# -*- coding: utf-8 -*-
"""卡99：深色主题下菜单/弹出层的对比度防回归。

QPalette 只能覆盖常规控件；QMenu 弹出层在 Windows 上仍可能拿系统浅色底，
于是浅字落在浅底上。这里锁住全局 QSS：菜单栏、QMenu、选中态、禁用项、
QToolTip 与 QComboBox 弹出列表都必须有规则，且颜色只来自 COLORS。
"""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtWidgets import QApplication  # noqa: E402

from serialpid.gui.theme import COLORS, apply_dark  # noqa: E402


def _app():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    apply_dark(app)
    return app


def test_global_qss_covers_all_popup_layers():
    app = _app()
    qss = app.styleSheet()
    for selector in (
        "QMenuBar",
        "QMenuBar::item",
        "QMenuBar::item:selected",
        "QMenu",
        "QMenu::item",
        "QMenu::item:selected",
        "QMenu::item:disabled",
        "QMenu::separator",
        "QToolTip",
        "QComboBox QAbstractItemView",
    ):
        assert selector in qss, selector


def test_menu_colors_come_from_colors_dict_only():
    app = _app()
    qss = app.styleSheet()
    used = {c.lower() for c in re.findall(r"#[0-9a-fA-F]{6}", qss)}
    palette = {v.lower() for v in COLORS.values() if isinstance(v, str) and v.startswith("#")}
    assert used
    assert used <= palette, f"QSS 出现 COLORS 之外的颜色：{sorted(used - palette)}"
    assert COLORS["text"].lower() in qss.lower()
    assert COLORS["panel"].lower() in qss.lower()
    assert COLORS["accent"].lower() in qss.lower()
    assert COLORS["on_accent"].lower() in qss.lower()


def test_menu_selected_and_disabled_states_are_explicit():
    app = _app()
    qss = app.styleSheet()
    selected = qss.split("QMenu::item:selected", 1)[1].split("}", 1)[0]
    disabled = qss.split("QMenu::item:disabled", 1)[1].split("}", 1)[0]
    assert COLORS["accent"].lower() in selected.lower()
    assert COLORS["on_accent"].lower() in selected.lower()
    assert COLORS["muted"].lower() in disabled.lower()
    assert "color" in disabled.lower()
