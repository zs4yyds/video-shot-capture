from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt, QThreadPool
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from video_shot_capture import video_io
from video_shot_capture.exporter import export_frames
from video_shot_capture.main_window import MainWindow, PreviewDialog
from video_shot_capture.models import (
    CandidateFrame,
    DetectionSettings,
    DetectionStrategy,
    Segment,
    VideoItem,
    VideoStatus,
)
from video_shot_capture.widgets import ThumbnailCard, ThumbnailStrip
from video_shot_capture.workers import DetectWorker, ExportWorker


@pytest.fixture(autouse=True)
def _isolate_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "tool_state"
    monkeypatch.setattr("video_shot_capture.main_window.state_dir", lambda: state)
    monkeypatch.setattr("video_shot_capture.presets.state_dir", lambda: state)
    monkeypatch.setattr("video_shot_capture.paths.state_dir", lambda: state)


def _make_test_video(path: Path) -> Path:
    fps = 10
    width, height = 320, 180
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


def _run_detect_through_window(window: MainWindow, item: VideoItem) -> None:
    worker = DetectWorker([item], DetectionSettings(strategy="histogram", sensitivity="low"), None)
    worker.progress.connect(window.on_detect_progress)
    worker.video_started.connect(window.on_video_started)
    worker.video_detected.connect(window.on_video_detected)
    worker.video_failed.connect(window.on_video_failed)
    worker.run()


