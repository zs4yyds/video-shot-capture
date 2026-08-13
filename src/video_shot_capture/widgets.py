from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

import cv2
from PySide6.QtCore import QPoint, QRect, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .sampler import extract_frame, extract_thumbnail
from .video_io import TimedVideoReader


def frame_to_qimage(frame) -> QImage:
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    height, width = rgb.shape[:2]
    return QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888).copy()


def thumbnail_qimage(frame, max_width: int = 960) -> QImage:
    height, width = frame.shape[:2]
    if width > max_width:
        scale = max_width / width
        frame = cv2.resize(frame, (max_width, max(1, int(height * scale))), interpolation=cv2.INTER_AREA)
    return frame_to_qimage(frame)


class VideoRowWidget(QWidget):
    """视频队列行：名称 + 状态徽章 + 附加信息。"""

    def __init__(self, name: str, status_text: str = "等待", status: str = "waiting", meta: str = "") -> None:
        super().__init__()
        self.setObjectName("VideoRow")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 5, 4, 5)
        layout.setSpacing(8)
        # 徽章高度与上下边距刚好等于行高时，下缘字形（如下划线）会被裁掉，留出余量
        self.setMinimumHeight(32)

        self.name_label = QLabel(name)
        self.name_label.setObjectName("VideoRowName")
        # 名称可压缩并让位给徽章；过长时由 _elide 省略，避免撑出横向滚动条
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.name_label.setMinimumWidth(48)
        layout.addWidget(self.name_label, 1)

        self.meta_label = QLabel(meta)
        self.meta_label.setObjectName("VideoRowMeta")
        self.meta_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.meta_label)

        self.badge = QLabel(status_text)
        self.badge.setObjectName("VideoRowBadge")
        # 徽章不被压缩：状态是关键信息，不能被长文件名挤掉
        self.badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.badge)
        self._full_name = name
        self.set_status(status, status_text)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide_name()

    def _elide_name(self) -> None:
        """按当前可用宽度中间省略文件名，保留头部与扩展名。"""
        available = self.name_label.width()
        if available <= 0:
            return
        metrics = self.name_label.fontMetrics()
        self.name_label.setText(
            metrics.elidedText(self._full_name, Qt.TextElideMode.ElideMiddle, available)
        )

    def update_row(self, name: str, status: str, status_text: str, meta: str) -> None:
        self._full_name = name
        self._elide_name()
        self.meta_label.setText(meta)
        self.set_status(status, status_text)

    def set_status(self, status: str, status_text: str) -> None:
        self.badge.setText(status_text)
        self.badge.setStyleSheet(theme.badge_qss(status))
        # 名称也跟随状态着色：原先由 QListWidgetItem 的前景色承担，
        # 现在 item 不再绘制文本，改由本控件呈现。
        self.name_label.setStyleSheet(f"color: {theme.row_status_color(status)}; font-weight: 600;")


class FlowLayout(QLayout):
    """自动换行布局：按可用宽度排列多列，超出则纵向滚动。"""

    def __init__(self, parent: QWidget | None = None, h_spacing: int = 8, v_spacing: int = 8) -> None:
        super().__init__(parent)
        self.h_spacing = h_spacing
        self.v_spacing = v_spacing
        self._items: list[QLayoutItem] = []

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y = effective.x(), effective.y()
        line_height = 0
        for item in self._items:
            widget = item.widget()
            if widget is None:
                continue
            hint = widget.sizeHint()
            next_x = x + hint.width() + self.h_spacing
            if next_x - self.h_spacing > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y += line_height + self.v_spacing
                next_x = x + hint.width() + self.h_spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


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
        frame = extract_thumbnail(self.video_path, self.timestamp)
        if frame is None:
            frame = extract_frame(self.video_path, self.timestamp)
        if frame is None:
            return
        if self.card.generation != self.generation:
            return
        with contextlib.suppress(RuntimeError):
            # 卡片已在任务完成前被清除（例如切换视频或片段）
            self.card.thumbnail_ready.emit(thumbnail_qimage(frame))


