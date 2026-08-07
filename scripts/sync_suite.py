"""把 suite 集成清单同步到宿主 VideoCleanLite 的 app_extensions 目录。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = REPO_ROOT / "scripts" / "suite" / "tool.json"
DEFAULT_TARGET = REPO_ROOT.parent / "VideoCleanLite" / "app_extensions" / "video_shot_capture" / "tool.json"


def main(argv: list[str]) -> int:
    target = Path(argv[0]).resolve() if argv else DEFAULT_TARGET
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(template, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"已同步 {template.get('id')} v{template.get('version')} -> {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
