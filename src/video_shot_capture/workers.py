from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .detector import detect_segments
from .exporter import export_frames
from .models import DetectionSettings, VideoItem, VideoStatus
from .sampler import find_first_timestamp


class DetectWorker(QObject):
    progress = Signal(str, int, str)
    video_detected = Signal(str, list)
    video_failed = Signal(str, str)
    finished = Signal()

    def __init__(
        self,
        items: list[VideoItem],
        settings: DetectionSettings,
        ffmpeg: Path | None,
    ) -> None:
        super().__init__()
        self.items = items
        self.settings = settings
        self.ffmpeg = ffmpeg
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        for item in self.items:
            if self._cancel_event.is_set():
                snapshot = (item.status, item.progress, item.message, item.stale)
                item.status = VideoStatus.CANCELLED
                item.message = "已取消"
                self.video_failed.emit(item.id, "已取消")
                item.status, item.progress, item.message, item.stale = snapshot
                continue
            snapshot = (item.status, item.progress, item.message, item.stale)
            item.status = VideoStatus.DETECTING
            item.progress = 0
            item.message = ""
            self.progress.emit(item.id, 0, "开始检测镜头切换")
            try:
                segments = detect_segments(
                    item.source,
                    self.settings.strategy,
                    self.settings.sensitivity,
                    self.settings.min_segment_seconds,
                    ffmpeg=self.ffmpeg,
                    threshold_override=self.settings.sensitivity_value,
                    progress=lambda pct, msg, tid=item.id: self.progress.emit(tid, pct, msg),
                    cancel=self._cancel_event.is_set,
                )
                for segment in segments:
                    first, fell_back = find_first_timestamp(
                        item.source,
                        segment.start,
                        segment.end,
                        self.settings,
                        cancel=self._cancel_event.is_set,
                    )
                    if fell_back:
                        self.progress.emit(item.id, 50, f"片段 {segment.index + 1} 未找到合格首帧，回退到片段起点")
                    segment.first_timestamp = round(first, 3)
                    segment.candidates = []
                item.segments = segments
                item.status = VideoStatus.DONE
                item.stale = False
                item.message = f"检测到 {len(segments)} 个片段"
                self.video_detected.emit(item.id, segments)
            except InterruptedError:
                item.status, item.progress, item.message, item.stale = snapshot
                item.message = "已取消"
                self.video_failed.emit(item.id, "已取消")
            except Exception as exc:
                item.status, item.progress, item.message, item.stale = snapshot
                item.message = f"检测失败：{exc}"
                self.video_failed.emit(item.id, f"检测失败：{exc}")
        self.finished.emit()


class ExportWorker(QObject):
    progress = Signal(int, str)
    finished = Signal(int, int)
    failed = Signal(str)

    def __init__(
        self,
        video: VideoItem,
        settings: DetectionSettings,
        output_dir: Path,
        selected_first: set[int],
        selected_candidates: set[tuple[int, float]],
    ) -> None:
        super().__init__()
        self.video = video
        self.settings = settings
        self.output_dir = output_dir
        self.selected_first = selected_first
        self.selected_candidates = selected_candidates
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self) -> None:
        ok = 0
        failed = 0
        try:
            ok, failed = export_frames(
                self.video,
                self.settings,
                self.output_dir,
                self.selected_first,
                self.selected_candidates,
                progress=self.progress.emit,
                cancel=self._cancel_event.is_set,
            )
        except Exception as exc:
            failed = max(failed, 1)
            self.failed.emit(f"导出失败：{exc}")
        finally:
            self.finished.emit(ok, failed)
