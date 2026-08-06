from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


TOOL_ID = "video_shot_capture"
APP_NAME = "Video Shot Capture"


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


def data_dir() -> Path:
    env_dir = os.environ.get("VIDEOCLEAN_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    return app_dir()


def output_dir() -> Path:
    env_dir = os.environ.get("VIDEOCLEAN_OUTPUT_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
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


def temp_dir() -> Path:
    env_dir = os.environ.get("VIDEOCLEAN_TEMP_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    return data_dir() / "temp"


def ffmpeg_path() -> Path | None:
    candidates = [app_dir() / "bin" / "ffmpeg.exe", app_dir() / "bin" / "ffmpeg"]
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    found = shutil.which("ffmpeg")
    return Path(found).resolve() if found else None
