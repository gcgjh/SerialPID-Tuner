# -*- coding: utf-8 -*-
"""漂移 + 建议的叠加视图（卡92 / B1 的呈现层）。

一张对话框，两个纵轴各自归一化的图：

* 上图：对象模型（K / τ / L）**相对第一条记录**的倍数——"对象漂了"；
* 下图：三档建议 Kp **相对第一条记录**的倍数——"建议跟着变了"。

为什么用"相对首次"而不是原值：K ≈ 2 PV/OUT、τ ≈ 60 s、L ≈ 20 s 混在一张图里
会互相压扁；归一化后三条线共用 1.0 基准，趋势才看得清。基准缺失/为 0 时该点
断开（``None``），不补 1.0 假装没变。

本对话框只读传入的 summary（``ApiBridge.suggest_history`` / ``GET
/api/suggest/history`` 的同一份字典），不读文件、不触发任何计算。
"""

from __future__ import annotations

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

#: 上图三条模型曲线的颜色（K 用强调色，τ / L 用中性色）
_MODEL_PENS = {
    "k": COLORS["accent"],
    "tau": COLORS["out"],
    "delay": COLORS["sp"],
}
_MODEL_LABELS = {"k": "K（对象增益）", "tau": "τ（时间常数）", "delay": "L（纯滞后）"}

#: 下图三档建议 Kp 的颜色
_LEVEL_PENS = {"快": "#f85149", "中": "#3fb950", "慢": "#4ea1ff"}


