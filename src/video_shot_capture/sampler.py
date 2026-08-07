from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from .models import CandidateFrame, DetectionSettings, Segment
from .video_io import video_capture


def extract_frame(video_path: Path, timestamp: float) -> np.ndarray | None:
    try:
        with video_capture(video_path) as cap:
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, timestamp * 1000.0))
            ok, frame = cap.read()
            return frame if ok and frame is not None else None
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
    if brightness < settings.black_threshold:
        return False
    if brightness > settings.bright_threshold:
        return False
    if frame_blur_score(frame) < settings.blur_threshold:
        return False
    return True


def find_first_timestamp(
    video_path: Path,
    start: float,
    end: float,
    settings: DetectionSettings,
) -> float:
    try:
        with video_capture(video_path) as cap:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
            position = start
            while position < end:
                cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, position * 1000.0))
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if first_frame_is_acceptable(frame, settings):
                    return position
                position += 1.0 / max(1.0, fps)
            return start
    except RuntimeError:
        return start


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
