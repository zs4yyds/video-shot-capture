from __future__ import annotations

import contextlib
import copy
import sys
import threading
import time
from pathlib import Path

import cv2
from PySide6.QtCore import QObject, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from . import video_io as _video_io
from .detector import scenedetect_available
from .exporter import all_first_frame_indexes, collect_videos_from_folder, is_video_file
from .models import (
    SENSITIVITY_THRESHOLDS,
    STRATEGY_LABELS,
    DetectionSettings,
    DetectionStrategy,
    Segment,
    VideoItem,
    VideoStatus,
)
from .paths import ffmpeg_path, output_dir, state_dir
from .presets import delete_preset, load_presets, load_settings, save_preset, save_settings
from .sampler import extract_frame, extract_thumbnail, sample_candidates
from .widgets import ThumbnailCard, ThumbnailStrip, VideoRowWidget, frame_to_qimage
from .workers import DetectWorker, ExportWorker

VIDEO_FILTER = "视频文件 (*.mp4 *.mkv *.mov *.webm *.avi *.m4v);;所有文件 (*.*)"


class _WarningBridge(QObject):
    warning = Signal(str)


class _HorizontalScrollArea(QScrollArea):
    """滚轮改为横向滚动。"""

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta:
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - delta)
            event.accept()
            return
        super().wheelEvent(event)


class _ClickableImageLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, event) -> None:
        self.clicked.emit()
        super().mousePressEvent(event)


class _GalleryPanel(QFrame):
    loaded = Signal(object)
    checked_changed = Signal(bool)

    def __init__(self, card: ThumbnailCard, parent=None) -> None:
        super().__init__(parent)
        self.card = card
        self.generation = 0
        self._image = None
        self._accept_images = True
        self.setObjectName("GalleryPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.checkbox = QCheckBox(card.checkbox.text())
        layout.addWidget(self.checkbox)

        self.image_label = _ClickableImageLabel("加载中…")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setMinimumWidth(120)
        self.image_label.setStyleSheet(
            "background: #0f172a; color: #cbd5e1; border-radius: 8px;"
        )
        layout.addWidget(self.image_label)

        self.title_label = QLabel(card.checkbox.text())
        self.title_label.setObjectName("TaskMeta")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title_label)

        self.checkbox.stateChanged.connect(self._on_checkbox_changed)
        self.image_label.clicked.connect(self._toggle_checked)
        self.loaded.connect(self._set_image)

    def _on_checkbox_changed(self, state: int) -> None:
        checked = state == Qt.CheckState.Checked.value
        self.checked_changed.emit(checked)
        if self.card.checkbox.isChecked() != checked:
            # 触发 card.toggled → 主界面模型与列表同步
            self.card.checkbox.setChecked(checked)

    def _toggle_checked(self) -> None:
        self.checkbox.setChecked(not self.checkbox.isChecked())

    def mousePressEvent(self, event) -> None:
        self._toggle_checked()
        super().mousePressEvent(event)

    def set_checked_silently(self, checked: bool) -> None:
        self.checkbox.blockSignals(True)
        self.checkbox.setChecked(checked)
        self.checkbox.blockSignals(False)

    def set_image_height(self, height: int) -> None:
        self.image_label.setFixedHeight(max(120, height))
        self._render()

    def _set_image(self, image) -> None:
        if not self._accept_images:
            return
        self._image = image
        self._render()

    def _render(self) -> None:
        if self._image is None:
            return
        pixmap = QPixmap.fromImage(self._image).scaledToHeight(
            self.image_label.height(),
            Qt.TransformationMode.SmoothTransformation,
        )
        self.image_label.setFixedSize(pixmap.size())
        self.image_label.setPixmap(pixmap)


