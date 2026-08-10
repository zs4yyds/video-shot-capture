from __future__ import annotations

import queue
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from .models import CandidateFrame, DetectionSettings, Segment
from .video_io import TimedVideoReader, _release_temp_copy, open_video_capture, warn_skipped_release


def extract_frame(video_path: Path, timestamp: float) -> np.ndarray | None:
    target_ms = max(0.0, timestamp * 1000.0)
    try:
        with TimedVideoReader.open(video_path, start_ms=target_ms) as reader:
            best_frame = None
            best_deviation = float("inf")
            for _ in range(3):
                ok, frame = reader.read()
                if not ok or frame is None:
                    break
                actual_ms = float(reader.cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
                if actual_ms <= 0:
                    # 后端不支持位置校验时接受该帧，避免本可用的帧被误判失败
                    return frame
                deviation = abs(actual_ms - target_ms)
                if deviation < best_deviation:
                    best_frame = frame
                    best_deviation = deviation
                if deviation <= 2000.0:
                    return frame
            if best_frame is not None and best_deviation <= 2000.0:
                return best_frame
            return None
    except RuntimeError:
        return None


def extract_thumbnail(video_path: Path, timestamp: float, max_width: int = 960) -> np.ndarray | None:
    """用 ffmpeg 快速抽取并缩小单帧，适合高分辨率/HEVC 视频。"""
    from .paths import ffmpeg_path

    ffmpeg = ffmpeg_path()
    if ffmpeg is None:
        return None
    cmd = [
        str(ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{timestamp:.3f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-vf",
        f"scale={max_width}:-2",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-",
    ]
    kwargs: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL, "timeout": 30}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(cmd, check=False, **kwargs)
    except Exception:
        return None
    if completed.returncode != 0 or not completed.stdout:
        return None
    try:
        frame = cv2.imdecode(np.frombuffer(completed.stdout, dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None
    return frame if frame is not None else None


def frame_brightness(frame: np.ndarray) -> float:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return float(gray.mean())


def frame_blur_score(frame: np.ndarray) -> float:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def first_frame_is_acceptable(frame: np.ndarray, settings: DetectionSettings) -> bool:
    if not settings.first_frame_filter:
        return True
    brightness = frame_brightness(frame)
    return (
        brightness >= settings.black_threshold
        and brightness <= settings.bright_threshold
        and frame_blur_score(frame) >= settings.blur_threshold
    )


def find_first_timestamp(
    video_path: Path,
    start: float,
    end: float,
    settings: DetectionSettings,
    cancel: Callable[[], bool] | None = None,
) -> tuple[float, bool]:
    try:
        reader = TimedVideoReader.open(video_path, start_ms=max(0.0, start * 1000.0))
    except RuntimeError as exc:
        raise RuntimeError(f"打开失败：{exc}") from exc
    with reader:
        fps = reader.fps
        position = start
        while position < end:
            if cancel and cancel():
                raise InterruptedError("已取消")
            ok, frame = reader.read()
            if not ok or frame is None:
                break
            if first_frame_is_acceptable(frame, settings):
                return position, False
            position += 1.0 / max(1.0, fps)
        return start, True


def _read_one_timeout(cap, timeout_sec: float = 8.0):
    result: queue.Queue = queue.Queue(maxsize=1)

    def _read() -> None:
        try:
            result.put(cap.read())
        except Exception as exc:
            result.put((False, exc))

    thread = threading.Thread(target=_read, daemon=True)
    thread.start()
    try:
        return result.get(timeout=timeout_sec)
    except queue.Empty as exc:
        raise RuntimeError(f"视频读取超过 {timeout_sec:.0f} 秒无数据，可能为网络盘、损坏文件或解码器卡死") from exc


def _read_validated_frame(cap, target_ms: float, timeout_sec: float = 8.0) -> np.ndarray | None:
    """最多 3 次 seek+read，校验实际位置偏差；超时抛 RuntimeError。"""
    for _ in range(3):
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, target_ms))
        ok, frame = _read_one_timeout(cap, timeout_sec)
        if not ok or frame is None:
            return None
        actual_ms = float(cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
        if actual_ms <= 0:
            # 后端不支持位置校验时接受该帧
            return frame
        if abs(actual_ms - target_ms) <= 2000.0:
            return frame
    return None


def extract_frames_stream(
    video_path: Path,
    timestamps: list[float],
    cancel: Callable[[], bool] | None = None,
    timeout_sec: float = 8.0,
):
    """流式逐帧解码+校验：打开一次视频，一帧解完即交给调用方写盘。

    单帧超时立即终止整批（不继续复用可能被阻塞读线程占用的 cap），
    剩余帧由调用方按失败处理。取消时同样立即停止解码。
    """
    if not timestamps:
        return
    try:
        cap, temp_copy = open_video_capture(video_path)
    except RuntimeError:
        for _ in timestamps:
            yield None
        return
    timed_out = False
    try:
        for timestamp in timestamps:
            if cancel and cancel():
                return
            try:
                frame = _read_validated_frame(cap, timestamp * 1000.0, timeout_sec)
            except RuntimeError:
                timed_out = True
                return
            yield frame
    finally:
        if timed_out:
            # 读线程可能仍阻塞在 cap.read()：不再使用该 cap，跳过释放避免跨线程崩溃
            warn_skipped_release("导出存在读帧超时，跳过视频句柄释放以避免崩溃")
        else:
            cap.release()
            if temp_copy is not None:
                _release_temp_copy(temp_copy)


def sample_candidates(
    segment: Segment,
    first_timestamp: float,
    interval: float,
    all_frames: bool = False,
    fps: float | None = None,
) -> list[CandidateFrame]:
    if all_frames and fps and fps > 0:
        start_idx = max(0, int(round(first_timestamp * fps)))
        end_idx = max(start_idx, int(round(segment.end * fps)) - 1)
        timestamps = [round(first_timestamp, 3)]
        timestamps.extend(round(index / fps, 3) for index in range(start_idx + 1, end_idx + 1))
    else:
        interval = max(0.1, float(interval))
        timestamps = [first_timestamp]
        timestamp = first_timestamp + interval
        while timestamp < segment.end - 0.001:
            timestamps.append(timestamp)
            timestamp += interval
    return [
        CandidateFrame(
            segment_index=segment.index,
            timestamp=round(ts, 3),
            is_first=index == 0,
        )
        for index, ts in enumerate(timestamps)
    ]
