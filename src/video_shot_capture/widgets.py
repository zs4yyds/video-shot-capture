from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

import cv2
from PySide6.QtCore import QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .sampler import extract_frame


def frame_to_qimage(frame) -> QImage:
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    height, width = rgb.shape[:2]
    return QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888).copy()


def thumbnail_qimage(frame, max_width: int = 260) -> QImage:
    height, width = frame.shape[:2]
    if width > max_width:
        scale = max_width / width
        frame = cv2.resize(frame, (max_width, max(1, int(height * scale))), interpolation=cv2.INTER_AREA)
    return frame_to_qimage(frame)


class _ThumbnailTask(QRunnable):
    def __init__(self, video_path: Path, timestamp: float, card: ThumbnailCard, generation: int) -> None:
        super().__init__()
        self.video_path = video_path
        self.timestamp = timestamp
        self.card = card
        self.generation = generation

    def run(self) -> None:
        if self.card.generation != self.generation:
            return
        frame = extract_frame(self.video_path, self.timestamp)
        if frame is None:
            return
        if self.card.generation != self.generation:
            return
        with contextlib.suppress(RuntimeError):
            # 卡片已在任务完成前被清除（例如切换视频或片段）
            self.card.thumbnail_ready.emit(thumbnail_qimage(frame))


class ThumbnailCard(QFrame):
    clicked = Signal(tuple)
    double_clicked = Signal(tuple)
    toggled = Signal(tuple, bool)
    thumbnail_ready = Signal(QImage)

    def __init__(self, key: tuple[Any, ...], title: str, subtitle: str, video_path: Path, timestamp: float) -> None:
        super().__init__()
        self.key = key
        self.video_path = video_path
        self.timestamp = timestamp
        self.generation = 0
        self.setObjectName("ThumbnailCard")
        self.setFixedWidth(170)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.checkbox = QCheckBox(title)
        self.checkbox.setChecked(False)
        self.checkbox.stateChanged.connect(self._on_checkbox_changed)
        layout.addWidget(self.checkbox)

        self.image_label = QLabel("加载中…")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setFixedSize(150, 80)
        self.image_label.setStyleSheet("background: #f1f5f9; border: 1px solid #d8e0eb;")
        layout.addWidget(self.image_label)

        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("TaskMeta")
        subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(subtitle_label)

        self.thumbnail_ready.connect(self._set_thumbnail)

    def _schedule_thumbnail(self) -> None:
        QThreadPool.globalInstance().start(_ThumbnailTask(self.video_path, self.timestamp, self, self.generation))

    def _set_thumbnail(self, image: QImage) -> None:
        pixmap = QPixmap.fromImage(image).scaled(
            self.image_label.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.image_label.setPixmap(pixmap)

    def _on_checkbox_changed(self, state: int) -> None:
        self.toggled.emit(self.key, state == Qt.CheckState.Checked.value)

    def set_checked(self, checked: bool) -> None:
        self.checkbox.blockSignals(True)
        self.checkbox.setChecked(checked)
        self.checkbox.blockSignals(False)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:
        self.clicked.emit(self.key)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_clicked.emit(self.key)
        super().mouseDoubleClickEvent(event)


class ThumbnailStrip(QWidget):
    clicked = Signal(tuple)
    double_clicked = Signal(tuple)
    toggled = Signal(tuple, bool)

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        QThreadPool.globalInstance().setMaxThreadCount(max(8, QThreadPool.globalInstance().maxThreadCount()))
        self._generation = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        header = QHBoxLayout()
        title_label = QLabel(title)
        title_label.setObjectName("PanelTitle")
        header.addWidget(title_label)
        header.addStretch(1)
        self.select_all_check = QCheckBox("全选")
        self.select_all_check.toggled.connect(self._on_select_all_toggled)
        header.addWidget(self.select_all_check)
        layout.addLayout(header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumHeight(150)
        self.container = QWidget()
        self.cards_layout = QHBoxLayout(self.container)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(8)
        self.cards_layout.addStretch(1)
        self.scroll.setWidget(self.container)
        layout.addWidget(self.scroll, 1)

    def clear(self) -> None:
        self._generation += 1
        self.select_all_check.blockSignals(True)
        self.select_all_check.setChecked(False)
        self.select_all_check.blockSignals(False)
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                if isinstance(widget, ThumbnailCard):
                    # 使在途缩略图任务提前失效（generation 校验不通过）
                    widget.generation = -1
                widget.setParent(None)
                widget.deleteLater()
        self.cards_layout.addStretch(1)

    def _on_select_all_toggled(self, checked: bool) -> None:
        for index in range(self.cards_layout.count() - 1):
            item = self.cards_layout.itemAt(index)
            card = item.widget() if item is not None else None
            if isinstance(card, ThumbnailCard):
                card.set_checked(checked)
                card.toggled.emit(card.key, checked)

    def add_card(self, card: ThumbnailCard) -> None:
        self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)
        card.generation = self._generation
        card.clicked.connect(self.clicked)
        card.double_clicked.connect(self.double_clicked)
        card.toggled.connect(self.toggled)
        # generation 必须在调度缩略图任务前就位，否则任务里的
        # generation 校验会判定为过期并直接返回（H1 回归）
        card._schedule_thumbnail()

    def set_selected_key(self, key: tuple) -> None:
        for index in range(self.cards_layout.count() - 1):
            item = self.cards_layout.itemAt(index)
            card = item.widget() if item is not None else None
            if isinstance(card, ThumbnailCard):
                card.set_selected(card.key == key)

    def count(self) -> int:
        return self.cards_layout.count() - 1
