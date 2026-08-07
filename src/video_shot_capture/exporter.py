from __future__ import annotations

import contextlib
import ctypes
import hashlib
import os
from collections.abc import Callable
from pathlib import Path

import cv2

from .models import DetectionSettings
from .sampler import extract_frames_stream

VIDEO_SUFFIXES = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"}
FORMAT_EXTENSIONS = {"jpg": ".jpg", "jpeg": ".jpg", "png": ".png"}
_WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"COM{i}" for i in range(1, 10)
} | {f"LPT{i}" for i in range(1, 10)}


def is_video_file(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_SUFFIXES


def collect_videos_from_folder(folder: Path) -> list[Path]:
    results: list[Path] = []
    try:
        candidates = list(folder.iterdir()) if folder.is_dir() else []
    except OSError:
        return []
    for item in candidates:
        if _is_hidden_or_system(item):
            continue
        if item.is_file() and is_video_file(item):
            results.append(item)
        elif item.is_dir() and not item.name.startswith("."):
            try:
                child_paths = sorted(item.iterdir())
            except OSError:
                continue
            results.extend(
                path
                for path in child_paths
                if not _is_hidden_or_system(path) and path.is_file() and is_video_file(path)
            )
    seen: set[Path] = set()
    deduped: list[Path] = []
    for path in results:
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen:
            continue
        seen.add(key)
        deduped.append(path)
    return deduped


def safe_filename_component(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "._- " else "_" for ch in name).strip()
    cleaned = cleaned.rstrip(". ")
    base = cleaned.split(".", 1)[0].upper()
    if base in _WINDOWS_RESERVED_NAMES:
        cleaned = f"{base}_file{cleaned[len(base):]}"
    if len(cleaned) > 64:
        cleaned = cleaned[:64].rstrip(". ")
    return cleaned or "video"


def _path_hash(source: Path) -> str:
    try:
        raw = str(source.resolve())
    except OSError:
        raw = str(source)
    return hashlib.sha1(raw.encode("utf-8", errors="surrogateescape")).hexdigest()[:6]


def export_dir_for(source: Path, output_dir: Path) -> Path:
    stem = safe_filename_component(source.stem)
    # 加稳定短哈希：避免 a/b.mp4 与 a_b.mp4 清洗后同名，也避免重复导出换目录
    return output_dir / f"{stem}_{_path_hash(source)}"


def _is_hidden_or_system(path: Path) -> bool:
    if path.name.startswith("."):
        return True
    if os.name != "nt":
        return False
    try:
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
    except Exception:
        return False
    return attrs != -1 and bool(attrs & (0x2 | 0x4))


def unique_output_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    index = 2
    while True:
        candidate = path.with_name(f"{stem}_{index}{suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def export_frames(
    source: Path,
    segments: list,
    settings: DetectionSettings,
    output_dir: Path,
    selected_first: set[int],
    selected_candidates: set[tuple[int, float]],
    progress: Callable[[int, str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    fmt = settings.export_format.lower()
    ext = FORMAT_EXTENSIONS.get(fmt, ".jpg")
    stem = safe_filename_component(source.stem)
    target_dir = export_dir_for(source, output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    tasks: list[tuple[int, float, str]] = []
    exported_keys: set[tuple[int, float]] = set()
    for segment in segments:
        if segment.index in selected_first and segment.first_timestamp is not None:
            key = (segment.index, round(segment.first_timestamp, 3))
            if key not in exported_keys:
                tasks.append((segment.index, segment.first_timestamp, "首帧"))
                exported_keys.add(key)
    for segment in segments:
        for candidate in segment.candidates:
            if not candidate.selected:
                continue
            key = (segment.index, candidate.timestamp)
            if key not in selected_candidates:
                continue
            if key in exported_keys:
                continue
            tasks.append((segment.index, candidate.timestamp, "候选帧"))
            exported_keys.add(key)

    total = len(tasks)
    ok_count = 0
    failed_count = 0
    stream = extract_frames_stream(
        source,
        [timestamp for _, timestamp, _ in tasks],
        cancel=cancel,
    )
    frame_iter = iter(stream)
    try:
        for index, (segment_index, timestamp, kind) in enumerate(tasks):
            if cancel and cancel():
                break
            try:
                frame = next(frame_iter)
            except StopIteration:
                # 解码层提前停止：取消不算失败，超时/读失败才把剩余任务计为失败
                if not (cancel and cancel()):
                    failed_count += len(tasks) - index
                break
            if frame is None:
                failed_count += 1
                continue
            filename = f"{stem}_片段{segment_index + 1:02d}_{timestamp:07.3f}_{kind}{ext}"
            output_path = unique_output_path(target_dir / filename)
            try:
                success, encoded = cv2.imencode(ext, frame)
                if not success:
                    raise RuntimeError("OpenCV 编码失败")
                output_path.write_bytes(encoded.tobytes())
                ok_count += 1
            except Exception:
                failed_count += 1
            if progress and total:
                progress(int((index + 1) / total * 100), f"已导出 {index + 1}/{total}")
    finally:
        # 显式关闭生成器，确保 cap 句柄及时释放，不依赖引用计数回收
        with contextlib.suppress(Exception):
            frame_iter.close()
    return ok_count, failed_count


def all_first_frame_indexes(segments: list) -> set[int]:
    return {segment.index for segment in segments if segment.first_timestamp is not None}
