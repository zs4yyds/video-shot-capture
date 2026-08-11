from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

TOOL_ID = "video_shot_capture"
APP_NAME = "Video Shot Capture"

_CACHE: dict[str, Path] = {}


def app_dir() -> Path:
    cached = _CACHE.get("app_dir")
    if cached is None:
        if getattr(sys, "frozen", False):
            cached = Path(sys.executable).resolve().parent
        else:
            cached = Path(__file__).resolve().parent.parent.parent
        _CACHE["app_dir"] = cached
    return cached


def _writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".vsc_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def data_dir() -> Path:
    env_dir = os.environ.get("VIDEOCLEAN_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    if getattr(sys, "frozen", False):
        bundled = app_dir()
        if _writable_dir(bundled):
            return bundled
        # 安装目录不可写（如 Program Files）时回退到用户数据目录
        local = os.environ.get("LOCALAPPDATA", "")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return base / "VideoShotCapture"
    return app_dir()


def output_dir() -> Path:
    env_dir = os.environ.get("VIDEOCLEAN_OUTPUT_DIR", "").strip()
    if env_dir:
        # suite 模式默认写入宿主输出目录下的工具子目录，避免与其他工具混写
        return (Path(env_dir) / TOOL_ID).resolve()
    home = Path.home()
    downloads = home / "Downloads"
    if downloads.exists():
        return downloads
    return home


def state_dir() -> Path:
    env_dir = os.environ.get("VIDEOCLEAN_TOOL_STATE_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    return data_dir() / "tool_state" / TOOL_ID


def ffmpeg_path() -> Path | None:
    candidates = [
        app_dir() / "bin" / "ffmpeg.exe",
        app_dir() / "bin" / "ffmpeg",
        # PyInstaller 6.x one-folder 布局：数据文件在 _internal 下
        app_dir() / "_internal" / "bin" / "ffmpeg.exe",
        app_dir() / "_internal" / "bin" / "ffmpeg",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    found = shutil.which("ffmpeg")
    return Path(found) if found else None
