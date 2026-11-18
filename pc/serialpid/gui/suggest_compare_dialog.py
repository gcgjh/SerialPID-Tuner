# -*- coding: utf-8 -*-
"""建议比较对话框（card98 / B2 的呈现层）。

只读传入的 ``suggest_compare.compare`` 报告，不读文件、不触发计算：

* 表格：第 N 次建议 / 时间 / 新鲜度 / K / τ / L / 中档 Kp / 距当前参数；
* 趋势：对象模型 K / τ / L 相对第一次可用建议的倍数；
* 结论：只写“建议人工复核”，**不**写“应该更新”，也没有下发按钮。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .pyqtgraph_compat import install_labelitem_sizehint_guard
from .theme import COLORS

install_labelitem_sizehint_guard()

_MODEL_PENS = {
    "k": COLORS["accent"],
    "tau": COLORS["out"],
    "delay": COLORS["sp"],
}
_MODEL_LABELS = {"k": "K（对象增益）", "tau": "τ（时间常数）", "delay": "L（纯滞后）"}
_MODEL_FIELDS = {"k": "gain", "tau": "tau1_s", "delay": "delay_s"}


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None or isinstance(value, bool):
        return "—"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _clean(values: List[Any]) -> List[Optional[float]]:
    """``None`` 给 ``nan``（pyqtgraph 会断线），只把非数字挡掉。"""
    result: List[Optional[float]] = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = float("nan")
        result.append(number if math.isfinite(number) else float("nan"))
    return result


class SuggestCompareDialog(QDialog):
    """只读比较视图：表格 + 对象模型趋势 + 一句人话结论。"""

    def __init__(self, report: Dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("比较历史建议（只读）")
        self.resize(900, 660)
        self._report = dict(report or {})
        self._rows = list(self._report.get("rows") or [])

        note = QLabel(self._note_text())
        note.setWordWrap(True)
        note.setObjectName("suggest_compare_note")
        note.setStyleSheet(f"color: {COLORS['muted']};")

        self._conclusion = QLabel(str((self._report.get("recommendation") or {}).get("text") or "建议人工复核。"))
        self._conclusion.setWordWrap(True)
        self._conclusion.setObjectName("suggest_compare_conclusion")
        self._conclusion.setStyleSheet(f"color: {COLORS['warn']}; font-weight: 600;")

        self._table = self._build_table()

        self._plot = pg.PlotWidget(title="对象模型（相对第一次可用建议，倍）")
        self._plot.setBackground(None)
        self._plot.showGrid(x=True, y=True, alpha=0.15)
        self._plot.addLegend(offset=(8, 8))
        self._plot.setLabel("left", "相对倍数")
        self._plot.setLabel("bottom", "第 N 次建议")
        self._curves: Dict[str, Any] = {}
        xs = [int(row.get("index") or 0) for row in self._rows]
        for key, label in _MODEL_LABELS.items():
            field = _MODEL_FIELDS[key]
            values = _clean([(row.get("model_ratio") or {}).get(field) for row in self._rows])
            self._curves[key] = self._plot.plot(
                xs,
                values,
                pen=pg.mkPen(_MODEL_PENS[key], width=2),
                symbol="o",
                symbolSize=6,
                name=label,
            )

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(note)
        lay.addWidget(self._conclusion)
        lay.addWidget(self._table, 1)
        lay.addWidget(self._plot, 1)
        lay.addWidget(buttons)

    @property
    def table(self) -> QTableWidget:
        return self._table

    @property
    def conclusion_text(self) -> str:
        return self._conclusion.text()

    def curve_point_counts(self) -> Dict[str, int]:
        """测试用：每条曲线实际画了多少个有限点。"""
        return {
            f"model:{key}": sum(
                1 for value in curve.getData()[1]
                if value is not None and math.isfinite(float(value))
            )
            for key, curve in self._curves.items()
        }

    def curve_y(self, key: str) -> List[float]:
        ys = self._curves[key].getData()[1]
        return [float(value) for value in ys if value is not None and math.isfinite(float(value))]

    def _note_text(self) -> str:
        consistency = self._report.get("consistency") or {}
        current = self._report.get("current") or {}
        return (
            "只读比较：新鲜度 = 指数半衰期权重（7 天减半）；距离 = 对 Kp/Ki/Kd 量级归一化后的相对均方根；"
            "漂移一致性只在漂移 ≥20% 时才判定，方向相反或幅度差 ≥50 个百分点才标失配。"
            f"当前参数来源：{self._report.get('current_source') or '未知'}；"
            f"漂移状态：{consistency.get('status') or '—'}。"
            f"当前 Kp/Ki/Kd：{_fmt(current.get('kp'))}/{_fmt(current.get('ki'))}/{_fmt(current.get('kd'))}。"
            "本视图不选择、不写参数、不下发。"
        )

    def _build_table(self) -> QTableWidget:
        table = QTableWidget(0, 8)
        table.setObjectName("suggest_compare_table")
        table.setHorizontalHeaderLabels(
            ["#", "时间", "新鲜度", "K", "τ", "L", "中档 Kp", "距当前"]
        )
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionMode(QTableWidget.NoSelection)
        table.setWordWrap(False)
        for row in reversed(self._rows):  # 最新在上
            index = table.rowCount()
            table.insertRow(index)
            model = row.get("model") or {}
            suggested = (row.get("suggestions") or {}).get(self._report.get("level") or "中", {})
            mark = []
            if row.get("is_latest"):
                mark.append("最新")
            if row.get("is_nearest"):
                mark.append("最近")
            if row.get("stale_risk"):
                mark.append("旧建议可能失配")
            number = f"{row.get('index')}" + (f"（{'/'.join(mark)}）" if mark else "")
            cells = [
                str(row.get("index") or "—"),
                str(row.get("recorded_at") or "—").replace("T", " "),
                _fmt(row.get("freshness_weight"), 2),
                _fmt(model.get("gain"), 3),
                _fmt(model.get("tau1_s"), 1),
                _fmt(model.get("delay_s"), 1),
                _fmt(suggested.get("kp"), 3),
                _fmt(row.get("distance"), 3),
            ]
            # 第一列用带标记的文字，但仍保留序号在首列命中测试里。
            cells[0] = number
            for column, text in enumerate(cells):
                item = QTableWidgetItem(str(text))
                if column:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                table.setItem(index, column, item)
        table.resizeColumnsToContents()
        return table


__all__ = ["SuggestCompareDialog"]
