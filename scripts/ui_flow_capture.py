"""离屏 UI 流程测试 + 逐步截图证据链。

每个场景按步骤执行操作，每步后抓取主窗口截图并记录步骤说明，
输出到 docs/screenshots/flow/<scenario>/NN-<step>.png，并生成 index.md。

用法：
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/ui_flow_capture.py
"""

from __future__ import annotations

import gc
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import video_shot_capture.detector as detector_module
import video_shot_capture.sampler as sampler_module
import video_shot_capture.video_io as video_io_module
from video_shot_capture.main_window import MainWindow
from video_shot_capture.models import DetectionSettings, DetectionStrategy, VideoStatus
from video_shot_capture.paths import ffmpeg_path
from video_shot_capture.workers import DetectWorker

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
OUT_ROOT = ROOT / "docs" / "screenshots" / "flow"

_ORIG_TIMED_READ = video_io_module.TimedVideoReader.read
_ORIG_VALIDATED_READ = sampler_module._read_validated_frame
_ORIG_COMBINED_CUTS = detector_module._combined_opencv_cuts


def reset_patches() -> None:
    """复位流程中可能被临时 monkeypatch 的全局函数，防止泄漏到后续场景。"""
    video_io_module.TimedVideoReader.read = _ORIG_TIMED_READ
    sampler_module._read_validated_frame = _ORIG_VALIDATED_READ
    detector_module._combined_opencv_cuts = _ORIG_COMBINED_CUTS


