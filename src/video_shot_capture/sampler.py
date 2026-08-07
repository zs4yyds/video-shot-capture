from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from .models import CandidateFrame, DetectionSettings, Segment
from .video_io import video_capture


def extract_frame(video_path: Path, timestamp: float) -> np.ndarray | None:
    try:
        with video_capture(video_path) as cap:
            target_ms = max(0.0, timestamp * 1000.0)
            best_frame = None
            best_deviation = float("inf")
            for _ in range(3):
                cap.set(cv2.CAP_PROP_POS_MSEC, target_ms)
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                actual_ms = float(cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
                deviation = abs(actual_ms - target_ms) if actual_ms > 0 else 0.0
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
    try:
        with video_capture(video_path) as cap:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
            position = start
            while position < end:
                if cancel and cancel():
                    raise InterruptedError("已取消")
                cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, position * 1000.0))
                ok, frame = cap.read()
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
