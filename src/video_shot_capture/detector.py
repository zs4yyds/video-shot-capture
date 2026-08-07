from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from .models import SENSITIVITY_THRESHOLDS, DetectionStrategy, Segment
from .video_io import video_capture

ProgressCallback = Callable[[int, str], None]
CancelCallback = Callable[[], bool]


def hidden_subprocess_kwargs() -> dict[str, object]:
    kwargs: dict[str, object] = {}
    if sys.platform != "win32":
        return kwargs
    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    startupinfo = getattr(subprocess, "STARTUPINFO", None)
    startf_use_show_window = getattr(subprocess, "STARTF_USESHOWWINDOW", None)
    if startupinfo is not None and startf_use_show_window is not None:
        info = startupinfo()
        info.dwFlags |= startf_use_show_window
        info.wShowWindow = 0
        kwargs["startupinfo"] = info
    return kwargs


def histogram_distance(frame_a: np.ndarray, frame_b: np.ndarray) -> float:
    hist_a = _histogram(frame_a)
    hist_b = _histogram(frame_b)
    return float(cv2.compareHist(hist_a, hist_b, cv2.HISTCMP_BHATTACHARYYA))


def _histogram(frame: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    return cv2.calcHist([hsv], [0, 1, 2], None, [8, 8, 8], [0, 180, 0, 256, 0, 256])


def edge_distance(frame_a: np.ndarray, frame_b: np.ndarray) -> float:
    gray_a = cv2.cvtColor(frame_a, cv2.COLOR_BGR2GRAY)
    gray_b = cv2.cvtColor(frame_b, cv2.COLOR_BGR2GRAY)
    diff = cv2.absdiff(gray_a, gray_b)
    mean_diff = float(diff.mean())
    edges_a = cv2.Canny(gray_a, 80, 160)
    edges_b = cv2.Canny(gray_b, 80, 160)
    edge_change = float(cv2.absdiff(edges_a, edges_b).mean())
    return mean_diff + edge_change


def detect_cuts_from_frames(frames: list[np.ndarray], strategy: str, threshold: float) -> list[int]:
    cuts: list[int] = []
    distance_fn = histogram_distance if strategy == DetectionStrategy.HISTOGRAM.value else edge_distance
    for index in range(1, len(frames)):
        score = distance_fn(frames[index - 1], frames[index])
        if score > threshold:
            cuts.append(index)
    return cuts


def ffmpeg_cut_times(
    video_path: Path,
    ffmpeg: Path,
    threshold: float,
    cancel: CancelCallback | None = None,
) -> list[float]:
    cmd = [
        str(ffmpeg),
        "-hide_banner",
        "-i",
        str(video_path),
        "-vf",
        f"select='gt(scene,{threshold})',showinfo",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **hidden_subprocess_kwargs(),
    )
    times: list[float] = []
    pattern = re.compile(r"pts_time:(\d+(?:\.\d+)?)")
    assert proc.stderr is not None
    cancelled = False
    for line in proc.stderr:
        if cancel and cancel():
            cancelled = True
            proc.kill()
            break
        match = pattern.search(line)
        if match:
            try:
                times.append(float(match.group(1)))
            except ValueError:
                continue
    proc.wait()
    if cancelled:
        raise InterruptedError("已取消")
    if proc.returncode not in (0, None):
        raise RuntimeError(f"ffmpeg scene 检测失败，退出码 {proc.returncode}")
    return times


def merge_cuts(cuts: list[float], duration: float, min_segment_seconds: float) -> list[Segment]:
    boundaries = [0.0] + sorted(set(cuts)) + [duration]
    segments: list[Segment] = []
    for index in range(len(boundaries) - 1):
        start = boundaries[index]
        end = boundaries[index + 1]
        if end - start < min_segment_seconds and segments:
            segments[-1].end = end
            continue
        segments.append(Segment(index=len(segments), start=start, end=end))
    return segments


def detect_segments(
    video_path: Path,
    strategy: str,
    sensitivity: str,
    min_segment_seconds: float,
    ffmpeg: Path | None = None,
    progress: ProgressCallback | None = None,
    cancel: CancelCallback | None = None,
) -> list[Segment]:
    thresholds = SENSITIVITY_THRESHOLDS.get(strategy, SENSITIVITY_THRESHOLDS[DetectionStrategy.HISTOGRAM.value])
    threshold = float(thresholds.get(sensitivity, thresholds["medium"]))
    duration = _probe_duration(video_path, ffmpeg)

    if strategy == DetectionStrategy.FFMPEG.value:
        if ffmpeg is None or not ffmpeg.exists():
            raise RuntimeError("ffmpeg scene 策略不可用：未找到随包 ffmpeg")
        cuts = ffmpeg_cut_times(video_path, ffmpeg, threshold, cancel)
        if progress:
            progress(90, f"ffmpeg scene 检测完成，共 {len(cuts)} 个切换点")
        return merge_cuts(cuts, duration, min_segment_seconds)

    if strategy == DetectionStrategy.COMBINED.value:
        cuts = _combined_cuts(video_path, sensitivity, ffmpeg, duration, progress, cancel)
        return merge_cuts(cuts, duration, min_segment_seconds)

    cuts = _opencv_cuts(video_path, strategy, threshold, duration, progress, cancel)
    return merge_cuts(cuts, duration, min_segment_seconds)


def _combined_cuts(
    video_path: Path,
    sensitivity: str,
    ffmpeg: Path | None,
    duration: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
) -> list[float]:
    hist_threshold = float(
        SENSITIVITY_THRESHOLDS[DetectionStrategy.HISTOGRAM.value].get(sensitivity, 0.35)
    )
    edge_threshold = float(
        SENSITIVITY_THRESHOLDS[DetectionStrategy.EDGE.value].get(sensitivity, 22.0)
    )
    if progress:
        progress(5, "组合策略：直方图 + 像素/边缘差异")
    cuts = _combined_opencv_cuts(
        video_path,
        hist_threshold,
        edge_threshold,
        duration,
        progress,
        cancel,
    )
    if ffmpeg is not None and ffmpeg.exists():
        ffmpeg_threshold = float(
            SENSITIVITY_THRESHOLDS[DetectionStrategy.FFMPEG.value].get(sensitivity, 0.35)
        )
        if progress:
            progress(70, "组合策略：ffmpeg scene")
        cuts.extend(ffmpeg_cut_times(video_path, ffmpeg, ffmpeg_threshold, cancel))
    return sorted(set(cuts))


def _combined_opencv_cuts(
    video_path: Path,
    hist_threshold: float,
    edge_threshold: float,
    duration: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
) -> list[float]:
    with video_capture(video_path) as cap:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        previous: np.ndarray | None = None
        cuts: list[float] = []
        frame_index = 0
        while True:
            if cancel and cancel():
                raise InterruptedError("已取消")
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if previous is not None:
                if histogram_distance(previous, frame) > hist_threshold:
                    cuts.append(frame_index / fps)
                if edge_distance(previous, frame) > edge_threshold:
                    cuts.append(frame_index / fps)
            previous = frame
            frame_index += 1
            if total > 0 and frame_index % 30 == 0:
                pct = min(95, int(frame_index / total * 100))
                if progress:
                    progress(pct, f"正在检测切换点：{frame_index}/{total} 帧")
        return cuts


def _opencv_cuts(
    video_path: Path,
    strategy: str,
    threshold: float,
    duration: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
) -> list[float]:
    with video_capture(video_path) as cap:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        distance_fn = histogram_distance if strategy == DetectionStrategy.HISTOGRAM.value else edge_distance
        previous: np.ndarray | None = None
        cuts: list[float] = []
        frame_index = 0
        while True:
            if cancel and cancel():
                raise InterruptedError("已取消")
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if previous is not None:
                score = distance_fn(previous, frame)
                if score > threshold:
                    cuts.append(frame_index / fps)
            previous = frame
            frame_index += 1
            if total > 0 and frame_index % 30 == 0:
                pct = min(95, int(frame_index / total * 100))
                if progress:
                    progress(pct, f"正在检测切换点：{frame_index}/{total} 帧")
        return cuts


def _probe_duration(video_path: Path, ffmpeg: Path | None = None) -> float:
    try:
        with video_capture(video_path) as cap:
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            if total > 0 and fps > 0:
                return total / fps
    except RuntimeError:
        # OpenCV 打不开时交给 ffmpeg 探测
        pass
    if ffmpeg is not None and ffmpeg.exists():
        try:
            completed = subprocess.run(
                [str(ffmpeg), "-hide_banner", "-i", str(video_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
                **hidden_subprocess_kwargs(),
            )
            match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", completed.stderr)
            if match:
                return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
        except Exception:
            pass
    raise RuntimeError(f"无法探测视频时长：{video_path}")
