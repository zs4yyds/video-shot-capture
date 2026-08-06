from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

from video_shot_capture.exporter import export_frames
from video_shot_capture.main_window import MainWindow
from video_shot_capture.models import DetectionSettings
from video_shot_capture.workers import DetectWorker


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
        window.video_list.setCurrentRow(0)
        app.processEvents()
        assert window.first_strip.count() == len(item.segments)

        window._on_first_clicked(("first", 0))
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
