from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, QThread
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .exporter import all_first_frame_indexes, collect_videos_from_folder, is_video_file
from .models import DetectionSettings, DetectionStrategy, STRATEGY_LABELS, VideoItem, VideoStatus
from .paths import ffmpeg_path, output_dir, state_dir
from .presets import delete_preset, load_presets, save_preset
from .sampler import extract_frame, sample_candidates
from .widgets import ThumbnailCard, ThumbnailStrip, frame_to_qimage
from .workers import DetectWorker, ExportWorker


VIDEO_FILTER = "视频文件 (*.mp4 *.mkv *.mov *.webm *.avi *.m4v);;所有文件 (*.*)"


class PreviewDialog(QDialog):
    def __init__(self, video_path: Path, timestamp: float, title: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(960, 640)
        layout = QVBoxLayout(self)
        self.image_label = QLabel("加载中…")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.image_label)
        frame = extract_frame(video_path, timestamp)
        if frame is not None:
            pixmap = QPixmap.fromImage(frame_to_qimage(frame)).scaled(
                920,
                560,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.image_label.setPixmap(pixmap)
        else:
            self.image_label.setText("无法读取该帧")


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("视频分镜取帧")
        self.items: dict[str, VideoItem] = {}
        self.order: list[str] = []
        self.current_id: str | None = None
        self.selected_segment_index: int | None = None
        self.settings = DetectionSettings()
        self.custom_output_dir: Path | None = None
        self.detect_thread: QThread | None = None
        self.detect_worker: DetectWorker | None = None
        self.export_thread: QThread | None = None
        self.export_worker: ExportWorker | None = None
        self._last_detection_key: tuple | None = None
        self._last_interval: float | None = None
        self._log_path = state_dir() / "logs" / f"video_shot_capture_{time.strftime('%Y%m%d')}.log"
        state_dir().mkdir(parents=True, exist_ok=True)
        self._build_ui()
        self._apply_settings_to_controls()
        self._last_detection_key = self._detection_key(self.settings)
        self._refresh_ffmpeg_strategy()
        self.add_log("工具已启动")

    def _build_ui(self) -> None:
        toolbar = QHBoxLayout()
        for text, slot in (
            ("添加文件", self.add_videos),
            ("添加文件夹", self.add_folder),
            ("检测当前", self.detect_current),
            ("检测全部", self.detect_all),
            ("取消", self.cancel_current_job),
            ("输出目录", self.choose_output_dir),
        ):
            button = QPushButton(text)
            button.clicked.connect(slot)
            toolbar.addWidget(button)
        toolbar.addStretch(1)

        toolbar_widget = QWidget()
        toolbar_widget.setLayout(toolbar)

        self.video_list = QListWidget()
        self.video_list.setMinimumWidth(220)
        self.video_list.currentItemChanged.connect(self._on_video_selected)

        center = QWidget()
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(12, 8, 12, 8)
        self.first_strip = ThumbnailStrip("片段首帧")
        self.candidate_strip = ThumbnailStrip("候选帧")
        center_layout.addWidget(self.first_strip, 2)
        center_layout.addWidget(self.candidate_strip, 2)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        params = QGroupBox("检测参数")
        form = QFormLayout(params)
        self.strategy_combo = QComboBox()
        for key, label in STRATEGY_LABELS.items():
            self.strategy_combo.addItem(label, key)
        self.sensitivity_combo = QComboBox()
        self.sensitivity_combo.addItem("低", "low")
        self.sensitivity_combo.addItem("中", "medium")
        self.sensitivity_combo.addItem("高", "high")
        self.min_segment_spin = QDoubleSpinBox()
        self.min_segment_spin.setRange(0.1, 60.0)
        self.min_segment_spin.setSingleStep(0.1)
        self.min_segment_spin.setSuffix(" 秒")
        self.interval_spin = QDoubleSpinBox()
        self.interval_spin.setRange(0.5, 60.0)
        self.interval_spin.setSingleStep(0.5)
        self.interval_spin.setSuffix(" 秒")
        form.addRow("检测策略", self.strategy_combo)
        form.addRow("灵敏度", self.sensitivity_combo)
        form.addRow("最小片段时长", self.min_segment_spin)
        form.addRow("候选帧间隔", self.interval_spin)

        self.filter_check = QCheckBox("启用首帧过滤")
        form.addRow(self.filter_check)
        self.black_spin = QSpinBox()
        self.black_spin.setRange(0, 255)
        self.bright_spin = QSpinBox()
        self.bright_spin.setRange(0, 255)
        self.blur_spin = QSpinBox()
        self.blur_spin.setRange(0, 2000)
        form.addRow("黑场阈值", self.black_spin)
        form.addRow("过亮阈值", self.bright_spin)
        form.addRow("模糊阈值", self.blur_spin)
        right_layout.addWidget(params)

        export_group = QGroupBox("导出")
        export_form = QFormLayout(export_group)
        self.format_combo = QComboBox()
        self.format_combo.addItem("JPG", "jpg")
        self.format_combo.addItem("PNG", "png")
        export_form.addRow("图片格式", self.format_combo)
        self.export_selected_btn = QPushButton("导出所选")
        self.export_selected_btn.clicked.connect(self.export_selected)
        self.export_all_btn = QPushButton("导出全部首帧")
        self.export_all_btn.clicked.connect(self.export_all_first_frames)
        export_form.addRow(self.export_selected_btn)
        export_form.addRow(self.export_all_btn)
        right_layout.addWidget(export_group)

        preset_group = QGroupBox("参数预设")
        preset_form = QFormLayout(preset_group)
        save_btn = QPushButton("保存预设")
        save_btn.clicked.connect(self.save_preset)
        load_btn = QPushButton("加载预设")
        load_btn.clicked.connect(self.load_preset)
        delete_btn = QPushButton("删除预设")
        delete_btn.clicked.connect(self.delete_preset)
        preset_form.addRow(save_btn)
        preset_form.addRow(load_btn)
        preset_form.addRow(delete_btn)
        right_layout.addWidget(preset_group)
        right_layout.addStretch(1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.video_list)
        splitter.addWidget(center)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)

        self.log_edit = QTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setMaximumHeight(150)

        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(8, 8, 8, 8)
        root_layout.addWidget(toolbar_widget)
        root_layout.addWidget(splitter, 1)
        root_layout.addWidget(self.log_edit)
        self.setCentralWidget(root)

        for widget in (
            self.strategy_combo,
            self.sensitivity_combo,
            self.min_segment_spin,
            self.interval_spin,
            self.filter_check,
            self.black_spin,
            self.bright_spin,
            self.blur_spin,
            self.format_combo,
        ):
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._on_settings_changed)
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(self._on_settings_changed)
            else:
                widget.valueChanged.connect(self._on_settings_changed)

    def add_videos(self) -> None:
        if self._busy():
            return
        files, _ = QFileDialog.getOpenFileNames(self, "添加视频", "", VIDEO_FILTER)
        added = 0
        for path in files:
            item = Path(path)
            if self._existing_key(item) is not None:
                continue
            video = VideoItem(source=item.resolve())
            self.items[video.id] = video
            self.order.append(video.id)
            self._append_video_row(video)
            added += 1
        if added:
            self.add_log(f"已添加 {added} 个视频")
            self.video_list.setCurrentRow(0)

    def add_folder(self) -> None:
        if self._busy():
            return
        folder = QFileDialog.getExistingDirectory(self, "添加文件夹")
        if not folder:
            return
        added = 0
        for path in collect_videos_from_folder(Path(folder)):
            if self._existing_key(path) is not None:
                continue
            video = VideoItem(source=path.resolve())
            self.items[video.id] = video
            self.order.append(video.id)
            self._append_video_row(video)
            added += 1
        self.add_log(f"从文件夹导入 {added} 个视频")
        if added:
            self.video_list.setCurrentRow(0)

    def _existing_key(self, path: Path) -> str | None:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        for video_id in self.order:
            if self.items[video_id].source == resolved:
                return video_id
        return None

    def _append_video_row(self, video: VideoItem) -> None:
        item = QListWidgetItem(self._row_text(video))
        item.setData(Qt.ItemDataRole.UserRole, video.id)
        self.video_list.addItem(item)

    def _row_text(self, video: VideoItem) -> str:
        status = {
            VideoStatus.WAITING: "等待",
            VideoStatus.DETECTING: "检测中",
            VideoStatus.DONE: "已分段" if not video.stale else "已过期",
            VideoStatus.FAILED: "失败",
            VideoStatus.CANCELLED: "已取消",
        }[video.status]
        if video.message and video.status in (VideoStatus.FAILED, VideoStatus.CANCELLED):
            return f"{video.name}\n{status}：{video.message}"
        return f"{video.name}\n{status}"

    def _refresh_video_row(self, video: VideoItem) -> None:
        for index in range(self.video_list.count()):
            item = self.video_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == video.id:
                item.setText(self._row_text(video))
                return

    def _on_video_selected(self, current: QListWidgetItem | None, _previous=None) -> None:
        if current is None:
            self.current_id = None
            self.first_strip.clear()
            self.candidate_strip.clear()
            return
        self.current_id = current.data(Qt.ItemDataRole.UserRole)
        self.selected_segment_index = None
        self._reload_first_strip()
        self.candidate_strip.clear()

    def _current_item(self) -> VideoItem | None:
        if self.current_id is None:
            return None
        return self.items.get(self.current_id)

    def _reload_first_strip(self) -> None:
        self.first_strip.clear()
        video = self._current_item()
        if video is None:
            return
        for segment in video.segments:
            timestamp = segment.first_timestamp if segment.first_timestamp is not None else segment.start
            card = ThumbnailCard(
                ("first", segment.index),
                f"片段 {segment.index + 1}",
                f"{segment.start:.2f}-{segment.end:.2f}s",
                video.source,
                timestamp,
            )
            card.set_checked(segment.first_selected)
            self.first_strip.add_card(card)

    def _reload_candidate_strip(self, segment_index: int) -> None:
        self.candidate_strip.clear()
        video = self._current_item()
        if video is None:
            return
        segment = video.segments[segment_index]
        for candidate in segment.candidates:
            card = ThumbnailCard(
                ("candidate", segment_index, candidate.timestamp),
                f"{candidate.timestamp:.3f}s" + ("（首帧）" if candidate.is_first else ""),
                f"片段 {segment_index + 1}",
                video.source,
                candidate.timestamp,
            )
            card.set_checked(candidate.selected)
            self.candidate_strip.add_card(card)

    def _on_first_clicked(self, key: tuple) -> None:
        if key[0] != "first":
            return
        segment_index = int(key[1])
        self.selected_segment_index = segment_index
        self._reload_candidate_strip(segment_index)

    def _on_candidate_clicked(self, key: tuple) -> None:
        if key[0] != "candidate":
            return
        video = self._current_item()
        if video is None:
            return
        dialog = PreviewDialog(video.source, float(key[2]), f"候选帧 {key[2]:.3f}s", self)
        dialog.exec()

    def _on_first_toggled(self, key: tuple, checked: bool) -> None:
        if key[0] != "first":
            return
        video = self._current_item()
        if video is None:
            return
        segment = video.segments[int(key[1])]
        segment.first_selected = checked

    def _on_candidate_toggled(self, key: tuple, checked: bool) -> None:
        if key[0] != "candidate":
            return
        video = self._current_item()
        if video is None:
            return
        segment_index = int(key[1])
        timestamp = float(key[2])
        for candidate in video.segments[segment_index].candidates:
            if abs(candidate.timestamp - timestamp) < 1e-6:
                candidate.selected = checked
                return

    def detect_current(self) -> None:
        video = self._current_item()
        if video is None:
            QMessageBox.information(self, "提示", "请先选择视频")
            return
        self._start_detection([video])

    def detect_all(self) -> None:
        videos = [self.items[video_id] for video_id in self.order]
        if not videos:
            QMessageBox.information(self, "提示", "请先添加视频")
            return
        self._start_detection(videos)

    def _start_detection(self, videos: list[VideoItem]) -> None:
        if self._busy():
            return
        self._sync_settings_from_controls()
        worker = DetectWorker(videos, self.settings, ffmpeg_path())
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_detect_progress)
        worker.video_detected.connect(self._on_video_detected)
        worker.video_failed.connect(self._on_video_failed)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_detect_finished)
        self.detect_worker = worker
        self.detect_thread = thread
        thread.start()
        self.add_log(f"开始检测 {len(videos)} 个视频")

    def _on_detect_progress(self, video_id: str, percent: int, message: str) -> None:
        video = self.items.get(video_id)
        if video is None:
            return
        video.progress = percent
        video.message = message
        self._refresh_video_row(video)

    def _on_video_detected(self, video_id: str, _segments: list) -> None:
        video = self.items.get(video_id)
        if video is None:
            return
        self.add_log(f"{video.name}: {video.message}")
        self._refresh_video_row(video)
        if video.id == self.current_id:
            self._reload_first_strip()

    def _on_video_failed(self, video_id: str, message: str) -> None:
        video = self.items.get(video_id)
        if video is None:
            return
        self._refresh_video_row(video)
        self.add_log(f"{video.name}: {message}")

    def _on_detect_finished(self) -> None:
        self.detect_thread = None
        self.detect_worker = None
        self.add_log("检测任务结束")

    def export_selected(self) -> None:
        video = self._current_item()
        if video is None:
            return
        if video.stale or video.status != VideoStatus.DONE:
            QMessageBox.information(self, "提示", "当前检测结果已过期或不存在，请先重新检测")
            return
        self._sync_settings_from_controls()
        self._start_export(
            video,
            {segment.index for segment in video.segments if segment.first_selected},
            {
                (segment.index, candidate.timestamp)
                for segment in video.segments
                for candidate in segment.candidates
                if candidate.selected
            },
        )

    def export_all_first_frames(self) -> None:
        video = self._current_item()
        if video is None:
            return
        if video.stale or video.status != VideoStatus.DONE:
            QMessageBox.information(self, "提示", "当前检测结果已过期或不存在，请先重新检测")
            return
        self._sync_settings_from_controls()
        self._start_export(video, all_first_frame_indexes(video), set())

    def _start_export(
        self,
        video: VideoItem,
        selected_first: set[int],
        selected_candidates: set[tuple[int, float]],
    ) -> None:
        if self._busy():
            return
        target = self.custom_output_dir if self.custom_output_dir is not None else output_dir()
        worker = ExportWorker(video, self.settings, target, selected_first, selected_candidates)
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(lambda pct, msg: self.add_log(msg))
        worker.finished.connect(lambda ok, failed: self._on_export_finished(ok, failed, target))
        worker.failed.connect(lambda msg: self._on_export_failed(msg))
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self.export_worker = worker
        self.export_thread = thread
        thread.start()

    def _on_export_finished(self, ok: int, failed: int, target: Path) -> None:
        self.export_thread = None
        self.export_worker = None
        self.add_log(f"导出完成：成功 {ok} 张，失败 {failed} 张，目录 {target}")

    def _on_export_failed(self, message: str) -> None:
        self.export_thread = None
        self.export_worker = None
        self.add_log(message)

    def cancel_current_job(self) -> None:
        if self.detect_worker is not None:
            self.detect_worker.cancel()
            self.add_log("正在取消检测…")
        if self.export_worker is not None:
            self.export_worker.cancel()
            self.add_log("正在取消导出…")

    def choose_output_dir(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self,
            "选择输出目录",
            str(self.custom_output_dir if self.custom_output_dir is not None else output_dir()),
        )
        if directory:
            self.custom_output_dir = Path(directory)
            self.add_log(f"输出目录：{self.custom_output_dir}")

    def save_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "保存预设", "预设名称：")
        if not ok or not name.strip():
            return
        self._sync_settings_from_controls()
        save_preset(name.strip(), self.settings, self.add_log)

    def load_preset(self) -> None:
        presets = load_presets()
        if not presets:
            QMessageBox.information(self, "提示", "还没有参数预设")
            return
        name, ok = QInputDialog.getItem(self, "加载预设", "选择预设：", list(presets), 0, False)
        if not ok or not name:
            return
        self.settings = presets[name]
        self._apply_settings_to_controls()
        self._on_settings_changed()
        self.add_log(f"已加载参数预设：{name}")

    def delete_preset(self) -> None:
        presets = load_presets()
        if not presets:
            QMessageBox.information(self, "提示", "还没有参数预设")
            return
        name, ok = QInputDialog.getItem(self, "删除预设", "选择预设：", list(presets), 0, False)
        if not ok or not name:
            return
        delete_preset(name, self.add_log)

    def _sync_settings_from_controls(self) -> None:
        self.settings.strategy = str(self.strategy_combo.currentData())
        self.settings.sensitivity = str(self.sensitivity_combo.currentData())
        self.settings.min_segment_seconds = self.min_segment_spin.value()
        self.settings.candidate_interval = self.interval_spin.value()
        self.settings.first_frame_filter = self.filter_check.isChecked()
        self.settings.black_threshold = float(self.black_spin.value())
        self.settings.bright_threshold = float(self.bright_spin.value())
        self.settings.blur_threshold = float(self.blur_spin.value())
        self.settings.export_format = str(self.format_combo.currentData())

    def _apply_settings_to_controls(self) -> None:
        for index in range(self.strategy_combo.count()):
            if self.strategy_combo.itemData(index) == self.settings.strategy:
                self.strategy_combo.setCurrentIndex(index)
                break
        for index in range(self.sensitivity_combo.count()):
            if self.sensitivity_combo.itemData(index) == self.settings.sensitivity:
                self.sensitivity_combo.setCurrentIndex(index)
                break
        self.min_segment_spin.setValue(self.settings.min_segment_seconds)
        self.interval_spin.setValue(self.settings.candidate_interval)
        self.filter_check.setChecked(self.settings.first_frame_filter)
        self.black_spin.setValue(int(self.settings.black_threshold))
        self.bright_spin.setValue(int(self.settings.bright_threshold))
        self.blur_spin.setValue(int(self.settings.blur_threshold))
        for index in range(self.format_combo.count()):
            if self.format_combo.itemData(index) == self.settings.export_format:
                self.format_combo.setCurrentIndex(index)
                break

    def _on_settings_changed(self, *_args) -> None:
        old_key = self._last_detection_key
        self._sync_settings_from_controls()
        new_key = self._detection_key(self.settings)
        self._last_detection_key = new_key

        if old_key is not None and new_key != old_key:
            changed = False
            for video_id in self.order:
                video = self.items[video_id]
                if video.segments and not video.stale:
                    video.stale = True
                    self._refresh_video_row(video)
                    changed = True
            if changed:
                self.add_log("检测参数已变更，已有结果标记为已过期，请重新检测后导出")

        current = self._current_item()
        if current is not None and current.segments:
            interval_changed = abs(
                getattr(self, "_last_interval", -1.0) - self.settings.candidate_interval
            ) > 1e-6
            if interval_changed:
                for segment in current.segments:
                    first = segment.first_timestamp if segment.first_timestamp is not None else segment.start
                    segment.candidates = sample_candidates(segment, first, self.settings.candidate_interval)
                if self.selected_segment_index is not None:
                    self._reload_candidate_strip(self.selected_segment_index)
                self.add_log("候选帧间隔已变更，候选帧已按新间隔重新生成")
        self._last_interval = self.settings.candidate_interval

    def _detection_key(self, settings: DetectionSettings) -> tuple:
        return (
            settings.strategy,
            settings.sensitivity,
            settings.min_segment_seconds,
            settings.first_frame_filter,
            settings.black_threshold,
            settings.bright_threshold,
            settings.blur_threshold,
        )

    def _refresh_ffmpeg_strategy(self) -> None:
        ffmpeg = ffmpeg_path()
        for index in range(self.strategy_combo.count()):
            key = self.strategy_combo.itemData(index)
            if key == DetectionStrategy.FFMPEG.value:
                available = ffmpeg is not None
                self.strategy_combo.model().item(index).setEnabled(available)
                self.strategy_combo.setItemData(
                    index,
                    "未找到随包 ffmpeg，该策略不可用；组合策略仍可使用 OpenCV 子策略" if not available else "",
                    Qt.ItemDataRole.ToolTipRole,
                )

    def add_log(self, message: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {message}"
        self.log_edit.append(line)
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass

    def _busy(self) -> bool:
        return self.detect_thread is not None or self.export_thread is not None

    def closeEvent(self, event) -> None:
        self.cancel_current_job()
        if self.detect_thread is not None:
            self.detect_thread.wait(2000)
        if self.export_thread is not None:
            self.export_thread.wait(2000)
        super().closeEvent(event)
