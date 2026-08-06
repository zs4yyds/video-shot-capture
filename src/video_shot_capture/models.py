from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from uuid import uuid4


class VideoStatus(str, Enum):
    WAITING = "waiting"
    DETECTING = "detecting"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DetectionStrategy(str, Enum):
    HISTOGRAM = "histogram"
    EDGE = "edge"
    FFMPEG = "ffmpeg"
    COMBINED = "combined"


STRATEGY_LABELS = {
    DetectionStrategy.HISTOGRAM.value: "直方图差异",
    DetectionStrategy.EDGE.value: "像素/边缘差异",
    DetectionStrategy.FFMPEG.value: "ffmpeg scene",
    DetectionStrategy.COMBINED.value: "组合策略",
}


SENSITIVITY_THRESHOLDS: dict[str, dict[str, float]] = {
    DetectionStrategy.HISTOGRAM.value: {"low": 0.25, "medium": 0.35, "high": 0.50},
    DetectionStrategy.EDGE.value: {"low": 12.0, "medium": 22.0, "high": 36.0},
    DetectionStrategy.FFMPEG.value: {"low": 0.25, "medium": 0.35, "high": 0.50},
}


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

    def reset_results(self) -> None:
        self.segments = []
        self.status = VideoStatus.WAITING
        self.progress = 0
        self.message = ""
        self.stale = False


@dataclass
class DetectionSettings:
    strategy: str = DetectionStrategy.HISTOGRAM.value
    sensitivity: str = "medium"
    min_segment_seconds: float = 0.5
    candidate_interval: float = 2.0
    first_frame_filter: bool = False
    black_threshold: float = 12.0
    bright_threshold: float = 245.0
    blur_threshold: float = 40.0
    export_format: str = "jpg"

    def to_dict(self) -> dict[str, object]:
        return {
            "strategy": self.strategy,
            "sensitivity": self.sensitivity,
            "min_segment_seconds": self.min_segment_seconds,
            "candidate_interval": self.candidate_interval,
            "first_frame_filter": self.first_frame_filter,
            "black_threshold": self.black_threshold,
            "bright_threshold": self.bright_threshold,
            "blur_threshold": self.blur_threshold,
            "export_format": self.export_format,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> "DetectionSettings":
        settings = cls()
        for key in settings.to_dict():
            if key in payload and payload[key] is not None:
                setattr(settings, key, payload[key])
        return settings
