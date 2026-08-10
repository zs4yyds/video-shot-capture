# -*- mode: python ; coding: utf-8 -*-

import os

from PyInstaller.utils.hooks import collect_submodules


dist_name = os.environ.get("VIDEO_SHOT_CAPTURE_DIST_NAME", "VideoShotCapture")
package_mode = os.environ.get("VIDEO_SHOT_CAPTURE_PACKAGE_MODE", "suite").strip().lower()

if package_mode not in {"suite", "standalone"}:
    raise RuntimeError(f"Unsupported VIDEO_SHOT_CAPTURE_PACKAGE_MODE: {package_mode}")

runtime_hooks = []
if package_mode == "suite":
    runtime_hooks.append("scripts/pyinstaller-hooks/video_shot_capture_suite_runtime.py")

# 打包随附 ffmpeg，保证新电脑免安装、双击即用（ffmpeg scene 策略开箱可用）。
ffmpeg_dir = os.environ.get("VIDEO_SHOT_CAPTURE_FFMPEG_DIR", "").strip()
datas = []
if ffmpeg_dir:
    ffmpeg_exe = os.path.join(ffmpeg_dir, "ffmpeg.exe")
    if os.path.isfile(ffmpeg_exe):
        datas.append((ffmpeg_exe, "bin"))


a = Analysis(
    ["src/video_shot_capture/app.py"],
    pathex=["src"],
    binaries=[],
    datas=datas,
    hiddenimports=(
        collect_submodules("cryptography")
        + collect_submodules("scenedetect")
        + collect_submodules("av")
    ),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=runtime_hooks,
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VideoShotCapture",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=dist_name,
)
