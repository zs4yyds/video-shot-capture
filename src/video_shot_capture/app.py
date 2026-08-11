from __future__ import annotations

import json
import multiprocessing as mp
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    mp.freeze_support()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--machine-code"]:
        from videoclean_tool_auth import current_machine_code

        print(current_machine_code(), flush=True)
        return 0
    if argv[:1] == ["--self-check"]:
        return run_self_check(argv[1:])

    from PySide6.QtWidgets import QApplication, QStyleFactory

    from video_shot_capture import theme
    from video_shot_capture.main_window import MainWindow
    from videoclean_tool_auth import AuthorizationError, require_authorized

    app = QApplication(sys.argv)
    fusion_style = QStyleFactory.create("Fusion")
    if fusion_style is not None:
        app.setStyle(fusion_style)
    app.setApplicationName("Video Shot Capture")
    app.setOrganizationName("Video Shot Capture")
    # 主题模式：--theme dark|light 优先，其次环境变量 VSC_THEME，默认 light
    theme.apply_theme(app, _theme_arg(argv))

    try:
        require_authorized("video_shot_capture", app_name="视频分镜取帧")
    except AuthorizationError:
        return 1

    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    return app.exec()


def _theme_arg(argv: list[str]) -> str | None:
    """解析 ``--theme <mode>`` / ``--theme=<mode>``，未指定返回 None。"""
    for index, item in enumerate(argv):
        if item == "--theme" and index + 1 < len(argv):
            return argv[index + 1]
        if item.startswith("--theme="):
            return item.split("=", 1)[1]
    return None


def run_self_check(argv: list[str]) -> int:
    result_json: Path | None = None
    if "--result-json" in argv:
        index = argv.index("--result-json")
        if index + 1 < len(argv):
            result_json = Path(argv[index + 1]).expanduser().resolve()

    payload: dict[str, object] = {"ok": False}
    try:
        import cv2

        from video_shot_capture.paths import ffmpeg_path, output_dir, state_dir
        from videoclean_tool_auth.licensing import authorization_required, strict_features_enabled

        state_dir().mkdir(parents=True, exist_ok=True)
        ffmpeg = ffmpeg_path()
        payload = {
            "ok": True,
            "opencv_version": cv2.__version__,
            "ffmpeg_path": str(ffmpeg) if ffmpeg else "",
            "ffmpeg_available": ffmpeg is not None,
            "output_dir": str(output_dir()),
            "state_dir": str(state_dir()),
            "authorization_required": authorization_required(),
            "strict_features_enabled": strict_features_enabled(),
            "license_policy": "full_access",
        }
    except Exception as exc:
        payload = {"ok": False, "error": str(exc)}

    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if result_json is not None:
        result_json.parent.mkdir(parents=True, exist_ok=True)
        result_json.write_text(text, encoding="utf-8")
    else:
        print(text, flush=True)
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
