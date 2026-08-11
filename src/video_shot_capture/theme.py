"""统一 UI 主题：设计令牌 + QSS 生成。

本模块只负责“表现层”：配色、圆角、间距、字体、控件状态（hover / pressed /
focus / disabled）。不参与布局构建，也不含业务逻辑。

用法::

    from video_shot_capture import theme

    theme.apply_theme(app)            # 应用级（含 QPalette，修正原生绘制箭头）
    widget.setStyleSheet(theme.build_qss())

主题模式解析优先级：显式参数 > 环境变量 ``VSC_THEME`` > ``light``。
"""

from __future__ import annotations

import os
from string import Template
from typing import Any

# ---------------------------------------------------------------------------
# 设计令牌
# ---------------------------------------------------------------------------

_FONT_FAMILY = (
    '"Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", '
    '"PingFang SC", "Noto Sans CJK SC", "Source Han Sans SC", sans-serif'
)
_FONT_MONO = '"Cascadia Mono", "Consolas", "JetBrains Mono", "Menlo", monospace'

LIGHT: dict[str, str] = {
    # 画布与容器 —— 来自 GPT macOS 设计图采样
    "bg_app": "#edf0f4",
    "bg_surface": "#ffffff",
    "bg_hover": "#f0f4fa",
    "bg_active": "#e2eaf7",
    "bg_disabled": "#f5f6f8",
    "strip_bg": "#f7f8fa",
    "card_hover": "#f8faff",
    "log_bg": "#f9fafb",
    "input_bg": "#ffffff",
    "btn_bg": "#ffffff",
    "track": "#e8edf4",
    # 描边
    "border": "#e2e4e8",
    "border_strong": "#d1d5dc",
    "accent_border": "#99bdfb",
    # 文本
    "text": "#242a32",
    "text_strong": "#1c2128",
    "text_muted": "#565f6e",
    "text_faint": "#8b949e",
    "text_disabled": "#adb5bd",
    # 强调色 —— Apple Blue #066efc
    "accent": "#066efc",
    "accent_hover": "#0561e0",
    "accent_active": "#0451c4",
    "accent_soft": "#e8f1ff",
    "accent_text": "#ffffff",
    "accent_disabled": "#a8ccfd",
    "accent_text_disabled": "#eef5ff",
    # 语义色
    "success": "#1a9e6e",
    "warn": "#d97706",
    "danger": "#e03535",
    # 滚动条（超细 6px，设计图风格）
    "scroll_handle": "#d0d5dd",
    "scroll_handle_hover": "#b0b8c8",
    # 浮层
    "tooltip_bg": "#1c2128",
    "tooltip_text": "#f0f2f5",
    # 排版
    "font_family": _FONT_FAMILY,
    "font_mono": _FONT_MONO,
}

DARK: dict[str, str] = {
    "bg_app": "#12161f",
    "bg_surface": "#1a1f2b",
    "bg_hover": "#262e3d",
    "bg_active": "#303a4d",
    "bg_disabled": "#1c212c",
    "strip_bg": "#161b25",
    "card_hover": "#202734",
    "log_bg": "#151a23",
    "input_bg": "#1e2431",
    "btn_bg": "#222936",
    "track": "#252d3b",
    "border": "#2c3446",
    "border_strong": "#3d4759",
    "accent_border": "#3f5f9e",
    "text": "#e2e8f2",
    "text_strong": "#f5f8fc",
    "text_muted": "#98a4b8",
    "text_faint": "#6b7688",
    "text_disabled": "#5a6579",
    "accent": "#4d8bff",
    "accent_hover": "#629bff",
    "accent_active": "#3d78e8",
    "accent_soft": "#1d2c48",
    "accent_text": "#ffffff",
    "accent_disabled": "#2f4468",
    "accent_text_disabled": "#8fa4c4",
    "success": "#22c58e",
    "warn": "#f0a33c",
    "danger": "#f2645a",
    "scroll_handle": "#3a4457",
    "scroll_handle_hover": "#4c5871",
    "tooltip_bg": "#0b0f16",
    "tooltip_text": "#e8eef8",
    "font_family": _FONT_FAMILY,
    "font_mono": _FONT_MONO,
}

MODES: dict[str, dict[str, str]] = {"light": LIGHT, "dark": DARK}

