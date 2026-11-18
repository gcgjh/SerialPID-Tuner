"""深色主题配色与 QApplication 调色板。"""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication


#: 全局 QSS：QPalette 只覆盖常规控件，QMenu 弹出层在 Windows 上仍可能用系统浅色底。
#: 这里把菜单/提示/下拉弹出层单独钉死，颜色全部来自 COLORS，避免“浅字浅底”。
_QSS = """\
QMenuBar {{
    background: {bg};
    color: {text};
}}
QMenuBar::item {{
    background: transparent;
    color: {text};
    padding: 4px 10px;
}}
QMenuBar::item:selected {{
    background: {accent};
    color: {on_accent};
}}
QMenu {{
    background-color: {panel};
    color: {text};
    border: 1px solid {border};
    padding: 4px;
}}
QMenu::item {{
    background: transparent;
    color: {text};
    padding: 4px 20px 4px 12px;
}}
QMenu::item:selected {{
    background: {accent};
    color: {on_accent};
}}
QMenu::item:disabled {{
    color: {muted};
}}
QMenu::separator {{
    height: 1px;
    background: {border};
    margin: 4px 8px;
}}
QToolTip {{
    background-color: {panel};
    color: {text};
    border: 1px solid {border};
    padding: 4px;
}}
QComboBox QAbstractItemView {{
    background-color: {panel};
    color: {text};
    border: 1px solid {border};
    selection-background-color: {accent};
    selection-color: {on_accent};
}}
"""


#: 集中配色，面板与曲线共用，保证界面风格一致
COLORS = {
    "bg": "#1e222a",
    "panel": "#262b35",
    "border": "#3a4150",
    "text": "#e6e9ef",
    "muted": "#9aa3b2",
    "accent": "#4ea1ff",
    "on_accent": "#ffffff",
    "ok": "#3fb950",
    "warn": "#d29922",
    "err": "#f85149",
    "sp": "#ffb454",     # 设定值曲线
    "pv": "#4ea1ff",     # 被控量曲线
    "out": "#a371f7",    # 输出量曲线
}


def apply_dark(app: QApplication) -> None:
    """把应用调色板切换为深色主题。"""
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(COLORS["bg"]))
    pal.setColor(QPalette.WindowText, QColor(COLORS["text"]))
    pal.setColor(QPalette.Base, QColor(COLORS["panel"]))
    pal.setColor(QPalette.AlternateBase, QColor(COLORS["bg"]))
    pal.setColor(QPalette.ToolTipBase, QColor(COLORS["panel"]))
    pal.setColor(QPalette.ToolTipText, QColor(COLORS["text"]))
    pal.setColor(QPalette.Text, QColor(COLORS["text"]))
    pal.setColor(QPalette.Button, QColor(COLORS["panel"]))
    pal.setColor(QPalette.ButtonText, QColor(COLORS["text"]))
    pal.setColor(QPalette.BrightText, QColor(COLORS["err"]))
    pal.setColor(QPalette.Link, QColor(COLORS["accent"]))
    pal.setColor(QPalette.Highlight, QColor(COLORS["accent"]))
    pal.setColor(QPalette.HighlightedText, QColor(COLORS["on_accent"]))
    pal.setColor(QPalette.PlaceholderText, QColor(COLORS["muted"]))
    app.setPalette(pal)

    # 全局 QSS：菜单栏/弹出菜单/提示/下拉列表。逐个 setStyleSheet 会漏，
    # 所以统一挂到 QApplication，覆盖主窗口和对话框里的所有 QMenu。
    app.setStyleSheet(_QSS.format(**COLORS))

    font = QFont("Microsoft YaHei UI", 9)
    app.setFont(font)
