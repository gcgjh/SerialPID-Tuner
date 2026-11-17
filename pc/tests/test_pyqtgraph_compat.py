"""B-23：pyqtgraph 0.14.x LabelItem 缺 ``_sizeHint`` 时的兼容兜底。"""

from __future__ import annotations

import pytest

pytest.importorskip("pyqtgraph")

import pyqtgraph as pg  # noqa: E402
from pyqtgraph.Qt import QtCore  # noqa: E402

from serialpid.gui.pyqtgraph_compat import install_labelitem_sizehint_guard  # noqa: E402


def test_guard_returns_zero_when_size_hint_attribute_is_missing() -> None:
    assert install_labelitem_sizehint_guard(), "pyqtgraph 0.14.x 应安装兼容兜底"

    from pyqtgraph.graphicsItems.LabelItem import LabelItem

    label = LabelItem("B-23")
    del label._sizeHint

    hint = label.sizeHint(QtCore.Qt.SizeHint.PreferredSize, None)
    assert hint == QtCore.QSizeF(0, 0)


def test_guard_keeps_upstream_size_hint_when_attribute_exists() -> None:
    assert install_labelitem_sizehint_guard(), "pyqtgraph 0.14.x 应安装兼容兜底"

    from pyqtgraph.graphicsItems.LabelItem import LabelItem

    label = LabelItem("B-23")
    hint = label.sizeHint(QtCore.Qt.SizeHint.PreferredSize, None)
    assert hint.width() > 0
    assert hint.height() > 0
