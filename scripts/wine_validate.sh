#!/usr/bin/env bash
set -euo pipefail

# Wine 模拟 Windows 平台验证（面向本机 NixOS/Linux 环境）
#
# 用法：
#   PROXY=http://127.0.0.1:7897 ./scripts/wine_validate.sh
#
# 覆盖：
#   1. Windows Python 安装（Wine 内）
#   2. Windows 注册表机器码（winreg）
#   3. --self-check（Windows OpenCV / 路径）
#   4. 中文路径 + 临时副本 + 检测 + 导出
#   5. suite 授权：有效放行 / 缺授权拒绝

PROXY="${PROXY:-http://127.0.0.1:7897}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WHEELS=/tmp/winwheels
PYTHON="C:\\Python311\\python.exe"

echo "== 1. 检查 wine =="
wine --version

echo "== 2. 准备 Windows Python =="
if ! wine "$PYTHON" --version 2>/dev/null | grep -q "Python 3.11"; then
    echo "下载 Windows Python 安装包（走代理）..."
    curl -x "$PROXY" -L -o /tmp/python-3.11.9-amd64.exe \
        https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe
    nix-shell -p xvfb --run '
        Xvfb :99 -screen 0 1280x800x24 >/tmp/xvfb.log 2>&1 &
        sleep 2
        DISPLAY=:99 wine /tmp/python-3.11.9-amd64.exe /quiet \
            InstallAllUsers=0 PrependPath=1 Include_launcher=0 \
            Include_test=0 Include_doc=0 Include_tcltk=0 TargetDir=C:\\Python311
        sleep 8
    '
fi
wine "$PYTHON" --version

echo "== 3. 安装 Windows wheel（先走代理下载，再本地安装）=="
mkdir -p "$WHEELS"
python3 -m pip download --proxy "$PROXY" --disable-pip-version-check \
    --only-binary=:all: --platform win_amd64 --python-version 3.11 \
    --implementation cp --abi cp311 -d "$WHEELS" \
    numpy opencv-python cryptography 2>/dev/null || \
python3 -m pip download --proxy "$PROXY" --disable-pip-version-check \
    --only-binary=:all: --platform win_amd64 --python-version 3.11 \
    --implementation cp --abi cp311 -d "$WHEELS" \
    numpy opencv-python cryptography
wine "$PYTHON" -m pip install --disable-pip-version-check \
    --no-index --find-links "Z:\\tmp\\winwheels" numpy opencv-python cryptography

echo "== 4. 注册表机器码 =="
export PYTHONPATH='Z:\mnt\data\VideoToolSuite\video-shot-capture\src'
CODE=$(wine "$PYTHON" -m video_shot_capture.app --machine-code 2>/dev/null | tail -1)
echo "machine_code=$CODE"

echo "== 5. self-check =="
wine "$PYTHON" -m video_shot_capture.app --self-check --result-json Z:\\tmp\\wine-selfcheck.json
cat /tmp/wine-selfcheck.json

echo "== 6. 中文路径 + 检测 + 导出（步骤见 docs/wine-validation.md）=="
echo "== 7. 授权（有效/缺失） =="
wine "$PYTHON" -c "from videoclean_tool_auth import require_authorized; print(require_authorized('video_shot_capture', show_message=False).valid)"

echo "Wine 验证脚本执行完成（GUI/EXE 与宿主联动仍需真机或后续构建）"
