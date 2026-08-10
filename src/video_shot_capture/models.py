from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from uuid import uuid4


class VideoStatus(StrEnum):
    WAITING = "waiting"
    DETECTING = "detecting"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DetectionStrategy(StrEnum):
    HISTOGRAM = "histogram"
    EDGE = "edge"
    FFMPEG = "ffmpeg"
    COMBINED = "combined"
    ADAPTIVE = "adaptive"
    SCENEDETECT = "scenedetect"
    SCENEDETECT_ADAPTIVE = "scenedetect_adaptive"


STRATEGY_LABELS = {
    DetectionStrategy.SCENEDETECT.value: "智能转场检测（推荐）",
    DetectionStrategy.SCENEDETECT_ADAPTIVE.value: "智能转场-运动自适应",
    DetectionStrategy.ADAPTIVE.value: "自适应检测",
    DetectionStrategy.HISTOGRAM.value: "直方图差异",
    DetectionStrategy.EDGE.value: "像素/边缘差异",
    DetectionStrategy.FFMPEG.value: "ffmpeg scene",
    DetectionStrategy.COMBINED.value: "组合策略",
}


SENSITIVITY_THRESHOLDS: dict[str, dict[str, float]] = {
    DetectionStrategy.HISTOGRAM.value: {"low": 0.25, "medium": 0.35, "high": 0.50},
    DetectionStrategy.EDGE.value: {"low": 12.0, "medium": 22.0, "high": 36.0},
    DetectionStrategy.FFMPEG.value: {"low": 0.25, "medium": 0.35, "high": 0.50},
    DetectionStrategy.SCENEDETECT.value: {"low": 35.0, "medium": 27.0, "high": 18.0},
    DetectionStrategy.SCENEDETECT_ADAPTIVE.value: {"low": 4.0, "medium": 3.0, "high": 2.0},
}

_UNSET_SENSITIVITY_VALUE = float("nan")


def default_sensitivity_value(strategy: str, sensitivity: str) -> float:
    thresholds = SENSITIVITY_THRESHOLDS.get(strategy)
    if thresholds:
        return float(thresholds.get(sensitivity, thresholds["medium"]))
    return 0.35


@dataclass
class CandidateFrame:
    segment_index: int
    timestamp: float
    selected: bool = False
    is_first: bool = False


@dataclass
class Segment:
    index: int
    start: float
    end: float
    first_timestamp: float | None = None
    first_selected: bool = False
    candidates: list[CandidateFrame] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class VideoItem:
    source: Path
    id: str = field(default_factory=lambda: uuid4().hex[:12])
    status: VideoStatus = VideoStatus.WAITING
    progress: int = 0
    message: str = ""
    stale: bool = False
    segments: list[Segment] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.source.name


@dataclass
class DetectionSettings:
    strategy: str = DetectionStrategy.SCENEDETECT.value
    sensitivity: str = "medium"
    sensitivity_value: float = _UNSET_SENSITIVITY_VALUE
    min_segment_seconds: float = 0.5
    candidate_interval: float = 1.0
    candidate_all_frames: bool = True
    first_frame_filter: bool = False
    black_threshold: float = 12.0
    bright_threshold: float = 245.0
    blur_threshold: float = 40.0
    export_format: str = "jpg"

    def __post_init__(self) -> None:
        if math.isnan(self.sensitivity_value):
            self.sensitivity_value = default_sensitivity_value(self.strategy, self.sensitivity)

    def to_dict(self) -> dict[str, object]:
        sensitivity_value = self.sensitivity_value
        if math.isnan(sensitivity_value):
            sensitivity_value = default_sensitivity_value(self.strategy, self.sensitivity)
        return {
            "strategy": self.strategy,
            "sensitivity": self.sensitivity,
            "sensitivity_value": sensitivity_value,
            "min_segment_seconds": self.min_segment_seconds,
            "candidate_interval": self.candidate_interval,
            "candidate_all_frames": self.candidate_all_frames,
            "first_frame_filter": self.first_frame_filter,
            "black_threshold": self.black_threshold,
            "bright_threshold": self.bright_threshold,
            "blur_threshold": self.blur_threshold,
            "export_format": self.export_format,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> DetectionSettings:
        settings = cls()
        strategy = str(payload.get("strategy", ""))
        if strategy in {item.value for item in DetectionStrategy}:
            settings.strategy = strategy
        sensitivity = str(payload.get("sensitivity", ""))
        if sensitivity in {"low", "medium", "high"}:
            settings.sensitivity = sensitivity
        settings.sensitivity_value = _clamped_float(
            payload.get("sensitivity_value"),
            default_sensitivity_value(settings.strategy, settings.sensitivity),
            0.0,
            100.0,
        )
        settings.min_segment_seconds = _clamped_float(payload.get("min_segment_seconds"), 0.5, 0.1, 60.0)
        settings.candidate_interval = _clamped_float(payload.get("candidate_interval"), 1.0, 0.5, 60.0)
        settings.candidate_all_frames = _as_bool(payload.get("candidate_all_frames"), True)
        settings.first_frame_filter = _as_bool(payload.get("first_frame_filter"), False)
        settings.black_threshold = _clamped_float(payload.get("black_threshold"), 12.0, 0.0, 255.0)
        settings.bright_threshold = _clamped_float(payload.get("bright_threshold"), 245.0, 0.0, 255.0)
        settings.blur_threshold = _clamped_float(payload.get("blur_threshold"), 40.0, 0.0, 2000.0)
        export_format = str(payload.get("export_format", "")).lower()
        if export_format in {"jpg", "jpeg"}:
            settings.export_format = "jpg"
        elif export_format == "png":
            settings.export_format = "png"
        return settings


def _clamped_float(value: object, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _as_bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    try:
        return bool(value)
    except Exception:
        return default