class PreviewDialog(QDialog):
    """横向画廊预览：整列表图片横排，滚轮横向滚动，复选框与列表互通。"""

    def __init__(
        self,
        video_path: Path,
        cards: list[ThumbnailCard],
        title: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.video_path = video_path
        self.cards = cards
        self._cancelled = False
        self._generation = 0
        self._loader_thread: threading.Thread | None = None
        self.panels: list[_GalleryPanel] = []
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(title)
        self.resize(1100, 700)

        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.select_all_check = QCheckBox("全选")
        count_label = QLabel(f"{len(cards)} 张")
        count_label.setObjectName("TaskMeta")
        self.close_button = QPushButton("关闭")
        bar.addWidget(self.select_all_check)
        bar.addWidget(count_label)
        bar.addStretch(1)
        bar.addWidget(self.close_button)
        layout.addLayout(bar)

        self.scroll = _HorizontalScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.container = QWidget()
        self.row = QHBoxLayout(self.container)
        self.row.setSpacing(12)
        self.row.setContentsMargins(8, 4, 8, 8)
        self.scroll.setWidget(self.container)
        layout.addWidget(self.scroll, 1)

        for card in cards:
            panel = _GalleryPanel(card)
            self.panels.append(panel)
            self.row.addWidget(panel)
            card.toggled.connect(
                lambda _key, checked, panel=panel: panel.set_checked_silently(checked)
            )
            panel.set_checked_silently(card.checkbox.isChecked())
            panel.checked_changed.connect(self._on_panel_check_changed)

        self.close_button.clicked.connect(self.close)
        self.select_all_check.toggled.connect(self._on_select_all)
        self._on_panel_check_changed()
        self._load_all()
        self._apply_image_height()

    def closeEvent(self, event) -> None:
        self._cancelled = True
        self._generation += 1
        for panel in self.panels:
            panel.generation = self._generation
            panel._accept_images = False
        if self._loader_thread is not None and self._loader_thread.is_alive():
            self._loader_thread.join(timeout=5.0)
        QApplication.processEvents()
        super().closeEvent(event)

    def _load_all(self) -> None:
        self._loader_thread = threading.Thread(
            target=self._load_worker,
            name="gallery-preview-loader",
            daemon=False,
        )
        self._loader_thread.start()

    def _on_select_all(self, checked: bool) -> None:
        for panel in self.panels:
            panel.checkbox.setChecked(checked)

    def _on_panel_check_changed(self, *_args) -> None:
        all_checked = bool(self.panels) and all(
            panel.checkbox.isChecked() for panel in self.panels
        )
        self.select_all_check.blockSignals(True)
        self.select_all_check.setChecked(all_checked)
        self.select_all_check.blockSignals(False)

    def _load_worker(self) -> None:
        target = 520
        for panel in self.panels:
            if self._cancelled or panel.generation != self._generation:
                return
            # 复用列表里已经加载好的缩略图，避免对每张图重新 seek 解码
            thumbnail = getattr(panel.card, "_thumbnail_image", None)
            if thumbnail is not None:
                with contextlib.suppress(RuntimeError):
                    panel.loaded.emit(thumbnail)
                continue
            frame = extract_thumbnail(self.video_path, panel.card.timestamp)
            if frame is None:
                frame = extract_frame(self.video_path, panel.card.timestamp)
            if self._cancelled or panel.generation != self._generation:
                return
            if frame is None:
                with contextlib.suppress(RuntimeError):
                    panel.loaded.emit(None)
                continue
            height, width = frame.shape[:2]
            if height > target:
                scale = target / height
                frame = cv2.resize(
                    frame,
                    (max(1, int(width * scale)), target),
                    interpolation=cv2.INTER_AREA,
                )
            with contextlib.suppress(RuntimeError):
                panel.loaded.emit(frame_to_qimage(frame))

    def _apply_image_height(self) -> None:
        target = max(200, self.scroll.viewport().height() - 70)
        for panel in self.panels:
            panel.set_image_height(target)
        self.container.adjustSize()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_image_height()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("视频分镜取帧")
        self.items: dict[str, VideoItem] = {}
        self.order: list[str] = []
        self.current_id: str | None = None
        self.selected_segment_index: int | None = None
        self._preview_dialog: PreviewDialog | None = None
        self.settings = load_settings()
        self.custom_output_dir: Path | None = None
        self.detect_thread: QThread | None = None
        self.detect_worker: DetectWorker | None = None
        self.export_thread: QThread | None = None
        self.export_worker: ExportWorker | None = None
        self._export_video_id: str | None = None
        self._detect_snapshots: dict[str, tuple] = {}
        self._detect_batch_ids: list[str] = []
        self._detect_done_ids: set[str] = set()
        self._detect_had_failure = False
        self._loading_settings = False
        self._custom_threshold = False
        self._settings_save_failed_reported = False
        self._warning_bridge = _WarningBridge()
        self._warning_bridge.warning.connect(self.append_log)
        _video_io.warning_callback = self._warning_bridge.warning.emit
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._reset_warning_callback)
        self._last_detection_key: tuple | None = None
        self._last_interval: float | None = None
        self._last_all_frames: bool | None = None
        self._closing_after_cancel = False
        self._close_retry_scheduled = False
        self._detect_cancelled = False
        self._export_target: Path | None = None
        self._log_path = state_dir() / "logs" / f"video_shot_capture_{time.strftime('%Y%m%d')}.log"
        with contextlib.suppress(OSError):
            state_dir().mkdir(parents=True, exist_ok=True)

        self.file_list = QListWidget()
        self.file_list.setObjectName("fileList")
        self.file_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

        self.first_strip = ThumbnailStrip("片段首帧")
        self.candidate_strip = ThumbnailStrip("候选帧", vertical=True)

        self.log_output = QPlainTextEdit()
        self.log_output.setObjectName("logOutput")
        self.log_output.setReadOnly(True)
        self.log_output.setMaximumBlockCount(1200)
        self.log_output.setMaximumHeight(120)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(True)
        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("statusLabel")

        self.add_files_button = QPushButton("添加文件")
        self.add_folder_button = QPushButton("添加文件夹")
        self.remove_button = QPushButton("移除")
        self.clear_button = QPushButton("清空")
        self.detect_current_button = QPushButton("检测当前")
        self.detect_all_button = QPushButton("检测全部")
        self.detect_all_button.setObjectName("PrimaryButton")
        self.cancel_button = QPushButton("取消")
        self.output_button = QPushButton("输出目录")
        self.open_output_button = QPushButton("打开输出")
        self.export_selected_button = QPushButton("导出所选")
        self.export_all_button = QPushButton("导出全部首帧")
        self.save_preset_button = QPushButton("保存预设")
        self.delete_preset_button = QPushButton("删除预设")

        self.strategy_combo = QComboBox()
        for key, label in STRATEGY_LABELS.items():
            self.strategy_combo.addItem(label, key)
        self.sensitivity_combo = QComboBox()
        self.sensitivity_combo.addItem("低", "low")
        self.sensitivity_combo.addItem("中", "medium")
        self.sensitivity_combo.addItem("高", "high")
        self.sensitivity_value_spin = QDoubleSpinBox()
        self.sensitivity_value_spin.setRange(0.0, 1.0)
        self.sensitivity_value_spin.setSingleStep(0.01)
        self.sensitivity_value_spin.setDecimals(2)
        self.ffmpeg_warning = QLabel("")
        self.ffmpeg_warning.setObjectName("WarningLabel")
        self.ffmpeg_warning.setWordWrap(True)
        self.min_segment_spin = QDoubleSpinBox()
        self.min_segment_spin.setRange(0.1, 60.0)
        self.min_segment_spin.setSingleStep(0.1)
        self.min_segment_spin.setSuffix(" 秒")
        self.interval_spin = QDoubleSpinBox()
        self.interval_spin.setRange(0.5, 60.0)
        self.interval_spin.setSingleStep(0.5)
        self.interval_spin.setSuffix(" 秒")
        self.all_frames_check = QCheckBox("候选帧显示全部帧")
        self.all_frames_check.setToolTip("勾选后候选帧取片段内每一帧，不再按间隔抽样")
        self.filter_check = QCheckBox("启用首帧过滤")
        self.black_spin = QSpinBox()
        self.black_spin.setRange(0, 255)
        self.bright_spin = QSpinBox()
        self.bright_spin.setRange(0, 255)
        self.blur_spin = QSpinBox()
        self.blur_spin.setRange(0, 2000)
        self.format_combo = QComboBox()
        self.format_combo.addItem("JPG", "jpg")
        self.format_combo.addItem("PNG", "png")
        self.preset_combo = QComboBox()

        self._build_layout()
        self._connect_signals()
        self._apply_styles()
        self._configure_button_icons()
        self._apply_settings_to_controls()
        self._last_detection_key = self._detection_key(self.settings)
        self._progress_log_buckets: dict[str, int] = {}
        self._refresh_ffmpeg_strategy()
        self._refresh_scenedetect_strategy()
        self._update_sensitivity_hint()
        if ffmpeg_path() is None:
            self.append_log("未找到随包 ffmpeg，ffmpeg scene 策略不可用")
        self.refresh_preset_combo()
        self.update_controls()
        self.append_log("工具已启动")

    def _build_layout(self) -> None:
        root = QWidget()
        root.setObjectName("rootWidget")
        self.setCentralWidget(root)

        title = QLabel("视频分镜取帧")
        title.setObjectName("appTitle")

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addWidget(title)
        toolbar.addStretch(1)
        for button in (
            self.add_files_button,
            self.add_folder_button,
            self.remove_button,
            self.clear_button,
            self.detect_current_button,
            self.detect_all_button,
            self.cancel_button,
            self.output_button,
            self.open_output_button,
        ):
            toolbar.addWidget(button)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        queue_panel = self._build_queue_panel()
        preview_panel = self._build_preview_panel()
        params_scroll = self._build_params_panel()
        splitter.addWidget(queue_panel)
        splitter.addWidget(preview_panel)
        splitter.addWidget(params_scroll)
        for panel in (queue_panel, preview_panel):
            self._apply_panel_shadow(panel)
        splitter.setSizes([250, 640, 290])

        progress_row = QHBoxLayout()
        progress_row.setSpacing(8)
        progress_row.addWidget(self.status_label)
        progress_row.addWidget(self.progress_bar, 1)

        layout = QVBoxLayout(root)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        layout.addLayout(toolbar)
        layout.addWidget(splitter, 6)
        layout.addLayout(progress_row)
        layout.addWidget(self.log_output, 1)

    def _build_queue_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("Panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        self.queue_title = QLabel("视频列表")
        self.queue_title.setObjectName("PanelTitle")
        layout.addWidget(self.queue_title)
        list_actions = QHBoxLayout()
        self.queue_select_all = QCheckBox("全选")
        self.queue_remove_button = QPushButton("移除")
        list_actions.addWidget(self.queue_select_all)
        list_actions.addWidget(self.queue_remove_button)
        list_actions.addStretch(1)
        layout.addLayout(list_actions)
        layout.addWidget(self.file_list, 1)
        return panel

    def _build_preview_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("Panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        header = QHBoxLayout()
        self.preview_title = QLabel("分镜预览")
        self.preview_title.setObjectName("PanelTitle")
        header.addWidget(self.preview_title)
        header.addStretch(1)
        self.preview_count = QLabel("")
        self.preview_count.setObjectName("TaskMeta")
        header.addWidget(self.preview_count)
        header.addWidget(self.export_selected_button)
        header.addWidget(self.export_all_button)
        layout.addLayout(header)
        layout.addWidget(self.first_strip, 2)
        layout.addWidget(self.candidate_strip, 2)
        return panel

    def _build_params_panel(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("ParamScroll")
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        detect_panel = QFrame()
        detect_panel.setObjectName("ParamGroup")
        detect_layout = QGridLayout(detect_panel)
        detect_layout.setContentsMargins(10, 8, 10, 10)
        detect_layout.setHorizontalSpacing(8)
        detect_layout.setVerticalSpacing(5)
        detect_layout.addWidget(self._panel_title("检测设置"), 0, 0, 1, 2)
        detect_layout.addWidget(QLabel("策略"), 1, 0)
        detect_layout.addWidget(self.strategy_combo, 1, 1)
        detect_layout.addWidget(QLabel("灵敏度"), 2, 0)
        detect_layout.addWidget(self.sensitivity_combo, 2, 1)
        detect_layout.addWidget(self.sensitivity_value_spin, 3, 0, 1, 2)
        self.sensitivity_hint = QLabel("")
        self.sensitivity_hint.setWordWrap(True)
        self.sensitivity_hint.setObjectName("TaskMeta")
        detect_layout.addWidget(self.sensitivity_hint, 4, 0, 1, 2)
        self.strategy_hint = QLabel("")
        self.strategy_hint.setWordWrap(True)
        self.strategy_hint.setObjectName("TaskMeta")
        detect_layout.addWidget(self.strategy_hint, 9, 0, 1, 2)
        detect_layout.addWidget(QLabel("最小片段时长"), 5, 0)
        detect_layout.addWidget(self.min_segment_spin, 5, 1)
        detect_layout.addWidget(QLabel("候选帧间隔"), 6, 0)
        detect_layout.addWidget(self.interval_spin, 6, 1)
        detect_layout.addWidget(self.all_frames_check, 7, 0, 1, 2)
        detect_layout.addWidget(self.ffmpeg_warning, 8, 0, 1, 2)
        layout.addWidget(detect_panel)

        filter_panel = QFrame()
        filter_panel.setObjectName("ParamGroup")
        filter_layout = QGridLayout(filter_panel)
        filter_layout.setContentsMargins(10, 8, 10, 10)
        filter_layout.setHorizontalSpacing(8)
        filter_layout.setVerticalSpacing(5)
        filter_layout.addWidget(self._panel_title("首帧过滤"), 0, 0, 1, 2)
        filter_layout.addWidget(self.filter_check, 1, 0, 1, 2)
        filter_layout.addWidget(QLabel("黑场阈值"), 2, 0)
        filter_layout.addWidget(self.black_spin, 2, 1)
        filter_layout.addWidget(QLabel("过亮阈值"), 3, 0)
        filter_layout.addWidget(self.bright_spin, 3, 1)
        filter_layout.addWidget(QLabel("模糊阈值"), 4, 0)
        filter_layout.addWidget(self.blur_spin, 4, 1)
        layout.addWidget(filter_panel)

        export_panel = QFrame()
        export_panel.setObjectName("ParamGroup")
        export_layout = QGridLayout(export_panel)
        export_layout.setContentsMargins(10, 8, 10, 10)
        export_layout.setHorizontalSpacing(8)
        export_layout.setVerticalSpacing(5)
        export_layout.addWidget(self._panel_title("导出"), 0, 0, 1, 2)
        export_layout.addWidget(QLabel("图片格式"), 1, 0)
        export_layout.addWidget(self.format_combo, 1, 1)
        export_layout.addWidget(self.export_selected_button, 2, 0)
        export_layout.addWidget(self.export_all_button, 2, 1)
        self.output_dir_label = QLabel("")
        self.output_dir_label.setObjectName("TaskMeta")
        self.output_dir_label.setWordWrap(True)
        export_layout.addWidget(self.output_dir_label, 3, 0, 1, 2)
        layout.addWidget(export_panel)

        preset_panel = QFrame()
        preset_panel.setObjectName("ParamGroup")
        preset_layout = QGridLayout(preset_panel)
        preset_layout.setContentsMargins(10, 8, 10, 10)
        preset_layout.setHorizontalSpacing(8)
        preset_layout.setVerticalSpacing(5)
        preset_layout.addWidget(self._panel_title("参数预设"), 0, 0, 1, 2)
        preset_layout.addWidget(self.preset_combo, 1, 0, 1, 2)
        preset_layout.addWidget(self.save_preset_button, 2, 0)
        preset_layout.addWidget(self.delete_preset_button, 2, 1)
        layout.addWidget(preset_panel)
        layout.addStretch(1)

        scroll.setWidget(panel)
        scroll.setMinimumWidth(260)
        return scroll

    def _panel_title(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("PanelTitle")
        return label

    def _connect_signals(self) -> None:
        self.add_files_button.clicked.connect(self.add_files)
        self.add_folder_button.clicked.connect(self.add_folder)
        self.remove_button.clicked.connect(self.remove_selected)
        self.clear_button.clicked.connect(self.clear_items)
        self.detect_current_button.clicked.connect(self.detect_current)
        self.detect_all_button.clicked.connect(self.detect_all)
        self.cancel_button.clicked.connect(self.cancel_batch)
        self.output_button.clicked.connect(self.choose_output_dir)
        self.open_output_button.clicked.connect(self.open_output_dir)
        self.export_selected_button.clicked.connect(self.export_selected)
        self.export_all_button.clicked.connect(self.export_all_first_frames)
        self.save_preset_button.clicked.connect(self.save_current_preset)
        self.delete_preset_button.clicked.connect(self.delete_current_preset)
        self.preset_combo.activated.connect(self.apply_selected_preset)
        self.file_list.currentRowChanged.connect(self.on_current_row_changed)
        self.file_list.itemSelectionChanged.connect(self.update_controls)
        self.queue_select_all.toggled.connect(self._on_queue_select_all)
        self.queue_remove_button.clicked.connect(self.remove_selected)
        self.first_strip.clicked.connect(self.on_first_clicked)
        self.first_strip.double_clicked.connect(self.on_first_double_clicked)
        self.first_strip.toggled.connect(self.on_first_toggled)
        self.candidate_strip.clicked.connect(self.on_candidate_clicked)
        self.candidate_strip.double_clicked.connect(self.on_candidate_double_clicked)
        self.candidate_strip.toggled.connect(self.on_candidate_toggled)
        # 灵敏度相关槽必须先于 on_processing_options_changed 执行，
        # 保证 sync 时数值框已更新（H1 回归）
        self.strategy_combo.currentIndexChanged.connect(self._on_strategy_changed)
        self.sensitivity_combo.currentIndexChanged.connect(self._on_sensitivity_level_changed)
        self.sensitivity_value_spin.valueChanged.connect(self._on_sensitivity_value_changed)
        for widget in (
            self.strategy_combo,
            self.sensitivity_combo,
            self.sensitivity_value_spin,
            self.min_segment_spin,
            self.interval_spin,
            self.all_frames_check,
            self.filter_check,
            self.black_spin,
            self.bright_spin,
            self.blur_spin,
            self.format_combo,
        ):
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self.on_processing_options_changed)
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(self.on_processing_options_changed)
            else:
                widget.valueChanged.connect(self.on_processing_options_changed)

    def _configure_button_icons(self) -> None:
        style = self.style()
        self.add_files_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_FileDialogDetailedView))
        self.add_folder_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_DirOpenIcon))
        self.remove_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_TrashIcon))
        self.clear_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_DialogResetButton))
        self.detect_current_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MediaSeekForward))
        self.detect_all_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.cancel_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_BrowserStop))
        self.output_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_DirIcon))
        self.open_output_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_DirLinkIcon))
        self.export_selected_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton))
        self.export_all_button.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton))

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QWidget#rootWidget {
                background: #f6f8fc;
                color: #1f2937;
                font-size: 13px;
                font-family: "Noto Sans CJK SC", "Microsoft YaHei", "PingFang SC", sans-serif;
            }
            QLabel#appTitle {
                font-size: 18px;
                font-weight: 700;
                color: #111827;
            }
            QFrame#Panel, QFrame#ParamGroup {
                background: #ffffff;
                border: 1px solid #e3e9f2;
                border-radius: 10px;
            }
            QLabel#PanelTitle {
                font-size: 14px;
                font-weight: 700;
                color: #111827;
            }
            QPushButton {
                padding: 6px 12px;
                border: 1px solid #d4dce8;
                border-radius: 8px;
                background: #ffffff;
                color: #1f2937;
            }
            QPushButton:hover {
                background: #f1f5fb;
                border-color: #bfcbe0;
            }
            QPushButton:pressed {
                background: #e6edf7;
            }
            QPushButton:disabled {
                color: #94a3b8;
                background: #f8fafc;
            }
            QPushButton#PrimaryButton {
                background: #2563eb;
                color: #ffffff;
                border-color: #2563eb;
                font-weight: 700;
            }
            QPushButton#PrimaryButton:hover {
                background: #1d4ed8;
                border-color: #1d4ed8;
            }
            QListWidget, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
                border: 1px solid #d4dce8;
                border-radius: 8px;
                background: #ffffff;
            }
            QListWidget::item {
                padding: 8px;
                border-radius: 6px;
            }
            QListWidget::item:selected {
                background: #e0ecff;
                color: #111827;
            }
            QPlainTextEdit {
                background: #fbfcfe;
            }
            QComboBox::drop-down {
                border: 0;
                width: 22px;
            }
            QCheckBox::indicator {
                width: 16px;
                height: 16px;
                border: 1px solid #c7d2e2;
                border-radius: 4px;
                background: #ffffff;
            }
            QCheckBox::indicator:checked {
                background: #2563eb;
                border-color: #2563eb;
            }
            QProgressBar {
                border: 1px solid #d4dce8;
                border-radius: 6px;
                background: #eef2f8;
                text-align: center;
                min-height: 16px;
            }
            QProgressBar::chunk {
                border-radius: 5px;
                background: #2563eb;
            }
            QScrollArea#ParamScroll {
                border: 1px solid #e3e9f2;
                border-radius: 10px;
                background: #ffffff;
            }
            QScrollBar:vertical {
                background: #f1f5f9;
                width: 8px;
                border-radius: 4px;
                margin: 0;
            }
            QScrollBar::handle:vertical {
                background: #cbd5e1;
                border-radius: 4px;
                min-height: 24px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0;
            }
            QLabel#statusLabel {
                min-width: 160px;
                color: #475569;
            }
            QLabel#WarningLabel {
                color: #d97706;
            }
            QLabel#VideoRowName {
                font-weight: 600;
                color: #111827;
            }
            QLabel#VideoRowMeta {
                color: #94a3b8;
                font-size: 11px;
            }
            QFrame#ThumbnailCard {
                background: #ffffff;
                border: 1px solid #e3e9f2;
                border-radius: 10px;
            }
            QFrame#ThumbnailCard:hover {
                border-color: #bfcbe0;
            }
            QFrame#ThumbnailCard[selected="true"] {
                border: 2px solid #2563eb;
            }
            """
        )

    def _apply_panel_shadow(self, widget: QWidget) -> None:
        effect = QGraphicsDropShadowEffect(widget)
        effect.setBlurRadius(24)
        effect.setOffset(0, 4)
        effect.setColor(QColor(15, 23, 42, 28))
        widget.setGraphicsEffect(effect)

    def refresh_preset_combo(self) -> None:
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItem("选择预设…", "")
        presets = load_presets()
        for name in presets:
            self.preset_combo.addItem(name, name)
        self.preset_combo.blockSignals(False)

    def add_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(self, "选择视频", str(Path.home()), VIDEO_FILTER)
        self.add_paths([Path(path) for path in paths])

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择文件夹", str(Path.home()))
        if not folder:
            return
        self.add_paths(collect_videos_from_folder(Path(folder)))

    def add_paths(self, paths: list[Path]) -> None:
        added = 0
        skipped = 0
        for path in paths:
            if not is_video_file(path):
                skipped += 1
                continue
            if self._add_video_path(path) is not None:
                added += 1
        if added:
            self.append_log(f"已添加 {added} 个视频")
            if skipped:
                self.append_log(f"跳过 {skipped} 个不支持的文件")
            self.file_list.setCurrentRow(0)
            self.update_controls()

    def _add_video_path(self, path: Path) -> VideoItem | None:
        if self._existing_key(path) is not None:
            return None
        video = VideoItem(source=path.resolve())
        self.items[video.id] = video
        self.order.append(video.id)
        item = QListWidgetItem(self._row_text(video))
        item.setData(Qt.ItemDataRole.UserRole, video.id)
        row = VideoRowWidget(video.name, self._status_text(video), self._status_key(video), self._row_meta(video))
        item.setSizeHint(row.sizeHint())
        self.file_list.addItem(item)
        self.file_list.setItemWidget(item, row)
        self._set_row_foreground(item, video)
        return video

    def _existing_key(self, path: Path) -> str | None:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        for video_id in self.order:
            if self.items[video_id].source == resolved:
                return video_id
        return None

    def _row_text(self, video: VideoItem) -> str:
        status = {
            VideoStatus.WAITING: "未开始",
            VideoStatus.DETECTING: "进行中",
            VideoStatus.DONE: "已完成" if not video.stale else "已过期",
            VideoStatus.FAILED: "失败",
            VideoStatus.CANCELLED: "已取消",
        }[video.status]
        if video.status == VideoStatus.DETECTING:
            detail = f" {video.progress}%"
            if video.message:
                detail += f"：{video.message}"
            return f"{video.name}\n进行中{detail}"
        if video.message and video.status in (VideoStatus.FAILED, VideoStatus.CANCELLED):
            return f"{video.name}\n{status}：{video.message}"
        return f"{video.name}\n{status}"

    def _refresh_row(self, video: VideoItem) -> None:
        for index in range(self.file_list.count()):
            item = self.file_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == video.id:
                item.setText(self._row_text(video))
                widget = self.file_list.itemWidget(item)
                if isinstance(widget, VideoRowWidget):
                    widget.update_row(
                        video.name,
                        self._status_key(video),
                        self._status_text(video),
                        self._row_meta(video),
                    )
                self._set_row_foreground(item, video)
                return

    def _status_key(self, video: VideoItem) -> str:
        if video.status == VideoStatus.DETECTING:
            return "detecting"
        if video.status == VideoStatus.DONE:
            return "done" if not video.stale else "cancelled"
        if video.status == VideoStatus.FAILED:
            return "failed"
        if video.status == VideoStatus.CANCELLED:
            return "cancelled"
        return "waiting"

    def _status_text(self, video: VideoItem) -> str:
        status = {
            VideoStatus.WAITING: "未开始",
            VideoStatus.DETECTING: "进行中",
            VideoStatus.DONE: "已完成" if not video.stale else "已过期",
            VideoStatus.FAILED: "失败",
            VideoStatus.CANCELLED: "已取消",
        }[video.status]
        if video.status == VideoStatus.DETECTING and video.message:
            return f"进行中 {video.progress}%"
        return status

    def _row_meta(self, video: VideoItem) -> str:
        if video.status == VideoStatus.DETECTING:
            return f"{video.progress}%"
        if video.status == VideoStatus.DONE:
            return f"{len(video.segments)} 段"
        return ""

    def _set_row_foreground(self, item: QListWidgetItem, video: VideoItem) -> None:
        color = {
            VideoStatus.WAITING: "#94a3b8",
            VideoStatus.DETECTING: "#2563eb",
            VideoStatus.DONE: "#059669" if not video.stale else "#d97706",
            VideoStatus.FAILED: "#dc2626",
            VideoStatus.CANCELLED: "#d97706",
        }[video.status]
        item.setForeground(QBrush(QColor(color)))

    def _on_queue_select_all(self, checked: bool) -> None:
        for index in range(self.file_list.count()):
            self.file_list.item(index).setSelected(checked)

    def remove_selected(self) -> None:
        removable: list[int] = []
        blocked = 0
        for index in range(self.file_list.count()):
            item = self.file_list.item(index)
            if not item.isSelected():
                continue
            video = self.items.get(item.data(Qt.ItemDataRole.UserRole))
            if video is not None and (
                video.status == VideoStatus.DETECTING or video.id == self._export_video_id
            ):
                blocked += 1
            else:
                removable.append(index)
        if blocked:
            QMessageBox.information(self, "提示", f"正在检测或导出的任务不能移除（跳过 {blocked} 个）")
        rows = sorted(removable, reverse=True)
        removed = 0
        for row in rows:
            item = self.file_list.takeItem(row)
            video_id = item.data(Qt.ItemDataRole.UserRole)
            if video_id in self.items:
                del self.items[video_id]
                self.order.remove(video_id)
                removed += 1
        if removed:
            self.append_log(f"已移除 {removed} 个视频")
            if self.file_list.count() > 0:
                self.file_list.setCurrentRow(min(self.file_list.currentRow(), self.file_list.count() - 1))
            else:
                self.current_id = None
                self.selected_segment_index = None
                self.first_strip.clear()
                self.candidate_strip.clear()
            self.update_controls()

    def clear_items(self) -> None:
        if self._busy():
            QMessageBox.information(self, "提示", "检测或导出进行中，不能清空列表")
            return
        self.items.clear()
        self.order.clear()
        self.file_list.clear()
        self.current_id = None
        self.selected_segment_index = None
        self.first_strip.clear()
        self.candidate_strip.clear()
        self.append_log("已清空视频列表")
        self.update_controls()

    def on_current_row_changed(self, row: int) -> None:
        if row < 0 or row >= self.file_list.count():
            self.current_id = None
            self.selected_segment_index = None
            self.first_strip.clear()
            self.candidate_strip.clear()
            self.update_controls()
            return
        item = self.file_list.item(row)
        self.current_id = item.data(Qt.ItemDataRole.UserRole)
        self.selected_segment_index = None
        self._reload_first_strip()
        self.candidate_strip.clear()
        self.update_controls()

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
                f"片段 {segment.index + 1:02d}",
                f"{self._format_ts(segment.start)} - {self._format_ts(segment.end)}",
                video.source,
                timestamp,
            )
            card.set_checked(segment.first_selected)
            self.first_strip.add_card(card)
        self.first_strip.set_selected_key(
            ("first", self.selected_segment_index) if self.selected_segment_index is not None else tuple()
        )

    def _reload_candidate_strip(self, segment_index: int) -> None:
        self.candidate_strip.clear()
        video = self._current_item()
        if video is None or not (0 <= segment_index < len(video.segments)):
            return
        segment = video.segments[segment_index]
        self.candidate_strip.begin_batch()
        try:
            for candidate in segment.candidates:
                card = ThumbnailCard(
                    ("candidate", segment_index, candidate.timestamp),
                    self._format_ts(candidate.timestamp) + (" · 首帧" if candidate.is_first else ""),
                    f"片段 {segment_index + 1}",
                    video.source,
                    candidate.timestamp,
                )
                card.set_checked(candidate.selected)
                self.candidate_strip.add_card(card, defer_thumbnail=True)
        finally:
            self.candidate_strip.end_batch()

    @staticmethod
    def _format_ts(seconds: float) -> str:
        total = max(0, int(seconds))
        hours, rem = divmod(total, 3600)
        minutes, secs = divmod(rem, 60)
        if hours:
            return f"{hours:02d}:{minutes:02d}:{secs:02d}"
        return f"{minutes:02d}:{secs:02d}"

    def _probe_fps(self, source: Path) -> float | None:
        try:
            reader = _video_io.TimedVideoReader.open(source)
            try:
                return reader.fps
            finally:
                reader.close()
        except Exception:
            return None

    def _build_candidates(self, video: VideoItem, segment: Segment) -> list:
        first = segment.first_timestamp if segment.first_timestamp is not None else segment.start
        if self.settings.candidate_all_frames:
            return sample_candidates(
                segment,
                first,
                self.settings.candidate_interval,
                all_frames=True,
                fps=self._probe_fps(video.source),
            )
        return sample_candidates(segment, first, self.settings.candidate_interval)

    def on_first_clicked(self, key: tuple) -> None:
        if key[0] != "first":
            return
        self.selected_segment_index = int(key[1])
        video = self._current_item()
        if video is not None and self.selected_segment_index < len(video.segments):
            segment = video.segments[self.selected_segment_index]
            if not segment.candidates:
                segment.candidates = self._build_candidates(video, segment)
        self._reload_candidate_strip(self.selected_segment_index)
        self.first_strip.set_selected_key(("first", self.selected_segment_index))
        self.update_controls()

    def on_first_double_clicked(self, key: tuple) -> None:
        if key[0] != "first":
            return
        video = self._current_item()
        if video is None:
            return
        segment_index = int(key[1])
        if segment_index >= len(video.segments):
            return
        timestamp = video.segments[segment_index].first_timestamp
        if timestamp is None:
            timestamp = video.segments[segment_index].start
        cards = self._strip_cards(self.first_strip)
        if not cards:
            return
        dialog = PreviewDialog(video.source, cards, f"片段首帧预览（{len(cards)} 张）", self)
        self._show_preview(dialog)

    def on_candidate_clicked(self, key: tuple) -> None:
        if key[0] != "candidate":
            return
        video = self._current_item()
        if video is None:
            return
        segment_index = int(key[1])
        if segment_index >= len(video.segments):
            return
        self.selected_segment_index = segment_index
        segment = video.segments[segment_index]
        if not segment.candidates:
            segment.candidates = self._build_candidates(video, segment)
            self._reload_candidate_strip(segment_index)
        self.first_strip.set_selected_key(("first", segment_index))
        self.candidate_strip.set_selected_key(key)
        self.update_controls()

    def on_candidate_double_clicked(self, key: tuple) -> None:
        if key[0] != "candidate":
            return
        video = self._current_item()
        if video is None:
            return
        segment_index = int(key[1])
        if segment_index >= len(video.segments):
            return
        cards = self._strip_cards(self.candidate_strip)
        if not cards:
            return
        dialog = PreviewDialog(video.source, cards, f"候选帧预览（{len(cards)} 张）", self)
        self._show_preview(dialog)

    @staticmethod
    def _strip_cards(strip: ThumbnailStrip) -> list[ThumbnailCard]:
        cards: list[ThumbnailCard] = []
        for index in range(strip.count()):
            item = strip.cards_layout.itemAt(index)
            widget = item.widget() if item is not None else None
            if isinstance(widget, ThumbnailCard):
                cards.append(widget)
        return cards

    def _show_preview(self, dialog: PreviewDialog) -> None:
        if self._preview_dialog is not None:
            with contextlib.suppress(RuntimeError):
                self._preview_dialog.close()
        self._preview_dialog = dialog
        dialog.show()

    def on_first_toggled(self, key: tuple, checked: bool) -> None:
        if key[0] != "first":
            return
        video = self._current_item()
        if video is None:
            return
        segment_index = int(key[1])
        if segment_index >= len(video.segments):
            return
        video.segments[segment_index].first_selected = checked
        self.update_controls()

    def on_candidate_toggled(self, key: tuple, checked: bool) -> None:
        if key[0] != "candidate":
            return
        video = self._current_item()
        if video is None:
            return
        segment_index = int(key[1])
        if segment_index >= len(video.segments):
            return
        timestamp = float(key[2])
        for candidate in video.segments[segment_index].candidates:
            if abs(candidate.timestamp - timestamp) < 1e-6:
                candidate.selected = checked
                self.update_controls()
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
        strategy_label = STRATEGY_LABELS.get(self.settings.strategy, self.settings.strategy)
        self.append_log(f"开始检测 {len(videos)} 个视频（策略：{strategy_label}）")
        self._detect_snapshots = {
            video.id: (video.status, video.progress, video.message, video.stale) for video in videos
        }
        self._detect_batch_ids = [video.id for video in videos]
        self._detect_done_ids = set()
        self._detect_had_failure = False
        # 同步置为检测中，避免 video_started 信号到达前出现可移除窗口（M1）
        for video in videos:
            video.status = VideoStatus.DETECTING
            video.progress = 0
            video.message = ""
            self._refresh_row(video)
        worker = DetectWorker(videos, self.settings, ffmpeg_path())
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self.on_detect_progress)
        worker.video_started.connect(self.on_video_started)
        worker.video_detected.connect(self.on_video_detected)
        worker.video_failed.connect(self.on_video_failed)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self.on_detect_finished)
        thread.destroyed.connect(self._on_detect_thread_destroyed)
        self.detect_worker = worker
        self.detect_thread = thread
        self.status_label.setText(f"正在检测 {len(videos)} 个视频")
        self.progress_bar.setValue(0)
        self.update_controls()
        thread.start()

    def on_detect_progress(self, video_id: str, percent: int, message: str) -> None:
        video = self.items.get(video_id)
        if video is not None:
            video.progress = percent
            video.message = message
            self._refresh_row(video)
            bucket = percent // 10
            last = self._progress_log_buckets.get(video_id, -1)
            if (
                percent >= 100
                or bucket != last
                or any(keyword in message for keyword in ("完成", "降级", "GPU", "回退"))
            ):
                self.append_log(f"{video.name}: {message}")
                self._progress_log_buckets[video_id] = bucket
        if self._detect_batch_ids:
            overall = self._overall_progress()
            if video is not None:
                self.status_label.setText(f"整体 {overall}%｜{video.name} {message}")
            else:
                self.status_label.setText(f"整体 {overall}%")
        else:
            overall = percent
            self.status_label.setText(message or f"检测进度 {percent}%")
        self.progress_bar.setValue(overall)

    def on_video_started(self, video_id: str) -> None:
        video = self.items.get(video_id)
        if video is None:
            return
        self._progress_log_buckets[video_id] = -1
        video.status = VideoStatus.DETECTING
        video.progress = 0
        video.message = ""
        self._refresh_row(video)

    def on_video_detected(self, video_id: str, segments: list) -> None:
        video = self.items.get(video_id)
        if video is None:
            return
        self._detect_done_ids.add(video_id)
        video.progress = 100
        video.segments = segments
        video.status = VideoStatus.DONE
        video.stale = False
        video.message = f"检测到 {len(segments)} 个片段"
        self._refresh_row(video)
        self.append_log(f"{video.name}: {video.message}")
        if video.id == self.current_id:
            self.selected_segment_index = None
            self.candidate_strip.clear()
            self._reload_first_strip()
        self.status_label.setText(f"整体 {self._overall_progress()}%")
        self.progress_bar.setValue(self._overall_progress())
        self.update_controls()

    def on_video_failed(self, video_id: str, message: str) -> None:
        video = self.items.get(video_id)
        if video is not None:
            self._detect_done_ids.add(video_id)
            snapshot = self._detect_snapshots.get(video_id)
            if message == "已取消":
                if snapshot is not None:
                    video.status, video.progress, video.message, video.stale = snapshot
                else:
                    video.status = VideoStatus.CANCELLED
                    video.progress = 0
                video.message = message
            else:
                video.status = VideoStatus.FAILED
                video.progress = 0
                video.stale = False
                video.segments = []
                video.message = message
                self._detect_had_failure = True
                if video.id == self.current_id:
                    self.selected_segment_index = None
                    self.first_strip.clear()
                    self.candidate_strip.clear()
            self._refresh_row(video)
            self.append_log(f"{video.name}: {message}")
        else:
            self.append_log(message)
        self.status_label.setText(f"整体 {self._overall_progress()}%｜{message}")
        self.progress_bar.setValue(self._overall_progress())
        self.update_controls()

    def on_detect_finished(self) -> None:
        self.detect_thread = None
        self._detect_batch_ids = []
        self._detect_done_ids = set()
        if self._detect_cancelled:
            self.status_label.setText("检测已取消")
            self.progress_bar.setValue(0)
            self.append_log("检测已取消")
            self._detect_cancelled = False
        elif self._detect_had_failure:
            self.status_label.setText("检测完成（部分失败）")
            self.progress_bar.setValue(0)
            self.append_log("检测任务结束（部分视频失败）")
        else:
            self.status_label.setText("检测完成")
            self.progress_bar.setValue(100)
            self.append_log("检测任务结束")
        self._detect_had_failure = False
        self._detect_snapshots.clear()
        self.update_controls()
        self._maybe_retry_close()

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
        self._start_export(video, all_first_frame_indexes(video.segments), set())

    def _start_export(
        self,
        video: VideoItem,
        selected_first: set[int],
        selected_candidates: set[tuple[int, float]],
    ) -> None:
        if self.export_thread is not None:
            return
        target = self.custom_output_dir if self.custom_output_dir is not None else output_dir()
        worker = ExportWorker(
            video.source,
            copy.deepcopy(video.segments),
            copy.deepcopy(self.settings),
            target,
            selected_first,
            selected_candidates,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self.on_export_progress)
        self._export_target = target
        worker.finished.connect(self.on_export_finished)
        worker.failed.connect(self.on_export_failed)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self.on_export_thread_finished)
        thread.destroyed.connect(self._on_export_thread_destroyed)
        self.export_worker = worker
        self.export_thread = thread
        self._export_video_id = video.id
        self.status_label.setText("正在导出…")
        self.progress_bar.setValue(0)
        self.update_controls()
        thread.start()

    def on_export_progress(self, percent: int, message: str) -> None:
        self.status_label.setText(message)
        self.progress_bar.setValue(percent)

    def on_export_finished(self, ok: int, failed: int) -> None:
        worker = self.export_worker
        target = worker.target_dir if worker is not None else (self._export_target or output_dir())
        if worker is not None and worker.cancelled:
            self.status_label.setText(f"导出已取消：已导出 {ok} 张")
            self.append_log(f"导出已取消：已导出 {ok} 张，目录 {target}")
            self.progress_bar.setValue(0)
            return
        if failed > 0:
            self.status_label.setText(f"导出失败：成功 {ok} 张，失败 {failed} 张")
            self.append_log(f"导出失败：成功 {ok} 张，失败 {failed} 张，目录 {target}")
            self.progress_bar.setValue(0)
            return
        self.status_label.setText(f"导出完成：成功 {ok} 张")
        self.progress_bar.setValue(100)
        self.append_log(f"导出完成：成功 {ok} 张，目录 {target}")

    def on_export_failed(self, message: str) -> None:
        self.status_label.setText("导出失败")
        self.progress_bar.setValue(0)
        self.append_log(message)

    def on_export_thread_finished(self) -> None:
        self.export_thread = None
        self._export_video_id = None
        self.update_controls()
        self._maybe_retry_close()

    def cancel_batch(self) -> None:
        if self.detect_worker is not None:
            self.detect_worker.cancel()
            self._detect_cancelled = True
            self.status_label.setText("正在取消检测…")
            self.append_log("正在取消检测…")
        if self.export_worker is not None:
            self.export_worker.cancel()
            self.status_label.setText("正在取消导出…")
            self.append_log("正在取消导出…")

    def choose_output_dir(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self,
            "选择输出目录",
            str(self.custom_output_dir if self.custom_output_dir is not None else output_dir()),
        )
        if directory:
            self.custom_output_dir = Path(directory)
            self.append_log(f"输出目录：{self.custom_output_dir}")

    def open_output_dir(self) -> None:
        target = self.custom_output_dir if self.custom_output_dir is not None else output_dir()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "提示", f"无法创建输出目录：{exc}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            QMessageBox.warning(self, "提示", f"无法打开目录：{target}")

    def save_current_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "保存预设", "预设名称：")
        if not ok or not name.strip():
            return
        self._sync_settings_from_controls()
        try:
            save_preset(name.strip(), self.settings, self.append_log)
        except OSError as exc:
            QMessageBox.warning(self, "提示", f"保存预设失败：{exc}")
            return
        self.refresh_preset_combo()

    def delete_current_preset(self) -> None:
        name = self.preset_combo.currentData()
        if not name:
            QMessageBox.information(self, "提示", "请先选择要删除的预设")
            return
        try:
            delete_preset(str(name), self.append_log)
        except OSError as exc:
            QMessageBox.warning(self, "提示", f"删除预设失败：{exc}")
            return
        self.refresh_preset_combo()

    def apply_selected_preset(self, _index: int) -> None:
        name = self.preset_combo.currentData()
        if not name:
            return
        presets = load_presets()
        if name not in presets:
            QMessageBox.warning(self, "提示", f"预设不存在：{name}")
            return
        self.settings = presets[name]
        self._apply_settings_to_controls()
        self.on_processing_options_changed()
        self._save_settings_with_notice()
        self.append_log(f"已加载参数预设：{name}")

    def _sync_settings_from_controls(self) -> None:
        self.settings.strategy = str(self.strategy_combo.currentData())
        self.settings.sensitivity = str(self.sensitivity_combo.currentData())
        self.settings.sensitivity_value = self.sensitivity_value_spin.value()
        self.settings.min_segment_seconds = self.min_segment_spin.value()
        self.settings.candidate_interval = self.interval_spin.value()
        self.settings.candidate_all_frames = self.all_frames_check.isChecked()
        self.settings.first_frame_filter = self.filter_check.isChecked()
        self.settings.black_threshold = float(self.black_spin.value())
        self.settings.bright_threshold = float(self.bright_spin.value())
        self.settings.blur_threshold = float(self.blur_spin.value())
        self.settings.export_format = str(self.format_combo.currentData())

    def _apply_settings_to_controls(self) -> None:
        if self.settings.strategy == DetectionStrategy.FFMPEG.value and ffmpeg_path() is None:
            self.settings.strategy = DetectionStrategy.HISTOGRAM.value
            self.append_log("预设使用 ffmpeg scene，但随包缺少 ffmpeg，已回退为直方图差异")
        self._loading_settings = True
        try:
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
            self.all_frames_check.setChecked(self.settings.candidate_all_frames)
            self.filter_check.setChecked(self.settings.first_frame_filter)
            self.black_spin.setValue(int(self.settings.black_threshold))
            self.bright_spin.setValue(int(self.settings.bright_threshold))
            self.blur_spin.setValue(int(self.settings.blur_threshold))
            for index in range(self.format_combo.count()):
                if self.format_combo.itemData(index) == self.settings.export_format:
                    self.format_combo.setCurrentIndex(index)
                    break
            # 先按策略设好量纲，再写回数值，避免自定义值被旧量纲截断
            self._configure_sensitivity_spin(self.settings.strategy)
            self._custom_threshold = self._settings_has_custom_threshold()
            self.sensitivity_value_spin.setValue(self.settings.sensitivity_value)
        finally:
            self._loading_settings = False
        self._update_sensitivity_hint()

    def _settings_has_custom_threshold(self) -> bool:
        strategy = self.settings.strategy
        if strategy == DetectionStrategy.COMBINED.value:
            return False
        thresholds = SENSITIVITY_THRESHOLDS.get(strategy)
        if thresholds is None:
            return False
        level_threshold = thresholds.get(self.settings.sensitivity, thresholds["medium"])
        return abs(self.settings.sensitivity_value - level_threshold) > 1e-6

    def on_processing_options_changed(self, *_args) -> None:
        if self._loading_settings:
            return
        old_key = self._last_detection_key
        self._sync_settings_from_controls()
        new_key = self._detection_key(self.settings)
        self._last_detection_key = new_key
        if old_key is not None and new_key != old_key:
            current = self._current_item()
            if current is not None and current.segments and not current.stale:
                current.stale = True
                self._refresh_row(current)
                self.append_log("检测参数已变更，当前视频结果标记为已过期，请重新检测后导出")
        current = self._current_item()
        if current is not None and current.segments:
            interval_changed = abs(
                (self._last_interval if self._last_interval is not None else -1.0)
                - self.settings.candidate_interval
            ) > 1e-6
            all_frames_changed = (
                self._last_all_frames is None
                or self._last_all_frames != self.settings.candidate_all_frames
            )
            if interval_changed or all_frames_changed:
                for segment in current.segments:
                    if segment.index == self.selected_segment_index:
                        segment.candidates = self._build_candidates(current, segment)
                    else:
                        segment.candidates = []
                if self.selected_segment_index is not None:
                    self._reload_candidate_strip(self.selected_segment_index)
                self.append_log("候选帧参数已变更，候选帧已重新生成")
        self._last_interval = self.settings.candidate_interval
        self._last_all_frames = self.settings.candidate_all_frames
        self._save_settings_with_notice()
        self.update_controls()

    def _save_settings_with_notice(self) -> None:
        if save_settings(self.settings):
            self._settings_save_failed_reported = False
        elif not self._settings_save_failed_reported:
            self._settings_save_failed_reported = True
            self.append_log("设置保存失败，请检查状态目录权限")

    def _reset_warning_callback(self) -> None:
        if _video_io.warning_callback == self._warning_bridge.warning.emit:
            _video_io.warning_callback = None

    def _detection_key(self, settings: DetectionSettings) -> tuple:
        return (
            settings.strategy,
            settings.sensitivity,
            settings.sensitivity_value,
            settings.min_segment_seconds,
            settings.first_frame_filter,
            settings.black_threshold,
            settings.bright_threshold,
            settings.blur_threshold,
        )

    def _refresh_ffmpeg_strategy(self) -> None:
        ffmpeg = ffmpeg_path()
        for index in range(self.strategy_combo.count()):
            if self.strategy_combo.itemData(index) == DetectionStrategy.FFMPEG.value:
                available = ffmpeg is not None
                self.strategy_combo.model().item(index).setEnabled(available)
                self.strategy_combo.setItemData(
                    index,
                    "未找到随包 ffmpeg，该策略不可用；组合策略仍可使用 OpenCV 子策略" if not available else "",
                    Qt.ItemDataRole.ToolTipRole,
                )
        if ffmpeg is None:
            self.ffmpeg_warning.setText("未找到随包 ffmpeg，ffmpeg scene 策略不可用")
            self.ffmpeg_warning.show()
        else:
            self.ffmpeg_warning.clear()
            self.ffmpeg_warning.hide()

    def _refresh_scenedetect_strategy(self) -> None:
        available = scenedetect_available()
        for index in range(self.strategy_combo.count()):
            if self.strategy_combo.itemData(index) in {
                DetectionStrategy.SCENEDETECT.value,
                DetectionStrategy.SCENEDETECT_ADAPTIVE.value,
            }:
                self.strategy_combo.model().item(index).setEnabled(available)
                self.strategy_combo.setItemData(
                    index,
                    "" if available else "未安装 PySceneDetect / PyAV，该策略不可用",
                    Qt.ItemDataRole.ToolTipRole,
                )

    def update_controls(self) -> None:
        busy = self._busy()
        has_items = bool(self.order)
        current = self._current_item()
        selected_count = sum(
            1 for index in range(self.file_list.count()) if self.file_list.item(index).isSelected()
        )
        self.queue_select_all.blockSignals(True)
        self.queue_select_all.setChecked(self.file_list.count() > 0 and selected_count == self.file_list.count())
        self.queue_select_all.blockSignals(False)
        self.queue_remove_button.setEnabled(has_items)
        self.queue_title.setText(f"视频列表（{len(self.order)}）")
        self.preview_count.setText(
            f"共 {len(current.segments)} 段" if current is not None and current.segments else ""
        )
        self.preview_title.setText(f"分镜预览（{current.name}）" if current is not None else "分镜预览")
        self.output_dir_label.setText(
            str(self.custom_output_dir if self.custom_output_dir is not None else output_dir())
        )
        has_result = (
            current is not None
            and current.status == VideoStatus.DONE
            and not current.stale
        )
        has_first_selection = bool(
            current is not None
            and any(segment.first_selected for segment in current.segments)
        )
        has_candidate_selection = bool(
            current is not None
            and any(candidate.selected for segment in current.segments for candidate in segment.candidates)
        )
        has_any_segments = bool(current is not None and current.segments)
        self.add_files_button.setEnabled(not busy)
        self.add_folder_button.setEnabled(not busy)
        self.remove_button.setEnabled(has_items)
        self.clear_button.setEnabled(has_items and not busy)
        self.detect_current_button.setEnabled(current is not None and not busy)
        self.detect_all_button.setEnabled(has_items and not busy)
        self.cancel_button.setEnabled(busy)
        self.output_button.setEnabled(not busy)
        self.open_output_button.setEnabled(not busy)
        self.first_strip.setEnabled(has_result)
        self.candidate_strip.setEnabled(has_result)
        self.export_selected_button.setEnabled(has_result and (has_first_selection or has_candidate_selection))
        self.export_all_button.setEnabled(has_result and has_any_segments)
        self.save_preset_button.setEnabled(not busy)
        self.delete_preset_button.setEnabled(not busy)
        for widget in (
            self.strategy_combo,
            self.sensitivity_combo,
            self.sensitivity_value_spin,
            self.min_segment_spin,
            self.interval_spin,
            self.all_frames_check,
            self.filter_check,
            self.black_spin,
            self.bright_spin,
            self.blur_spin,
            self.format_combo,
            self.preset_combo,
        ):
            widget.setEnabled(not busy)
        self.interval_spin.setEnabled(not busy and not self.all_frames_check.isChecked())

    def _busy(self) -> bool:
        return self.detect_thread is not None or self.export_thread is not None

    def _overall_progress(self) -> int:
        if not self._detect_batch_ids:
            return 0
        total = len(self._detect_batch_ids)
        done_sum = 0
        for video_id in self._detect_batch_ids:
            if video_id in self._detect_done_ids:
                done_sum += 100
                continue
            video = self.items.get(video_id)
            done_sum += min(100, video.progress if video is not None else 0)
        return int(done_sum / total)

    def _on_detect_thread_destroyed(self, _obj=None) -> None:
        with contextlib.suppress(RuntimeError):
            self.detect_worker = None

    def _on_export_thread_destroyed(self, _obj=None) -> None:
        with contextlib.suppress(RuntimeError):
            self.export_worker = None

    def _configure_sensitivity_spin(self, strategy: str) -> None:
        self.sensitivity_value_spin.blockSignals(True)
        try:
            if strategy == DetectionStrategy.EDGE.value:
                self.sensitivity_value_spin.setRange(0.0, 100.0)
                self.sensitivity_value_spin.setSingleStep(1.0)
                self.sensitivity_value_spin.setDecimals(1)
            elif strategy == DetectionStrategy.SCENEDETECT.value:
                self.sensitivity_value_spin.setRange(5.0, 50.0)
                self.sensitivity_value_spin.setSingleStep(1.0)
                self.sensitivity_value_spin.setDecimals(0)
            elif strategy == DetectionStrategy.SCENEDETECT_ADAPTIVE.value:
                self.sensitivity_value_spin.setRange(0.5, 10.0)
                self.sensitivity_value_spin.setSingleStep(0.5)
                self.sensitivity_value_spin.setDecimals(1)
            else:
                self.sensitivity_value_spin.setRange(0.0, 1.0)
                self.sensitivity_value_spin.setSingleStep(0.01)
                self.sensitivity_value_spin.setDecimals(2)
        finally:
            self.sensitivity_value_spin.blockSignals(False)

    def _update_sensitivity_hint(self) -> None:
        if self._loading_settings:
            return
        strategy = str(self.strategy_combo.currentData())
        if strategy == DetectionStrategy.COMBINED.value:
            self._custom_threshold = False
        self._configure_sensitivity_spin(strategy)
        if strategy != DetectionStrategy.COMBINED.value and not self._custom_threshold:
            level = str(self.sensitivity_combo.currentData())
            thresholds = SENSITIVITY_THRESHOLDS.get(strategy, {})
            value = thresholds.get(level, thresholds.get("medium"))
            if value is not None:
                self.sensitivity_value_spin.blockSignals(True)
                self.sensitivity_value_spin.setValue(float(value))
                self.sensitivity_value_spin.blockSignals(False)
        hints = {
            DetectionStrategy.HISTOGRAM.value: "阈值（低/中/高）：0.25 / 0.35 / 0.50",
            DetectionStrategy.EDGE.value: "阈值（低/中/高）：12 / 22 / 36",
            DetectionStrategy.FFMPEG.value: "scene 阈值（低/中/高）：0.25 / 0.35 / 0.50",
            DetectionStrategy.COMBINED.value: "组合策略：各子策略使用各自的阈值",
            DetectionStrategy.SCENEDETECT.value:
                "ContentDetector 阈值（低/中/高）：35 / 27 / 18（越小越灵敏）",
            DetectionStrategy.SCENEDETECT_ADAPTIVE.value:
                "AdaptiveDetector 阈值（低/中/高）：4.0 / 3.0 / 2.0（越小越灵敏）",
        }
        self.sensitivity_hint.setText(hints.get(strategy, ""))
        strategy_hints = {
            DetectionStrategy.HISTOGRAM.value: "基于画面直方图变化检测镜头边界",
            DetectionStrategy.EDGE.value: "基于像素/边缘差异检测镜头边界",
            DetectionStrategy.FFMPEG.value: "使用 ffmpeg scene 滤镜检测镜头边界",
            DetectionStrategy.COMBINED.value: "组合多种策略，结果更稳定",
            DetectionStrategy.SCENEDETECT.value:
                "PySceneDetect ContentDetector：按画面内容差异检测硬切换/镜头边界（推荐）",
            DetectionStrategy.SCENEDETECT_ADAPTIVE.value:
                "PySceneDetect AdaptiveDetector：滚动窗口自适应阈值，适合运镜/抖动较多的视频",
            DetectionStrategy.ADAPTIVE.value: "滑动窗口均值+标准差自适应检测（易受画面运动影响）",
        }
        self.strategy_hint.setText(strategy_hints.get(strategy, ""))

    def _on_sensitivity_value_changed(self, value: float) -> None:
        if self._loading_settings:
            return
        strategy = str(self.strategy_combo.currentData())
        if strategy == DetectionStrategy.COMBINED.value:
            return
        self._custom_threshold = True
        thresholds = SENSITIVITY_THRESHOLDS.get(strategy, {})
        best = None
        best_diff = float("inf")
        for label, threshold in thresholds.items():
            diff = abs(float(value) - threshold)
            if diff < best_diff:
                best_diff = diff
                best = label
        if best is not None:
            index = self.sensitivity_combo.findData(best)
            if index >= 0:
                self.sensitivity_combo.blockSignals(True)
                self.sensitivity_combo.setCurrentIndex(index)
                self.sensitivity_combo.blockSignals(False)

    def _on_strategy_changed(self, *_args) -> None:
        if self._loading_settings:
            return
        # 策略切换时丢弃跨策略沿用的自定义值，按当前档位阈值重置
        self._custom_threshold = False
        self._update_sensitivity_hint()

    def _on_sensitivity_level_changed(self, *_args) -> None:
        if self._loading_settings:
            return
        strategy = str(self.strategy_combo.currentData())
        if strategy == DetectionStrategy.COMBINED.value:
            return
        self._custom_threshold = False
        level = str(self.sensitivity_combo.currentData())
        thresholds = SENSITIVITY_THRESHOLDS.get(strategy, {})
        value = thresholds.get(level, thresholds.get("medium"))
        if value is not None:
            self.sensitivity_value_spin.blockSignals(True)
            self.sensitivity_value_spin.setValue(float(value))
            self.sensitivity_value_spin.blockSignals(False)
        self._update_sensitivity_hint()

    def _maybe_retry_close(self) -> None:
        if self._closing_after_cancel and not self._busy():
            QTimer.singleShot(0, self.retry_close_after_cancel)

    def retry_close_after_cancel(self) -> None:
        self._close_retry_scheduled = False
        if not self._busy():
            self._closing_after_cancel = False
            self.close()
        elif not self._close_retry_scheduled:
            self._close_retry_scheduled = True
            QTimer.singleShot(100, self.retry_close_after_cancel)

    def append_log(self, message: str) -> None:
        safe_message = message.replace("\r", "\\r").replace("\n", "\\n")
        line = f"{time.strftime('%H:%M:%S')} {safe_message}"
        self.log_output.appendPlainText(line)
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError as exc:
            print(f"警告：日志写入失败 {self._log_path}：{exc}", file=sys.stderr)
            self.log_output.appendPlainText(f"⚠ 日志文件写入失败：{exc}")

    def closeEvent(self, event) -> None:
        if self._busy():
            event.ignore()
            self.cancel_batch()
            self.status_label.setText("正在取消任务")
            self._closing_after_cancel = True
            if not self._close_retry_scheduled:
                self._close_retry_scheduled = True
                QTimer.singleShot(100, self.retry_close_after_cancel)
            return
        self._reset_warning_callback()
        self._save_settings_with_notice()
        super().closeEvent(event)
