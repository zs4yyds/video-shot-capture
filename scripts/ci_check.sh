#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ ! -f dev/linux-env.sh ]]; then
    echo "错误：dev/linux-env.sh 不存在，本脚本面向 Linux 开发环境" >&2
    exit 1
fi

# shellcheck disable=SC1091
source dev/linux-env.sh

echo "== ruff =="
.venv/bin/python -m ruff check src tests scripts

echo "== pytest =="
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests -q

echo "== flow screenshot integrity =="
.venv/bin/python scripts/verify_flow_screenshots.py

echo "CI check passed"
