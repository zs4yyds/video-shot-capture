from __future__ import annotations

import queue
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from .models import CandidateFrame, DetectionSettings, Segment
from .video_io import TimedVideoReader, _release_temp_copy, open_video_capture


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
    with TimedVideoReader.open(video_path, start_ms=max(0.0, start * 1000.0)) as reader:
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


def extract_frames_batch(
    video_path: Path,
    timestamps: list[float],
    timeout_sec: float = 8.0,
) -> list[np.ndarray | None]:
    """批量抽帧：打开一次视频，逐时间戳 seek+read；单个超时计为失败帧。"""
    if not timestamps:
        return []
    try:
        cap, temp_copy = open_video_capture(video_path)
    except RuntimeError:
        return [None] * len(timestamps)
    timed_out = False
    results: list[np.ndarray | None] = []
    try:
        for timestamp in timestamps:
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, timestamp * 1000.0))
            try:
                ok, frame = _read_one_timeout(cap, timeout_sec)
            except RuntimeError:
                timed_out = True
                results.append(None)
                continue
            results.append(frame if ok and frame is not None else None)
    finally:
        if timed_out:
            # 可能有读线程仍阻塞在 cap.read()，跳过释放避免跨线程崩溃
            print("警告：导出存在读帧超时，跳过视频句柄释放以避免崩溃", file=sys.stderr)
        else:
            cap.release()
            if temp_copy is not None:
                _release_temp_copy(temp_copy)
    return results


def sample_candidates(
    segment: Segment,
    first_timestamp: float,
    interval: float,
) -> list[CandidateFrame]:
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