class SuggestDriftDialog(QDialog):
    """只读叠加视图：对象模型 vs 建议参数。"""

    def __init__(self, summary: Dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("漂移 + 建议叠加视图")
        self.resize(820, 680)
        self._summary = dict(summary or {})

        self._note = QLabel(self._note_text())
        self._note.setWordWrap(True)
        self._note.setObjectName("suggest_drift_note")
        self._note.setStyleSheet(f"color: {COLORS['muted']};")

        self._table = self._build_table()

        self._model_plot = pg.PlotWidget(title="对象模型（相对首次记录，倍）")
        self._kp_plot = pg.PlotWidget(title="建议 Kp（相对首次记录，倍）")
        for plot in (self._model_plot, self._kp_plot):
            plot.setBackground(None)
            plot.showGrid(x=True, y=True, alpha=0.15)
            plot.addLegend(offset=(8, 8))
            plot.setLabel("left", "相对倍数")
            plot.setLabel("bottom", "第 N 次建议")

        self._model_curves: Dict[str, Any] = {}
        self._kp_curves: Dict[str, Any] = {}
        overlay = self._summary.get("overlay") if isinstance(self._summary.get("overlay"), dict) else {}
        points = list(overlay.get("points") or [])
        normalized = overlay.get("normalized") if isinstance(overlay.get("normalized"), dict) else {}
        xs = [int(point.get("index") or 0) for point in points]

        model_norm = {key: normalized.get(key) or [] for key in ("k", "tau", "delay")}
        for key, label in _MODEL_LABELS.items():
            curve = self._model_plot.plot(
                xs, _clean(model_norm.get(key)), pen=pg.mkPen(_MODEL_PENS[key], width=2),
                symbol="o", symbolSize=6, name=label,
            )
            self._model_curves[key] = curve

        kp_norm = (normalized.get("kp") if isinstance(normalized.get("kp"), dict) else {})
        for level, color in _LEVEL_PENS.items():
            curve = self._kp_plot.plot(
                xs, _clean(kp_norm.get(level)), pen=pg.mkPen(color, width=2),
                symbol="o", symbolSize=6, name=f"{level}档 Kp",
            )
            self._kp_curves[level] = curve

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)

        lay = QVBoxLayout(self)
        lay.addWidget(self._note)
        lay.addWidget(self._table)
        lay.addWidget(self._model_plot, 1)
        lay.addWidget(self._kp_plot, 1)
        lay.addWidget(buttons)

    # -- 表格（"表格 + 曲线"里的表格；最新在上） ---------------------------- #

    def _build_table(self) -> QTableWidget:
        rows = list(self._summary.get("history") or [])
        table = QTableWidget(0, 7)
        table.setObjectName("suggest_history_table")
        table.setHorizontalHeaderLabels(
            ["时间", "置信", "K", "τ", "L", "R²", "中档 Kp"]
        )
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionMode(QTableWidget.NoSelection)
        table.setMaximumHeight(190)
        for row in reversed(rows[-8:]):
            index = table.rowCount()
            table.insertRow(index)
            kp_block = row.get("kp") if isinstance(row.get("kp"), dict) else {}
            cells = [
                str(row.get("recorded_at") or "—").replace("T", " "),
                str(row.get("status") or "—"),
                _fmt(row.get("gain")),
                _fmt(row.get("tau1_s")),
                _fmt(row.get("delay_s")),
                _fmt(row.get("r2")),
                _fmt(kp_block.get("中")),
            ]
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if column:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                table.setItem(index, column, item)
        table.resizeColumnsToContents()
        return table

    # -- 测试与外部读取 ----------------------------------------------------- #

    @property
    def summary(self) -> Dict[str, Any]:
        return dict(self._summary)

    @property
    def table(self) -> QTableWidget:
        return self._table

    def curve_point_counts(self) -> Dict[str, int]:
        """每根曲线实际点了几点（``None`` 已被转成 nan，故等于数据长度）。"""
        counts: Dict[str, int] = {}
        for key, curve in self._model_curves.items():
            counts[f"model:{key}"] = _point_count(curve)
        for level, curve in self._kp_curves.items():
            counts[f"kp:{level}"] = _point_count(curve)
        return counts

    def curve_y(self, name: str) -> List[Optional[float]]:
        curve = self._model_curves.get(name) or self._kp_curves.get(name)
        if curve is None:
            raise KeyError(name)
        data = curve.getData()[1]
        return [] if data is None else [float(value) for value in data]

    def _note_text(self) -> str:
        count = int(self._summary.get("count") or 0)
        overlay = self._summary.get("overlay") if isinstance(self._summary.get("overlay"), dict) else {}
        baseline = overlay.get("baseline_at")
        lines = [
            "读法：上面表格是逐次建议的原始数值（最新在上），下面两张图看趋势——"
            "上图对象怎么变，下图对应三档建议怎么变。归一化基准是第一条记录（"
            f"{baseline or '—'}）。"
        ]
        if count < 2:
            lines.append(
                f"目前只有 {count} 条建议记录，看不出趋势；在「建议 · 只读链」再生成一次"
                "（对象要真的变过，建议才会跟着动）才会出现两个点。"
            )
        else:
            lines.append(
                f"共 {count} 条记录。若 K 上升而建议 Kp 下降，说明新建议在按模型变小，"
                "这正是 IMC 的预期行为；两者反着走时先看置信等级。"
            )
        return "\n".join(lines)


def _fmt(value: object) -> str:
    """表格里的数字：三位有效数字，缺失写 ``—``（不写 0 冒充测量值）。"""
    if value is None or isinstance(value, bool):
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if number != number:  # NaN
        return "—"
    return f"{number:.3g}"


def _point_count(curve: Any) -> int:
    data = curve.getData()[0]
    return 0 if data is None else len(data)


def _clean(values: Any) -> List[Any]:
    """``None`` 原样交给 pyqtgraph（它会断线），只把非数字挡掉。"""
    cleaned: List[Any] = []
    for value in list(values or []):
        if value is None:
            cleaned.append(float("nan"))
            continue
        try:
            cleaned.append(float(value))
        except (TypeError, ValueError):
            cleaned.append(float("nan"))
    return cleaned


__all__ = ["SuggestDriftDialog"]
