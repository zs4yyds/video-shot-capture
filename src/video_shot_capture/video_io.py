from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

import cv2


def path_needs_temp_copy(path: Path) -> bool:
    # Windows 上 OpenCV 对非 ASCII 路径支持不可靠，复制到临时 ASCII 路径再读取
    return os.name == "nt" and not str(path).isascii()


_TEMP_COPY_CACHE: OrderedDict[str, Path] = OrderedDict()
_TEMP_CACHE_LIMIT = 8
_TEMP_CACHE_LOCK = threading.Lock()


def _ascii_temp_dir() -> Path:
    base = Path(tempfile.gettempdir()).resolve()
    if str(base).isascii():
        return base
    system_root = os.environ.get("SYSTEMROOT", "")
    if system_root:
        candidate = Path(system_root) / "Temp"
        if str(candidate).isascii():
            return candidate
    return base


def _cached_temp_copy(path: Path) -> Path:
    try:
        stat = path.stat()
    except OSError:
        return path
    key = f"{path}:{stat.st_mtime_ns}:{stat.st_size}"
    with _TEMP_CACHE_LOCK:
        cached = _TEMP_COPY_CACHE.get(key)
        if cached is not None:
            _TEMP_COPY_CACHE.move_to_end(key)
            return cached
        if len(_TEMP_COPY_CACHE) >= _TEMP_CACHE_LIMIT:
            _old_key, old_path = _TEMP_COPY_CACHE.popitem(last=False)
            with contextlib.suppress(OSError):
                old_path.unlink(missing_ok=True)
        fd, name = tempfile.mkstemp(prefix="vsc_", suffix=path.suffix or ".mp4", dir=str(_ascii_temp_dir()))
        os.close(fd)
        temp_path = Path(name)
        try:
            shutil.copy2(path, temp_path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        _TEMP_COPY_CACHE[key] = temp_path
        return temp_path


@contextlib.contextmanager
def video_capture(path: Path):
    target = path
    cap = None
    try:
        if path_needs_temp_copy(path) and path.exists():
            target = _cached_temp_copy(path)
        cap = cv2.VideoCapture(str(target))
        if cap is None or not cap.isOpened():
            raise RuntimeError(f"无法打开视频：{path}")
        yield cap
    finally:
        if cap is not None:
            cap.release()
