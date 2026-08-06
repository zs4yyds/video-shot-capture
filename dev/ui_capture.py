from __future__ import annotations

import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

from video_shot_capture.main_window import MainWindow
from video_shot_capture.models import DetectionSettings
from video_shot_capture.workers import DetectWorker


OUTPUT = Path(__file__).resolve().parent.parent / ".codex-tmp" / "ui-window.png"
SAMPLE = Path("/tmp/vsc_ui_sample.avi")


def make_test_video(path: Path) -> Path:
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


def main() -> int:
    app = QApplication(sys.argv)
    video_path = make_test_video(SAMPLE)
    window = MainWindow()
    item = window._add_video_path(video_path)
    worker = DetectWorker([item], DetectionSettings(strategy="histogram", sensitivity="low"), None)
    worker.run()
    window.resize(1180, 760)
    window.file_list.setCurrentRow(0)
    window.on_first_clicked(("first", 0))
    window.show()
    for _ in range(12):
        app.processEvents()
        time.sleep(0.1)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    saved = window.grab().save(str(OUTPUT))
    print(f"SAVED {OUTPUT} {saved}")
    window.close()
    app.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
