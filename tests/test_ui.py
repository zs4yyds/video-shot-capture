from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

from video_shot_capture.exporter import export_frames
from video_shot_capture.main_window import MainWindow
from video_shot_capture.models import DetectionSettings, VideoItem
from video_shot_capture.widgets import ThumbnailCard, ThumbnailStrip
from video_shot_capture.workers import DetectWorker, ExportWorker


def _make_test_video(path: Path) -> Path:
    fps = 10
    width, height = 320, 180
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (width, height))
    scenes = [
        np.zeros((height, width, 3), dtype=np.uint8),
        np.full((height, width, 3), 255, dtype=np.uint8),
        np.full((height, width, 3), (0, 0, 255), dtype=np.uint8),
    ]
    for scene in scenes:
        for _ in range(fps * 2):
            writer.write(scene)
    writer.release()
    return path


def test_ui_detection_strips_and_export(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    video_path = _make_test_video(tmp_path / "sample.avi")
    window = MainWindow()
    try:
        item = window._add_video_path(video_path)
        assert item is not None

        settings = DetectionSettings(strategy="histogram", sensitivity="low")
        worker = DetectWorker([item], settings, None)
        worker.run()

        assert item.status.value == "done"
        assert len(item.segments) >= 2
        window.file_list.setCurrentRow(0)
        app.processEvents()
        assert window.first_strip.count() == len(item.segments)

        window.on_first_clicked(("first", 0))
        app.processEvents()
        assert window.candidate_strip.count() >= 1

        segment = item.segments[0]
        segment.first_selected = True
        segment.candidates[0].selected = True
        output_dir = tmp_path / "out"
        ok, failed = export_frames(
            item,
            settings,
            output_dir,
            {0},
            {(0, segment.candidates[0].timestamp)},
        )
        assert ok == 1
        assert failed == 0
        assert list(output_dir.rglob("*.jpg"))
    finally:
        window.close()
        app.processEvents()


def test_export_worker_failure_still_finishes(tmp_path: Path) -> None:
    QApplication.instance() or QApplication([])
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    video = VideoItem(source=tmp_path / "missing.avi")
    worker = ExportWorker(video, DetectionSettings(), blocker, set(), set())
    counts = {"finished": 0, "failed": 0}
    worker.finished.connect(lambda *_: counts.__setitem__("finished", counts["finished"] + 1))
    worker.failed.connect(lambda *_: counts.__setitem__("failed", counts["failed"] + 1))

    worker.run()

    assert counts["failed"] == 1
    assert counts["finished"] == 1


def test_strip_select_all(tmp_path: Path) -> None:
    QApplication.instance() or QApplication([])
    video_path = _make_test_video(tmp_path / "sample.avi")
    strip = ThumbnailStrip("片段首帧")
    card_a = ThumbnailCard(("first", 0), "片段 1", "0.0-1.0s", video_path, 0.0)
    card_b = ThumbnailCard(("first", 1), "片段 2", "1.0-2.0s", video_path, 1.0)
    strip.add_card(card_a)
    strip.add_card(card_b)

    strip.select_all_check.setChecked(True)

    assert card_a.checkbox.isChecked()
    assert card_b.checkbox.isChecked()


def test_remove_and_clear(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        first = _make_test_video(tmp_path / "a.avi")
        second = _make_test_video(tmp_path / "b.avi")
        window._add_video_path(first)
        window._add_video_path(second)
        assert window.file_list.count() == 2

        window.file_list.item(0).setSelected(True)
        window.file_list.item(1).setSelected(True)
        window.remove_selected()
        assert window.file_list.count() == 0
        assert len(window.order) == 0

        window._add_video_path(first)
        window._add_video_path(second)
        window.clear_items()
        assert window.file_list.count() == 0
        assert len(window.items) == 0
    finally:
        window.close()
        app.processEvents()


def test_export_finished_updates_ui_from_worker_thread(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = _make_test_video(tmp_path / "sample.avi")
        item = window._add_video_path(video_path)
        settings = DetectionSettings(strategy="histogram", sensitivity="low")
        worker = DetectWorker([item], settings, None)
        worker.run()
        item.segments[0].first_selected = True
        window.file_list.setCurrentRow(0)
        window._start_export(item, {0}, set())

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            app.processEvents()
            if window.export_thread is None:
                break
            time.sleep(0.01)

        assert "导出完成" in window.status_label.text()
    finally:
        window.close()
        app.processEvents()
