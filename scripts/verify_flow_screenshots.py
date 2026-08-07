"""校验离屏流程截图体系完整性。

检查项：
1. 每个场景 index.md 存在；
2. index.md 引用的 PNG 都存在；
3. 场景步骤结果没有 ❌（全部断言通过）。

用法：
    .venv/bin/python scripts/verify_flow_screenshots.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLOW_ROOT = ROOT / "docs" / "screenshots" / "flow"


def main() -> int:
    if not FLOW_ROOT.is_dir():
        print(f"错误：未找到截图目录 {FLOW_ROOT}", file=sys.stderr)
        return 1
    indexes = sorted(FLOW_ROOT.glob("*/index.md"))
    problems: list[str] = []
    steps = 0
    failures = 0
    for index in indexes:
        text = index.read_text(encoding="utf-8")
        if "❌" in text:
            failures += 1
            problems.append(f"{index.parent.name}: 存在未通过步骤（❌）")
        for line in text.splitlines():
            match = re.search(r"\]\(([^)]+\.png)\)", line)
            if match:
                steps += 1
                if not (index.parent / match.group(1)).exists():
                    problems.append(f"{index.parent.name}: 截图缺失 {match.group(1)}")
    missing_scene_dirs = [
        path.name
        for path in FLOW_ROOT.iterdir()
        if path.is_dir() and not (path / "index.md").exists()
    ]
    for name in missing_scene_dirs:
        problems.append(f"{name}: 场景目录缺少 index.md")

    print(f"场景数：{len(indexes)}")
    print(f"步骤数：{steps}")
    print(f"断言失败场景数：{failures}")
    if problems:
        print("问题：")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("校验通过：所有场景索引完整、截图存在、断言全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