def test_ui_detection_strips_and_export(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    video_path = _make_test_video(tmp_path / "sample.avi")
    window = MainWindow()
    try:
        item = window._add_video_path(video_path)
        assert item is not None

        settings = DetectionSettings(strategy="histogram", sensitivity="low")
        _run_detect_through_window(window, item)

        assert item.status.value == "done"
        assert len(item.segments) >= 2
        window.file_list.setCurrentRow(0)
        app.processEvents()
        assert window.first_strip.count() == len(item.segments)

        window.on_first_clicked(("first", 0))
        app.processEvents()
        assert window.candidate_strip.count() >= 1

        segment = item.segments[0]
        segment.first_selected = True
        segment.candidates[0].selected = True
        output_dir = tmp_path / "out"
        ok, failed = export_frames(
            item.source,
            item.segments,
            settings,
            output_dir,
            {0},
            {(0, segment.candidates[0].timestamp)},
        )
        assert ok == 1
        assert failed == 0
        assert list(output_dir.rglob("*.jpg"))
    finally:
        window.close()
        app.processEvents()


def test_export_worker_failure_still_finishes(tmp_path: Path) -> None:
    QApplication.instance() or QApplication([])
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    video = VideoItem(source=tmp_path / "missing.avi")
    worker = ExportWorker(video.source, [], DetectionSettings(), blocker, set(), set())
    counts = {"finished": 0, "failed": 0}
    worker.finished.connect(lambda *_: counts.__setitem__("finished", counts["finished"] + 1))
    worker.failed.connect(lambda *_: counts.__setitem__("failed", counts["failed"] + 1))

    worker.run()

    assert counts["failed"] == 1
    assert counts["finished"] == 1


def test_strip_select_all(tmp_path: Path) -> None:
    QApplication.instance() or QApplication([])
    video_path = _make_test_video(tmp_path / "sample.avi")
    strip = ThumbnailStrip("片段首帧")
    card_a = ThumbnailCard(("first", 0), "片段 1", "0.0-1.0s", video_path, 0.0)
    card_b = ThumbnailCard(("first", 1), "片段 2", "1.0-2.0s", video_path, 1.0)
    strip.add_card(card_a)
    strip.add_card(card_b)

    strip.select_all_check.setChecked(True)

    assert card_a.checkbox.isChecked()
    assert card_b.checkbox.isChecked()


def test_strip_zoom_resizes_cards_and_ctrl_wheel(tmp_path: Path) -> None:
    QApplication.instance() or QApplication([])
    video_path = _make_test_video(tmp_path / "sample.avi")
    strip = ThumbnailStrip("片段首帧")
    card = ThumbnailCard(("first", 0), "片段 1", "0.0-1.0s", video_path, 0.0)
    strip.add_card(card)
    base_width = card.width()

    strip.set_zoom(1.5)

    assert card.width() > base_width
    assert card.image_label.width() > 150

    event = QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPoint(0, 120),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.ControlModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    strip.wheelEvent(event)
    assert strip._zoom > 1.5


def test_remove_and_clear(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        first = _make_test_video(tmp_path / "a.avi")
        second = _make_test_video(tmp_path / "b.avi")
        window._add_video_path(first)
        window._add_video_path(second)
        assert window.file_list.count() == 2

        window.file_list.item(0).setSelected(True)
        window.file_list.item(1).setSelected(True)
        window.remove_selected()
        assert window.file_list.count() == 0
        assert len(window.order) == 0

        window._add_video_path(first)
        window._add_video_path(second)
        window.clear_items()
        assert window.file_list.count() == 0
        assert len(window.items) == 0
    finally:
        window.close()
        app.processEvents()


def test_export_finished_updates_ui_from_worker_thread(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = _make_test_video(tmp_path / "sample.avi")
        item = window._add_video_path(video_path)
        _run_detect_through_window(window, item)
        item.segments[0].first_selected = True
        window.file_list.setCurrentRow(0)
        window.custom_output_dir = tmp_path / "out"
        window._start_export(item, {0}, set())

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            app.processEvents()
            if window.export_thread is None:
                break
            time.sleep(0.01)

        assert "导出完成" in window.status_label.text()
    finally:
        window.close()
        app.processEvents()


def test_thumbnail_scheduled_after_generation_assigned(tmp_path: Path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    video_path = _make_test_video(tmp_path / "sample.avi")
    tasks: list = []
    monkeypatch.setattr(QThreadPool, "start", lambda _pool, task: tasks.append(task))
    strip = ThumbnailStrip("片段首帧")
    strip.clear()
    card = ThumbnailCard(("first", 0), "片段 1", "0.0-1.0s", video_path, 0.0)

    strip.add_card(card)

    assert tasks
    assert tasks[-1].generation == card.generation == strip._generation


def test_sensitivity_level_syncs_spin_and_settings(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("histogram"))
        window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("high"))
        assert window.sensitivity_value_spin.value() == pytest.approx(0.50)
        window._sync_settings_from_controls()
        assert window.settings.sensitivity_value == pytest.approx(0.50)

        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("edge"))
        window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("low"))
        assert window.sensitivity_value_spin.value() == pytest.approx(12.0)
        window._sync_settings_from_controls()
        assert window.settings.sensitivity_value == pytest.approx(12.0)
    finally:
        window.close()
        app.processEvents()


def test_custom_sensitivity_restored_and_switches(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        # 自定义值启动恢复：settings 存 24.0（edge/medium 默认 22.0）
        window.settings = DetectionSettings(
            strategy="edge",
            sensitivity="medium",
            sensitivity_value=24.0,
        )
        window._apply_settings_to_controls()
        assert window.sensitivity_value_spin.value() == pytest.approx(24.0)
        window._sync_settings_from_controls()
        assert window.settings.sensitivity_value == pytest.approx(24.0)

        # 自定义后切档位：数值框与 settings 同步为高阈值
        window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("high"))
        assert window.sensitivity_value_spin.value() == pytest.approx(36.0)
        assert window.settings.sensitivity_value == pytest.approx(36.0)

        # 自定义后切策略：按当前档位重置为新策略阈值，不跨策略沿用旧值
        window.sensitivity_value_spin.setValue(0.42)  # edge 下会吸附到 low
        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("histogram"))
        assert window.sensitivity_value_spin.value() == pytest.approx(0.25)
        assert window.settings.sensitivity_value == pytest.approx(0.25)
    finally:
        window.close()
        app.processEvents()


