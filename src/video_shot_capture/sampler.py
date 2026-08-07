from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from .models import CandidateFrame, DetectionSettings, Segment
from .video_io import TimedVideoReader


def extract_frame(video_path: Path, timestamp: float) -> np.ndarray | None:
    target_ms = max(0.0, timestamp * 1000.0)
    try:
        with TimedVideoReader.open(video_path, start_ms=target_ms) as reader:
            ok, frame = reader.read()
            if not ok or frame is None:
                return None
            actual_ms = float(reader.cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
            if actual_ms > 0 and abs(actual_ms - target_ms) > 2000.0:
                # seek 偏差过大时再读一帧；仍不理想则接受当前帧，避免导出失败
                ok, frame = reader.read()
                if not ok or frame is None:
                    return None
            return frame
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
    try:
        with TimedVideoReader.open(video_path, start_ms=max(0.0, start * 1000.0)) as reader:
            fps = float(reader.cap.get(cv2.CAP_PROP_FPS) or 25.0)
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
    except RuntimeError:
        return start, True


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
