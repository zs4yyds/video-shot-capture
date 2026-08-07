from __future__ import annotations

import contextlib
import queue
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from .models import SENSITIVITY_THRESHOLDS, DetectionStrategy, Segment
from .video_io import video_capture

ProgressCallback = Callable[[int, str], None]
CancelCallback = Callable[[], bool]


class _TimedVideoReader:
    """在独立守护线程里读帧，避免 cap.read() 在网络盘/损坏文件上无限阻塞。"""

    def __init__(self, cap, queue_size: int = 4, timeout_sec: float = 30.0) -> None:
        self._cap = cap
        self._queue: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=queue_size)
        self._timeout_sec = timeout_sec
        self._thread = threading.Thread(target=self._run, name="vsc-cv-reader", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            while True:
                ok, frame = self._cap.read()
                if not ok or frame is None:
                    self._queue.put((False, None))
                    return
                self._queue.put((True, frame))
        except Exception as exc:
            with contextlib.suppress(queue.Full):
                self._queue.put((False, exc))

    def read(self) -> tuple[bool, object]:
        try:
            return self._queue.get(timeout=self._timeout_sec)
        except queue.Empty as exc:
            raise RuntimeError(
                f"视频读取超过 {self._timeout_sec:.0f} 秒无数据，可能为网络盘、损坏文件或解码器卡死"
            ) from exc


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
    timeout_sec: float = 1200.0,
    progress: ProgressCallback | None = None,
    total_frames: int | None = None,
) -> list[float]:
    cmd = [
        str(ffmpeg),
        "-hide_banner",
        "-nostdin",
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
    assert proc.stderr is not None
    line_queue: queue.Queue[str | None] = queue.Queue()

    def _read_stderr() -> None:
        try:
            for line in proc.stderr:
                line_queue.put(line)
        finally:
            line_queue.put(None)

    reader = threading.Thread(target=_read_stderr, daemon=True)
    reader.start()
    times: list[float] = []
    pattern = re.compile(r"pts_time:(\d+(?:\.\d+)?)")
    frame_pattern = re.compile(r"\bn:(\d+)\b")
    if progress:
        progress(10, "正在启动 ffmpeg scene 检测")
    deadline = time.monotonic() + max(1.0, timeout_sec)
    while True:
        if cancel and cancel():
            proc.kill()
            reader.join(timeout=2)
            proc.wait(timeout=5)
            raise InterruptedError("已取消")
        if time.monotonic() > deadline:
            proc.kill()
            reader.join(timeout=2)
            proc.wait(timeout=5)
            raise RuntimeError(f"ffmpeg scene 检测超时（超过 {timeout_sec:.0f} 秒）")
        try:
            line = line_queue.get(timeout=0.2)
        except queue.Empty:
            if proc.poll() is not None and line_queue.empty():
                break
            continue
        if line is None:
            break
        match = pattern.search(line)
        if match:
            try:
                times.append(float(match.group(1)))
            except ValueError:
                continue
        frame_match = frame_pattern.search(line)
        if frame_match and total_frames and total_frames > 0:
            try:
                frame_number = int(frame_match.group(1))
            except ValueError:
                frame_number = 0
            pct = min(85, int(frame_number / total_frames * 100))
            if progress:
                progress(pct, f"ffmpeg scene 检测中：{frame_number}/{total_frames} 帧")
    reader.join(timeout=2)
    proc.wait()
    if proc.returncode not in (0, None):
        raise RuntimeError(f"ffmpeg scene 检测失败，退出码 {proc.returncode}")
    return times


def merge_cuts(cuts: list[float], duration: float, min_segment_seconds: float) -> list[Segment]:
    if duration <= 0:
        raise ValueError("duration must be positive")
    valid_cuts = sorted({float(cut) for cut in cuts if 0.0 < cut < duration})
    boundaries = [0.0] + valid_cuts + [duration]
    while len(boundaries) > 2 and boundaries[1] - 0.0 < min_segment_seconds:
        boundaries.pop(1)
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
    threshold_override: float | None = None,
    progress: ProgressCallback | None = None,
    cancel: CancelCallback | None = None,
) -> list[Segment]:
    thresholds = SENSITIVITY_THRESHOLDS.get(strategy, SENSITIVITY_THRESHOLDS[DetectionStrategy.HISTOGRAM.value])
    threshold = float(thresholds.get(sensitivity, thresholds["medium"]))
    if threshold_override is not None and strategy != DetectionStrategy.COMBINED.value:
        threshold = float(threshold_override)
    duration = _probe_duration(video_path, ffmpeg)

    if strategy == DetectionStrategy.FFMPEG.value:
        if ffmpeg is None or not ffmpeg.exists():
            raise RuntimeError("ffmpeg scene 策略不可用：未找到随包 ffmpeg")
        total_frames = int(duration * 25.0)
        cuts = ffmpeg_cut_times(
            video_path,
            ffmpeg,
            threshold,
            cancel,
            progress=progress,
            total_frames=total_frames,
        )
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
    try:
        cuts = _combined_opencv_cuts(
            video_path,
            hist_threshold,
            edge_threshold,
            duration,
            progress,
            cancel,
        )
    except (RuntimeError, OSError) as exc:
        if ffmpeg is None or not ffmpeg.exists():
            raise
        if progress:
            progress(10, f"组合策略 OpenCV 读取失败（{exc}），降级为 ffmpeg scene")
        cuts = []
    if ffmpeg is not None and ffmpeg.exists():
        ffmpeg_threshold = float(
            SENSITIVITY_THRESHOLDS[DetectionStrategy.FFMPEG.value].get(sensitivity, 0.35)
        )
        if progress:
            progress(70, "组合策略：ffmpeg scene")
        cuts.extend(
            ffmpeg_cut_times(
                video_path,
                ffmpeg,
                ffmpeg_threshold,
                cancel,
                progress=progress,
                total_frames=int(duration * 25.0),
            )
        )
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
        reader = _TimedVideoReader(cap)
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        previous: np.ndarray | None = None
        cuts: list[float] = []
        frame_index = 0
        while True:
            if cancel and cancel():
                raise InterruptedError("已取消")
            ok, frame = reader.read()
            if not ok and isinstance(frame, Exception):
                raise frame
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
        reader = _TimedVideoReader(cap)
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        distance_fn = histogram_distance if strategy == DetectionStrategy.HISTOGRAM.value else edge_distance
        previous: np.ndarray | None = None
        cuts: list[float] = []
        frame_index = 0
        while True:
            if cancel and cancel():
                raise InterruptedError("已取消")
            ok, frame = reader.read()
            if not ok and isinstance(frame, Exception):
                raise frame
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
                [str(ffmpeg), "-hide_banner", "-nostdin", "-i", str(video_path)],
                stdout=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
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