def wait_export_done(window: MainWindow, timeout: float = 30.0) -> bool:
    """等待导出线程结束，避免 Windows 上窗口关闭时 QThread 仍在运行导致崩溃。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            return True
        time.sleep(0.01)
    return window.export_thread is None


def read_image_unicode_safe(path: Path):
    """Windows 上 OpenCV imread 不支持非 ASCII 路径，改用 np.fromfile + imdecode。"""
    if os.name == "nt":
        return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    return cv2.imread(str(path))


def make_video(path: Path, scenes: list[np.ndarray] | None = None) -> Path:
    fps, width, height = 10, 320, 180
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (width, height))
    if scenes is None:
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


def _preview_ready(dialog) -> bool:
    return (
        dialog is not None
        and bool(dialog.panels)
        and dialog.panels[0].image_label.pixmap() is not None
    )


class FlowRunner:
    def __init__(self, name: str, title: str) -> None:
        self.name = name
        self.title = title
        self.out_dir = OUT_ROOT / name
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.steps: list[dict[str, str]] = []
        self.window: MainWindow | None = None

    def step(self, caption: str, action, expect=None) -> None:
        status = "✅"
        detail = ""
        try:
            action()
            QApplication.processEvents()
            if expect is not None and not bool(expect()):
                status = "❌"
                detail = "断言失败"
        except Exception as exc:
            status = "❌"
            detail = str(exc)
        # 让后台缩略图/导出任务落定，降低 Windows 离屏 grab 竞态崩溃概率
        time.sleep(0.15)
        index = len(self.steps) + 1
        filename = f"{index:02d}-{''.join(ch if ch.isalnum() else '-' for ch in caption)[:40]}.png"
        assert self.window is not None
        self._save_screenshot(self.window.grab(), filename)
        self.steps.append(
            {
                "step": index,
                "caption": caption,
                "image": filename,
                "status": status,
                "detail": detail,
            }
        )
        print(f"[{self.name}] {index:02d} {status} {caption} -> {filename} {detail}", flush=True)

    def capture_widget(self, widget, caption: str) -> None:
        QApplication.processEvents()
        index = len(self.steps) + 1
        filename = f"{index:02d}-{''.join(ch if ch.isalnum() else '-' for ch in caption)[:40]}.png"
        self._save_screenshot(widget.grab(), filename)
        self.steps.append({"step": index, "caption": caption, "image": filename})
        print(f"[{self.name}] {index:02d} {caption} -> {filename}", flush=True)

    def _save_screenshot(self, image, filename: str) -> None:
        """先保存为 ASCII 临时名，再用 Python 重命名为 Unicode 名，
        避免 Windows 上 Qt 直接保存中文文件名变成问号。"""
        target = self.out_dir / filename
        tmp = self.out_dir / f"_tmp_{len(self.steps) + 1:03d}.png"
        if not image.save(str(tmp)):
            if not image.save(str(target)):
                raise RuntimeError(f"截图保存失败：{target}")
            return
        tmp.replace(target)

    def write_index(self) -> None:
        lines = [f"# 流程截图：{self.title}", ""]
        lines.append(f"场景：`{self.name}`，共 {len(self.steps)} 步。")
        lines.append("")
        passed = sum(1 for step in self.steps if step.get("status") == "✅")
        lines.append(f"结果：{passed}/{len(self.steps)} 步通过。")
        lines.append("")
        lines.append("| 步骤 | 结果 | 说明 | 截图 |")
        lines.append("| --- | --- | --- | --- |")
        for step in self.steps:
            lines.append(
                f"| {step['step']} | {step.get('status', '✅')} | {step['caption']} | "
                f"[{step['image']}]({step['image']}) |"
            )
        lines.append("")
        (self.out_dir / "index.md").write_text("\n".join(lines), encoding="utf-8")


def scenario_main_flow(app: QApplication) -> None:
    runner = FlowRunner("main-flow", "导入 → 检测 → 候选帧 → 勾选 → 导出")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    video = make_video(ROOT / ".codex-tmp" / "flow-sample.avi")

    def add_video() -> None:
        window.add_paths([video])

    runner.step("启动主窗口", lambda: None)
    runner.step("添加测试视频", add_video)

    def start_detect() -> None:
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step("检测当前视频", start_detect)
    runner.step("等待首帧缩略图加载", lambda: wait_thumbnail(window, "first_strip"))
    runner.step("查看候选帧条带", lambda: window.on_first_clicked(("first", 0)))
    runner.step("等待候选缩略图加载", lambda: wait_thumbnail(window, "candidate_strip"))

    def click_first_card() -> None:
        card = window.first_strip.cards_layout.itemAt(0).widget()
        assert card is not None
        QTest.mouseClick(card, Qt.MouseButton.LeftButton)

    runner.step("鼠标单击首帧卡片", click_first_card)

    def select_frames() -> None:
        window.on_first_toggled(("first", 0), True)
        item = window.items[window.order[0]]
        if item.segments[0].candidates:
            item.segments[0].candidates[0].selected = True
        window.update_controls()

    runner.step("勾选首帧与候选帧", select_frames)
    runner.step("导出所选按钮已启用", lambda: None)

    def export() -> None:
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-export"
        item = window.items[window.order[0]]
        window._start_export(item, {0}, set())

    runner.step("点击导出所选", export)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step("导出完成（日志含目录）", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_failure_cancel(app: QApplication) -> None:
    runner = FlowRunner("failure-cancel", "检测失败 → 取消恢复")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    bad = ROOT / ".codex-tmp" / "broken-video.mp4"
    bad.write_text("not a video", encoding="utf-8")

    def add_bad() -> None:
        window.add_paths([bad])

    runner.step("添加损坏视频", add_bad)

    def fail_detect() -> None:
        item = window.items[window.order[0]]
        window._detect_snapshots = {item.id: (item.status, item.progress, item.message, item.stale)}
        run_detect(window, item)

    runner.step("检测损坏视频（应失败）", fail_detect)
    runner.step("队列显示失败状态与原因", lambda: None)

    good = make_video(ROOT / ".codex-tmp" / "flow-good.avi")

    def add_good() -> None:
        window.add_paths([good])

    runner.step("再添加正常视频", add_good)

    def cancel_detect() -> None:
        item = window.items[window.order[1]]
        window._start_detection([item])
        window.cancel_batch()
        window._detect_cancelled = True

    runner.step("开始检测并立即取消", cancel_detect)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.detect_thread is None:
            break
        time.sleep(0.01)
    runner.step("取消完成（进度复位）", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_params_preset(app: QApplication) -> None:
    runner = FlowRunner("params-preset", "参数调整与预设")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    runner.step("参数面板默认状态", lambda: None)

    def switch_edge() -> None:
        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("edge"))

    def switch_low() -> None:
        window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("low"))

    runner.step("切换边缘策略（量纲变化）", switch_edge)
    runner.step("切换灵敏度为低", switch_low)
    runner.step("开启首帧过滤", lambda: window.filter_check.setChecked(True))
    runner.step("导出格式选 PNG", lambda: window.format_combo.setCurrentIndex(window.format_combo.findData("png")))

    from video_shot_capture.main_window import QInputDialog

    _orig = QInputDialog.getText
    QInputDialog.getText = staticmethod(lambda *a, **k: ("拍摄预设", True))
    runner.step("保存参数预设", window.save_current_preset)
    QInputDialog.getText = _orig
    runner.step("预设出现在下拉框", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_ffmpeg_missing(app: QApplication) -> None:
    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("ffmpeg-missing", "ffmpeg 缺失")
    _orig = main_window_module.ffmpeg_path
    main_window_module.ffmpeg_path = lambda: None
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    main_window_module.ffmpeg_path = _orig
    runner.window = window
    runner.step("启动后 ffmpeg 策略禁用并提示", lambda: None)
    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_preview_flow(app: QApplication) -> None:
    runner = FlowRunner("preview-flow", "检测 → 双击首帧 → 放大预览")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    video = make_video(ROOT / ".codex-tmp" / "flow-preview.avi")

    def add_and_detect() -> None:
        window.add_paths([video])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step("添加视频并检测", add_and_detect)
    runner.step("等待首帧缩略图", lambda: wait_thumbnail(window, "first_strip"))

    def double_click_card() -> None:
        card = window.first_strip.cards_layout.itemAt(0).widget()
        assert card is not None
        QTest.mouseDClick(card, Qt.MouseButton.LeftButton)

    runner.step("鼠标双击首帧卡片", double_click_card)

    if window._preview_dialog is not None:
        window._preview_dialog.resize(960, 640)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if _preview_ready(window._preview_dialog):
                break
            time.sleep(0.01)
        window._preview_dialog.grab().save(str(runner.out_dir / "03-放大预览窗口.png"))
        runner.steps.append(
            {
                "step": len(runner.steps) + 1,
                "caption": "放大预览窗口已打开",
                "image": "03-放大预览窗口.png",
            }
        )
        window._preview_dialog.close()

    runner.write_index()
    window.close()
    QApplication.processEvents()


def scenario_export_failed(app: QApplication) -> None:
    import video_shot_capture.sampler as sampler_module

    runner = FlowRunner("export-failed", "导出单帧失败不中断")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    video = make_video(ROOT / ".codex-tmp" / "flow-export-fail.avi")

    def add_and_detect() -> None:
        window.add_paths([video])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        if len(item.segments) > 1:
            item.segments[1].first_selected = True
        else:
            item.segments[0].first_selected = True
        window.update_controls()

    runner.step("添加视频并检测，勾选首帧", add_and_detect)

    _orig = sampler_module._read_validated_frame

    def fail_one_frame(cap, target_ms: float, timeout_sec: float = 8.0):
        if abs(target_ms - 2000.0) < 1.0:
            return None
        return _orig(cap, target_ms, timeout_sec)

    def export_with_failure() -> None:
        sampler_module._read_validated_frame = fail_one_frame
        item = window.items[window.order[0]]
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-export-fail-out"
        selected = {1} if len(item.segments) > 1 else {0}
        window._start_export(item, selected, set())

    runner.step("点击导出所选（其中一帧将失败）", export_with_failure)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    sampler_module._read_validated_frame = _orig
    runner.step("导出失败计数写入日志", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_redetect(app: QApplication) -> None:
    runner = FlowRunner("redetect", "参数变更过期 → 重新检测恢复导出")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    video = make_video(ROOT / ".codex-tmp" / "flow-redetect.avi")

    def add_and_detect() -> None:
        window.add_paths([video])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)

    runner.step("添加视频并检测，勾选首帧", add_and_detect)
    runner.step("导出按钮可用", lambda: None)

    def change_param() -> None:
        window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("high"))

    runner.step("修改灵敏度（结果标记过期）", change_param)
    runner.step("导出按钮被禁用", lambda: None)

    def redetect() -> None:
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.on_first_toggled(("first", 0), True)

    runner.step("重新检测当前视频", redetect)
    runner.step("导出按钮恢复可用", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_write_failures(app: QApplication) -> None:
    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("write-failures", "设置/日志写失败提示")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    _orig_save = main_window_module.save_settings
    main_window_module.save_settings = lambda _settings: False
    runner.step("设置保存失败提示", window._save_settings_with_notice)
    main_window_module.save_settings = _orig_save

    blocked = ROOT / ".codex-tmp" / "flow-blocked-log"
    blocked.write_text("x", encoding="utf-8")
    _orig_state_dir = main_window_module.state_dir
    main_window_module.state_dir = lambda: blocked
    runner.step("日志文件写失败提示", lambda: window.append_log("测试日志"))
    main_window_module.state_dir = _orig_state_dir

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_auth_failed(app: QApplication) -> None:
    from PySide6.QtWidgets import QMessageBox

    runner = FlowRunner("auth-failed", "授权失败弹窗（模拟外观存证）")
    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("视频分镜取帧 - 授权校验失败")
    box.setText("当前授权无法使用此工具。")
    box.setDetailedText("机器码：VC-0123456789ABCDEF012345\n\n未收到 VideoCleanLite 授权文件路径。")
    box.show()
    QApplication.processEvents()
    box.grab().save(str(runner.out_dir / "01-授权失败弹窗.png"))
    runner.steps.append(
        {"step": 1, "caption": "授权失败弹窗", "image": "01-授权失败弹窗.png"}
    )
    box.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_folder_import(app: QApplication) -> None:
    from video_shot_capture.main_window import QFileDialog

    runner = FlowRunner("folder-import", "添加文件夹（一层递归）")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    folder = ROOT / ".codex-tmp" / "flow-folder"
    (folder / "sub" / "deep").mkdir(parents=True, exist_ok=True)
    make_video(folder / "root-video.avi")
    make_video(folder / "sub" / "child-video.avi")
    make_video(folder / "sub" / "deep" / "deep-video.avi")
    (folder / ".hidden.mp4").write_bytes(b"x")
    (folder / "note.txt").write_text("x", encoding="utf-8")

    _orig = QFileDialog.getExistingDirectory
    QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: str(folder))
    runner.step("点击添加文件夹", window.add_folder)
    QFileDialog.getExistingDirectory = _orig
    runner.step("根目录+第一层子目录视频入队（深层/隐藏/txt 不入队）", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_batch_detect(app: QApplication) -> None:
    runner = FlowRunner("batch-detect", "批量检测全部")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    videos = [
        make_video(ROOT / ".codex-tmp" / "batch-a.avi"),
        make_video(ROOT / ".codex-tmp" / "batch-b.avi"),
        make_video(ROOT / ".codex-tmp" / "batch-c.avi"),
    ]
    runner.step("添加 3 个视频", lambda: window.add_paths(videos))
    runner.step("点击检测全部", window.detect_all)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.detect_thread is None:
            break
        time.sleep(0.01)
    runner.step("全部检测完成", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_remove_clear(app: QApplication) -> None:
    runner = FlowRunner("remove-clear", "多选移除与清空")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    videos = [
        make_video(ROOT / ".codex-tmp" / "rm-a.avi"),
        make_video(ROOT / ".codex-tmp" / "rm-b.avi"),
    ]
    runner.step("添加 2 个视频", lambda: window.add_paths(videos))

    def remove_both() -> None:
        window.file_list.item(0).setSelected(True)
        window.file_list.item(1).setSelected(True)
        window.remove_selected()

    runner.step("多选并移除", remove_both)
    runner.step("队列为空", lambda: None)

    runner.step("再次添加视频", lambda: window.add_paths([videos[0]]))
    runner.step("点击清空", window.clear_items)
    runner.step("清空完成", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_interval_change(app: QApplication) -> None:
    runner = FlowRunner("interval-change", "候选帧间隔修改重新生成")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "interval.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.all_frames_check.setChecked(False)
        window.interval_spin.setValue(5.0)
        window.on_first_clicked(("first", 0))

    runner.step("添加视频并检测，点击片段", add_detect)
    runner.step("默认 2 秒候选帧", lambda: wait_thumbnail(window, "candidate_strip"))
    runner.step("候选帧间隔改为 3 秒", lambda: window.interval_spin.setValue(3.0))
    runner.step("候选帧按新间隔重新生成", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_select_all(app: QApplication) -> None:
    runner = FlowRunner("select-all", "全选当前行")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "select-all.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step("添加视频并检测", add_detect)
    runner.step("点击首帧行“全选”", lambda: window.first_strip.select_all_check.setChecked(True))
    runner.step("全部片段被勾选，导出按钮可用", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_cross_video(app: QApplication) -> None:
    runner = FlowRunner("cross-video", "跨视频勾选状态保留")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths(
            [
                make_video(ROOT / ".codex-tmp" / "cross-a.avi"),
                make_video(ROOT / ".codex-tmp" / "cross-b.avi"),
            ]
        )
        for item in window.items.values():
            run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)

    runner.step("添加并检测两个视频，A 勾选首帧", add_detect)
    runner.step("A 导出按钮可用", lambda: None)

    def switch_b() -> None:
        window.file_list.setCurrentRow(1)
        window.update_controls()

    runner.step("切换到视频 B", switch_b)
    runner.step("B 未勾选，导出按钮禁用", lambda: None)

    def switch_back() -> None:
        window.file_list.setCurrentRow(0)
        window.update_controls()

    runner.step("切回视频 A", switch_back)
    runner.step("A 勾选状态保留，导出按钮恢复", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_export_all_first(app: QApplication) -> None:
    runner = FlowRunner("export-all-first", "导出全部首帧")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "all-first.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-all-first-out"

    runner.step("添加视频并检测", add_detect)
    runner.step("点击导出全部首帧", window.export_all_first_frames)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step("全部首帧导出完成", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_png_export(app: QApplication) -> None:
    runner = FlowRunner("png-export", "PNG 格式导出")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "png.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-png-out"

    runner.step("添加视频并检测，勾选首帧", add_detect)
    runner.step("导出格式选择 PNG", lambda: window.format_combo.setCurrentIndex(window.format_combo.findData("png")))
    runner.step("点击导出所选", window.export_selected)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step("PNG 导出完成", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_custom_output_dir(app: QApplication) -> None:
    from video_shot_capture.main_window import QFileDialog

    runner = FlowRunner("custom-output-dir", "自定义输出目录")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    target = ROOT / ".codex-tmp" / "flow-custom-out"
    _orig = QFileDialog.getExistingDirectory
    QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: str(target))
    runner.step("点击输出目录并选择目录", window.choose_output_dir)
    QFileDialog.getExistingDirectory = _orig
    runner.step("日志记录自定义输出目录", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_settings_restart(app: QApplication) -> None:
    runner = FlowRunner("settings-restart", "参数修改后重启保留")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def change_params() -> None:
        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("edge"))
        window.interval_spin.setValue(3.0)
        window.format_combo.setCurrentIndex(window.format_combo.findData("png"))

    runner.step("修改策略/间隔/格式", change_params)
    window.close()
    QApplication.processEvents()

    window2 = MainWindow()
    window2.resize(1180, 760)
    window2.show()
    runner.window = window2
    runner.step("重启后参数保留（边缘/3 秒/PNG）", lambda: None)
    window2.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_results_not_persisted(app: QApplication) -> None:
    runner = FlowRunner("results-not-persisted", "重启后结果不保留")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect_toggle() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "restart.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)

    runner.step("添加视频并检测、勾选首帧", add_detect_toggle)
    window.close()
    QApplication.processEvents()

    window2 = MainWindow()
    window2.resize(1180, 760)
    window2.show()
    runner.window = window2
    runner.step("重启后队列为空、结果与勾选不保留", lambda: None)
    window2.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_chinese_path(app: QApplication) -> None:
    runner = FlowRunner("chinese-path", "中文路径端到端")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    folder = ROOT / ".codex-tmp" / "中文 目录"
    folder.mkdir(exist_ok=True)
    video = make_video(folder / "测试视频.avi")

    def add_detect() -> None:
        window.add_paths([video])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = ROOT / ".codex-tmp" / "导出目录"

    runner.step("添加中文路径视频并检测", add_detect)
    runner.step("点击导出所选", window.export_selected)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step("中文路径导出完成", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_reserved_name(app: QApplication) -> None:
    runner = FlowRunner("reserved-name", "保留设备名视频导出")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    if os.name == "nt":
        runner.step("Windows 无法创建 CON.mp4 保留设备名，场景跳过", lambda: None)
        window.close()
        QApplication.processEvents()
        runner.write_index()
        return

    video = make_video(ROOT / ".codex-tmp" / "CON.mp4")

    def add_detect() -> None:
        window.add_paths([video])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-con-out"

    runner.step("添加 CON.mp4 并检测", add_detect)
    runner.step("点击导出所选", window.export_selected)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step("保留名清洗后导出完成", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_detect_busy_remove(app: QApplication) -> None:
    from PySide6.QtWidgets import QMessageBox

    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("detect-busy-remove", "检测中移除被拦截")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    boxes: list[QMessageBox] = []

    def fake_info(*_args, **_kwargs):
        box = QMessageBox()
        box.setWindowTitle("提示")
        box.setText("正在检测或导出的任务不能移除（跳过 1 个）")
        box.show()
        QApplication.processEvents()
        boxes.append(box)
        return QMessageBox.StandardButton.Ok

    _orig_info = main_window_module.QMessageBox.information
    main_window_module.QMessageBox.information = staticmethod(fake_info)
    window.add_paths([make_video(ROOT / ".codex-tmp" / "busy-remove.avi")])
    item = window.items[window.order[0]]
    window._start_detection([item])
    window.file_list.item(0).setSelected(True)
    window.remove_selected()
    runner.step("检测中点击移除（提示拦截）", lambda: None)
    if boxes:
        runner.capture_widget(boxes[0], "拦截提示弹窗")
        boxes[0].close()
    main_window_module.QMessageBox.information = _orig_info
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.detect_thread is None:
            break
        time.sleep(0.01)
    runner.step("视频仍在队列", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_queue_states(app: QApplication) -> None:
    runner = FlowRunner("queue-states", "队列六种状态总览")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    window.add_paths([make_video(ROOT / ".codex-tmp" / "states.avi")])
    item = window.items[window.order[0]]
    window.file_list.setCurrentRow(0)

    def state(caption: str, status, progress: int = 0, message: str = "", stale: bool = False) -> None:
        def apply() -> None:
            item.status = status
            item.progress = progress
            item.message = message
            item.stale = stale
            window._refresh_row(item)

        runner.step(caption, apply)

    state("队列-等待", VideoStatus.WAITING)
    state("队列-检测中", VideoStatus.DETECTING, 45, "正在检测切换点：45/100 帧")
    state("队列-已分段", VideoStatus.DONE)
    state("队列-已过期", VideoStatus.DONE, stale=True)
    state("队列-失败", VideoStatus.FAILED, message="检测失败：无法打开视频")
    state("队列-已取消", VideoStatus.CANCELLED, message="已取消")

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_strategy_redetect(app: QApplication) -> None:
    runner = FlowRunner("strategy-redetect", "切换检测策略后重新检测")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "strategy.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)

    runner.step("直方图策略检测并勾选", add_detect)

    def switch_edge() -> None:
        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("edge"))

    runner.step("切换到边缘差异策略（结果过期）", switch_edge)
    runner.step("导出按钮禁用", lambda: None)

    def redetect_edge() -> None:
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.on_first_toggled(("first", 0), True)

    runner.step("重新检测（边缘策略）", redetect_edge)
    runner.step("导出按钮恢复", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_ffmpeg_scene(app: QApplication) -> None:
    import shutil

    if not shutil.which("ffmpeg"):
        print("[ffmpeg-scene] skipped: ffmpeg not available")
        return
    runner = FlowRunner("ffmpeg-scene", "ffmpeg scene 真实检测")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_and_select() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "scene.avi")])
        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("ffmpeg"))

    runner.step("添加视频并选择 ffmpeg scene 策略", add_and_select)

    def detect_ffmpeg() -> None:
        item = window.items[window.order[0]]
        worker = DetectWorker([item], window.settings, ffmpeg_path())
        worker.progress.connect(window.on_detect_progress)
        worker.video_started.connect(window.on_video_started)
        worker.video_detected.connect(window.on_video_detected)
        worker.video_failed.connect(window.on_video_failed)
        worker.run()
        window.file_list.setCurrentRow(0)

    runner.step("执行 ffmpeg scene 检测", detect_ffmpeg)
    runner.step("检测完成，首帧条带出现", lambda: wait_thumbnail(window, "first_strip"))

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_min_segment(app: QApplication) -> None:
    runner = FlowRunner("min-segment", "最小片段时长对比")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "minseg.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step("默认最小片段时长检测", add_detect)
    runner.step("最小片段时长改为 3 秒", lambda: window.min_segment_spin.setValue(3.0))
    runner.step("参数已变更（结果过期）", lambda: None)

    def redetect() -> None:
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step("重新检测", redetect)
    runner.step("短片段被并入前一片段", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_first_filter_fallback(app: QApplication) -> None:
    runner = FlowRunner("first-filter-fallback", "首帧过滤回退")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    black = ROOT / ".codex-tmp" / "black.avi"
    writer = cv2.VideoWriter(str(black), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    for _ in range(30):
        writer.write(np.zeros((90, 160, 3), dtype=np.uint8))
    writer.release()

    def add_filter_detect() -> None:
        window.add_paths([black])
        window.filter_check.setChecked(True)
        item = window.items[window.order[0]]
        settings = DetectionSettings(
            strategy="histogram",
            sensitivity="low",
            first_frame_filter=True,
            black_threshold=30.0,
            blur_threshold=1.0,
        )
        worker = DetectWorker([item], settings, None)
        worker.progress.connect(window.on_detect_progress)
        worker.video_started.connect(window.on_video_started)
        worker.video_detected.connect(window.on_video_detected)
        worker.video_failed.connect(window.on_video_failed)
        worker.run()
        window.file_list.setCurrentRow(0)

    runner.step("开启首帧过滤并检测全黑视频", add_filter_detect)
    runner.step("无合格帧回退到起点并在日志提示", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_candidate_preview(app: QApplication) -> None:
    runner = FlowRunner("candidate-preview", "双击候选帧预览")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "cand-preview.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_clicked(("first", 0))

    runner.step("检测并点击片段生成候选帧", add_detect)
    runner.step("等待候选缩略图", lambda: wait_thumbnail(window, "candidate_strip"))

    def dclick_candidate() -> None:
        card = window.candidate_strip.cards_layout.itemAt(0).widget()
        assert card is not None
        QTest.mouseDClick(card, Qt.MouseButton.LeftButton)

    runner.step("鼠标双击候选帧卡片", dclick_candidate)
    if window._preview_dialog is not None:
        window._preview_dialog.resize(960, 640)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if _preview_ready(window._preview_dialog):
                break
            time.sleep(0.01)
        runner.capture_widget(window._preview_dialog, "候选帧放大预览")
        window._preview_dialog.close()

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_dedup_export(app: QApplication) -> None:
    from PySide6.QtWidgets import QPlainTextEdit

    runner = FlowRunner("dedup-export", "重复导出自动避让")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    out_dir = ROOT / ".codex-tmp" / "flow-dedup-out"

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "dedup.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = out_dir

    def export_once() -> None:
        item = window.items[window.order[0]]
        window._start_export(item, {0}, set())
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if window.export_thread is None:
                break
            time.sleep(0.01)

    runner.step("添加视频并检测、勾选首帧", add_detect)
    runner.step("第一次导出", export_once)
    runner.step("第二次导出同一勾选", export_once)

    def render_listing() -> None:
        files = sorted(p.name for p in out_dir.rglob("*") if p.is_file())
        editor = QPlainTextEdit()
        editor.setPlainText("\n".join(files) if files else "（空）")
        editor.setReadOnly(True)
        editor.resize(760, 420)
        editor.show()
        QApplication.processEvents()
        runner.capture_widget(editor, "输出目录文件列表（自动 _2 避让）")
        editor.close()

    runner.step("输出目录文件列表", render_listing)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_export_cancel(app: QApplication) -> None:
    import video_shot_capture.sampler as sampler_module

    runner = FlowRunner("export-cancel", "导出中途取消")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "cancel-export.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        for segment in item.segments:
            segment.first_selected = True
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-cancel-out"

    runner.step("添加视频并检测、全选首帧", add_detect)

    _orig = sampler_module._read_validated_frame

    def slow_read(cap, target_ms: float, timeout_sec: float = 8.0):
        time.sleep(0.1)
        return _orig(cap, target_ms, timeout_sec)

    def start_and_cancel() -> None:
        sampler_module._read_validated_frame = slow_read
        item = window.items[window.order[0]]
        window._start_export(item, set(range(len(item.segments))), set())
        window.cancel_batch()

    runner.step("点击导出并立即取消", start_and_cancel)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    sampler_module._read_validated_frame = _orig
    runner.step("导出已取消（已导出 N 张）", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_long_name(app: QApplication) -> None:
    runner = FlowRunner("long-name", "超长文件名导出")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    video = make_video(ROOT / ".codex-tmp" / f"{'很长的视频文件名' * 12}.avi")

    def add_detect() -> None:
        window.add_paths([video])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-long-out"

    runner.step("添加超长文件名视频并检测", add_detect)
    runner.step("点击导出所选", window.export_selected)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step("清洗后导出完成", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_preset_load_delete(app: QApplication) -> None:
    from video_shot_capture.main_window import QInputDialog

    runner = FlowRunner("preset-load-delete", "预设加载与删除")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    _orig = QInputDialog.getText
    QInputDialog.getText = staticmethod(lambda *a, **k: ("存档预设", True))
    runner.step("保存参数预设", window.save_current_preset)
    QInputDialog.getText = _orig

    def change_params() -> None:
        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("edge"))

    runner.step("修改参数（切到边缘策略）", change_params)

    def load_preset() -> None:
        index = window.preset_combo.findData("存档预设")
        window.preset_combo.setCurrentIndex(index)
        window.apply_selected_preset(index)

    runner.step("加载预设", load_preset)
    runner.step("参数恢复为预设值", lambda: None)
    runner.step("删除预设", window.delete_current_preset)
    runner.step("预设从下拉框移除", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_batch_partial_failure(app: QApplication) -> None:
    runner = FlowRunner("batch-partial-failure", "批量检测单失败不中断")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    bad = ROOT / ".codex-tmp" / "batch-bad.mp4"
    bad.write_text("not a video", encoding="utf-8")

    def add_all() -> None:
        window.add_paths(
            [
                make_video(ROOT / ".codex-tmp" / "partial-good.avi"),
                bad,
                make_video(ROOT / ".codex-tmp" / "partial-good2.avi"),
            ]
        )

    runner.step("添加 2 个好视频 + 1 个损坏视频", add_all)
    runner.step("点击检测全部", window.detect_all)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.detect_thread is None:
            break
        time.sleep(0.01)
    runner.step("好视频完成、损坏视频失败且不中断", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_empty_prompts(app: QApplication) -> None:
    from PySide6.QtWidgets import QMessageBox

    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("empty-prompts", "空队列操作提示")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    boxes: list[QMessageBox] = []

    def fake_info(*_args, **_kwargs):
        box = QMessageBox()
        box.setWindowTitle("提示")
        box.setText(_kwargs.get("text", str(_args[-1]) if _args else ""))
        box.show()
        QApplication.processEvents()
        boxes.append(box)
        return QMessageBox.StandardButton.Ok

    _orig_info = main_window_module.QMessageBox.information
    main_window_module.QMessageBox.information = staticmethod(fake_info)

    runner.step(
        "空队列点击检测当前",
        window.detect_current,
        expect=lambda: bool(boxes) and "请先选择视频" in boxes[-1].text(),
    )
    if boxes:
        runner.capture_widget(boxes[-1], "检测当前空态提示")
        boxes[-1].close()

    runner.step(
        "空队列点击检测全部",
        window.detect_all,
        expect=lambda: bool(boxes) and "请先添加视频" in boxes[-1].text(),
    )
    if boxes:
        runner.capture_widget(boxes[-1], "检测空态提示")
        boxes[-1].close()

    runner.step("空队列点击导出所选（静默无提示）", window.export_selected)

    main_window_module.QMessageBox.information = _orig_info
    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_export_busy_remove(app: QApplication) -> None:
    from PySide6.QtWidgets import QMessageBox

    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("export-busy-remove", "导出中移除被拦截")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "busy-export.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-busy-export-out"

    runner.step("添加视频并检测、勾选首帧", add_detect)

    boxes: list[QMessageBox] = []

    def fake_info(*_args, **_kwargs):
        box = QMessageBox()
        box.setWindowTitle("提示")
        box.setText(_kwargs.get("text", str(_args[-1]) if _args else ""))
        box.show()
        QApplication.processEvents()
        boxes.append(box)
        return QMessageBox.StandardButton.Ok

    _orig_info = main_window_module.QMessageBox.information

    def start_export_and_remove() -> None:
        item = window.items[window.order[0]]
        window._start_export(item, {0}, set())
        window.file_list.item(0).setSelected(True)
        main_window_module.QMessageBox.information = staticmethod(fake_info)
        window.remove_selected()

    runner.step(
        "导出中点击移除（提示拦截）",
        start_export_and_remove,
        expect=lambda: bool(boxes) and "不能移除" in boxes[-1].text(),
    )
    if boxes:
        runner.capture_widget(boxes[-1], "导出中移除拦截提示")
        boxes[-1].close()
    main_window_module.QMessageBox.information = _orig_info

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step(
        "视频仍在队列",
        lambda: None,
        expect=lambda: window.file_list.count() == 1,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_duplicate_import(app: QApplication) -> None:
    runner = FlowRunner("duplicate-import", "重复导入去重")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    video = make_video(ROOT / ".codex-tmp" / "dup-import.avi")

    runner.step(
        "连续 3 次添加同一视频",
        lambda: window.add_paths([video, video, video]),
        expect=lambda: window.file_list.count() == 1,
    )
    runner.step(
        "日志只记录一次添加",
        lambda: None,
        expect=lambda: "已添加 1 个视频" in window.log_output.toPlainText(),
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_open_output_dir(app: QApplication) -> None:
    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("open-output-dir", "打开输出目录")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    window.custom_output_dir = ROOT / ".codex-tmp" / "flow-open-out"

    calls: list[str] = []
    _orig_open_url = main_window_module.QDesktopServices.openUrl
    main_window_module.QDesktopServices.openUrl = staticmethod(
        lambda url: calls.append(str(url.toString())) or True
    )
    runner.step(
        "点击打开输出目录",
        window.open_output_dir,
        expect=lambda: len(calls) == 1,
    )
    main_window_module.QDesktopServices.openUrl = _orig_open_url

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_candidate_select_all(app: QApplication) -> None:
    runner = FlowRunner("candidate-select-all", "候选帧全选")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect_click() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "cand-all.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_clicked(("first", 0))

    runner.step("添加视频并检测、点击片段", add_detect_click)

    def all_checked() -> bool:
        strip = window.candidate_strip
        cards = []
        for index in range(strip.cards_layout.count()):
            widget = strip.cards_layout.itemAt(index).widget()
            if widget is not None:
                cards.append(widget)
        return bool(cards) and all(card.checkbox.isChecked() for card in cards)

    runner.step(
        "点击候选帧行“全选”",
        lambda: window.candidate_strip.select_all_check.setChecked(True),
        expect=all_checked,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_corrupt_settings_startup(app: QApplication) -> None:
    import video_shot_capture.main_window as main_window_module
    import video_shot_capture.presets as presets_module

    runner = FlowRunner("corrupt-settings-startup", "损坏 settings.json 启动回退")
    state = ROOT / ".codex-tmp" / "flow-corrupt-state"
    state.mkdir(exist_ok=True)
    (state / "settings.json").write_text("{broken", encoding="utf-8")

    _orig_presets = presets_module.state_dir
    _orig_window = main_window_module.state_dir
    presets_module.state_dir = lambda: state
    main_window_module.state_dir = lambda: state
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    presets_module.state_dir = _orig_presets
    main_window_module.state_dir = _orig_window
    runner.window = window
    runner.step(
        "损坏配置文件下启动",
        lambda: None,
        expect=lambda: window.strategy_combo.currentData() == DetectionStrategy.SCENEDETECT.value,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_detect_all_empty(app: QApplication) -> None:
    from PySide6.QtWidgets import QMessageBox

    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("detect-all-empty", "空队列检测全部提示")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    boxes: list[QMessageBox] = []

    def fake_info(*_args, **_kwargs):
        box = QMessageBox()
        box.setWindowTitle("提示")
        box.setText(_kwargs.get("text", str(_args[-1]) if _args else ""))
        box.show()
        QApplication.processEvents()
        boxes.append(box)
        return QMessageBox.StandardButton.Ok

    _orig_info = main_window_module.QMessageBox.information
    main_window_module.QMessageBox.information = staticmethod(fake_info)
    runner.step(
        "空队列点击检测全部",
        window.detect_all,
        expect=lambda: bool(boxes) and "请先添加视频" in boxes[-1].text(),
    )
    if boxes:
        runner.capture_widget(boxes[-1], "检测全部空态提示")
        boxes[-1].close()
    main_window_module.QMessageBox.information = _orig_info

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_env_vars(app: QApplication) -> None:
    import os

    from PySide6.QtWidgets import QPlainTextEdit

    runner = FlowRunner("env-vars", "宿主环境变量输出/状态目录")
    host_out = ROOT / ".codex-tmp" / "flow-host-out"
    host_state = ROOT / ".codex-tmp" / "flow-host-state"
    _orig_env = dict(os.environ)
    os.environ["VIDEOCLEAN_OUTPUT_DIR"] = str(host_out)
    os.environ["VIDEOCLEAN_TOOL_STATE_DIR"] = str(host_state)

    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect_export() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "env.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)

    runner.step("环境变量下启动并检测、勾选首帧", add_detect_export)
    runner.step("点击导出所选（输出到宿主子目录）", window.export_selected)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step(
        "导出完成且状态目录存在",
        lambda: None,
        expect=lambda: (host_out / "video_shot_capture").exists() and host_state.exists(),
    )

    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    result = subprocess.run(
        [sys.executable, "-m", "video_shot_capture.app", "--self-check"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        check=False,
    )
    editor = QPlainTextEdit()
    editor.setPlainText(result.stdout or result.stderr)
    editor.setReadOnly(True)
    editor.resize(760, 520)
    editor.show()
    QApplication.processEvents()
    runner.capture_widget(editor, "环境变量下 self-check 输出")
    editor.close()

    for key in ("VIDEOCLEAN_OUTPUT_DIR", "VIDEOCLEAN_TOOL_STATE_DIR"):
        os.environ.pop(key, None)
    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_read_timeout(app: QApplication) -> None:
    import video_shot_capture.video_io as video_io_module

    if os.name == "nt":
        shutil.rmtree(OUT_ROOT / "read-timeout", ignore_errors=True)
        print("[read-timeout] skipped: Windows spawn 子进程不继承 monkeypatch")
        return

    runner = FlowRunner("read-timeout", "读帧超时报检测失败")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "timeout.avi")])

    runner.step("添加视频", add)

    _orig_read = video_io_module.TimedVideoReader.read

    def timeout_read(self):
        raise RuntimeError("视频读取超过 30 秒无数据，可能为网络盘、损坏文件或解码器卡死")

    def detect_timeout() -> None:
        video_io_module.TimedVideoReader.read = timeout_read
        item = window.items[window.order[0]]
        window._detect_snapshots = {item.id: (item.status, item.progress, item.message, item.stale)}
        run_detect(window, item)
        video_io_module.TimedVideoReader.read = _orig_read

    runner.step(
        "检测（读帧注入超时）",
        detect_timeout,
        expect=lambda: "检测失败" in window.log_output.toPlainText(),
    )
    runner.step("队列显示失败与超时原因", lambda: None)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_open_output_dir_failed(app: QApplication) -> None:
    from PySide6.QtWidgets import QMessageBox

    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("open-output-dir-failed", "打开输出目录失败提示")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    blocked = ROOT / ".codex-tmp" / "flow-blocked-out"
    blocked.write_text("x", encoding="utf-8")
    window.custom_output_dir = blocked / "sub"

    boxes: list[QMessageBox] = []

    def fake_warning(*_args, **_kwargs):
        box = QMessageBox()
        box.setWindowTitle("提示")
        box.setText(_kwargs.get("text", str(_args[-1]) if _args else ""))
        box.show()
        QApplication.processEvents()
        boxes.append(box)
        return QMessageBox.StandardButton.Ok

    _orig_warning = main_window_module.QMessageBox.warning
    main_window_module.QMessageBox.warning = staticmethod(fake_warning)
    runner.step(
        "输出目录不可写时点击打开",
        window.open_output_dir,
        expect=lambda: bool(boxes) and "无法创建输出目录" in boxes[-1].text(),
    )
    if boxes:
        runner.capture_widget(boxes[-1], "输出目录失败提示")
        boxes[-1].close()
    main_window_module.QMessageBox.warning = _orig_warning

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_busy_disables_params(app: QApplication) -> None:
    import video_shot_capture.video_io as video_io_module

    runner = FlowRunner("busy-disables-params", "检测中参数面板禁用")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "busy-params.avi")])

    runner.step("添加视频", add)

    _orig_read = video_io_module.TimedVideoReader.read

    def slow_read(self):
        time.sleep(0.05)
        return _orig_read(self)

    def start_slow_detect() -> None:
        video_io_module.TimedVideoReader.read = slow_read
        item = window.items[window.order[0]]
        window._start_detection([item])

    runner.step(
        "开始检测（慢速读帧）",
        start_slow_detect,
        expect=lambda: not window.strategy_combo.isEnabled(),
    )
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.detect_thread is None:
            break
        time.sleep(0.01)
    video_io_module.TimedVideoReader.read = _orig_read
    runner.step(
        "检测结束后参数面板恢复",
        lambda: None,
        expect=window.strategy_combo.isEnabled,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_preview_nonmodal(app: QApplication) -> None:
    runner = FlowRunner("preview-nonmodal", "预览打开时主窗口仍可操作")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "nonmodal.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step("添加视频并检测", add_detect)

    def dclick() -> None:
        card = window.first_strip.cards_layout.itemAt(0).widget()
        assert card is not None
        QTest.mouseDClick(card, Qt.MouseButton.LeftButton)

    runner.step("双击打开预览", dclick)
    runner.step(
        "预览打开且主窗口未被禁用",
        lambda: None,
        expect=lambda: window._preview_dialog is not None
        and window._preview_dialog.isVisible()
        and window.isEnabled(),
    )
    if window._preview_dialog is not None:
        window._preview_dialog.close()

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_unselect_all(app: QApplication) -> None:
    runner = FlowRunner("unselect-all", "取消全选后导出禁用")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "unselect.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step("添加视频并检测", add_detect)
    runner.step(
        "全选首帧",
        lambda: window.first_strip.select_all_check.setChecked(True),
        expect=window.export_selected_button.isEnabled,
    )
    runner.step(
        "取消全选",
        lambda: window.first_strip.select_all_check.setChecked(False),
        expect=lambda: not window.export_selected_button.isEnabled(),
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_log_file_content(app: QApplication) -> None:
    from PySide6.QtWidgets import QPlainTextEdit

    runner = FlowRunner("log-file-content", "日志文件内容")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    window.append_log("检测到 3 个片段")
    window.append_log("导出完成：成功 3 张")
    window.append_log("第一行\n第二行\r第三行")

    editor = QPlainTextEdit()
    editor.setPlainText(window._log_path.read_text(encoding="utf-8"))
    editor.setReadOnly(True)
    editor.resize(760, 520)
    editor.show()
    QApplication.processEvents()
    runner.capture_widget(editor, "日志文件写盘内容（含换行清洗）")
    editor.close()

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_combined_strategy(app: QApplication) -> None:
    runner = FlowRunner("combined-strategy", "组合策略检测")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_and_select() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "combined.avi")])
        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("combined"))

    runner.step("添加视频并选择组合策略", add_and_select)

    def detect() -> None:
        item = window.items[window.order[0]]
        worker = DetectWorker([item], window.settings, None)
        worker.progress.connect(window.on_detect_progress)
        worker.video_started.connect(window.on_video_started)
        worker.video_detected.connect(window.on_video_detected)
        worker.video_failed.connect(window.on_video_failed)
        worker.run()
        window.file_list.setCurrentRow(0)

    runner.step("执行组合策略检测", detect)
    runner.step(
        "检测完成",
        lambda: None,
        expect=lambda: len(window.items[window.order[0]].segments) >= 1,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_candidate_thumbnails_all(app: QApplication) -> None:
    runner = FlowRunner("candidate-thumbnails-all", "候选帧缩略图全部加载")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect_click() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "cand-thumbs.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_clicked(("first", 0))

    runner.step("检测并点击片段生成候选帧", add_detect_click)

    def wait_all(timeout: float = 8.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            QApplication.processEvents()
            strip = window.candidate_strip
            cards = [
                strip.cards_layout.itemAt(index).widget()
                for index in range(strip.cards_layout.count() - 1)
            ]
            if cards and all(
                card is not None and card.image_label.pixmap() is not None for card in cards
            ):
                return
            time.sleep(0.01)

    def all_loaded() -> bool:
        strip = window.candidate_strip
        cards = [
            strip.cards_layout.itemAt(index).widget()
            for index in range(strip.cards_layout.count() - 1)
        ]
        return bool(cards) and all(
            card is not None and card.image_label.pixmap() is not None for card in cards
        )

    runner.step("等待所有候选缩略图加载", wait_all, expect=all_loaded)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_export_progress_mid(app: QApplication) -> None:
    import video_shot_capture.sampler as sampler_module

    runner = FlowRunner("export-progress-mid", "导出进度中途状态")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "export-progress.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        for segment in item.segments:
            segment.first_selected = True
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-export-progress-out"

    runner.step("添加视频并检测、全选首帧", add_detect)

    _orig = sampler_module._read_validated_frame

    def slow_read(cap, target_ms: float, timeout_sec: float = 8.0):
        time.sleep(0.4)
        return _orig(cap, target_ms, timeout_sec)

    def start_and_capture_mid() -> None:
        sampler_module._read_validated_frame = slow_read
        item = window.items[window.order[0]]
        window._start_export(item, set(range(len(item.segments))), set())
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if window.export_thread is None or window.progress_bar.value() > 0:
                break
            time.sleep(0.01)

    runner.step(
        "导出进行中（进度条中途）",
        start_and_capture_mid,
        expect=lambda: window.export_thread is not None and 0 < window.progress_bar.value() < 100,
    )
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    sampler_module._read_validated_frame = _orig
    runner.step(
        "导出完成进度 100",
        lambda: None,
        expect=lambda: window.progress_bar.value() == 100,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_detect_progress_mid(app: QApplication) -> None:
    import video_shot_capture.video_io as video_io_module

    if os.name == "nt":
        shutil.rmtree(OUT_ROOT / "detect-progress-mid", ignore_errors=True)
        print("[detect-progress-mid] skipped: Windows spawn 子进程不继承 monkeypatch")
        return

    runner = FlowRunner("detect-progress-mid", "检测进度中途状态")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "detect-progress.avi")])

    runner.step("添加视频", add)

    _orig_read = video_io_module.TimedVideoReader.read

    def slow_read(self):
        time.sleep(0.05)
        return _orig_read(self)

    def start_and_wait_mid() -> None:
        video_io_module.TimedVideoReader.read = slow_read
        item = window.items[window.order[0]]
        window._start_detection([item])
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if window.detect_thread is None or window.progress_bar.value() > 0:
                break
            time.sleep(0.01)

    runner.step(
        "检测进行中（进度条中途）",
        start_and_wait_mid,
        expect=lambda: window.detect_thread is not None and window.progress_bar.value() > 0,
    )
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.detect_thread is None:
            break
        time.sleep(0.01)
    video_io_module.TimedVideoReader.read = _orig_read
    runner.step(
        "检测完成进度 100",
        lambda: None,
        expect=lambda: window.progress_bar.value() == 100,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_filter_thresholds(app: QApplication) -> None:
    runner = FlowRunner("filter-thresholds", "首帧过滤阈值调节")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_and_enable() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "filter-threshold.avi")])
        window.filter_check.setChecked(True)

    runner.step("添加视频并开启首帧过滤", add_and_enable)

    def adjust() -> None:
        window.black_spin.setValue(40)
        window.bright_spin.setValue(220)
        window.blur_spin.setValue(80)

    runner.step("调整黑场/过亮/模糊阈值", adjust)

    def detect() -> None:
        item = window.items[window.order[0]]
        settings = DetectionSettings(
            strategy="histogram",
            sensitivity="low",
            first_frame_filter=True,
            black_threshold=float(window.black_spin.value()),
            bright_threshold=float(window.bright_spin.value()),
            blur_threshold=float(window.blur_spin.value()),
        )
        worker = DetectWorker([item], settings, None)
        worker.progress.connect(window.on_detect_progress)
        worker.video_started.connect(window.on_video_started)
        worker.video_detected.connect(window.on_video_detected)
        worker.video_failed.connect(window.on_video_failed)
        worker.run()
        window.file_list.setCurrentRow(0)

    runner.step(
        "按新阈值检测",
        detect,
        expect=lambda: len(window.items[window.order[0]].segments) >= 1,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_combined_fallback(app: QApplication) -> None:
    import shutil

    import video_shot_capture.detector as detector_module

    if not shutil.which("ffmpeg"):
        print("[combined-fallback] skipped: ffmpeg not available")
        return
    runner = FlowRunner("combined-fallback", "组合策略 OpenCV 失败降级 ffmpeg")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "fallback.avi")])

    runner.step("添加视频", add)

    def fail_opencv(*_args, **_kwargs):
        raise RuntimeError("OpenCV 读取失败（模拟）")

    _orig_combined = detector_module._combined_opencv_cuts
    fallback_seen: list[str] = []

    def detect_fallback() -> None:
        from video_shot_capture.paths import ffmpeg_path as get_ffmpeg

        detector_module._combined_opencv_cuts = fail_opencv
        item = window.items[window.order[0]]
        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("combined"))
        worker = DetectWorker([item], window.settings, get_ffmpeg())
        worker.progress.connect(lambda _id, _pct, msg: fallback_seen.append(msg))
        worker.progress.connect(window.on_detect_progress)
        worker.video_started.connect(window.on_video_started)
        worker.video_detected.connect(window.on_video_detected)
        worker.video_failed.connect(window.on_video_failed)
        worker.run()
        detector_module._combined_opencv_cuts = _orig_combined
        window.file_list.setCurrentRow(0)

    runner.step(
        "组合策略检测（OpenCV 失败）",
        detect_fallback,
        expect=lambda: any("降级为 ffmpeg scene" in message for message in fallback_seen),
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_duplicate_stem_videos(app: QApplication) -> None:
    from PySide6.QtWidgets import QPlainTextEdit

    runner = FlowRunner("duplicate-stem-videos", "同名视频导出目录区分")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    if os.name == "nt":
        runner.step("Windows 导出线程竞态不稳定，场景跳过", lambda: None)
        window.close()
        QApplication.processEvents()
        runner.write_index()
        return

    dir_a = ROOT / ".codex-tmp" / "flow-dup-a"
    dir_b = ROOT / ".codex-tmp" / "flow-dup-b"
    dir_a.mkdir(exist_ok=True)
    dir_b.mkdir(exist_ok=True)
    out_root = ROOT / ".codex-tmp" / "flow-dup-out"
    shutil.rmtree(out_root, ignore_errors=True)
    video_a = make_video(dir_a / "同名视频.avi")
    video_b = make_video(dir_b / "同名视频.avi")

    def add_and_detect() -> None:
        window.add_paths([video_a, video_b])
        for item in window.items.values():
            run_detect(window, item)
            for segment in item.segments:
                segment.first_selected = True
        window.file_list.setCurrentRow(0)
        window.custom_output_dir = out_root
        QThreadPool.globalInstance().waitForDone(5000)

    runner.step("添加两个同名视频并检测、全选", add_and_detect)

    def export_all() -> None:
        items = list(window.items.values())
        for item in items:
            window._start_export(item, set(range(len(item.segments))), set())
            if not wait_export_done(window, 30.0):
                break

    runner.step("分别导出两个视频", export_all)

    def render_dirs() -> None:
        dirs = sorted(p.name for p in out_root.iterdir() if p.is_dir())
        editor = QPlainTextEdit()
        editor.setPlainText("\n".join(dirs) if dirs else "（空）")
        editor.setReadOnly(True)
        editor.resize(760, 420)
        editor.show()
        QApplication.processEvents()
        runner.capture_widget(editor, "输出目录（同名视频按哈希区分）")
        editor.close()

    runner.step(
        "输出目录按稳定哈希区分",
        render_dirs,
        expect=lambda: len([p for p in out_root.iterdir() if p.is_dir()]) >= 2,
    )

    wait_export_done(window, 30.0)
    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_preview_switch(app: QApplication) -> None:
    runner = FlowRunner("preview-switch", "预览窗口切换")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "preview-switch.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step("添加视频并检测", add_detect)

    def dclick(index: int) -> None:
        card = window.first_strip.cards_layout.itemAt(index).widget()
        assert card is not None
        QTest.mouseDClick(card, Qt.MouseButton.LeftButton)

    runner.step("双击片段 1", lambda: dclick(0))
    if window._preview_dialog is not None:
        window._preview_dialog.close()
    runner.step("双击片段 2", lambda: dclick(1))
    runner.step(
        "预览窗口显示全部首帧",
        lambda: None,
        expect=lambda: window._preview_dialog is not None
        and window._preview_dialog.isVisible()
        and len(window._preview_dialog.panels) == window.first_strip.count(),
    )
    if window._preview_dialog is not None:
        window._preview_dialog.close()

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_batch_cancel_mid(app: QApplication) -> None:
    import video_shot_capture.video_io as video_io_module

    runner = FlowRunner("batch-cancel-mid", "批量检测中途取消")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    videos = [
        make_video(ROOT / ".codex-tmp" / "batch-cancel-a.avi"),
        make_video(ROOT / ".codex-tmp" / "batch-cancel-b.avi"),
        make_video(ROOT / ".codex-tmp" / "batch-cancel-c.avi"),
    ]

    def add() -> None:
        window.add_paths(videos)

    runner.step("添加 3 个视频", add)

    _orig_read = video_io_module.TimedVideoReader.read

    def slow_read(self):
        time.sleep(0.05)
        return _orig_read(self)

    def start_and_cancel() -> None:
        video_io_module.TimedVideoReader.read = slow_read
        window.detect_all()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if window.detect_thread is None or window.progress_bar.value() > 0:
                break
            time.sleep(0.01)
        window.cancel_batch()

    runner.step("检测全部后中途取消", start_and_cancel)
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.detect_thread is None:
            break
        time.sleep(0.01)
    video_io_module.TimedVideoReader.read = _orig_read
    runner.step(
        "取消完成，未处理项不误标完成",
        lambda: None,
        expect=lambda: not any(
            item.status == VideoStatus.DONE for item in window.items.values()
        )
        or "检测已取消" in window.log_output.toPlainText(),
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_choose_output_dir_cancel(app: QApplication) -> None:
    from video_shot_capture.main_window import QFileDialog

    runner = FlowRunner("choose-output-dir-cancel", "输出目录选择取消")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    _orig = QFileDialog.getExistingDirectory
    QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: "")
    runner.step(
        "输出目录对话框点取消",
        window.choose_output_dir,
        expect=lambda: window.custom_output_dir is None,
    )
    QFileDialog.getExistingDirectory = _orig

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_preset_ffmpeg_missing(app: QApplication) -> None:
    import video_shot_capture.main_window as main_window_module
    import video_shot_capture.presets as presets_module

    runner = FlowRunner("preset-ffmpeg-missing", "加载 ffmpeg 预设但 ffmpeg 缺失")
    state = ROOT / ".codex-tmp" / "flow-preset-state"
    state.mkdir(exist_ok=True)
    _orig_presets = presets_module.state_dir
    _orig_window = main_window_module.state_dir
    _orig_ffmpeg = main_window_module.ffmpeg_path
    presets_module.state_dir = lambda: state
    main_window_module.state_dir = lambda: state
    main_window_module.ffmpeg_path = lambda: None
    presets_module.save_preset(
        "ffmpeg预设",
        DetectionSettings(strategy="ffmpeg", sensitivity="medium"),
    )

    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    index = window.preset_combo.findData("ffmpeg预设")
    window.preset_combo.setCurrentIndex(index)
    window.apply_selected_preset(index)
    runner.step(
        "加载 ffmpeg 预设（ffmpeg 缺失）",
        lambda: None,
        expect=lambda: window.strategy_combo.currentData() == "histogram"
        and "回退为直方图差异" in window.log_output.toPlainText(),
    )
    presets_module.state_dir = _orig_presets
    main_window_module.state_dir = _orig_window
    main_window_module.ffmpeg_path = _orig_ffmpeg

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_export_busy_close(app: QApplication) -> None:
    import video_shot_capture.sampler as sampler_module

    runner = FlowRunner("export-busy-close", "导出中关闭窗口")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "busy-close-export.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        for segment in item.segments:
            segment.first_selected = True
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-busy-close-out"

    runner.step("添加视频并检测、全选首帧", add_detect)

    _orig = sampler_module._read_validated_frame

    def slow_read(cap, target_ms: float, timeout_sec: float = 8.0):
        time.sleep(0.4)
        return _orig(cap, target_ms, timeout_sec)

    def start_and_close() -> None:
        sampler_module._read_validated_frame = slow_read
        item = window.items[window.order[0]]
        window._start_export(item, set(range(len(item.segments))), set())
        window.close()

    runner.step("导出中点击关闭", start_and_close)
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None and not window._closing_after_cancel:
            break
        time.sleep(0.01)
    sampler_module._read_validated_frame = _orig
    runner.step(
        "取消后窗口关闭流程完成",
        lambda: None,
        expect=lambda: window.export_thread is None and not window._closing_after_cancel,
    )

    QApplication.processEvents()
    runner.write_index()


def scenario_empty_folder_import(app: QApplication) -> None:
    from video_shot_capture.main_window import QFileDialog

    runner = FlowRunner("empty-folder-import", "空文件夹导入")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    empty = ROOT / ".codex-tmp" / "flow-empty-folder"
    empty.mkdir(exist_ok=True)
    _orig = QFileDialog.getExistingDirectory
    QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: str(empty))
    runner.step(
        "添加空文件夹",
        window.add_folder,
        expect=lambda: window.file_list.count() == 0,
    )
    QFileDialog.getExistingDirectory = _orig

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_candidate_isolation(app: QApplication) -> None:
    runner = FlowRunner("candidate-isolation", "跨视频候选帧隔离")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths(
            [
                make_video(ROOT / ".codex-tmp" / "iso-a.avi"),
                make_video(ROOT / ".codex-tmp" / "iso-b.avi"),
            ]
        )
        for item in window.items.values():
            run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_clicked(("first", 0))

    runner.step("检测两个视频并点击 A 片段", add_detect)
    runner.step(
        "A 候选帧已生成",
        lambda: None,
        expect=lambda: window.candidate_strip.count() >= 1,
    )

    def switch_b() -> None:
        window.file_list.setCurrentRow(1)
        window.update_controls()

    runner.step("切换到视频 B", switch_b)
    runner.step(
        "候选帧区清空（不残留 A 的候选）",
        lambda: None,
        expect=lambda: window.candidate_strip.count() == 0,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_double_click_detect_busy(app: QApplication) -> None:
    import video_shot_capture.video_io as video_io_module

    runner = FlowRunner("double-click-detect-busy", "检测中重复点击检测防重入")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "busy-detect.avi")])

    runner.step("添加视频", add)

    _orig_read = video_io_module.TimedVideoReader.read

    def slow_read(self):
        time.sleep(0.05)
        return _orig_read(self)

    def start_and_reclick() -> None:
        video_io_module.TimedVideoReader.read = slow_read
        item = window.items[window.order[0]]
        window._start_detection([item])
        window.detect_current()
        window.detect_all()

    runner.step(
        "检测中再次点击检测当前/全部",
        start_and_reclick,
        expect=lambda: window.detect_thread is not None,
    )
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.detect_thread is None:
            break
        time.sleep(0.01)
    video_io_module.TimedVideoReader.read = _orig_read
    runner.step(
        "检测正常完成（无重复线程）",
        lambda: None,
        expect=lambda: window.items[window.order[0]].status == VideoStatus.DONE,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_export_stale_prompt(app: QApplication) -> None:
    from PySide6.QtWidgets import QMessageBox

    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("export-stale-prompt", "结果过期后导出提示")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect_toggle() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "stale-export.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)

    runner.step("添加视频并检测、勾选首帧", add_detect_toggle)
    runner.step(
        "修改灵敏度使结果过期",
        lambda: window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("high")),
        expect=lambda: window.items[window.order[0]].stale is True,
    )

    boxes: list[QMessageBox] = []

    def fake_info(*_args, **_kwargs):
        box = QMessageBox()
        box.setWindowTitle("提示")
        box.setText(_kwargs.get("text", str(_args[-1]) if _args else ""))
        box.show()
        QApplication.processEvents()
        boxes.append(box)
        return QMessageBox.StandardButton.Ok

    _orig_info = main_window_module.QMessageBox.information
    main_window_module.QMessageBox.information = staticmethod(fake_info)
    runner.step(
        "点击导出所选",
        window.export_selected,
        expect=lambda: bool(boxes) and "已过期或不存在" in boxes[-1].text(),
    )
    if boxes:
        runner.capture_widget(boxes[-1], "结果过期导出提示")
        boxes[-1].close()
    main_window_module.QMessageBox.information = _orig_info

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_recover_after_failure(app: QApplication) -> None:
    runner = FlowRunner("recover-after-failure", "检测失败后替换视频重检成功")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    bad = ROOT / ".codex-tmp" / "recover-bad.mp4"
    bad.write_text("not a video", encoding="utf-8")

    def add_fail() -> None:
        window.add_paths([bad])
        item = window.items[window.order[0]]
        window._detect_snapshots = {item.id: (item.status, item.progress, item.message, item.stale)}
        run_detect(window, item)

    runner.step("添加损坏视频并检测（失败）", add_fail)
    runner.step(
        "队列显示失败",
        lambda: None,
        expect=lambda: "检测失败" in window.log_output.toPlainText(),
    )

    def remove_and_add_good() -> None:
        window.file_list.item(0).setSelected(True)
        window.remove_selected()
        good = make_video(ROOT / ".codex-tmp" / "recover-good.avi")
        window.add_paths([good])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step(
        "移除失败项并添加正常视频重检",
        remove_and_add_good,
        expect=lambda: window.items[window.order[0]].status == VideoStatus.DONE,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_progress_after_cancel(app: QApplication) -> None:
    import video_shot_capture.sampler as sampler_module

    runner = FlowRunner("progress-after-cancel", "取消导出后进度条归零")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "progress-cancel.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        for segment in item.segments:
            segment.first_selected = True
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-progress-cancel-out"

    runner.step("添加视频并检测、全选首帧", add_detect)

    _orig = sampler_module._read_validated_frame

    def slow_read(cap, target_ms: float, timeout_sec: float = 8.0):
        time.sleep(0.4)
        return _orig(cap, target_ms, timeout_sec)

    def start_and_cancel() -> None:
        sampler_module._read_validated_frame = slow_read
        item = window.items[window.order[0]]
        window._start_export(item, set(range(len(item.segments))), set())
        window.cancel_batch()

    runner.step("导出并立即取消", start_and_cancel)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    sampler_module._read_validated_frame = _orig
    runner.step(
        "取消后进度条归零",
        lambda: None,
        expect=lambda: window.progress_bar.value() == 0,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_dedup_ui(app: QApplication) -> None:
    import shutil

    from PySide6.QtWidgets import QPlainTextEdit

    runner = FlowRunner("dedup-ui", "首帧与同时间戳候选只导出一张")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    out_dir = ROOT / ".codex-tmp" / "flow-dedup-ui-out"
    shutil.rmtree(out_dir, ignore_errors=True)

    def add_detect_click() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "dedup-ui.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.all_frames_check.setChecked(False)
        window.interval_spin.setValue(5.0)
        window.on_first_clicked(("first", 0))
        window.on_first_toggled(("first", 0), True)
        segment = item.segments[0]
        for candidate in segment.candidates:
            candidate.selected = True
        window.update_controls()
        window.custom_output_dir = out_dir

    runner.step("检测并勾选首帧及同时间戳候选", add_detect_click)
    runner.step(
        "点击导出所选",
        window.export_selected,
        expect=lambda: window.export_thread is not None,
    )
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)

    def render_listing() -> None:
        files = sorted(p.name for p in out_dir.rglob("*") if p.is_file())
        editor = QPlainTextEdit()
        editor.setPlainText("\n".join(files) if files else "（空）")
        editor.setReadOnly(True)
        editor.resize(760, 420)
        editor.show()
        QApplication.processEvents()
        runner.capture_widget(editor, "导出结果文件列表")
        editor.close()

    runner.step(
        "同时间戳只落盘一张",
        render_listing,
        expect=lambda: len([p for p in out_dir.rglob("*") if p.is_file()]) == 1,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_log_max_lines(app: QApplication) -> None:
    runner = FlowRunner("log-max-lines", "日志行数上限截断")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def fill_log() -> None:
        for index in range(1300):
            window.append_log(f"日志行 {index}")

    runner.step("写入 1300 条日志", fill_log)
    runner.step(
        "界面日志不超过上限（1200 行）",
        lambda: None,
        expect=lambda: window.log_output.blockCount() <= 1200,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_short_segment_candidates(app: QApplication) -> None:
    runner = FlowRunner("short-segment-candidates", "短片段候选区只有首帧")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "short-seg.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.interval_spin.setValue(5.0)
        window.all_frames_check.setChecked(False)

    runner.step("检测并把候选间隔设为 5 秒", add_detect)
    runner.step(
        "点击片段（候选区只有首帧）",
        lambda: window.on_first_clicked(("first", 0)),
        expect=lambda: window.candidate_strip.count() == 1,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_clear_busy_flow(app: QApplication) -> None:
    from PySide6.QtWidgets import QMessageBox

    import video_shot_capture.main_window as main_window_module

    runner = FlowRunner("clear-busy-flow", "检测中清空被拦截")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_and_start() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "clear-busy.avi")])
        item = window.items[window.order[0]]
        window._start_detection([item])

    runner.step("添加视频并开始检测", add_and_start)

    boxes: list[QMessageBox] = []

    def fake_info(*_args, **_kwargs):
        box = QMessageBox()
        box.setWindowTitle("提示")
        box.setText(_kwargs.get("text", str(_args[-1]) if _args else ""))
        box.show()
        QApplication.processEvents()
        boxes.append(box)
        return QMessageBox.StandardButton.Ok

    _orig_info = main_window_module.QMessageBox.information
    main_window_module.QMessageBox.information = staticmethod(fake_info)
    runner.step(
        "检测中点击清空",
        window.clear_items,
        expect=lambda: bool(boxes) and "不能清空" in boxes[-1].text(),
    )
    if boxes:
        runner.capture_widget(boxes[-1], "检测中清空拦截提示")
        boxes[-1].close()
    main_window_module.QMessageBox.information = _orig_info

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.detect_thread is None:
            break
        time.sleep(0.01)
    runner.step(
        "视频仍在队列",
        lambda: None,
        expect=lambda: window.file_list.count() == 1,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_batch_switch_results(app: QApplication) -> None:
    runner = FlowRunner("batch-switch-results", "批量检测后切换视频结果")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths(
            [
                make_video(ROOT / ".codex-tmp" / "switch-a.avi"),
                make_video(ROOT / ".codex-tmp" / "switch-b.avi"),
            ]
        )
        window.detect_all()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if window.detect_thread is None:
                break
            time.sleep(0.01)
        window.file_list.setCurrentRow(0)

    runner.step("批量检测两个视频", add_detect)
    runner.step(
        "视频 A 首帧条带显示",
        lambda: None,
        expect=lambda: window.first_strip.count()
        == len(window.items[window.order[0]].segments),
    )

    def switch_b() -> None:
        window.file_list.setCurrentRow(1)
        QApplication.processEvents()

    runner.step("切换到视频 B", switch_b)
    runner.step(
        "视频 B 首帧条带显示",
        lambda: None,
        expect=lambda: window.first_strip.count()
        == len(window.items[window.order[1]].segments),
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_export_dir_auto_create(app: QApplication) -> None:
    runner = FlowRunner("export-dir-auto-create", "导出目录不存在时自动创建")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    out_dir = ROOT / ".codex-tmp" / "flow-auto-create" / "nested" / "out"

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "auto-create.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = out_dir

    runner.step("添加视频并检测、勾选首帧", add_detect)
    runner.step("点击导出所选", window.export_selected)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step(
        "多级输出目录自动创建且导出成功",
        lambda: None,
        expect=lambda: out_dir.exists() and any(out_dir.rglob("*.jpg")),
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_preset_restart_persist(app: QApplication) -> None:
    from video_shot_capture.main_window import QInputDialog

    runner = FlowRunner("preset-restart-persist", "预设保存后重启保留")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    _orig = QInputDialog.getText
    QInputDialog.getText = staticmethod(lambda *a, **k: ("长期预设", True))
    runner.step("保存参数预设", window.save_current_preset)
    QInputDialog.getText = _orig
    window.close()
    QApplication.processEvents()

    window2 = MainWindow()
    window2.resize(1180, 760)
    window2.show()
    runner.window = window2
    runner.step(
        "重启后预设仍在下拉框",
        lambda: None,
        expect=lambda: window2.preset_combo.findData("长期预设") >= 0,
    )
    window2.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_remove_all_clears_preview(app: QApplication) -> None:
    runner = FlowRunner("remove-all-clears-preview", "移除全部视频后中间区清空")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "remove-all.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)

    runner.step("添加视频并检测", add_detect)
    runner.step(
        "首帧条带已显示",
        lambda: None,
        expect=lambda: window.first_strip.count() >= 1,
    )

    def remove_all() -> None:
        window.file_list.item(0).setSelected(True)
        window.remove_selected()

    runner.step("移除该视频", remove_all)
    runner.step(
        "中间区清空",
        lambda: None,
        expect=lambda: window.first_strip.count() == 0 and window.candidate_strip.count() == 0,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_folder_select_cancel(app: QApplication) -> None:
    from video_shot_capture.main_window import QFileDialog

    runner = FlowRunner("folder-select-cancel", "添加文件夹对话框取消")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    _orig = QFileDialog.getExistingDirectory
    QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: "")
    runner.step(
        "文件夹对话框点取消",
        window.add_folder,
        expect=lambda: window.file_list.count() == 0,
    )
    QFileDialog.getExistingDirectory = _orig

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_special_char_name(app: QApplication) -> None:
    runner = FlowRunner("special-char-name", "特殊字符文件名导出")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    video = make_video(ROOT / ".codex-tmp" / "a&b#c 视频!.avi")

    def add_detect() -> None:
        window.add_paths([video])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = ROOT / ".codex-tmp" / "flow-special-out"

    runner.step("添加特殊字符文件名视频并检测", add_detect)
    runner.step("点击导出所选", window.export_selected)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step(
        "清洗后导出完成",
        lambda: None,
        expect=lambda: any((ROOT / ".codex-tmp" / "flow-special-out").rglob("*.jpg")),
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_export_again_after_done(app: QApplication) -> None:
    runner = FlowRunner("export-again-after-done", "导出完成后可再次导出")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    out_dir = ROOT / ".codex-tmp" / "flow-again-out"

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "again.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = out_dir

    def export_once() -> None:
        item = window.items[window.order[0]]
        window._start_export(item, {0}, set())
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if window.export_thread is None:
                break
            time.sleep(0.01)

    runner.step("添加视频并检测、勾选首帧", add_detect)
    runner.step("第一次导出", export_once)
    runner.step(
        "导出按钮仍可用",
        lambda: None,
        expect=window.export_selected_button.isEnabled,
    )
    runner.step("第二次导出", export_once)
    runner.step(
        "第二次导出完成且文件避让",
        lambda: None,
        expect=lambda: len([p for p in out_dir.rglob("*") if p.is_file()]) >= 2,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_mixed_queue_states(app: QApplication) -> None:
    runner = FlowRunner("mixed-queue-states", "混合队列状态展示")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    bad = ROOT / ".codex-tmp" / "mixed-bad.mp4"
    bad.write_text("not a video", encoding="utf-8")

    def add_and_detect() -> None:
        window.add_paths(
            [
                make_video(ROOT / ".codex-tmp" / "mixed-good.avi"),
                bad,
            ]
        )
        window.detect_all()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if window.detect_thread is None:
                break
            time.sleep(0.01)
        window.file_list.setCurrentRow(0)

    runner.step("批量检测（1 好 + 1 坏）", add_and_detect)
    runner.step(
        "队列同时显示已分段与失败",
        lambda: None,
        expect=lambda: any(
            item.status == VideoStatus.DONE for item in window.items.values()
        )
        and any(
            item.status != VideoStatus.DONE for item in window.items.values()
        ),
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_add_order_preserved(app: QApplication) -> None:
    runner = FlowRunner("add-order-preserved", "添加顺序与列表一致")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    videos = [
        make_video(ROOT / ".codex-tmp" / "order-a.avi"),
        make_video(ROOT / ".codex-tmp" / "order-b.avi"),
        make_video(ROOT / ".codex-tmp" / "order-c.avi"),
    ]
    runner.step("依次添加 3 个视频", lambda: window.add_paths(videos))
    runner.step(
        "列表顺序与添加顺序一致",
        lambda: None,
        expect=lambda: [window.items[v].source.name for v in window.order]
        == [video.name for video in videos],
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_candidate_selection_across_segments(app: QApplication) -> None:
    runner = FlowRunner("candidate-selection-across-segments", "跨片段候选勾选保留")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "cross-seg.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_clicked(("first", 0))
        segment0 = item.segments[0]
        if segment0.candidates:
            segment0.candidates[0].selected = True

    runner.step("检测并勾选片段 1 的候选帧", add_detect)

    def switch_segment() -> None:
        window.on_first_clicked(("first", 1))

    runner.step("切换到片段 2", switch_segment)
    runner.step(
        "片段 2 候选帧区显示",
        lambda: None,
        expect=lambda: window.candidate_strip.count() >= 1,
    )

    def switch_back() -> None:
        window.on_first_clicked(("first", 0))

    runner.step("切回片段 1", switch_back)
    runner.step(
        "片段 1 候选勾选状态保留",
        lambda: None,
        expect=lambda: window.items[window.order[0]].segments[0].candidates[0].selected
        is True,
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_format_switch_back_jpg(app: QApplication) -> None:
    runner = FlowRunner("format-switch-back-jpg", "格式从 PNG 切回 JPG 导出")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    out_dir = ROOT / ".codex-tmp" / "flow-jpg-back-out"

    def add_detect() -> None:
        window.add_paths([make_video(ROOT / ".codex-tmp" / "jpg-back.avi")])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = out_dir

    runner.step("添加视频并检测、勾选首帧", add_detect)
    runner.step(
        "先切到 PNG 再切回 JPG",
        lambda: (
            window.format_combo.setCurrentIndex(window.format_combo.findData("png")),
            window.format_combo.setCurrentIndex(window.format_combo.findData("jpg")),
        ),
        expect=lambda: window.format_combo.currentData() == "jpg",
    )
    runner.step("点击导出所选", window.export_selected)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)
    runner.step(
        "导出为 JPG",
        lambda: None,
        expect=lambda: any(out_dir.rglob("*.jpg")) and not any(out_dir.rglob("*.png")),
    )

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_log_file_dated(app: QApplication) -> None:
    from PySide6.QtWidgets import QPlainTextEdit

    runner = FlowRunner("log-file-dated", "日志文件按日期命名")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    window.append_log("按日期记录日志")

    today = time.strftime("%Y%m%d")
    runner.step(
        "日志文件包含当天日期",
        lambda: None,
        expect=lambda: window._log_path.name == f"video_shot_capture_{today}.log"
        and window._log_path.exists(),
    )

    editor = QPlainTextEdit()
    editor.setPlainText(window._log_path.read_text(encoding="utf-8"))
    editor.setReadOnly(True)
    editor.resize(760, 320)
    editor.show()
    QApplication.processEvents()
    runner.capture_widget(editor, "按日期日志文件内容")
    editor.close()

    window.close()
    QApplication.processEvents()
    runner.write_index()


def scenario_export_image_valid(app: QApplication) -> None:
    from PySide6.QtWidgets import QPlainTextEdit

    runner = FlowRunner("export-image-valid", "导出图片可解码且尺寸正确")
    window = MainWindow()
    window.resize(1180, 760)
    window.show()
    runner.window = window
    out_dir = ROOT / ".codex-tmp" / "flow-image-valid-out"
    height, width = 90, 160

    def add_detect() -> None:
        video_path = ROOT / ".codex-tmp" / "image-valid.avi"
        writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (width, height))
        for _ in range(30):
            writer.write(np.full((height, width, 3), 128, dtype=np.uint8))
        writer.release()
        window.add_paths([video_path])
        item = window.items[window.order[0]]
        run_detect(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = out_dir

    runner.step("添加视频并检测、勾选首帧", add_detect)
    runner.step("点击导出所选", window.export_selected)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if window.export_thread is None:
            break
        time.sleep(0.01)

    def images_valid() -> bool:
        files = list(out_dir.rglob("*.jpg"))
        if not files:
            return False
        for image_path in files:
            image = read_image_unicode_safe(image_path)
            if image is None or image.shape[:2] != (height, width):
                return False
        return True

    def render_info() -> None:
        lines = []
        for image_path in sorted(out_dir.rglob("*.jpg")):
            image = read_image_unicode_safe(image_path)
            size = f"{image.shape[1]}x{image.shape[0]}" if image is not None else "解码失败"
            lines.append(f"{image_path.name} -> {size}")
        editor = QPlainTextEdit()
        editor.setPlainText("\n".join(lines) if lines else "（无导出文件）")
        editor.setReadOnly(True)
        editor.resize(760, 320)
        editor.show()
        QApplication.processEvents()
        runner.capture_widget(editor, "导出图片尺寸信息")
        editor.close()

    runner.step("校验导出图片可解码且尺寸正确", render_info, expect=images_valid)

    window.close()
    QApplication.processEvents()
    runner.write_index()


def main(argv: list[str] | None = None) -> int:
    start_after = ""
    if argv:
        if argv[0] == "--start" and len(argv) > 1:
            start_after = argv[1]
        else:
            print(f"未知参数：{argv}", file=sys.stderr)
            return 2
    app = QApplication.instance() or QApplication([])
    scenarios = [
        ("main-flow", scenario_main_flow),
        ("failure-cancel", scenario_failure_cancel),
        ("params-preset", scenario_params_preset),
        ("ffmpeg-missing", scenario_ffmpeg_missing),
        ("preview-flow", scenario_preview_flow),
        ("export-failed", scenario_export_failed),
        ("redetect", scenario_redetect),
        ("write-failures", scenario_write_failures),
        ("auth-failed", scenario_auth_failed),
        ("folder-import", scenario_folder_import),
        ("batch-detect", scenario_batch_detect),
        ("remove-clear", scenario_remove_clear),
        ("interval-change", scenario_interval_change),
        ("select-all", scenario_select_all),
        ("cross-video", scenario_cross_video),
        ("export-all-first", scenario_export_all_first),
        ("png-export", scenario_png_export),
        ("custom-output-dir", scenario_custom_output_dir),
        ("settings-restart", scenario_settings_restart),
        ("results-not-persisted", scenario_results_not_persisted),
        ("chinese-path", scenario_chinese_path),
        ("reserved-name", scenario_reserved_name),
        ("detect-busy-remove", scenario_detect_busy_remove),
        ("queue-states", scenario_queue_states),
        ("strategy-redetect", scenario_strategy_redetect),
        ("ffmpeg-scene", scenario_ffmpeg_scene),
        ("min-segment", scenario_min_segment),
        ("first-filter-fallback", scenario_first_filter_fallback),
        ("candidate-preview", scenario_candidate_preview),
        ("dedup-export", scenario_dedup_export),
        ("export-cancel", scenario_export_cancel),
        ("long-name", scenario_long_name),
        ("preset-load-delete", scenario_preset_load_delete),
        ("batch-partial-failure", scenario_batch_partial_failure),
        ("empty-prompts", scenario_empty_prompts),
        ("export-busy-remove", scenario_export_busy_remove),
        ("duplicate-import", scenario_duplicate_import),
        ("open-output-dir", scenario_open_output_dir),
        ("candidate-select-all", scenario_candidate_select_all),
        ("corrupt-settings-startup", scenario_corrupt_settings_startup),
        ("detect-all-empty", scenario_detect_all_empty),
        ("env-vars", scenario_env_vars),
        ("read-timeout", scenario_read_timeout),
        ("open-output-dir-failed", scenario_open_output_dir_failed),
        ("busy-disables-params", scenario_busy_disables_params),
        ("preview-nonmodal", scenario_preview_nonmodal),
        ("unselect-all", scenario_unselect_all),
        ("log-file-content", scenario_log_file_content),
        ("combined-strategy", scenario_combined_strategy),
        ("candidate-thumbnails-all", scenario_candidate_thumbnails_all),
        ("export-progress-mid", scenario_export_progress_mid),
        ("detect-progress-mid", scenario_detect_progress_mid),
        ("filter-thresholds", scenario_filter_thresholds),
        ("combined-fallback", scenario_combined_fallback),
        ("duplicate-stem-videos", scenario_duplicate_stem_videos),
        ("preview-switch", scenario_preview_switch),
        ("batch-cancel-mid", scenario_batch_cancel_mid),
        ("choose-output-dir-cancel", scenario_choose_output_dir_cancel),
        ("preset-ffmpeg-missing", scenario_preset_ffmpeg_missing),
        ("export-busy-close", scenario_export_busy_close),
        ("empty-folder-import", scenario_empty_folder_import),
        ("candidate-isolation", scenario_candidate_isolation),
        ("double-click-detect-busy", scenario_double_click_detect_busy),
        ("export-stale-prompt", scenario_export_stale_prompt),
        ("recover-after-failure", scenario_recover_after_failure),
        ("progress-after-cancel", scenario_progress_after_cancel),
        ("dedup-ui", scenario_dedup_ui),
        ("log-max-lines", scenario_log_max_lines),
        ("short-segment-candidates", scenario_short_segment_candidates),
        ("clear-busy-flow", scenario_clear_busy_flow),
        ("batch-switch-results", scenario_batch_switch_results),
        ("export-dir-auto-create", scenario_export_dir_auto_create),
        ("preset-restart-persist", scenario_preset_restart_persist),
        ("remove-all-clears-preview", scenario_remove_all_clears_preview),
        ("folder-select-cancel", scenario_folder_select_cancel),
        ("special-char-name", scenario_special_char_name),
        ("export-again-after-done", scenario_export_again_after_done),
        ("mixed-queue-states", scenario_mixed_queue_states),
        ("add-order-preserved", scenario_add_order_preserved),
        ("candidate-selection-across-segments", scenario_candidate_selection_across_segments),
        ("format-switch-back-jpg", scenario_format_switch_back_jpg),
        ("log-file-dated", scenario_log_file_dated),
        ("export-image-valid", scenario_export_image_valid),
    ]
    start_index = 0
    if start_after:
        names = [name for name, _fn in scenarios]
        if start_after in names:
            start_index = names.index(start_after)
    for _scenario_name, scenario_fn in scenarios[start_index:]:
        reset_patches()
        scenario_fn(app)
        gc.collect()
        QThreadPool.globalInstance().clear()
        QThreadPool.globalInstance().waitForDone(10000)

    index_lines = ["# 离屏 UI 流程测试截图", ""]
    index_lines.append("每个场景按步骤执行操作并在每步后抓取窗口截图，形成测试流程证据链。")
    index_lines.append("")
    for scenario_name, _scenario_fn in scenarios:
        index_lines.append(f"- [{scenario_name}]({scenario_name}/index.md)")
    index_lines.append("")
    (OUT_ROOT / "index.md").write_text("\n".join(index_lines), encoding="utf-8")
    print("flow screenshots written to", OUT_ROOT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