class _BatchThumbnailTask(QRunnable):
    """批量候选帧缩略图：单次打开视频流式解码，避免每帧一个 ffmpeg 进程。"""

    def __init__(self, cards: list[ThumbnailCard], generation: int) -> None:
        super().__init__()
        self.cards = cards
        self.generation = generation

    def run(self) -> None:
        if not self.cards:
            return
        groups: dict[Path, list[ThumbnailCard]] = {}
        for card in self.cards:
            groups.setdefault(card.video_path, []).append(card)
        for video_path, cards in groups.items():
            cards.sort(key=lambda card: card.timestamp)
            try:
                self._stream_cards(video_path, cards)
            except Exception:
                self._fallback_cards(cards)

    def _stream_cards(self, video_path: Path, cards: list[ThumbnailCard]) -> None:
        if any(card.generation != self.generation for card in cards):
            return
        first_ms = max(0.0, cards[0].timestamp * 1000.0)
        reader = TimedVideoReader.open(video_path, start_ms=first_ms)
        try:
            frame = None
            position = -1.0
            for card in cards:
                if card.generation != self.generation:
                    continue
                target = card.timestamp
                while True:
                    if frame is not None and (position < 0 or position >= target - 0.02):
                        break
                    ok, frame = reader.read()
                    if not ok or frame is None:
                        frame = None
                        break
                    position = float(reader.cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0) / 1000.0
                    if position <= 0:
                        break
                if frame is None:
                    continue
                with contextlib.suppress(RuntimeError):
                    card.thumbnail_ready.emit(thumbnail_qimage(frame))
                frame = None
        finally:
            reader.close()

    def _fallback_cards(self, cards: list[ThumbnailCard]) -> None:
        for card in cards:
            if card.generation != self.generation:
                continue
            frame = extract_thumbnail(card.video_path, card.timestamp)
            if frame is None:
                frame = extract_frame(card.video_path, card.timestamp)
            if frame is None:
                continue
            with contextlib.suppress(RuntimeError):
                card.thumbnail_ready.emit(thumbnail_qimage(frame))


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
        self._thumbnail_image: QImage | None = None
        self.setObjectName("ThumbnailCard")
        self.setFixedWidth(170)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._zoom = 1.0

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
        self.image_label.setStyleSheet(theme.thumbnail_placeholder_qss())
        layout.addWidget(self.image_label)

        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("TaskMeta")
        subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(subtitle_label)

        self.thumbnail_ready.connect(self._set_thumbnail)

    def set_zoom(self, factor: float) -> None:
        self._zoom = max(0.6, min(2.5, float(factor)))
        width = max(90, int(170 * self._zoom))
        image_width = max(70, int(150 * self._zoom))
        image_height = max(40, int(80 * self._zoom))
        self.setFixedWidth(width)
        self.image_label.setFixedSize(image_width, image_height)
        self._render_thumbnail()

    def _schedule_thumbnail(self) -> None:
        QThreadPool.globalInstance().start(_ThumbnailTask(self.video_path, self.timestamp, self, self.generation))

    def _set_thumbnail(self, image: QImage) -> None:
        if self.generation < 0:
            return
        self._thumbnail_image = image
        self._render_thumbnail()

    def _render_thumbnail(self) -> None:
        if self._thumbnail_image is None:
            return
        pixmap = QPixmap.fromImage(self._thumbnail_image).scaled(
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

    def __init__(self, title: str, parent: QWidget | None = None, vertical: bool = False) -> None:
        super().__init__(parent)
        self.vertical = vertical
        QThreadPool.globalInstance().setMaxThreadCount(
            min(4, max(2, QThreadPool.globalInstance().maxThreadCount()))
        )
        self._generation = 0
        self._pending_batch: list[ThumbnailCard] = []
        self._zoom = 1.0
        # 懒加载：卡片数量大时先只挂载一部分，滚动到底再追加，避免 UI 卡死
        self._lazy_cards: list[ThumbnailCard] = []
        self._lazy_initial = 160
        self._lazy_batch = 120
        self._loading_lazy = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        header = QHBoxLayout()
        title_label = QLabel(title)
        title_label.setObjectName("PanelTitle")
        header.addWidget(title_label)
        header.addStretch(1)
        self.zoom_hint = QLabel("Ctrl+滚轮缩放")
        self.zoom_hint.setObjectName("TaskMeta")
        header.addWidget(self.zoom_hint)
        self.select_all_check = QCheckBox("全选")
        self.select_all_check.toggled.connect(self._on_select_all_toggled)
        header.addWidget(self.select_all_check)
        layout.addLayout(header)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("StripScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumHeight(220 if vertical else 150)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.container = QWidget()
        self.cards_layout = FlowLayout(self.container, h_spacing=8, v_spacing=8)
        self.cards_layout.setContentsMargins(8, 8, 8, 8)
        self.scroll.setWidget(self.container)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll_value_changed)
        layout.addWidget(self.scroll, 1)

    def clear(self) -> None:
        self._generation += 1
        self._pending_batch = []
        lazy_cards = self._lazy_cards
        self._lazy_cards = []
        self.select_all_check.blockSignals(True)
        self.select_all_check.setChecked(False)
        self.select_all_check.blockSignals(False)
        cards: list[ThumbnailCard] = []
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                if isinstance(widget, ThumbnailCard):
                    # 使在途缩略图任务提前失效（generation 校验不通过）
                    widget.generation = -1
                    cards.append(widget)
                else:
                    widget.setParent(None)
                    widget.deleteLater()
        # 先让在途任务收尾并排空已入队的图片信号，再销毁卡片，
        # 避免 deleteLater 与后台信号竞争导致 Windows access violation
        QApplication.processEvents()
        QThreadPool.globalInstance().waitForDone(1000)
        QApplication.processEvents()
        for card in cards:
            card.setParent(None)
            card.deleteLater()
        for card in lazy_cards:
            card.setParent(None)
            card.deleteLater()

    def _all_cards(self) -> list[ThumbnailCard]:
        cards: list[ThumbnailCard] = []
        for index in range(self.cards_layout.count()):
            item = self.cards_layout.itemAt(index)
            card = item.widget() if item is not None else None
            if isinstance(card, ThumbnailCard):
                cards.append(card)
        cards.extend(self._lazy_cards)
        return cards

    def lazy_cards(self) -> list[ThumbnailCard]:
        """尚未挂载到布局的懒加载卡片（供预览/全选等逻辑访问全部卡片）。"""
        return list(self._lazy_cards)

    def total_count(self) -> int:
        return self.cards_layout.count() + len(self._lazy_cards)

    def _on_scroll_value_changed(self, value: int) -> None:
        sb = self.scroll.verticalScrollBar()
        if sb.maximum() - value < 500:
            self._load_lazy_batch()

    def _load_lazy_batch(self) -> None:
        if self._loading_lazy or not self._lazy_cards:
            return
        self._loading_lazy = True
        try:
            self.begin_batch()
            added = 0
            while self._lazy_cards and added < self._lazy_batch:
                card = self._lazy_cards.pop(0)
                self._attach_card(card, defer_thumbnail=True)
                added += 1
            self.end_batch()
            QApplication.processEvents()
        finally:
            self._loading_lazy = False

    def _on_select_all_toggled(self, checked: bool) -> None:
        for card in self._all_cards():
            card.set_checked(checked)
            card.toggled.emit(card.key, checked)

    def begin_batch(self) -> None:
        self._pending_batch = []

    def end_batch(self) -> None:
        if not self._pending_batch:
            return
        QThreadPool.globalInstance().start(
            _BatchThumbnailTask(self._pending_batch, self._generation)
        )
        self._pending_batch = []

    def add_card(self, card: ThumbnailCard, defer_thumbnail: bool = False) -> None:
        if self.cards_layout.count() >= self._lazy_initial:
            self._lazy_cards.append(card)
            return
        self._attach_card(card, defer_thumbnail)

    def _attach_card(self, card: ThumbnailCard, defer_thumbnail: bool = False) -> None:
        self.cards_layout.addWidget(card)
        card.generation = self._generation
        if self._zoom != 1.0:
            card.set_zoom(self._zoom)
        card.clicked.connect(self.clicked)
        card.double_clicked.connect(self.double_clicked)
        card.toggled.connect(self.toggled)
        if defer_thumbnail:
            self._pending_batch.append(card)
        else:
            # generation 必须在调度缩略图任务前就位，否则任务里的
            # generation 校验会判定为过期并直接返回（H1 回归）
            card._schedule_thumbnail()

    def set_selected_key(self, key: tuple) -> None:
        for card in self._all_cards():
            card.set_selected(card.key == key)

    def count(self) -> int:
        return self.cards_layout.count()

    def set_zoom(self, factor: float) -> None:
        self._zoom = max(0.6, min(2.5, float(factor)))
        for card in self._all_cards():
            card.set_zoom(self._zoom)
        self.cards_layout.invalidate()
        self.container.adjustSize()

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                self.set_zoom(self._zoom + (0.1 if delta > 0 else -0.1))
            event.accept()
            return
        super().wheelEvent(event)
