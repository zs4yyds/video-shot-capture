from __future__ import annotations

import contextlib
import multiprocessing as mp
import os
import queue
import threading
import time
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .detector import detect_segments
from .exporter import export_dir_for, export_frames
from .models import DetectionSettings, VideoItem
from .sampler import find_first_timestamp


def _detect_one_process(
    video_id: str,
    source: str,
    settings_dict: dict,
    ffmpeg_value: str | None,
    cancel_event,
    progress_queue,
) -> None:
    """在独立进程中检测单个视频，结果通过队列回传。"""
    settings = DetectionSettings.from_dict(settings_dict)
    ffmpeg = Path(ffmpeg_value) if ffmpeg_value else None
    if cancel_event.is_set():
        progress_queue.put(("failed", video_id, "已取消"))
        return
    progress_queue.put(("started", video_id))
    progress_queue.put(("progress", video_id, 0, "开始检测镜头切换"))
    try:
        segments = detect_segments(
            Path(source),
            settings.strategy,
            settings.sensitivity,
            settings.min_segment_seconds,
            ffmpeg=ffmpeg,
            threshold_override=settings.sensitivity_value,
            progress=lambda pct, msg: progress_queue.put(("progress", video_id, pct, msg)),
            cancel=cancel_event.is_set,
        )
        total_segments = max(1, len(segments))
        for index, segment in enumerate(segments):
            if cancel_event.is_set():
                raise InterruptedError("已取消")
            first, fell_back = find_first_timestamp(
                Path(source),
                segment.start,
                segment.end,
                settings,
                cancel=cancel_event.is_set,
            )
            pct = min(99, 95 + int((index + 1) / total_segments * 5))
            progress_queue.put(
                ("progress", video_id, pct, f"提取首帧 {index + 1}/{total_segments}")
            )
            if fell_back:
                progress_queue.put(
                    ("progress", video_id, pct, f"片段 {segment.index + 1} 未找到合格首帧，回退到片段起点")
                )
            segment.first_timestamp = round(first, 3)
            segment.candidates = []
        progress_queue.put(("detected", video_id, segments))
    except InterruptedError:
        progress_queue.put(("failed", video_id, "已取消"))
    except Exception as exc:
        progress_queue.put(("failed", video_id, f"检测失败：{exc}"))


class DetectWorker(QObject):
    progress = Signal(str, int, str)
    video_started = Signal(str)
    video_detected = Signal(str, list)
    video_failed = Signal(str, str)
    finished = Signal()

    def __init__(
        self,
        items: list[VideoItem],
        settings: DetectionSettings,
        ffmpeg: Path | None,
        max_workers: int | None = None,
    ) -> None:
        super().__init__()
        self.items = items
        self.settings = settings
        self.ffmpeg = ffmpeg
        self._max_workers = max_workers
        ctx = mp.get_context("spawn" if os.name == "nt" else "fork")
        self._ctx = ctx
        self._manager = mp.Manager()
        self._cancel_event = self._manager.Event()
        self._progress_queue = self._manager.Queue()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        if not self.items:
            with contextlib.suppress(Exception):
                self._manager.shutdown()
            self.finished.emit()
            return
        workers = self._max_workers or max(1, min(8, os.cpu_count() or 4))
        workers = min(len(self.items), workers)
        futures: dict[str, Future] = {}
        done_ids: set[str] = set()

        def process(message: tuple) -> None:
            kind = message[0]
            if kind == "started":
                self.video_started.emit(message[1])
            elif kind == "progress":
                _, video_id, percent, text = message
                self.progress.emit(video_id, percent, text)
            elif kind in ("detected", "failed"):
                video_id = message[1]
                done_ids.add(video_id)
                if kind == "detected":
                    self.video_detected.emit(video_id, message[2])
                else:
                    self.video_failed.emit(video_id, message[2])
                futures.pop(video_id, None)

        try:
            with ProcessPoolExecutor(max_workers=workers, mp_context=self._ctx) as executor:
                for item in self.items:
                    futures[item.id] = executor.submit(
                        _detect_one_process,
                        item.id,
                        str(item.source),
                        self.settings.to_dict(),
                        str(self.ffmpeg) if self.ffmpeg is not None else None,
                        self._cancel_event,
                        self._progress_queue,
                    )
                while futures:
                    try:
                        message = self._progress_queue.get(timeout=0.2)
                    except queue.Empty:
                        message = None
                    if message is not None:
                        process(message)
                        continue
                    # 子进程被系统杀死（OOM/崩溃）时不会发终态消息，必须主动兜底；
                    # 但队列消息可能滞后于 future 完成，先给队列 1 秒传递窗口再判失败。
                    for video_id, future in list(futures.items()):
                        if not future.done():
                            continue
                        grace_end = time.monotonic() + 1.0
                        while video_id in futures and video_id not in done_ids and time.monotonic() < grace_end:
                            try:
                                message = self._progress_queue.get(timeout=0.1)
                            except queue.Empty:
                                continue
                            process(message)
                        if video_id not in futures or video_id in done_ids:
                            continue
                        futures.pop(video_id, None)
                        try:
                            future.result()
                        except Exception as exc:
                            self.video_failed.emit(video_id, f"检测进程异常退出：{exc}")
                        else:
                            self.video_failed.emit(video_id, "检测进程异常退出（未返回结果）")
                for future in futures.values():
                    with contextlib.suppress(Exception):
                        future.result()
        finally:
            with contextlib.suppress(Exception):
                self._manager.shutdown()
        self.finished.emit()


class ExportWorker(QObject):
    progress = Signal(int, str)
    finished = Signal(int, int)
    failed = Signal(str)

    def __init__(
        self,
        source: Path,
        segments: list,
        settings: DetectionSettings,
        output_dir: Path,
        selected_first: set[int],
        selected_candidates: set[tuple[int, float]],
    ) -> None:
        super().__init__()
        self.source = source
        self.segments = segments
        self.settings = settings
        self.output_dir = output_dir
        self.target_dir = export_dir_for(source, output_dir)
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
                self.source,
                self.segments,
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
