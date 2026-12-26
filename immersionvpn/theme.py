"""Colours and styles, for light and dark."""
from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QPalette
from PyQt6.QtWidgets import QApplication

from . import i18n, system


@dataclass(frozen=True)
class Colors:
    window: str
    surface: str
    raised: str
    line: str
    text: str
    muted: str
    accent: str  # Links and focus.
    accent_hover: str
    action: str  # Filled buttons, with white text.
    action_hover: str
    danger: str
    danger_hover: str
    good: str
    warn: str
    bad: str
    selection: str


LIGHT = Colors(
    window="#f2f3f5", surface="#ffffff", raised="#f7f8f9", line="#cdd2d9", text="#1b2129",
    muted="#59636f", accent="#1b5cab", accent_hover="#154a8b", action="#1b5cab",
    action_hover="#154a8b", danger="#b3261e", danger_hover="#8f1d17",
    good="#1a7040", warn="#835800", bad="#b3261e", selection="#d9e6f7",
)
DARK = Colors(
    window="#181a1e", surface="#202327", raised="#272a2f", line="#3d4249", text="#e7e9ec",
    muted="#a5acb5", accent="#86b4f2", accent_hover="#a9caf7", action="#2461b0",
    action_hover="#2f72c9", danger="#b5322a", danger_hover="#cc4037",
    good="#70c795", warn="#e5b65c", bad="#f1908a", selection="#2c4467",
)

# Arial everywhere, then the font that suits each language's own characters.
_FONTS = {
    "ja": "Hiragino Sans", "ko": "Apple SD Gothic Neo", "zh_CN": "PingFang SC",
    "zh_TW": "PingFang TC",
} if system.MAC else {
    "ja": "Yu Gothic UI", "ko": "Malgun Gothic", "zh_CN": "Microsoft YaHei UI",
    "zh_TW": "Microsoft JhengHei UI",
} if system.WINDOWS else {
    "ja": "Noto Sans CJK JP", "ko": "Noto Sans CJK KR", "zh_CN": "Noto Sans CJK SC",
    "zh_TW": "Noto Sans CJK TC",
}

current = LIGHT


def apply(app: QApplication, choice: str) -> None:
    """``choice`` is "light", "dark" or "" to follow the computer."""
    global current
    hints = app.styleHints()
    if hasattr(hints, "setColorScheme"):  # Also darkens title bars. Needs Qt 6.8.
        hints.setColorScheme({
            "light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark,
        }.get(choice, Qt.ColorScheme.Unknown))
    dark = choice == "dark" or (not choice and hints.colorScheme() == Qt.ColorScheme.Dark)
    current = c = DARK if dark else LIGHT
    app.setStyle("Fusion")
    palette = QPalette()
    role = QPalette.ColorRole
    for which, color in (
        (role.Window, c.window), (role.WindowText, c.text), (role.Base, c.surface),
        (role.AlternateBase, c.raised), (role.Text, c.text), (role.Button, c.surface),
        (role.ButtonText, c.text), (role.ToolTipBase, c.surface), (role.ToolTipText, c.text),
        (role.Highlight, c.selection), (role.HighlightedText, c.text), (role.Link, c.accent),
        (role.PlaceholderText, c.muted),
    ):
        palette.setColor(which, QColor(color))
    for which in (role.Text, role.WindowText, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, which, QColor(c.muted))
    app.setPalette(palette)
    font = QFont()
    own = _FONTS.get(i18n.language())
    font.setFamilies(["Arial", *([own] if own else []), *_FONTS.values()])
    font.setPointSize(13 if system.MAC else 10)  # The same size: a Mac's points are smaller.
    # Windows gives some kinds of widgets a font of their own.
    for kind in (None, "QAbstractItemView", "QHeaderView", "QMenu", "QMessageBox", "QTipLabel"):
        app.setFont(font, kind)
    app.setStyleSheet(_style(c))


