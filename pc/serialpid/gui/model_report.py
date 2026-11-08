# -*- coding: utf-8 -*-
"""对象模型报告（card58）：让辨识结果"看得见"。

最小可用，不做大而全的辨识工作台：

* 上半部分是**最近一次辨识**的结论——状态、参数、置信信息（R² / RMSE / 样本数）；
* 下半部分是定时辨识器写下的漂移历史（最近 10 条，只读）；
* 唯一的动作是「立即辨识最近 N 秒」——**纯计算**，不碰串口、不改任何参数。

展示口径与 API（``GET /api/model`` / ``POST /api/model/identify``）同源：
数据来自同一个 ``ApiBridge``，不在界面里另算一套。判 ``not_identifiable`` 时
参数一律显示「—」——**宁可不给数，也不给一个看起来很像的伪模型**。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .theme import COLORS

#: 界面上的状态文案（与 docs/IDENTIFICATION.md §四 三态口径一致）
STATUS_TEXT = {
    "ok": "可用（模型与数据匹配）",
    "low_confidence": "低置信（只能定性参考，别直接拿去算 Kp/Ki）",
    "not_identifiable": "不可辨识（没有给参数）",
}

#: 参数为空时的占位符：不允许用 0 或上一次的值冒充
EMPTY = "—"


def _fmt(value: Any, unit: str = "", digits: int = 4) -> str:
    if value is None:
        return EMPTY
    try:
        number = float(value)
    except (TypeError, ValueError):
        return EMPTY
    text = f"{number:.{digits}g}"
    return f"{text} {unit}".strip()


def _fmt_iso(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return EMPTY
    # 2026-11-08T13:37:00+0800 -> 2026-11-08 13:37
    try:
        date, clock = text.split("T", 1)
        return f"{date} {clock[:5]}"
    except ValueError:
        return text


class ModelReportDialog(QDialog):
    """最近一次辨识 + 漂移历史；提供不 exec 的构造与查询接口（测试/截图用）。"""

    def __init__(self, api, parent=None) -> None:
        super().__init__(parent)
        self._api = api
        self._payload: Optional[Dict[str, Any]] = None
        self.setWindowTitle("对象模型（辨识）")
        self.resize(720, 560)

        title = QLabel("你的对象长这样")
        title.setStyleSheet(
            f"font-size: 16pt; font-weight: 600; color: {COLORS['text']};"
        )
        subtitle = QLabel(
            "参数来自遥测数据的系统辨识；R² / RMSE 是可信度的唯一依据，不是装饰。"
        )
        subtitle.setStyleSheet(f"color: {COLORS['muted']};")
        subtitle.setWordWrap(True)

        self._status = QLabel("还没有辨识结果")
        self._status.setStyleSheet(
            f"font-size: 12pt; font-weight: 600; color: {COLORS['text']};"
        )
        self._reason = QLabel("")
        self._reason.setWordWrap(True)
        self._reason.setStyleSheet(f"color: {COLORS['muted']};")

        self._params = QGridLayout()
        self._params.setHorizontalSpacing(12)
        self._params.setVerticalSpacing(4)
        self._param_labels: Dict[str, QLabel] = {}
        for row, name in enumerate(("模型族", "稳态增益 K", "时间常数 τ1", "时间常数 τ2", "纯延迟 L")):
            key = QLabel(name)
            key.setStyleSheet(f"color: {COLORS['muted']};")
            value = QLabel(EMPTY)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._param_labels[name] = value
            self._params.addWidget(key, row, 0)
            self._params.addWidget(value, row, 1)
        self._params.setColumnStretch(1, 1)

        self._quality = QGridLayout()
        self._quality.setHorizontalSpacing(12)
        self._quality.setVerticalSpacing(4)
        self._quality_labels: Dict[str, QLabel] = {}
        for row, name in enumerate(("拟合优度 R²", "RMSE", "样本", "数据段", "残差", "来源")):
            key = QLabel(name)
            key.setStyleSheet(f"color: {COLORS['muted']};")
            value = QLabel(EMPTY)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setWordWrap(True)
            self._quality_labels[name] = value
            self._quality.addWidget(key, row, 0)
            self._quality.addWidget(value, row, 1)
        self._quality.setColumnStretch(1, 1)

        self._notes = QLabel("")
        self._notes.setWordWrap(True)
        self._notes.setStyleSheet(f"color: {COLORS['muted']};")

        self._history = QTableWidget(0, 6)
        self._history.setHorizontalHeaderLabels(
            ["时间", "状态", "模型族", "K", "τ1 (s)", "R²"]
        )
        self._history.verticalHeader().setVisible(False)
        self._history.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._history.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self._history.setMaximumHeight(170)

        self._window = QSpinBox()
        self._window.setRange(10, 3600)
        self._window.setValue(120)
        self._window.setSuffix(" s")
        self._window.setToolTip("取最近多少秒遥测做辨识；阶跃段越长，时间常数越可信")
        self._identify_btn = QPushButton("立即辨识")
        self._identify_btn.setToolTip("纯计算：只读遥测，不会给设备下发任何参数")
        self._identify_btn.clicked.connect(self.run_identify)
        self._refresh_btn = QPushButton("刷新")
        self._refresh_btn.clicked.connect(self.refresh)
        close_btn = QPushButton("关闭")
        close_btn.setDefault(True)
        close_btn.clicked.connect(self.accept)

        actions = QHBoxLayout()
        actions.addWidget(QLabel("窗口"))
        actions.addWidget(self._window)
        actions.addWidget(self._identify_btn)
        actions.addStretch(1)
        actions.addWidget(self._refresh_btn)
        actions.addWidget(close_btn)

        body = QHBoxLayout()
        left = QVBoxLayout()
        left.addLayout(self._params)
        body.addLayout(left, 1)
        right = QVBoxLayout()
        right.addLayout(self._quality)
        body.addLayout(right, 1)

        history_title = QLabel("漂移历史（定时辨识写入，最近 10 条）")
        history_title.setStyleSheet(f"color: {COLORS['muted']};")

        box = QVBoxLayout(self)
        box.addWidget(title)
        box.addWidget(subtitle)
        box.addSpacing(6)
        box.addWidget(self._status)
        box.addWidget(self._reason)
        box.addSpacing(6)
        box.addLayout(body)
        box.addWidget(self._notes)
        box.addSpacing(6)
        box.addWidget(history_title)
        box.addWidget(self._history)
        box.addSpacing(6)
        box.addLayout(actions)

        self.refresh()

    # ---- 对外接口（测试与截图脚本都走这些，不 exec）--------------------

    def status_text(self) -> str:
        return self._status.text()

    def reason_text(self) -> str:
        return self._reason.text()

    def param_texts(self) -> Dict[str, str]:
        return {name: label.text() for name, label in self._param_labels.items()}

    def quality_texts(self) -> Dict[str, str]:
        return {name: label.text() for name, label in self._quality_labels.items()}

    def history_rows(self) -> int:
        return self._history.rowCount()

    def payload(self) -> Optional[Dict[str, Any]]:
        return self._payload

    def refresh(self) -> Optional[Dict[str, Any]]:
        """读一次 ``/api/model`` 的等义数据并重画（不触发辨识）。"""
        try:
            summary = self._api.model(10) if self._api is not None else {}
        except Exception as exc:  # noqa: BLE001 - 读失败要显示出来，不能静默空白
            self._show_error(f"读取模型摘要失败：{exc}")
            return None
        self._populate_model(summary or {})
        return summary

    def run_identify(self) -> Optional[Dict[str, Any]]:
        """用当前窗口做一次辨识；失败显示原因并返回 ``None``。"""
        if self._api is None:
            self._show_error("没有可用的界面适配层，无法辨识")
            return None
        window_s = float(self._window.value())
        self._identify_btn.setEnabled(False)
        try:
            result = self._api.identify(window_s=window_s)
        except Exception as exc:  # noqa: BLE001 - 409/400 的文案要原样给用户看
            self._show_error(f"辨识失败：{exc}")
            return None
        finally:
            self._identify_btn.setEnabled(True)
        self._populate_identify(result)
        # 历史与缓存一起刷新：同一次结果不该在界面里出现两个版本
        self.refresh()
        return result

    # ---- 内部：把数据画上去 ---------------------------------------------

    def _populate_model(self, summary: Dict[str, Any]) -> None:
        block = summary.get("identify") if isinstance(summary, dict) else None
        if isinstance(block, dict):
            self._populate_identify(block)
        else:
            self._payload = None
            self._status.setText("还没有辨识结果")
            self._reason.setText(
                "点「立即辨识」用最近一段遥测算一次；"
                "或先跑 tools/model_tracker.py 采集定时辨识记录。"
            )
            self._clear_numbers()
        self._populate_history(summary.get("history") if isinstance(summary, dict) else None)

    def _populate_identify(self, block: Dict[str, Any]) -> None:
        self._payload = block
        status = str(block.get("status") or "")
        usable = bool(block.get("identifiable")) and block.get("params")
        # 「闭环数据」这句只在给出参数时加：不可辨识的结论已经是最终判词，
        # 再叠一句"别用于整定"会让人以为参数只是没显示出来。
        suffix = "（闭环数据，别直接用于整定）" if usable and self._closed_loop(block) else ""
        self._status.setText(f"{STATUS_TEXT.get(status, status or '未辨识')}{suffix}")
        reason = str(block.get("reason") or "").strip()
        at = _fmt_iso(block.get("at"))
        source = {"session": "本次会话（刚算的）", "drift": "漂移记录"}.get(
            str(block.get("source") or ""), EMPTY
        )
        self._reason.setText(
            (f"{reason}  " if reason else "")
            + f"时间 {at} · 来源 {source}"
        )

        params = block.get("params") if usable else None
        kind = block.get("family") or block.get("kind")
        self._param_labels["模型族"].setText(str(kind) if usable and kind else EMPTY)
        if isinstance(params, dict):
            self._param_labels["稳态增益 K"].setText(_fmt(params.get("gain"), "PV/OUT"))
            self._param_labels["时间常数 τ1"].setText(_fmt(params.get("tau1_s"), "s"))
            tau2 = params.get("tau2_s")
            self._param_labels["时间常数 τ2"].setText(
                _fmt(tau2, "s") if tau2 else "—（FOPDT 无二级惯性）"
            )
            self._param_labels["纯延迟 L"].setText(_fmt(params.get("delay_s"), "s"))
        else:
            for name in ("模型族", "稳态增益 K", "时间常数 τ1", "时间常数 τ2", "纯延迟 L"):
                self._param_labels[name].setText(EMPTY)

        conf = block.get("confidence") if isinstance(block.get("confidence"), dict) else {}
        self._quality_labels["拟合优度 R²"].setText(
            _fmt(conf.get("r2"), digits=4) + ("（仅作诊断，不采用）" if not usable else "")
            if conf.get("r2") is not None
            else EMPTY
        )
        self._quality_labels["RMSE"].setText(_fmt(conf.get("rmse"), digits=4))
        self._quality_labels["样本"].setText(
            f"{conf.get('n')} 拍 · dt={_fmt(conf.get('dt_s'), 's')} · 平滑 {conf.get('smooth')}"
            if conf.get("n") is not None
            else EMPTY
        )
        window = block.get("window") if isinstance(block.get("window"), dict) else {}
        if window.get("rows"):
            self._quality_labels["数据段"].setText(
                f"{window.get('rows')} 行 / {_fmt(window.get('duration_s'), 's')}"
                f"（{_fmt(window.get('start_ms') and window.get('start_ms') / 1000.0, 's')}"
                f"–{_fmt(window.get('end_ms') and window.get('end_ms') / 1000.0, 's')}）"
            )
        else:
            self._quality_labels["数据段"].setText(str(window.get("source") or EMPTY))
        residual = block.get("residual") if isinstance(block.get("residual"), dict) else {}
        self._quality_labels["残差"].setText(
            f"{residual.get('points')} 点 · |resid|max={_fmt(residual.get('max_abs'), digits=3)}"
            if residual.get("points")
            else "—（不可辨识不导出残差）"
        )
        self._quality_labels["来源"].setText(
            f"{source} · 引擎 {block.get('engine', {}).get('model', 'auto')}"
            if isinstance(block.get("engine"), dict)
            else source
        )

        notes = [str(n) for n in (block.get("notes") or []) if str(n).strip()]
        segment = block.get("segment") if isinstance(block.get("segment"), dict) else {}
        for note in segment.get("notes") or []:
            text = str(note).strip()
            if text and text not in notes:
                notes.append(text)
        if not usable:
            notes.append("判定不可辨识：参数栏一律留空，不拿拟合噪声冒充模型。")
        self._notes.setText(("说明：" + "；".join(notes)) if notes else "")

    def _populate_history(self, history: Any) -> None:
        rows = [h for h in (history or []) if isinstance(h, dict)]
        self._history.setRowCount(len(rows))
        for index, item in enumerate(rows):
            values = [
                _fmt_iso(item.get("recorded_at")),
                str(item.get("status") or EMPTY),
                str(item.get("family") or EMPTY),
                _fmt(item.get("gain")),
                _fmt(item.get("tau1_s")),
                _fmt(item.get("r2"), digits=4),
            ]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                cell.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                self._history.setItem(index, column, cell)

    def _clear_numbers(self) -> None:
        for label in self._param_labels.values():
            label.setText(EMPTY)
        for label in self._quality_labels.values():
            label.setText(EMPTY)
        self._notes.setText("")

    def _show_error(self, message: str) -> None:
        self._payload = None
        self._status.setText("辨识没有完成")
        self._reason.setText(message)
        self._status.setStyleSheet(
            f"font-size: 12pt; font-weight: 600; color: {COLORS['warn']};"
        )
        self._clear_numbers()

    @staticmethod
    def _closed_loop(block: Dict[str, Any]) -> bool:
        segment = block.get("segment") if isinstance(block.get("segment"), dict) else {}
        if segment.get("closed_loop"):
            return True
        return any("闭环" in str(note) for note in block.get("notes") or [])


__all__ = ["EMPTY", "STATUS_TEXT", "ModelReportDialog"]