#: 队列状态徽章配色： status -> (背景, 前景)
_BADGES: dict[str, dict[str, tuple[str, str]]] = {
    "light": {
        "waiting": ("#eef2f8", "#64748b"),
        "detecting": ("#e0ecff", "#1d4fb8"),
        "done": ("#d8f5e6", "#0f7a56"),
        "failed": ("#fde4e4", "#b91c1c"),
        "cancelled": ("#fdf0d5", "#b45309"),
    },
    "dark": {
        "waiting": ("#242c3a", "#98a4b8"),
        "detecting": ("#1d2c48", "#84b0ff"),
        "done": ("#123528", "#4fd6a4"),
        "failed": ("#3a1b1b", "#f28b84"),
        "cancelled": ("#3a2c14", "#f0b968"),
    },
}

#: 队列行文字色： status -> 颜色令牌名
_ROW_STATUS_TOKENS: dict[str, str] = {
    "waiting": "text_faint",
    "detecting": "accent",
    "done": "success",
    "stale": "warn",
    "failed": "danger",
    "cancelled": "warn",
}

#: 面板投影 RGBA
_SHADOW: dict[str, tuple[int, int, int, int]] = {
    "light": (15, 23, 42, 26),
    "dark": (0, 0, 0, 110),
}

# ---------------------------------------------------------------------------
# QSS 模板（使用 string.Template，避免与 QSS 花括号冲突）
# ---------------------------------------------------------------------------

