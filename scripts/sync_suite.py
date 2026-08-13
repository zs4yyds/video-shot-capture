"""把 suite 集成清单同步到宿主 VideoCleanLite 的 app_extensions 目录。"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = REPO_ROOT / "scripts" / "suite" / "tool.json"
DEFAULT_TARGET = REPO_ROOT.parent / "VideoCleanLite" / "app_extensions" / "video_shot_capture" / "tool.json"
DEFAULT_BUILD_DIR = REPO_ROOT / "dist" / "VideoShotCapture"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="同步 suite manifest（及可选构建产物）到宿主 VideoCleanLite")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET, help="tool.json 目标路径")
    parser.add_argument(
        "--build-dir",
        type=Path,
        default=DEFAULT_BUILD_DIR,
        help="PyInstaller 构建产物目录（dist/VideoShotCapture）",
    )
    parser.add_argument(
        "--no-copy",
        action="store_true",
        help="只同步 tool.json，不复制构建产物",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="目标目录不在预期的 app_extensions/video_shot_capture 下时仍继续",
    )
    args = parser.parse_args(argv)

    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    target: Path = args.target.resolve()
    dest = target.parent / "VideoShotCapture"
    if dest.parent.name != "video_shot_capture" and not args.force:
        print(f"目标目录不受保护：{dest}（需要位于 app_extensions/video_shot_capture 下，加 --force 可继续）")
        return 2
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(template, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"已同步 {template.get('id')} v{template.get('version')} -> {target}")

    if args.no_copy:
        return 0
    build_dir = args.build_dir.resolve()
    if not build_dir.is_dir():
        print(f"未找到构建产物：{build_dir}（已跳过复制，请先运行 build-windows.ps1）")
        return 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    backup = dest.parent / f".backup-{dest.name}-{uuid.uuid4().hex}"
    had_old = dest.exists()
    if had_old:
        shutil.move(str(dest), str(backup))
    temp = dest.parent / f".installing-{dest.name}-{uuid.uuid4().hex}"
    try:
        shutil.copytree(build_dir, temp)
        shutil.move(str(temp), str(dest))
    except Exception:
        if had_old and backup.exists():
            shutil.rmtree(dest, ignore_errors=True)
            shutil.move(str(backup), str(dest))
        raise
    else:
        if backup.exists():
            shutil.rmtree(backup)
    print(f"已复制构建产物 {build_dir} -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
