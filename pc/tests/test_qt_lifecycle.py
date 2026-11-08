# -*- coding: utf-8 -*-
"""B-21：钉住 Qt DeferredDelete 的收口判据。

这条用例不测产品端点，只测测试基础设施：`deleteLater()` 之后仅调用
`processEvents()` 不会销毁 C++ 对象；必须显式 `sendPostedEvents`。没有这条
判据，夹具很容易写成“看起来销毁了”，实际把对象留给后续用例的 GC。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("shiboken6")

import shiboken6  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from qt_lifecycle import flush_deferred_deletes  # noqa: E402


def test_process_events_alone_leaves_deferred_delete_pending() -> None:
    app = QApplication.instance() or QApplication([])
    widget = QWidget()
    widget.deleteLater()

    app.processEvents()
    assert shiboken6.isValid(widget), "processEvents 不应被误认为已处理 deleteLater"

    flush_deferred_deletes(app)
    assert not shiboken6.isValid(widget), "DeferredDelete flush 后 C++ 对象必须已销毁"
