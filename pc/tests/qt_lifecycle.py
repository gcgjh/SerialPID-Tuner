"""测试侧 Qt 生命周期收口（B-21）。

`QWidget.deleteLater()` 只是把 DeferredDelete 事件排进 Qt 队列；
`QApplication.processEvents()` **不会**处理这一类事件（PySide6 6.12 实测）。
于是测试夹具里 `deleteLater(); processEvents()` 之后 C++ 对象仍然存活，
Python 包装对象会在之后的某个用例/GC 里被直接析构，表现为
`pyside6.abi3.dll` / `shiboken6.abi3.dll` 的 access violation，或被 WER
记成 `ucrtbase.dll` 的 fail-fast（`Fatal Python error: Aborted`）。

这里提供唯一收口：显式 `sendPostedEvents(None, DeferredDelete)`，再跑一次
普通事件，确保对象在用例结束时已经按 Qt 的删除队列销毁。
"""

from __future__ import annotations

from typing import Any, Optional


def flush_deferred_deletes(app: Optional[Any] = None) -> None:
    """把 Qt 的 DeferredDelete 队列真正清掉；没有 Qt / 没有 app 时静默返回。"""
    try:
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication
    except ImportError:  # pragma: no cover - 无 Qt 的环境不装这个哨兵
        return
    try:
        target = app if app is not None else QApplication.instance()
        if target is None:
            return
        target.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        target.processEvents()
    except Exception:  # noqa: BLE001 - 收口失败不能把一个用例的失败变成进程退出
        return