def _style(c: Colors) -> str:
    kind = "light" if c is LIGHT else "dark"
    arrow, tick = (system.asset(f"{name}-{kind}.png").replace("\\", "/")
                   for name in ("arrow", "tick"))
    return f"""
QToolTip {{ background: {c.surface}; color: {c.text}; border: 1px solid {c.line}; padding: 4px; }}
QPushButton {{ background: {c.surface}; border: 1px solid {c.line}; border-radius: 2px;
    padding: 7px 16px; }}
QPushButton:hover {{ background: {c.raised}; border-color: {c.muted}; }}
QPushButton:focus {{ border-color: {c.accent}; }}
QPushButton:pressed {{ background: {c.selection}; }}
QPushButton:disabled {{ color: {c.muted}; background: {c.window}; }}
QPushButton#primary, QPushButton#danger, QPushButton#choose {{ color: white; font-weight: bold; }}
QPushButton#primary, QPushButton#choose {{ background: {c.action}; border-color: {c.action}; }}
QPushButton#primary:hover, QPushButton#choose:hover {{ background: {c.action_hover}; }}
QPushButton#danger {{ background: {c.danger}; border-color: {c.danger}; }}
QPushButton#danger:hover {{ background: {c.danger_hover}; }}
QPushButton#primary:focus, QPushButton#danger:focus, QPushButton#choose:focus {{ border-color: {c.text}; }}
QPushButton#primary:disabled, QPushButton#danger:disabled, QPushButton#choose:disabled {{
    background: {c.raised}; border-color: {c.line}; color: {c.muted}; }}
QPushButton#choose {{ font-size: 15px; padding: 10px 20px; }}
QPushButton#quiet {{ background: transparent; border: 1px solid transparent; padding: 6px 12px; }}
QPushButton#quiet:hover {{ background: {c.raised}; border-color: {c.line}; }}
QPushButton#quiet:focus {{ border-color: {c.accent}; }}
QPushButton#quiet:disabled {{ color: {c.muted}; background: transparent; }}
QPushButton#filter {{ padding: 6px 10px; }}
QPushButton#star {{ background: transparent; border: 1px solid transparent; padding: 4px 8px;
    font-size: 17px; color: {c.warn}; }}
QPushButton#star:hover {{ border-color: {c.line}; }}
QPushButton#star:focus {{ border-color: {c.accent}; }}
QPushButton::menu-indicator {{ image: none; width: 0; }}
QCheckBox {{ spacing: 7px; }}
QCheckBox::indicator {{ width: 15px; height: 15px; border: 1px solid {c.muted}; border-radius: 2px;
    background: {c.surface}; }}
QCheckBox::indicator:checked {{ background: {c.accent}; border-color: {c.accent};
    image: url("{tick}"); }}
QCheckBox::indicator:focus {{ border: 2px solid {c.accent_hover}; }}
QComboBox, QLineEdit {{ background: {c.surface}; border: 1px solid {c.line};
    border-radius: 2px; padding: 6px 9px; selection-background-color: {c.action};
    selection-color: white; }}
QComboBox:focus, QLineEdit:focus {{ border-color: {c.accent}; }}
QComboBox::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow {{ image: url("{arrow}"); width: 16px; height: 16px; }}
QSpinBox {{ min-height: 28px; }}
QComboBox QAbstractItemView {{ background: {c.surface}; border: 1px solid {c.line};
    selection-background-color: {c.selection}; selection-color: {c.text}; outline: none; }}
QComboBox#country {{ font-size: 15px; padding: 10px 12px; }}
QFrame#header {{ background: {c.surface}; border: none; border-bottom: 1px solid {c.line}; }}
QFrame#card {{ background: {c.surface}; border: 1px solid {c.line}; border-radius: 2px; }}
QFrame#divider {{ background: {c.line}; border: none; }}
QLabel#title, QLabel#status {{ font-size: 21px; font-weight: bold; }}
QLabel#cardTitle {{ font-size: 15px; font-weight: bold; }}
QLabel#heading {{ font-weight: bold; }}
QLabel#muted {{ color: {c.muted}; }}
QTableView {{ background: {c.surface}; alternate-background-color: {c.raised};
    border: 1px solid {c.line}; selection-background-color: {c.selection};
    selection-color: {c.text}; }}
QTableView::item {{ padding: 0 6px; }}
QTableView#frozen {{ border: none; border-right: 1px solid {c.line}; }}
QHeaderView::section {{ background: {c.raised}; color: {c.text}; border: none;
    border-right: 1px solid {c.line}; border-bottom: 1px solid {c.line}; padding: 6px 8px; }}
QAbstractScrollArea::corner {{ background: transparent; border: none; }}
QTableCornerButton::section {{ background: {c.raised}; border: none; }}
QProgressBar {{ background: {c.line}; border: none; max-height: 3px; min-height: 3px; }}
QProgressBar::chunk {{ background: {c.accent}; }}
QPlainTextEdit {{ background: {c.surface}; border: 1px solid {c.line}; }}
QTabWidget::pane {{ border: 1px solid {c.line}; background: {c.surface}; }}
QTabBar::tab {{ background: transparent; color: {c.muted}; padding: 8px 16px;
    border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {c.text}; border-bottom-color: {c.accent}; }}
QMenu {{ background: {c.surface}; border: 1px solid {c.line}; padding: 2px; }}
QMenu::item {{ padding: 6px 22px; }}
QMenu::item:selected {{ background: {c.selection}; }}
QMenu::item:disabled {{ color: {c.muted}; }}
QMenu::separator {{ height: 1px; background: {c.line}; margin: 3px; }}
QScrollBar:vertical {{ background: transparent; width: 12px; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; }}
QScrollBar::handle {{ background: {c.line}; min-height: 28px; min-width: 28px; margin: 2px; }}
QScrollBar::handle:hover {{ background: {c.muted}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
"""
