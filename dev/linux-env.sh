#!/usr/bin/env bash
# NixOS / Linux 本地开发环境：自动探测并补齐运行依赖所需的 64 位系统库。
# 用法：source dev/linux-env.sh

add_lib_dir() {
    local pattern="$1"
    local dir
    dir="$(find /nix/store -maxdepth 6 -name "$pattern" 2>/dev/null | while read -r f; do file "$f" | grep -q 'x86-64' && dirname "$f"; done | head -1)" || true
    if [ -n "$dir" ] && [[ ":${LD_LIBRARY_PATH-}:" != *":$dir:"* ]]; then
        if [ -n "${LD_LIBRARY_PATH-}" ]; then
            export LD_LIBRARY_PATH="$dir:$LD_LIBRARY_PATH"
        else
            export LD_LIBRARY_PATH="$dir"
        fi
    fi
}

# 常用基础库先补一轮，减少循环次数
for pattern in \
    'libstdc++.so.6*' \
    'libGL.so.1*' \
    'libEGL.so.1*' \
    'libxkbcommon.so.0*' \
    'libfontconfig.so.1*' \
    'libfreetype.so.6*' \
    'libglib-2.0.so.0*' \
    'libzstd.so.1*' \
    'libdbus-1.so.3*' \
    'libz.so.1*' \
    'libX11.so.6*' \
    'libxcb.so.1*' \
    'libXrender.so.1*' \
    'libxkbcommon-x11.so.0*'; do
    add_lib_dir "$pattern"
done

# 探测 numpy / OpenCV / PySide6 导入，缺哪个库就自动补哪个
resolve_one_round() {
    local out lib dir
    out="$("${PYTHON:-$PWD/.venv/bin/python}" - <<'PY' 2>&1
import importlib
for name in ("numpy", "cv2", "PySide6.QtWidgets"):
    try:
        importlib.import_module(name)
    except Exception as exc:
        lines = [line for line in str(exc).splitlines() if line.strip()]
        print(lines[-1] if lines else str(exc))
        break
PY
)"
    lib="$(printf '%s\n' "$out" | grep -oE 'lib[^ :]+\.so(\.([0-9]+))*' | head -1)"
    if [ -z "$lib" ]; then
        return 1
    fi
    dir="$(find /nix/store -maxdepth 6 -name "$lib*" 2>/dev/null | while read -r f; do file "$f" | grep -q 'x86-64' && dirname "$f"; done | head -1)" || true
    if [ -z "$dir" ]; then
        echo "missing system lib not found in Nix store: $lib"
        return 2
    fi
    if [[ ":${LD_LIBRARY_PATH-}:" == *":$dir:"* ]]; then
        echo "stuck on $lib; check environment manually"
        return 2
    fi
    export LD_LIBRARY_PATH="$dir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    echo "resolved $lib -> $dir"
    return 0
}

for _ in $(seq 1 30); do
    resolve_one_round || break
done

export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"
export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"

echo "Linux dev environment ready"
echo "  Run GUI:   .venv/bin/python -m video_shot_capture.app"
echo "  Run tests: .venv/bin/python -m pytest tests -q"