_QSS = Template(
    """
/* ---------- 基础 ---------- */
QMainWindow, QWidget#rootWidget {
    background: $bg_app;
    color: $text;
    font-size: 13px;
    font-family: $font_family;
}
QDialog {
    background: $bg_app;
    color: $text;
    font-family: $font_family;
}
QToolTip {
    background: $tooltip_bg;
    color: $tooltip_text;
    border: 1px solid $border_strong;
    border-radius: 6px;
    padding: 5px 8px;
}

/* ---------- 文本 ---------- */
QLabel {
    color: $text;
    background: transparent;
}
QLabel#appTitle {
    font-size: 19px;
    font-weight: 800;
    color: $text_strong;
    padding: 2px 6px 2px 2px;
}
QLabel#PanelTitle {
    font-size: 14px;
    font-weight: 700;
    color: $text_strong;
}
QLabel#TaskMeta {
    color: $text_muted;
    font-size: 11px;
}
QLabel#statusLabel {
    min-width: 168px;
    color: $text_muted;
    font-weight: 600;
    padding-left: 2px;
}
QLabel#WarningLabel {
    color: $warn;
    font-size: 11px;
}
QLabel#VideoRowName {
    font-weight: 600;
    color: $text_strong;
}
QLabel#VideoRowMeta {
    color: $text_faint;
    font-size: 11px;
}
QWidget#VideoRow {
    background: transparent;
}

/* ---------- 容器 ---------- */
QFrame#Panel {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: 16px;
}
QFrame#ParamGroup {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: 12px;
}
QFrame#GalleryPanel {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: 12px;
}
QFrame#GalleryPanel:hover {
    border-color: $accent_border;
}

/* ---------- 按钮 ---------- */
QPushButton {
    padding: 6px 14px;
    border: 1px solid $border_strong;
    border-radius: 10px;
    background: $btn_bg;
    color: $text;
    font-weight: 500;
    min-height: 20px;
}
QPushButton:hover {
    background: $bg_hover;
    border-color: $accent_border;
    color: $text_strong;
}
QPushButton:pressed {
    background: $bg_active;
}
QPushButton:focus {
    border-color: $accent;
    outline: none;
}
QPushButton:disabled {
    color: $text_disabled;
    background: $bg_disabled;
    border-color: $border;
}
QPushButton#PrimaryButton {
    background: $accent;
    color: $accent_text;
    border-color: $accent;
    font-weight: 700;
}
QPushButton#PrimaryButton:hover {
    background: $accent_hover;
    border-color: $accent_hover;
    color: $accent_text;
}
QPushButton#PrimaryButton:pressed {
    background: $accent_active;
    border-color: $accent_active;
}
QPushButton#PrimaryButton:disabled {
    background: $accent_disabled;
    border-color: $accent_disabled;
    color: $accent_text_disabled;
}

/* ---------- 输入控件 ---------- */
QListWidget, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    border: 1px solid $border_strong;
    border-radius: 8px;
    background: $input_bg;
    color: $text;
    selection-background-color: $accent_soft;
    selection-color: $text_strong;
}
QComboBox, QSpinBox, QDoubleSpinBox {
    padding: 5px 8px;
    min-height: 20px;
}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    border-color: $accent_border;
}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPlainTextEdit:focus, QListWidget:focus {
    border-color: $accent;
}
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    background: $bg_disabled;
    color: $text_disabled;
    border-color: $border;
}
QComboBox::drop-down {
    border: 0;
    width: 22px;
    subcontrol-origin: padding;
    subcontrol-position: center right;
}
QComboBox QAbstractItemView {
    border: 1px solid $border_strong;
    border-radius: 8px;
    background: $bg_surface;
    color: $text;
    selection-background-color: $accent_soft;
    selection-color: $text_strong;
    padding: 4px;
    outline: none;
}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    background: transparent;
    border: 0;
    width: 18px;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background: $bg_hover;
    border-radius: 4px;
}

QListWidget {
    padding: 4px;
}
QListWidget::item {
    padding: 4px 6px;
    border-radius: 8px;
    color: $text;
}
QListWidget::item:hover {
    background: $bg_hover;
}
QListWidget::item:selected {
    background: $accent_soft;
    color: $text_strong;
}
QPlainTextEdit#logOutput {
    background: $log_bg;
    color: $text_muted;
    border-radius: 10px;
    padding: 8px;
    font-family: $font_mono;
    font-size: 11px;
}

/* ---------- 复选框 ---------- */
QCheckBox {
    color: $text;
    spacing: 7px;
    background: transparent;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border: 1px solid $border_strong;
    border-radius: 5px;
    background: $input_bg;
}
QCheckBox::indicator:hover {
    border-color: $accent;
}
QCheckBox::indicator:checked {
    background: $accent;
    border-color: $accent;
}
QCheckBox::indicator:checked:hover {
    background: $accent_hover;
    border-color: $accent_hover;
}
QCheckBox::indicator:disabled {
    background: $bg_disabled;
    border-color: $border;
}
QCheckBox:disabled {
    color: $text_disabled;
}

/* ---------- 进度条 ---------- */
QProgressBar {
    border: 0;
    border-radius: 6px;
    background: $track;
    text-align: center;
    min-height: 16px;
    color: $text_muted;
    font-size: 11px;
    font-weight: 600;
}
QProgressBar::chunk {
    border-radius: 6px;
    background: $accent;
}

/* ---------- 滚动容器 ---------- */
QScrollArea {
    border: none;
    background: transparent;
}
QScrollArea#ParamScroll {
    border: 1px solid $border;
    border-radius: 16px;
    background: $bg_app;
}
QScrollArea#ParamScroll > QWidget > QWidget {
    background: transparent;
}
QScrollArea#StripScroll {
    border: 1px solid $border;
    border-radius: 12px;
    background: $strip_bg;
}
QScrollArea#StripScroll > QWidget > QWidget {
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 2px;
    border-radius: 3px;
}
QScrollBar::handle:vertical {
    background: $scroll_handle;
    border-radius: 3px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: $scroll_handle_hover;
}
QScrollBar:horizontal {
    background: transparent;
    height: 6px;
    margin: 2px;
    border-radius: 3px;
}
QScrollBar::handle:horizontal {
    background: $scroll_handle;
    border-radius: 3px;
    min-width: 24px;
}
QScrollBar::handle:horizontal:hover {
    background: $scroll_handle_hover;
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0;
    height: 0;
    border: 0;
    background: transparent;
}
QScrollBar::add-page, QScrollBar::sub-page {
    background: transparent;
}

/* ---------- 分隔条 ---------- */
QSplitter::handle {
    background: transparent;
}
QSplitter::handle:horizontal {
    width: 10px;
}
QSplitter::handle:vertical {
    height: 10px;
}
QSplitter::handle:hover {
    background: $accent_soft;
    border-radius: 5px;
}

/* ---------- 缩略图卡片 ---------- */
QFrame#ThumbnailCard {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: 12px;
}
QFrame#ThumbnailCard:hover {
    border-color: $accent_border;
    background: $card_hover;
}
QFrame#ThumbnailCard[selected="true"] {
    border-color: $accent;
    background: $accent_soft;
}

/* ---------- 菜单 ---------- */
QMenu {
    background: $bg_surface;
    border: 1px solid $border_strong;
    border-radius: 10px;
    padding: 4px;
    color: $text;
}
QMenu::item {
    padding: 6px 18px 6px 12px;
    border-radius: 8px;
}
QMenu::item:selected {
    background: $accent_soft;
    color: $text_strong;
}
QMenu::separator {
    height: 1px;
    background: $border;
    margin: 4px 6px;
}
"""
)


# ---------------------------------------------------------------------------
# 模式状态
# ---------------------------------------------------------------------------

_STATE: dict[str, object] = {"mode": "light", "tokens": dict(LIGHT)}


