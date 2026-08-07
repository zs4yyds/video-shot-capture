"""离屏渲染功能点截图，输出到 docs/screenshots/feature/。

用法：
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/capture_ui_screenshots.py
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPlainTextEdit

from video_shot_capture import __version__
from video_shot_capture.main_window import MainWindow
from video_shot_capture.models import DetectionSettings, VideoStatus
from video_shot_capture.workers import DetectWorker

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "docs" / "screenshots" / "feature"


def make_video(path: Path) -> Path:
    fps, width, height = 10, 320, 180
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (width, height))
    scenes = [
        np.zeros((height, width, 3), dtype=np.uint8),
        np.full((height, width, 3), 255, dtype=np.uint8),
        np.full((height, width, 3), (0, 0, 255), dtype=np.uint8),
    ]
    for scene in scenes:
        for _ in range(fps * 2):
            writer.write(scene)
    writer.release()
    return path


def save(widget, name: str) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    widget.grab().save(str(OUT_DIR / f"{name}.png"))
    print(f"saved {name}.png")


def run_detect(window: MainWindow, item) -> None:
    worker = DetectWorker([item], DetectionSettings(strategy="histogram", sensitivity="low"), None)
    worker.progress.connect(window.on_detect_progress)
    worker.video_started.connect(window.on_video_started)
    worker.video_detected.connect(window.on_video_detected)
    worker.video_failed.connect(window.on_video_failed)
    worker.run()


def wait_thumbnail(window: MainWindow, strip_name: str, timeout: float = 6.0) -> None:
    strip = getattr(window, strip_name)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        card = strip.cards_layout.itemAt(0).widget()
        if card is not None and card.image_label.pixmap() is not None:
            return
        time.sleep(0.01)


def main() -> int:
    app = QApplication.instance() or QApplication([])
    sample = make_video(ROOT / ".codex-tmp" / "screenshot-sample.avi")

    # FP-01 主窗口初始
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    app.processEvents()
    save(window, "01-main-window")

    # FP-02..07 队列五种状态 + 过期
    item = window._add_video_path(sample)
    assert item is not None
    window.file_list.setCurrentRow(0)
    app.processEvents()
    save(window, "02-queue-waiting")

    item.status = VideoStatus.DETECTING
    item.progress = 40
    item.message = "正在检测切换点：40/100 帧"
    window._refresh_row(item)
    app.processEvents()
    save(window, "03-queue-detecting")

    run_detect(window, item)
    window.file_list.setCurrentRow(0)
    app.processEvents()
    wait_thumbnail(window, "first_strip")
    save(window, "04-queue-detected")

    item.status = VideoStatus.FAILED
    item.message = "检测失败：无法打开视频"
    window._refresh_row(item)
    app.processEvents()
    save(window, "05-queue-failed")

    item.status = VideoStatus.CANCELLED
    item.message = "已取消"
    window._refresh_row(item)
    app.processEvents()
    save(window, "06-queue-cancelled")

    item.status = VideoStatus.DONE
    item.stale = True
    window._refresh_row(item)
    app.processEvents()
    save(window, "07-queue-stale")
    item.stale = False

    # FP-08 检测完成首帧条带（已有缩略图）
    run_detect(window, item)
    window.file_list.setCurrentRow(0)
    app.processEvents()
    wait_thumbnail(window, "first_strip")
    save(window, "08-first-strip")

    # FP-09 点击片段生成候选帧
    window.on_first_clicked(("first", 0))
    app.processEvents()
    wait_thumbnail(window, "candidate_strip")
    save(window, "09-candidates")

    # FP-10 双击预览
    window.on_first_double_clicked(("first", 0))
    app.processEvents()
    if window._preview_dialog is not None:
        window._preview_dialog.resize(960, 640)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            app.processEvents()
            if window._preview_dialog.image_label.pixmap() is not None:
                break
            time.sleep(0.01)
        save(window._preview_dialog, "10-preview-dialog")
        window._preview_dialog.close()

    # FP-11 勾选后导出按钮可用
    window.on_first_toggled(("first", 0), True)
    if item.segments[0].candidates:
        item.segments[0].candidates[0].selected = True
    window.update_controls()
    app.processEvents()
    save(window, "11-selected-export")
    window.close()
    app.processEvents()

    # FP-12 参数面板（直方图/灵敏度中）
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    app.processEvents()
    save(window, "12-params-histogram")

    # FP-13 边缘策略量纲
    window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("edge"))
    window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("low"))
    app.processEvents()
    save(window, "13-params-edge")

    # FP-15 首帧过滤开关
    window.filter_check.setChecked(True)
    app.processEvents()
    save(window, "15-first-filter")

    # FP-16 格式 PNG
    window.format_combo.setCurrentIndex(window.format_combo.findData("png"))
    app.processEvents()
    save(window, "16-format-png")

    # FP-17 预设下拉
    from video_shot_capture.main_window import QInputDialog

    _orig_get_text = QInputDialog.getText
    QInputDialog.getText = staticmethod(lambda *a, **k: ("拍摄预设", True))
    window.save_current_preset()
    QInputDialog.getText = _orig_get_text
    app.processEvents()
    save(window, "17-preset-dropdown")

    # FP-18 导出完成（真线程）
    video_item = window._add_video_path(sample)
    assert video_item is not None
    window.file_list.setCurrentRow(1)
    run_detect(window, video_item)
    video_item.segments[0].first_selected = True
    window.custom_output_dir = ROOT / ".codex-tmp" / "screenshot-export"
    window._start_export(video_item, {0}, set())
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        app.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    app.processEvents()
    save(window, "18-export-done")

    # FP-19 导出失败状态（模拟计数）
    window.on_export_finished(2, 1)
    app.processEvents()
    save(window, "19-export-failed")
    window.close()
    app.processEvents()

    # FP-20 取消检测完成态
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    window._detect_cancelled = True
    window.progress_bar.setValue(60)
    window.on_detect_finished()
    app.processEvents()
    save(window, "20-detect-cancelled")

    # FP-21 日志换行清洗示例
    window.append_log("片段 1 未找到合格首帧，回退到片段起点")
    window.append_log("第一行\n第二行\r第三行")
    app.processEvents()
    save(window, "21-log-visible")
    window.close()
    app.processEvents()

    # FP-22 设置保存失败提示
    import video_shot_capture.main_window as main_window_module

    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    _orig_save_settings = main_window_module.save_settings
    main_window_module.save_settings = lambda _settings: False
    window._save_settings_with_notice()
    main_window_module.save_settings = _orig_save_settings
    app.processEvents()
    save(window, "22-settings-save-failed")
    window.close()
    app.processEvents()

    # FP-23 日志文件写失败提示
    blocked = ROOT / ".codex-tmp" / "blocked-log"
    blocked.write_text("x", encoding="utf-8")
    _orig_state_dir = main_window_module.state_dir
    main_window_module.state_dir = lambda: blocked
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    window.append_log("测试日志")
    app.processEvents()
    save(window, "23-log-write-failed")
    main_window_module.state_dir = _orig_state_dir
    window.close()
    app.processEvents()

    # FP-24 授权失败弹窗（模拟外观）
    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("视频分镜取帧 - 授权校验失败")
    box.setText("当前授权无法使用此工具。")
    box.setDetailedText("机器码：VC-0123456789ABCDEF012345\n\n未收到 VideoCleanLite 授权文件路径。")
    box.show()
    app.processEvents()
    save(box, "24-auth-failed")
    box.close()
    app.processEvents()

    # FP-25 原生文件对话框（外观存证）
    dlg = QFileDialog(window, "选择视频", str(Path.home()))
    dlg.show()
    app.processEvents()
    save(dlg, "25-native-file-dialog")
    dlg.close()
    app.processEvents()

    # FP-26 空态提示框（无视频导出）
    info = QMessageBox()
    info.setWindowTitle("提示")
    info.setText("请先选择视频")
    info.show()
    app.processEvents()
    save(info, "26-empty-selection-prompt")
    info.close()
    app.processEvents()

    # FP-27 自定义输出目录已设置
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    window.custom_output_dir = ROOT / ".codex-tmp" / "screenshot-export"
    app.processEvents()
    save(window, "27-custom-output-dir")

    # FP-14 ffmpeg 缺失警告
    _orig_ffmpeg_path = main_window_module.ffmpeg_path
    main_window_module.ffmpeg_path = lambda: None
    window.close()
    app.processEvents()
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    app.processEvents()
    save(window, "14-ffmpeg-missing")
    main_window_module.ffmpeg_path = _orig_ffmpeg_path
    window.close()
    app.processEvents()

    # FP-28 self-check 文本渲染
    env = {"QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-m", "video_shot_capture.app", "--self-check"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        check=False,
    )
    text = result.stdout or result.stderr
    editor = QPlainTextEdit()
    editor.setPlainText(text)
    editor.setReadOnly(True)
    editor.resize(760, 520)
    editor.show()
    app.processEvents()
    save(editor, "28-self-check")
    editor.close()

    print(f"version={__version__}")
    print(f"screenshots dir: {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
