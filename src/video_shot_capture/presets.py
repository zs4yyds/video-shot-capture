from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

from .models import DetectionSettings
from .paths import state_dir

PRESETS_FILE = "presets.json"
SETTINGS_FILE = "settings.json"


def presets_path() -> Path:
    return state_dir() / PRESETS_FILE


def settings_path() -> Path:
    return state_dir() / SETTINGS_FILE


def load_settings() -> DetectionSettings:
    path = settings_path()
    if not path.exists():
        return DetectionSettings()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return DetectionSettings()
    if not isinstance(payload, dict):
        return DetectionSettings()
    return DetectionSettings.from_dict(payload)


def save_settings(settings: DetectionSettings) -> bool:
    path = settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_name(f".{path.name}.tmp")
        temp_path.write_text(json.dumps(settings.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(path)
        return True
    except OSError as exc:
        print(f"警告：设置保存失败 {path}：{exc}", file=sys.stderr)
        return False


def load_presets() -> dict[str, DetectionSettings]:
    path = presets_path()
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    result: dict[str, DetectionSettings] = {}
    for name, raw in payload.items():
        if isinstance(raw, dict):
            result[str(name)] = DetectionSettings.from_dict(raw)
    return result


def save_preset(name: str, settings: DetectionSettings, log: Callable[[str], None] | None = None) -> None:
    presets = load_presets()
    presets[name] = settings
    try:
        _write_presets(presets)
    except OSError as exc:
        if log:
            log(f"参数预设保存失败：{exc}")
        return
    if log:
        log(f"已保存参数预设：{name}")


def delete_preset(name: str, log: Callable[[str], None] | None = None) -> None:
    presets = load_presets()
    if name in presets:
        del presets[name]
        try:
            _write_presets(presets)
        except OSError as exc:
            if log:
                log(f"参数预设删除失败：{exc}")
            return
    if log:
        log(f"已删除参数预设：{name}")


def _write_presets(presets: dict[str, DetectionSettings]) -> None:
    path = presets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {name: settings.to_dict() for name, settings in presets.items()}
    temp_path = path.with_name(f".{path.name}.tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_path.replace(path)