def resolve_mode(mode: str | None = None) -> str:
    """解析主题模式，非法值回退到 ``light``。"""
    candidate = mode or os.environ.get("VSC_THEME") or "light"
    candidate = str(candidate).strip().lower()
    return candidate if candidate in MODES else "light"


def active_mode() -> str:
    """返回当前生效的主题模式。"""
    return str(_STATE["mode"])


def tokens() -> dict[str, str]:
    """返回当前主题的设计令牌副本。"""
    return dict(_STATE["tokens"])


def set_mode(mode: str | None = None) -> str:
    """切换当前令牌集，返回实际生效的模式。"""
    resolved = resolve_mode(mode)
    _STATE["mode"] = resolved
    _STATE["tokens"] = dict(MODES[resolved])
    return resolved


def build_qss(mode: str | None = None) -> str:
    """生成 QSS。传入 ``mode`` 时同时切换当前令牌集。"""
    resolved = set_mode(mode) if mode is not None else str(_STATE["mode"])
    return _QSS.substitute(MODES[resolved])


# ---------------------------------------------------------------------------
# 局部样式（供内联 setStyleSheet 使用，避免散落硬编码色值）
# ---------------------------------------------------------------------------


def badge_qss(status: str) -> str:
    """队列状态徽章样式。"""
    table = _BADGES[str(_STATE["mode"])]
    background, foreground = table.get(status, table["waiting"])
    return (
        f"background: {background}; color: {foreground}; border-radius: 9px;"
        "padding: 1px 9px; font-size: 11px; font-weight: 600;"
    )


def row_status_color(status: str) -> str:
    """队列行文字色。"""
    token = _ROW_STATUS_TOKENS.get(status, "text_faint")
    return str(_STATE["tokens"][token])


def thumbnail_placeholder_qss() -> str:
    """缩略图卡片内的图片占位样式。"""
    t = _STATE["tokens"]
    return (
        f"background: {t['strip_bg']}; border: 1px solid {t['border']};"
        f"border-radius: 8px; color: {t['text_faint']}; font-size: 11px;"
    )


def gallery_placeholder_qss() -> str:
    """画廊预览图片区域样式（始终深色，便于看图）。"""
    return "background: #0f172a; color: #cbd5e1; border-radius: 8px;"


def shadow_color() -> tuple[int, int, int, int]:
    """面板投影 RGBA。"""
    return _SHADOW[str(_STATE["mode"])]


# ---------------------------------------------------------------------------
# 应用主题
# ---------------------------------------------------------------------------


def _build_palette(t: dict[str, str]) -> Any:
    """构造与令牌一致的 QPalette，修正 Fusion 原生绘制元素（下拉箭头等）。"""
    from PySide6.QtGui import QColor, QPalette

    palette = QPalette()
    role = QPalette.ColorRole
    group = QPalette.ColorGroup

    palette.setColor(role.Window, QColor(t["bg_app"]))
    palette.setColor(role.WindowText, QColor(t["text"]))
    palette.setColor(role.Base, QColor(t["input_bg"]))
    palette.setColor(role.AlternateBase, QColor(t["bg_hover"]))
    palette.setColor(role.Text, QColor(t["text"]))
    palette.setColor(role.Button, QColor(t["btn_bg"]))
    palette.setColor(role.ButtonText, QColor(t["text"]))
    palette.setColor(role.BrightText, QColor(t["danger"]))
    palette.setColor(role.Highlight, QColor(t["accent"]))
    palette.setColor(role.HighlightedText, QColor(t["accent_text"]))
    palette.setColor(role.ToolTipBase, QColor(t["tooltip_bg"]))
    palette.setColor(role.ToolTipText, QColor(t["tooltip_text"]))
    palette.setColor(role.PlaceholderText, QColor(t["text_faint"]))
    palette.setColor(role.Link, QColor(t["accent"]))

    for disabled_role in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(group.Disabled, disabled_role, QColor(t["text_disabled"]))
    palette.setColor(group.Disabled, role.Base, QColor(t["bg_disabled"]))
    palette.setColor(group.Disabled, role.Button, QColor(t["bg_disabled"]))
    return palette


def apply_theme(app: Any, mode: str | None = None) -> str:
    """在 QApplication 上应用主题（QPalette + QSS），返回生效的模式。"""
    resolved = set_mode(mode)
    t = MODES[resolved]
    with_palette = getattr(app, "setPalette", None)
    if callable(with_palette):
        app.setPalette(_build_palette(t))
    app.setStyleSheet(_QSS.substitute(t))
    return resolved