def test_export_button_refreshes_after_toggle(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = _make_test_video(tmp_path / "sample.avi")
        item = window._add_video_path(video_path)
        assert item is not None
        item.status = VideoStatus.DONE
        item.segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
        window.file_list.setCurrentRow(0)
        window.update_controls()

        assert not window.export_selected_button.isEnabled()
        window.on_first_toggled(("first", 0), True)
        assert window.export_selected_button.isEnabled()
        window.on_first_toggled(("first", 0), False)
        assert not window.export_selected_button.isEnabled()

        item.segments[0].candidates = [CandidateFrame(segment_index=0, timestamp=0.5)]
        window.on_candidate_toggled(("candidate", 0, 0.5), True)
        assert window.export_selected_button.isEnabled()
    finally:
        window.close()
        app.processEvents()


def test_warning_bridge_reaches_log(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_io.emit_warning("测试警告")
        app.processEvents()
        assert "测试警告" in window.log_output.toPlainText()
    finally:
        window.close()
        app.processEvents()


def test_param_change_disables_export(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = _make_test_video(tmp_path / "sample.avi")
        item = window._add_video_path(video_path)
        assert item is not None
        item.status = VideoStatus.DONE
        item.segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        assert window.export_selected_button.isEnabled()

        window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("high"))

        assert item.stale is True
        assert not window.export_selected_button.isEnabled()
    finally:
        window.close()
        app.processEvents()


def test_ffmpeg_missing_disables_strategy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("video_shot_capture.main_window.ffmpeg_path", lambda: None)
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        index = window.strategy_combo.findData(DetectionStrategy.FFMPEG.value)
        assert index >= 0
        assert not window.strategy_combo.model().item(index).isEnabled()
        assert "未找到随包 ffmpeg" in window.ffmpeg_warning.text()
        assert not window.ffmpeg_warning.isHidden()
    finally:
        window.close()
        app.processEvents()


def test_batch_detect_one_failure_continues(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        good_path = _make_test_video(tmp_path / "good.avi")
        good = window._add_video_path(good_path)
        bad = window._add_video_path(tmp_path / "missing.avi")
        assert good is not None
        assert bad is not None
        window._detect_snapshots = {
            bad.id: (bad.status, bad.progress, bad.message, bad.stale),
        }
        worker = DetectWorker([good, bad], DetectionSettings(strategy="histogram", sensitivity="low"), None)
        worker.progress.connect(window.on_detect_progress)
        worker.video_started.connect(window.on_video_started)
        worker.video_detected.connect(window.on_video_detected)
        worker.video_failed.connect(window.on_video_failed)
        worker.run()

        assert good.status == VideoStatus.DONE
        assert len(good.segments) >= 1
        assert bad.status == VideoStatus.FAILED
        assert "检测失败" in bad.message
    finally:
        window.close()
        app.processEvents()


def test_candidate_interval_regenerates(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = tmp_path / "long-segment.avi"
        writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
        for _ in range(50):
            writer.write(np.full((90, 160, 3), 128, dtype=np.uint8))
        for _ in range(50):
            writer.write(np.full((90, 160, 3), 0, dtype=np.uint8))
        writer.release()
        item = window._add_video_path(video_path)
        assert item is not None
        _run_detect_through_window(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_clicked(("first", 0))
        window.all_frames_check.setChecked(False)
        old_timestamps = [c.timestamp for c in item.segments[0].candidates]

        window.interval_spin.setValue(3.0)

        new_timestamps = [c.timestamp for c in item.segments[0].candidates]
        assert new_timestamps != old_timestamps
        first = item.segments[0].first_timestamp or item.segments[0].start
        assert new_timestamps[0] == pytest.approx(first)
        assert len(new_timestamps) >= 2
        assert window.candidate_strip.count() == len(new_timestamps)
    finally:
        window.close()
        app.processEvents()


def test_first_filter_fallback_logged(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = _make_test_video(tmp_path / "sample.avi")
        item = window._add_video_path(video_path)
        assert item is not None
        window.on_detect_progress(item.id, 50, "片段 1 未找到合格首帧，回退到片段起点")

        log_text = window.log_output.toPlainText()
        assert "回退" in log_text
        assert item.name in log_text
    finally:
        window.close()
        app.processEvents()


def test_redetect_restores_export(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = _make_test_video(tmp_path / "sample.avi")
        item = window._add_video_path(video_path)
        assert item is not None
        item.status = VideoStatus.DONE
        item.segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("high"))
        assert item.stale is True
        assert not window.export_selected_button.isEnabled()

        _run_detect_through_window(window, item)
        window.on_first_toggled(("first", 0), True)

        assert item.stale is False
        assert window.export_selected_button.isEnabled()
    finally:
        window.close()
        app.processEvents()


def test_cross_video_selection_preserved(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        first = window._add_video_path(_make_test_video(tmp_path / "a.avi"))
        second = window._add_video_path(_make_test_video(tmp_path / "b.avi"))
        assert first is not None and second is not None
        for item in (first, second):
            item.status = VideoStatus.DONE
            item.segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
        first.segments[0].first_selected = True
        second.segments[0].first_selected = False

        window.file_list.setCurrentRow(0)
        window.update_controls()
        assert window.export_selected_button.isEnabled()

        window.file_list.setCurrentRow(1)
        window.update_controls()
        assert not window.export_selected_button.isEnabled()

        window.file_list.setCurrentRow(0)
        window.update_controls()
        assert first.segments[0].first_selected is True
        assert window.export_selected_button.isEnabled()
    finally:
        window.close()
        app.processEvents()


def test_first_filter_real_fallback(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = tmp_path / "black.avi"
        writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
        for _ in range(20):
            writer.write(np.zeros((90, 160, 3), dtype=np.uint8))
        writer.release()
        item = window._add_video_path(video_path)
        assert item is not None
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

        assert item.status == VideoStatus.DONE
        assert "回退到" in window.log_output.toPlainText()
    finally:
        window.close()
        app.processEvents()


def test_worker_reports_crashed_child(tmp_path: Path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = _make_test_video(tmp_path / "crash.avi")
        item = window._add_video_path(video_path)
        assert item is not None

        def _crash(*_args):
            raise SystemExit(3)

        monkeypatch.setattr("video_shot_capture.workers._detect_one_process", _crash)
        worker = DetectWorker([item], DetectionSettings(strategy="histogram", sensitivity="low"), None)
        worker.progress.connect(window.on_detect_progress)
        worker.video_started.connect(window.on_video_started)
        worker.video_detected.connect(window.on_video_detected)
        worker.video_failed.connect(window.on_video_failed)

        worker.run()

        assert item.status == VideoStatus.FAILED
        assert "异常退出" in item.message
    finally:
        window.close()
        app.processEvents()


def test_preview_dialog_loads_frame(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    video_path = _make_test_video(tmp_path / "preview.avi")
    card_a = ThumbnailCard(("first", 0), "片段 1", "0.0-1.0s", video_path, 0.0)
    card_b = ThumbnailCard(("first", 1), "片段 2", "1.0-2.0s", video_path, 1.0)
    dialog = PreviewDialog(video_path, [card_a, card_b], "预览")
    dialog.show()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            app.processEvents()
            if (
                len(dialog.panels) == 2
                and dialog.panels[0].image_label.pixmap() is not None
                and dialog.panels[1].image_label.pixmap() is not None
            ):
                break
            time.sleep(0.01)
        assert len(dialog.panels) == 2
        assert dialog.panels[0].image_label.pixmap() is not None

        # 真实鼠标点击图片切换勾选（事件不得冒泡导致双重切换）
        QTest.mouseClick(dialog.panels[0].image_label, Qt.MouseButton.LeftButton)
        assert card_a.checkbox.isChecked()
        QTest.mouseClick(dialog.panels[0].image_label, Qt.MouseButton.LeftButton)
        assert not card_a.checkbox.isChecked()

        # 弹窗复选框与列表卡片勾选状态互通
        dialog.panels[0].checkbox.setChecked(True)
        assert card_a.checkbox.isChecked()
        card_a.checkbox.setChecked(False)
        app.processEvents()
        assert not dialog.panels[0].checkbox.isChecked()

        # 全选按钮同步所有卡片
        dialog.select_all_check.setChecked(True)
        assert card_a.checkbox.isChecked()
        assert card_b.checkbox.isChecked()
        dialog.select_all_check.setChecked(False)
        assert not card_a.checkbox.isChecked()
        assert not card_b.checkbox.isChecked()
    finally:
        dialog.close()
        app.processEvents()


def test_add_paths_dedup(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = _make_test_video(tmp_path / "dup.avi")
        window.add_paths([video_path, video_path])

        assert window.file_list.count() == 1
        assert "已添加 1 个视频" in window.log_output.toPlainText()
    finally:
        window.close()
        app.processEvents()


def test_export_failure_logged(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.on_export_finished(2, 1)
        assert "导出失败：成功 2 张，失败 1 张" in window.log_output.toPlainText()
    finally:
        window.close()
        app.processEvents()


def test_detection_cancel_restores_snapshot(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        window._detect_snapshots = {
            item.id: (VideoStatus.WAITING, 0, "旧消息", False),
        }

        window.on_video_failed(item.id, "已取消")

        assert item.status == VideoStatus.WAITING
        assert item.message == "已取消"
        assert "已取消" in window.log_output.toPlainText()
        assert item.name in window.log_output.toPlainText()
    finally:
        window.close()
        app.processEvents()


def test_param_change_only_marks_current_video(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        first = window._add_video_path(_make_test_video(tmp_path / "a.avi"))
        second = window._add_video_path(_make_test_video(tmp_path / "b.avi"))
        assert first is not None and second is not None
        for item in (first, second):
            item.status = VideoStatus.DONE
            item.segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
        window.file_list.setCurrentRow(0)

        window.sensitivity_combo.setCurrentIndex(window.sensitivity_combo.findData("high"))

        assert first.stale is True
        assert second.stale is False
    finally:
        window.close()
        app.processEvents()


def test_log_file_written(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.append_log("测试日志内容")
        assert window._log_path.exists()
        assert "测试日志内容" in window._log_path.read_text(encoding="utf-8")
    finally:
        window.close()
        app.processEvents()


def test_thumbnail_real_load(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        _run_detect_through_window(window, item)
        window.file_list.setCurrentRow(0)
        app.processEvents()

        card = window.first_strip.cards_layout.itemAt(0).widget()
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            app.processEvents()
            if card.image_label.pixmap() is not None:
                break
            time.sleep(0.01)
        assert card.image_label.pixmap() is not None
    finally:
        window.close()
        app.processEvents()


def test_format_switch_exports_png(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        _run_detect_through_window(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)
        window.custom_output_dir = tmp_path / "out"
        window.format_combo.setCurrentIndex(window.format_combo.findData("png"))
        window.export_selected()

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            app.processEvents()
            if window.export_thread is None:
                break
            time.sleep(0.01)

        assert window.export_thread is None
        assert list((tmp_path / "out").rglob("*.png"))
        assert not list((tmp_path / "out").rglob("*.jpg"))
    finally:
        window.close()
        app.processEvents()


def test_export_busy_blocks_remove(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "video_shot_capture.main_window.QMessageBox.information",
        staticmethod(lambda *args, **kwargs: None),
    )
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        window.file_list.item(0).setSelected(True)
        window._export_video_id = item.id

        window.remove_selected()

        assert window.file_list.count() == 1
        assert item.id in window.items
    finally:
        window.close()
        app.processEvents()


def test_strategy_switch_redetect(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        _run_detect_through_window(window, item)
        window.file_list.setCurrentRow(0)
        window.on_first_toggled(("first", 0), True)

        window.strategy_combo.setCurrentIndex(window.strategy_combo.findData("edge"))
        assert item.stale is True
        assert not window.export_selected_button.isEnabled()

        worker = DetectWorker([item], window.settings, None)
        worker.progress.connect(window.on_detect_progress)
        worker.video_started.connect(window.on_video_started)
        worker.video_detected.connect(window.on_video_detected)
        worker.video_failed.connect(window.on_video_failed)
        worker.run()
        window.on_first_toggled(("first", 0), True)

        assert item.stale is False
        assert len(item.segments) >= 1
        assert window.export_selected_button.isEnabled()
    finally:
        window.close()
        app.processEvents()


def test_log_newline_sanitized(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.append_log("第一行\n第二行\r第三行")
        text = window.log_output.toPlainText()
        assert "第一行\\n第二行" in text
        assert "第二行\\r第三行" in text
    finally:
        window.close()
        app.processEvents()


def test_settings_save_failure_notice(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("video_shot_capture.main_window.save_settings", lambda settings: False)
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window._save_settings_with_notice()
        assert "设置保存失败" in window.log_output.toPlainText()
    finally:
        window.close()
        app.processEvents()


def test_log_write_failure_visible(tmp_path: Path, monkeypatch) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("x", encoding="utf-8")
    monkeypatch.setattr("video_shot_capture.main_window.state_dir", lambda: blocked)
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.append_log("测试")
        assert "日志文件写入失败" in window.log_output.toPlainText()
    finally:
        window.close()
        app.processEvents()


def test_detect_cancel_finish_state(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window._detect_cancelled = True
        window.progress_bar.setValue(60)

        window.on_detect_finished()

        assert window.progress_bar.value() == 0
        assert "检测已取消" in window.log_output.toPlainText()
        assert window.detect_thread is None
    finally:
        window.close()
        app.processEvents()


def test_preset_ui_crud(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "video_shot_capture.main_window.QInputDialog.getText",
        staticmethod(lambda *args, **kwargs: ("p1", True)),
    )
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.save_current_preset()
        index = window.preset_combo.findData("p1")
        assert index >= 0

        window.preset_combo.setCurrentIndex(index)
        window.apply_selected_preset(index)
        assert window.preset_combo.currentData() == "p1"

        window.delete_current_preset()
        assert window.preset_combo.findData("p1") == -1
    finally:
        window.close()
        app.processEvents()


def test_settings_ui_persistence_roundtrip(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    first_window = MainWindow()
    try:
        first_window.strategy_combo.setCurrentIndex(first_window.strategy_combo.findData("edge"))
        first_window.interval_spin.setValue(3.0)
    finally:
        first_window.close()
        app.processEvents()

    second_window = MainWindow()
    try:
        assert second_window.strategy_combo.currentData() == "edge"
        assert second_window.interval_spin.value() == pytest.approx(3.0)
    finally:
        second_window.close()
        app.processEvents()


def test_batch_progress_and_finish_state(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        first = window._add_video_path(_make_test_video(tmp_path / "a.avi"))
        second = window._add_video_path(_make_test_video(tmp_path / "b.avi"))
        assert first is not None and second is not None

        window.on_detect_progress(first.id, 50, "正在检测切换点：30/60 帧")
        assert "30/60" in window.status_label.text()
        assert window.progress_bar.value() == 50

        _run_detect_through_window(window, first)
        _run_detect_through_window(window, second)
        window.on_detect_finished()

        assert window.progress_bar.value() == 100
        assert "检测完成" in window.status_label.text()
        assert "检测任务结束" in window.log_output.toPlainText()
    finally:
        window.close()
        app.processEvents()


def test_batch_progress_uses_average_not_last_video(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        first = window._add_video_path(_make_test_video(tmp_path / "a.avi"))
        second = window._add_video_path(_make_test_video(tmp_path / "b.avi"))
        assert first is not None and second is not None
        window._detect_batch_ids = [first.id, second.id]
        window._detect_done_ids = set()

        window.on_detect_progress(first.id, 80, "视频A 处理中")
        window.on_detect_progress(second.id, 20, "视频B 处理中")
        assert window.progress_bar.value() == 50
        assert "整体 50%" in window.status_label.text()

        window.on_video_detected(first.id, [])
        assert window.progress_bar.value() == 60

        window.on_video_detected(second.id, [])
        assert window.progress_bar.value() == 100
    finally:
        window.close()
        app.processEvents()


def test_detect_busy_blocks_remove(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "video_shot_capture.main_window.QMessageBox.information",
        staticmethod(lambda *args, **kwargs: None),
    )
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        item.status = VideoStatus.DETECTING
        window.file_list.item(0).setSelected(True)

        window.remove_selected()

        assert window.file_list.count() == 1
        assert item.id in window.items
    finally:
        window.close()
        app.processEvents()


def test_real_click_card_generates_candidates(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        _run_detect_through_window(window, item)
        window.file_list.setCurrentRow(0)
        app.processEvents()

        card = window.first_strip.cards_layout.itemAt(0).widget()
        assert card is not None
        QTest.mouseClick(card, Qt.MouseButton.LeftButton)
        app.processEvents()

        assert window.selected_segment_index == 0
        assert window.candidate_strip.count() >= 1
    finally:
        window.close()
        app.processEvents()


def test_detect_thread_lifecycle(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        window.file_list.setCurrentRow(0)

        window._start_detection([item])
        assert window.detect_thread is not None

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            app.processEvents()
            if window.detect_thread is None:
                break
            time.sleep(0.01)

        assert window.detect_thread is None
        assert item.status == VideoStatus.DONE
        assert window.first_strip.count() == len(item.segments)
    finally:
        window.close()
        app.processEvents()


def test_batch_switch_results(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        first = window._add_video_path(_make_test_video(tmp_path / "a.avi"))
        second = window._add_video_path(_make_test_video(tmp_path / "b.avi"))
        assert first is not None and second is not None
        _run_detect_through_window(window, first)
        _run_detect_through_window(window, second)

        window.file_list.setCurrentRow(0)
        app.processEvents()
        assert window.first_strip.count() == len(first.segments)

        window.file_list.setCurrentRow(1)
        app.processEvents()
        assert window.first_strip.count() == len(second.segments)
    finally:
        window.close()
        app.processEvents()


def test_preset_survives_restart(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    first_window = MainWindow()
    try:
        from video_shot_capture.main_window import QInputDialog

        original = QInputDialog.getText
        QInputDialog.getText = staticmethod(lambda *a, **k: ("重启预设", True))
        first_window.save_current_preset()
        QInputDialog.getText = original
    finally:
        first_window.close()
        app.processEvents()

    second_window = MainWindow()
    try:
        assert second_window.preset_combo.findData("重启预设") >= 0
    finally:
        second_window.close()
        app.processEvents()


def test_log_file_dated_name(tmp_path: Path) -> None:
    import time as time_module

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.append_log("按日期记录")
        today = time_module.strftime("%Y%m%d")
        assert window._log_path.name == f"video_shot_capture_{today}.log"
        assert "按日期记录" in window._log_path.read_text(encoding="utf-8")
    finally:
        window.close()
        app.processEvents()


def test_mixed_queue_states(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        good = window._add_video_path(_make_test_video(tmp_path / "good.avi"))
        bad = window._add_video_path(tmp_path / "missing.avi")
        assert good is not None and bad is not None
        window._detect_snapshots = {
            bad.id: (bad.status, bad.progress, bad.message, bad.stale),
        }
        worker = DetectWorker([good, bad], DetectionSettings(strategy="histogram", sensitivity="low"), None)
        worker.progress.connect(window.on_detect_progress)
        worker.video_started.connect(window.on_video_started)
        worker.video_detected.connect(window.on_video_detected)
        worker.video_failed.connect(window.on_video_failed)
        worker.run()

        statuses = {item.status for item in (good, bad)}
        assert VideoStatus.DONE in statuses
        assert VideoStatus.FAILED in statuses
        assert "检测失败" in bad.message
    finally:
        window.close()
        app.processEvents()


def test_real_double_click_opens_preview(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        _run_detect_through_window(window, item)
        window.file_list.setCurrentRow(0)
        app.processEvents()

        card = window.first_strip.cards_layout.itemAt(0).widget()
        assert card is not None
        QTest.mouseDClick(card, Qt.MouseButton.LeftButton)
        app.processEvents()

        assert window._preview_dialog is not None
        assert window._preview_dialog.isVisible()
        window._preview_dialog.close()
    finally:
        window.close()
        app.processEvents()


def test_busy_close_cancels_and_cleans_up(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        window.file_list.setCurrentRow(0)
        window._start_detection([window.items[window.order[0]]])
        assert window.detect_thread is not None

        window.close()

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            app.processEvents()
            if window.detect_thread is None and not window._closing_after_cancel:
                break
            time.sleep(0.01)

        assert window.detect_thread is None
        assert window._closing_after_cancel is False
        assert window._detect_cancelled is False
    finally:
        window.close()
        app.processEvents()


def test_row_text_states(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None

        item.status = VideoStatus.WAITING
        assert "未开始" in window._row_text(item)
        item.status = VideoStatus.DETECTING
        item.progress = 40
        item.message = "检测中"
        assert "进行中" in window._row_text(item)
        assert "40%" in window._row_text(item)
        item.status = VideoStatus.DONE
        assert "已完成" in window._row_text(item)
        item.stale = True
        assert "已过期" in window._row_text(item)
        item.status = VideoStatus.FAILED
        item.message = "检测失败：x"
        assert "失败" in window._row_text(item)
        assert "检测失败" in window._row_text(item)
        item.status = VideoStatus.CANCELLED
        item.message = "已取消"
        assert "已取消" in window._row_text(item)
    finally:
        window.close()
        app.processEvents()


def test_mixed_add_paths_skips_unsupported(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        video_path = _make_test_video(tmp_path / "sample.avi")
        text_path = tmp_path / "note.txt"
        text_path.write_text("x", encoding="utf-8")

        window.add_paths([video_path, text_path])

        assert window.file_list.count() == 1
        assert "跳过 1 个不支持的文件" in window.log_output.toPlainText()
    finally:
        window.close()
        app.processEvents()


def test_first_card_title_and_duration(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        item = window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        _run_detect_through_window(window, item)
        window.file_list.setCurrentRow(0)
        app.processEvents()

        card = window.first_strip.cards_layout.itemAt(0).widget()
        assert card is not None
        assert "片段 01" in card.checkbox.text()
        subtitle = card.findChild(QLabel, "TaskMeta")
        assert subtitle is not None
        assert " - " in subtitle.text()
        assert "00:00" in subtitle.text()
    finally:
        window.close()
        app.processEvents()


def test_results_not_persisted_across_restart(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    first_window = MainWindow()
    try:
        item = first_window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        assert item is not None
        _run_detect_through_window(first_window, item)
        first_window.on_first_toggled(("first", 0), True)
    finally:
        first_window.close()
        app.processEvents()

    second_window = MainWindow()
    try:
        assert second_window.file_list.count() == 0
        assert len(second_window.items) == 0
    finally:
        second_window.close()
        app.processEvents()


def test_chinese_path_detect_and_export(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        chinese_dir = tmp_path / "中文 目录"
        chinese_dir.mkdir()
        video_path = _make_test_video(chinese_dir / "测试视频.avi")
        item = window._add_video_path(video_path)
        assert item is not None
        _run_detect_through_window(window, item)
        item.segments[0].first_selected = True

        output_dir_path = tmp_path / "导出目录"
        ok, failed = export_frames(
            item.source,
            item.segments,
            DetectionSettings(),
            output_dir_path,
            {0},
            set(),
        )

        assert ok >= 1
        assert failed == 0
        assert list(output_dir_path.rglob("*.jpg"))
    finally:
        window.close()
        app.processEvents()


def test_empty_queue_button_state(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        assert not window.detect_all_button.isEnabled()
        assert not window.export_selected_button.isEnabled()
        assert not window.cancel_button.isEnabled()

        window.add_paths([_make_test_video(tmp_path / "sample.avi")])

        assert window.detect_all_button.isEnabled()
    finally:
        window.close()
        app.processEvents()


def test_busy_disables_param_controls(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.detect_thread = object()
        window.update_controls()

        for widget in (
            window.strategy_combo,
            window.sensitivity_combo,
            window.sensitivity_value_spin,
            window.interval_spin,
            window.preset_combo,
        ):
            assert not widget.isEnabled()
        assert not window.detect_all_button.isEnabled()
    finally:
        window.detect_thread = None
        window.close()
        app.processEvents()


def test_clear_busy_blocked(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "video_shot_capture.main_window.QMessageBox.information",
        staticmethod(lambda *args, **kwargs: None),
    )
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window._add_video_path(_make_test_video(tmp_path / "sample.avi"))
        window.detect_thread = object()

        window.clear_items()

        assert window.file_list.count() == 1
    finally:
        window.detect_thread = None
        window.close()
        app.processEvents()


def test_empty_selection_prompts(tmp_path: Path, monkeypatch) -> None:
    messages: list[str] = []
    monkeypatch.setattr(
        "video_shot_capture.main_window.QMessageBox.information",
        staticmethod(lambda *args, **kwargs: messages.append(str(args[-1]))),
    )
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.export_selected()
        window.detect_current()
        window.detect_all()

        assert any("请先选择视频" in message for message in messages)
        assert any("请先添加视频" in message for message in messages)
    finally:
        window.close()
        app.processEvents()


def test_open_output_dir_failure_warns(tmp_path: Path, monkeypatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(
        "video_shot_capture.main_window.QMessageBox.warning",
        staticmethod(lambda *args, **kwargs: warnings.append(str(args[-1]))),
    )
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        blocked = tmp_path / "blocked"
        blocked.write_text("x", encoding="utf-8")
        window.custom_output_dir = blocked / "sub"

        window.open_output_dir()

        assert warnings
        assert "无法创建输出目录" in warnings[0]
    finally:
        window.close()
        app.processEvents()


def test_warning_callback_reset_on_close(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        assert video_io.warning_callback is not None
    finally:
        window.close()
        app.processEvents()
    assert video_io.warning_callback is None


def test_preset_empty_name_not_saved(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "video_shot_capture.main_window.QInputDialog.getText",
        staticmethod(lambda *args, **kwargs: ("", True)),
    )
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.save_current_preset()
        assert window.preset_combo.count() == 1  # 只有“选择预设…”
    finally:
        window.close()
        app.processEvents()
