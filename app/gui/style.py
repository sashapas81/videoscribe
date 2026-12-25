"""Тёмная и светлая темы приложения (QSS + палитра Qt)."""
from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette

THEMES = [("Как в системе", "system"), ("Тёмная", "dark"), ("Светлая", "light")]

# Имена цветов в QSS ниже: @имя
COLORS = {
    "dark": {
        "window": "#17181d",
        "text": "#e6e7eb",
        "muted": "#8b8e98",
        "info": "#a7aab4",
        "field": "#23242c",
        "field_border": "#33353f",
        "accent": "#3d6df2",
        "focus": "#4f8cff",
        "button": "#2b2d36",
        "button_border": "#3a3c47",
        "button_hover": "#343641",
        "pressed": "#23242c",
        "disabled": "#6a6d78",
        "accent_hover": "#5480f4",
        "accent_off": "#2b3a63",
        "danger": "#ff7b7b",
        "panel": "#1c1d24",
        "line": "#2b2d36",
        "selected": "#2c3a5e",
        "hover": "#262833",
        "header": "#23242c",
        "tab": "#9a9daa",
        "progress_text": "#cfd1d8",
        "group": "#b8bac4",
        "scroll": "#3a3c47",
        "tooltip": "#2b2d36",
        "link": "#7aa5ff",
    },
    "light": {
        "window": "#f4f5f8",
        "text": "#1f2128",
        "muted": "#646875",
        "info": "#4d515d",
        "field": "#ffffff",
        "field_border": "#cdd0d9",
        "accent": "#3d6df2",
        "focus": "#3d6df2",
        "button": "#ffffff",
        "button_border": "#c5c9d3",
        "button_hover": "#eceef4",
        "pressed": "#dfe2ea",
        "disabled": "#a0a4b0",
        "accent_hover": "#5480f4",
        "accent_off": "#b9c8f7",
        "danger": "#c93434",
        "panel": "#ffffff",
        "line": "#dcdfe6",
        "selected": "#d9e3ff",
        "hover": "#eef1f8",
        "header": "#eceef4",
        "tab": "#646875",
        "progress_text": "#1f2128",
        "group": "#4d515d",
        "scroll": "#bfc3ce",
        "tooltip": "#ffffff",
        "link": "#2456d6",
    },
}

QSS = """
* { font-family: "Segoe UI", "Inter", sans-serif; font-size: 13px; }

QMainWindow, QDialog { background: @window; }
QWidget { color: @text; }

QLabel#hint { color: @muted; font-size: 14px; }
QLabel#engineLabel { color: @muted; }
QLabel#jobInfo { color: @info; }

QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit {
    background: @field; border: 1px solid @field_border; border-radius: 6px;
    padding: 6px 8px; selection-background-color: @accent; selection-color: white;
}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus { border-color: @focus; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: @field; border: 1px solid @field_border;
    selection-background-color: @accent; selection-color: white;
}

QPushButton {
    background: @button; border: 1px solid @button_border; border-radius: 6px;
    padding: 7px 14px;
}
QPushButton:hover { background: @button_hover; }
QPushButton:pressed { background: @pressed; }
QPushButton:disabled { color: @disabled; background: @window; }
QPushButton#primary {
    background: @accent; border-color: @accent; color: white; font-weight: 600;
}
QPushButton#primary:hover { background: @accent_hover; }
QPushButton#primary:disabled { background: @accent_off; color: @muted; }
QPushButton#danger { color: @danger; }

QListWidget {
    background: @panel; border: 1px solid @line; border-radius: 8px;
    padding: 4px;
}
QListWidget::item { padding: 8px; border-radius: 6px; margin: 2px; }
QListWidget::item:selected { background: @selected; color: @text; }
QListWidget::item:hover { background: @hover; }

QTableWidget {
    background: @panel; border: 1px solid @line; border-radius: 8px;
    gridline-color: @line;
}
QTableWidget::item { padding: 4px; }
QTableWidget::item:selected { background: @selected; color: @text; }
QHeaderView::section {
    background: @header; border: none; border-bottom: 1px solid @field_border;
    padding: 6px; font-weight: 600;
}
QTableCornerButton::section { background: @header; border: none; }

QTabWidget::pane { border: 1px solid @line; border-radius: 8px; top: -1px; }
QTabBar::tab {
    background: transparent; padding: 8px 16px; color: @tab;
    border-bottom: 2px solid transparent;
}
QTabBar::tab:selected { color: @text; border-bottom-color: @focus; }

QProgressBar {
    background: @field; border: 1px solid @field_border; border-radius: 6px;
    text-align: center; color: @progress_text; min-height: 14px; max-height: 16px;
}
QProgressBar::chunk { background: @accent; border-radius: 5px; }

QGroupBox {
    border: 1px solid @line; border-radius: 8px; margin-top: 12px;
    padding: 10px; padding-top: 16px; font-weight: 600;
}
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: @group; }

QCheckBox, QRadioButton { spacing: 7px; }
QCheckBox::indicator, QRadioButton::indicator { width: 16px; height: 16px; }

QStatusBar { background: @panel; border-top: 1px solid @line; }
QSplitter::handle { background: @line; width: 2px; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar:horizontal { background: transparent; height: 10px; }
QScrollBar::handle { background: @scroll; border-radius: 5px; }
QScrollBar::handle:vertical { min-height: 30px; }
QScrollBar::handle:horizontal { min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QToolTip { background: @tooltip; color: @text; border: 1px solid @button_border; }
"""


def resolve_theme(app, theme: str) -> str:
    """"system" -> тема Windows; если система её не сообщает — тёмная."""
    if theme in ("dark", "light"):
        return theme
    return "light" if app.styleHints().colorScheme() == Qt.ColorScheme.Light else "dark"


def _palette(c: dict) -> QPalette:
    """Палитра для того, что QSS не красит: ссылки, флажки, подсказки в полях."""
    p = QPalette()
    for role, name in ((QPalette.Window, "window"), (QPalette.Base, "field"),
                       (QPalette.AlternateBase, "panel"), (QPalette.Button, "button"),
                       (QPalette.Text, "text"), (QPalette.WindowText, "text"),
                       (QPalette.ButtonText, "text"), (QPalette.PlaceholderText, "muted"),
                       (QPalette.ToolTipBase, "tooltip"), (QPalette.ToolTipText, "text"),
                       (QPalette.Highlight, "accent"), (QPalette.Link, "link"),
                       (QPalette.LinkVisited, "link")):
        p.setColor(role, QColor(c[name]))
    p.setColor(QPalette.HighlightedText, QColor("white"))
    return p


def apply_style(app, theme: str = "dark") -> None:
    c = COLORS[resolve_theme(app, theme)]
    app.setStyle("Fusion")
    app.setPalette(_palette(c))
    app.setStyleSheet(re.sub(r"@(\w+)", lambda m: c[m.group(1)], QSS))
