"""离屏 UI 流程测试 + 逐步截图证据链。

每个场景按步骤执行操作，每步后抓取主窗口截图并记录步骤说明，
输出到 docs/screenshots/flow/<scenario>/NN-<step>.png，并生成 index.md。

用法：
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/ui_flow_capture.py
"""

from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from video_shot_capture.main_window import MainWindow
from video_shot_capture.models import DetectionSettings
from video_shot_capture.workers import DetectWorker

ROOT = Path(__file__).resolve().parent.parent
OUT_ROOT = ROOT / "docs" / "screenshots" / "flow"


def make_video(path: Path, scenes: list[np.ndarray] | None = None) -> Path:
    fps, width, height = 10, 320, 180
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


class FlowRunner:
    def __init__(self, name: str, title: str) -> None:
        self.name = name
        self.title = title
        self.out_dir = OUT_ROOT / name
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.steps: list[dict[str, str]] = []
        self.window: MainWindow | None = None

    def step(self, caption: str, action) -> None:
        action()
        QApplication.processEvents()
        index = len(self.steps) + 1
        filename = f"{index:02d}-{''.join(ch if ch.isalnum() else '-' for ch in caption)[:40]}.png"
        assert self.window is not None
        self.window.grab().save(str(self.out_dir / filename))
        self.steps.append({"step": index, "caption": caption, "image": filename})
        print(f"[{self.name}] {index:02d} {caption} -> {filename}")

    def write_index(self) -> None:
        lines = [f"# 流程截图：{self.title}", ""]
        lines.append(f"场景：`{self.name}`，共 {len(self.steps)} 步。")
        lines.append("")
        lines.append("| 步骤 | 说明 | 截图 |")
        lines.append("| --- | --- | --- |")
        for step in self.steps:
            lines.append(
                f"| {step['step']} | {step['caption']} | "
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


def main() -> int:
    app = QApplication.instance() or QApplication([])
    scenario_main_flow(app)
    scenario_failure_cancel(app)
    scenario_params_preset(app)
    scenario_ffmpeg_missing(app)

    index_lines = ["# 离屏 UI 流程测试截图", ""]
    index_lines.append("每个场景按步骤执行操作并在每步后抓取窗口截图，形成测试流程证据链。")
    index_lines.append("")
    for scenario in ("main-flow", "failure-cancel", "params-preset", "ffmpeg-missing"):
        index_lines.append(f"- [{scenario}]({scenario}/index.md)")
    index_lines.append("")
    (OUT_ROOT / "index.md").write_text("\n".join(index_lines), encoding="utf-8")
    print("flow screenshots written to", OUT_ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
