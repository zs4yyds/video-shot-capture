from __future__ import annotations

import atexit
import contextlib
import os
import queue
import shutil
import sys
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Callable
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
_SKIPPED_RELEASES: list[int] = [0]
_SKIPPED_RELEASE_LIMIT = 16
_SKIPPED_RELEASE_LOCK = threading.Lock()
warning_callback: Callable[[str], None] | None = None


def emit_warning(message: str) -> None:
    if warning_callback is not None:
        with contextlib.suppress(Exception):
            warning_callback(message)
            return
    print(f"警告：{message}", file=sys.stderr)


def warn_skipped_release(reason: str) -> None:
    with _SKIPPED_RELEASE_LOCK:
        _SKIPPED_RELEASES[0] += 1
        count = _SKIPPED_RELEASES[0]
    emit_warning(f"{reason}（已累计 {count} 次，超过 {_SKIPPED_RELEASE_LIMIT} 次建议重启工具）")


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


def open_video_capture(path: Path) -> tuple[cv2.VideoCapture, Path | None]:
    """打开视频并返回 (cap, 临时副本路径或 None)。"""
    temp_copy = None
    target = path
    if path_needs_temp_copy(path) and path.exists():
        temp_copy = _cached_temp_copy(path)
        target = temp_copy
    cap = cv2.VideoCapture(str(target))
    if cap is None or not cap.isOpened():
        if temp_copy is not None:
            _release_temp_copy(temp_copy)
        raise RuntimeError(f"无法打开视频：{path}")
    return cap, temp_copy


@contextlib.contextmanager
def video_capture(path: Path):
    cap, temp_copy = open_video_capture(path)
    try:
        yield cap
    finally:
        cap.release()
        if temp_copy is not None:
            _release_temp_copy(temp_copy)


class TimedVideoReader:
    """带超时的视频读取器：独立守护线程读帧，避免 cap.read() 无限阻塞。

    close() 时若读线程已退出则安全释放；若线程仍阻塞在 cap.read() 中，
    则放弃释放（进程退出时统一清理），避免跨线程 release 导致崩溃。
    """

    def __init__(
        self,
        cap: cv2.VideoCapture,
        temp_copy: Path | None,
        timeout_sec: float = 30.0,
        start_ms: float = 0.0,
    ) -> None:
        self._cap = cap
        self._temp_copy = temp_copy
        self._timeout_sec = timeout_sec
        # 有界队列：生产者（解码线程）通常快于消费者，无界会缓存整段视频导致 OOM
        self._queue: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=4)
        self._stop = threading.Event()
        self._closed = False
        # 在 reader 线程启动前读取属性，避免与解码线程并发访问 cap
        self.fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        self.frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if start_ms > 0:
            cap.set(cv2.CAP_PROP_POS_MSEC, start_ms)
        self._thread = threading.Thread(target=self._run, name="vsc-cv-reader", daemon=True)
        self._thread.start()

    @classmethod
    def open(
        cls,
        path: Path,
        timeout_sec: float = 30.0,
        start_ms: float = 0.0,
    ) -> TimedVideoReader:
        cap, temp_copy = open_video_capture(path)
        return cls(cap, temp_copy, timeout_sec=timeout_sec, start_ms=start_ms)

    @property
    def cap(self) -> cv2.VideoCapture:
        return self._cap

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                ok, frame = self._cap.read()
                if not ok or frame is None:
                    self._queue.put((False, None))
                    return
                self._queue.put((True, frame))
        except Exception as exc:
            self._queue.put((False, exc))

    def read(self) -> tuple[bool, object]:
        try:
            return self._queue.get(timeout=self._timeout_sec)
        except queue.Empty as exc:
            raise RuntimeError(
                f"视频读取超过 {self._timeout_sec:.0f} 秒无数据，可能为网络盘、损坏文件或解码器卡死"
            ) from exc

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        # 排空队列：读线程可能阻塞在有界队列的 put 上，
        # 排空后它会回到循环顶部并看到 stop 标志，从而正常退出
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._thread.join(timeout=1.0)
        if not self._thread.is_alive():
            self._cap.release()
            if self._temp_copy is not None:
                _release_temp_copy(self._temp_copy)
            return
        # 读线程仍可能阻塞在 cap.read()：跨线程 release 不安全，先延时再试一次；
        # 仍不退出则保留句柄与临时副本引用，进程退出时统一清理。
        warn_skipped_release("视频读取线程未退出，暂缓释放")
        threading.Thread(target=self._delayed_release, daemon=True).start()

    def _delayed_release(self) -> None:
        self._thread.join(timeout=5.0)
        if not self._thread.is_alive():
            self._cap.release()
            if self._temp_copy is not None:
                _release_temp_copy(self._temp_copy)
            with _SKIPPED_RELEASE_LOCK:
                _SKIPPED_RELEASES[0] = max(0, _SKIPPED_RELEASES[0] - 1)

    def __enter__(self) -> TimedVideoReader:
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()
