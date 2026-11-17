"""pyqtgraph 0.14.x 的 LabelItem.sizeHint 兼容兜底（B-23）。

上游 0.14.0 的 ``LabelItem.sizeHint()`` 直接读 ``self._sizeHint``。正常构造路径
会在 ``__init__`` 里初始化该属性，但 Qt 在控件/解释器收尾阶段仍可能回调 Python
override；此时包装对象的属性可能已经被清掉，于是每次回调都往 stderr 打一条
``AttributeError``。这不是本项目的业务缺陷，也不需要升级整个图形栈。

这里只替换 ``LabelItem.sizeHint`` 一个方法，并且只在属性缺失时返回 0 尺寸；
属性存在时完全沿用上游实现，标签显示与布局不受影响。
"""

from __future__ import annotations

import pyqtgraph as pg
from pyqtgraph.Qt import QtCore

_INSTALLED = False


def install_labelitem_sizehint_guard() -> bool:
    """给 pyqtgraph 0.14.x 的 LabelItem 装一层缺属性兜底。

    返回是否已安装（版本不在 0.14.x 时返回 ``False``，不碰上游类）。
    重复调用是幂等的。
    """
    global _INSTALLED
    if _INSTALLED:
        return True

    version = str(getattr(pg, "__version__", ""))
    if version.split(".")[:2] != ["0", "14"]:
        return False

    from pyqtgraph.graphicsItems.LabelItem import LabelItem

    original_size_hint = LabelItem.sizeHint

    def size_hint(self, hint, constraint):
        if not hasattr(self, "_sizeHint"):
            return QtCore.QSizeF(0, 0)
        return original_size_hint(self, hint, constraint)

    size_hint.__name__ = "sizeHint"
    size_hint.__doc__ = original_size_hint.__doc__
    LabelItem.sizeHint = size_hint
    _INSTALLED = True
    return True
