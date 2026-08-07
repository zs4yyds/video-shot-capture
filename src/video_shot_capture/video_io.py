from __future__ import annotations

import atexit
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
_TEMP_COPY_REFS: dict[Path, int] = {}
_TEMP_COPY_ORPHANS: set[Path] = set()


def _candidate_ascii_temp_dirs() -> list[Path]:
    candidates: list[Path] = []
    base = Path(tempfile.gettempdir()).resolve()
    if str(base).isascii():
        candidates.append(base)
    system_root = os.environ.get("SYSTEMROOT", "")
    if system_root:
        candidates.append(Path(system_root) / "Temp")
    local = os.environ.get("LOCALAPPDATA", "")
    if local and str(local).isascii():
        candidates.append(Path(local) / "Temp")
    seen: set[str] = set()
    unique: list[Path] = []
    for candidate in candidates:
        key = str(candidate).lower()
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def _ascii_temp_dir() -> Path:
    failures: list[str] = []
    for candidate in _candidate_ascii_temp_dirs():
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe_fd, probe_name = tempfile.mkstemp(prefix="vsc_probe_", dir=str(candidate))
            os.close(probe_fd)
            Path(probe_name).unlink(missing_ok=True)
            return candidate
        except OSError as exc:
            failures.append(f"{candidate}（{exc}）")
    raise RuntimeError(f"无法找到可写的 ASCII 临时目录：{'；'.join(failures)}")


def _release_temp_copy(path: Path) -> None:
    with _TEMP_CACHE_LOCK:
        refs = _TEMP_COPY_REFS.get(path, 0)
        if refs <= 1:
            _TEMP_COPY_REFS.pop(path, None)
            if path in _TEMP_COPY_ORPHANS:
                _TEMP_COPY_ORPHANS.discard(path)
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
        else:
            _TEMP_COPY_REFS[path] = refs - 1


def _cleanup_temp_copies() -> None:
    with _TEMP_CACHE_LOCK:
        paths = list(_TEMP_COPY_CACHE.values()) + list(_TEMP_COPY_ORPHANS)
        _TEMP_COPY_CACHE.clear()
        _TEMP_COPY_ORPHANS.clear()
        _TEMP_COPY_REFS.clear()
    for path in paths:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


atexit.register(_cleanup_temp_copies)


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
            _TEMP_COPY_REFS[cached] = _TEMP_COPY_REFS.get(cached, 0) + 1
            return cached
        while len(_TEMP_COPY_CACHE) >= _TEMP_CACHE_LIMIT:
            _old_key, old_path = _TEMP_COPY_CACHE.popitem(last=False)
            if _TEMP_COPY_REFS.get(old_path, 0) > 0:
                # 仍被任务使用：先移出缓存，引用释放后再删除
                _TEMP_COPY_ORPHANS.add(old_path)
            else:
                _TEMP_COPY_REFS.pop(old_path, None)
                with contextlib.suppress(OSError):
                    old_path.unlink(missing_ok=True)
        try:
            fd, name = tempfile.mkstemp(
                prefix="vsc_", suffix=path.suffix or ".mp4", dir=str(_ascii_temp_dir())
            )
        except OSError as exc:
            raise RuntimeError(f"无法创建视频临时副本：{exc}（请检查临时目录）") from exc
        os.close(fd)
        temp_path = Path(name)
        try:
            shutil.copy2(path, temp_path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        _TEMP_COPY_CACHE[key] = temp_path
        _TEMP_COPY_REFS[temp_path] = 1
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
        if target != path:
            _release_temp_copy(target)
