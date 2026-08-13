from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from scripts import sync_suite


def _make_build(build: Path, marker: str = "v1") -> None:
    (build / "VideoShotCapture.exe").write_text(marker, encoding="utf-8")
    (build / "tool.json").write_text('{"version": "0.4.10"}', encoding="utf-8")


def test_sync_copies_and_keeps_old_on_failure(tmp_path: Path, monkeypatch) -> None:
    app_ext = tmp_path / "app_extensions" / "video_shot_capture"
    app_ext.mkdir(parents=True)
    (app_ext / "tool.json").write_text('{"version": "0.4.10"}', encoding="utf-8")
    dest = app_ext / "VideoShotCapture"
    dest.mkdir()
    (dest / "VideoShotCapture.exe").write_text("OLD", encoding="utf-8")

    build = tmp_path / "build"
    build.mkdir()
    _make_build(build, "NEW")

    original_copytree = shutil.copytree

    def failing_copytree(src, dst, **kwargs):
        raise RuntimeError("simulated copy failure")

    monkeypatch.setattr(shutil, "copytree", failing_copytree)
    with pytest.raises(RuntimeError, match="simulated copy failure"):
        sync_suite.main(["--target", str(app_ext / "tool.json"), "--build-dir", str(build)])
    monkeypatch.undo()

    assert (dest / "VideoShotCapture.exe").read_text(encoding="utf-8") == "OLD"
    assert not any(p.name.startswith(".installing-") for p in app_ext.iterdir())
    assert not any(p.name.startswith(".backup-") for p in app_ext.iterdir())


def test_sync_success(tmp_path: Path) -> None:
    app_ext = tmp_path / "app_extensions" / "video_shot_capture"
    app_ext.mkdir(parents=True)
    (app_ext / "tool.json").write_text('{"version": "0.4.10"}', encoding="utf-8")
    build = tmp_path / "build"
    build.mkdir()
    _make_build(build, "NEW")

    code = sync_suite.main(["--target", str(app_ext / "tool.json"), "--build-dir", str(build)])
    assert code == 0
    dest = app_ext / "VideoShotCapture"
    assert (dest / "VideoShotCapture.exe").read_text(encoding="utf-8") == "NEW"
