from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path

import cv2


def path_needs_temp_copy(path: Path) -> bool:
    # Windows 上 OpenCV 对非 ASCII 路径支持不可靠，复制到临时 ASCII 路径再读取
    return os.name == "nt" and not str(path).isascii()


@contextlib.contextmanager
def video_capture(path: Path):
    target = path
    temp_path: Path | None = None
    cap = None
    try:
        if path_needs_temp_copy(path) and path.exists():
            fd, name = tempfile.mkstemp(prefix="vsc_", suffix=path.suffix or ".mp4")
            os.close(fd)
            temp_path = Path(name)
            shutil.copy2(path, temp_path)
            target = temp_path
        cap = cv2.VideoCapture(str(target))
        if cap is None or not cap.isOpened():
            raise RuntimeError(f"无法打开视频：{path}")
        yield cap
    finally:
        if cap is not None:
            cap.release()
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
