#!/usr/bin/env bash
# NixOS / Linux 本地开发环境：自动把 64 位系统库目录加入 LD_LIBRARY_PATH。
# 用法：source dev/linux-env.sh

add_lib_dir() {
    local pattern="$1"
    local dir
    dir="$(find /nix/store -maxdepth 6 -name "$pattern" 2>/dev/null | while read -r f; do file "$f" | grep -q 'x86-64' && dirname "$f"; done | head -1)"
    if [ -n "$dir" ] && [[ ":$LD_LIBRARY_PATH:" != *":$dir:"* ]]; then
        export LD_LIBRARY_PATH="$dir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    fi
}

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
    'libX11.so.6*' \
    'libxcb.so.1*' \
    'libXrender.so.1*' \
    'libxkbcommon-x11.so.0*'; do
    add_lib_dir "$pattern"
done

export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"
export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"

echo "Linux dev environment ready"
echo "  Run GUI:   .venv/bin/python -m video_shot_capture.app"
echo "  Run tests: .venv/bin/python -m pytest tests -q"
