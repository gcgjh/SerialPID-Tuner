"""Ziegler-Nichols / IMC 自整定辅助面板（纯 PC 侧计算，不改动 MCU）。

面板只做三件事：
1. 录入临界增益/周期（闭环法）或对象 K/L/T（开环反应曲线法），按经典
   Z-N 公式算出 P / PI / PID 三组 Kp/Ki/Kd；
2. 模型基（IMC / λ）：手填 K/τ/L，或一键带入最近一次辨识结果 / 定性模型，
   按 IMC 公式算一组参数，并与同一模型的 Z-N 开环建议并排对比；
3. 把用户选中的一组参数经 ``applied`` 信号抛给主窗口，由链路层通过
   既有 ``PID_SET`` 帧下发。面板本身不打开串口、不碰固件。

公式文案唯一来源是本文件的 ``CLOSED_FORMULAS`` / ``OPEN_FORMULAS`` /
``IMC_FORMULA_LINES``：每个控制律一行（长表达式另起一行），参数名与数值
分开写，不使用连除式；系数与 ``zn_tuning.py`` / ``imc_tuning.py`` 逐项对应，
并由 ``tests/test_zn_panel.py`` / ``tests/test_imc_tuning.py`` 交叉核对。
"""

from __future__ import annotations

from typing import Callable, Dict, Optional, Sequence, Tuple

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..imc_tuning import (
    DEFAULT_FORM,
    DEFAULT_LEVEL,
    FORMULA_LINES,
    FORMS,
    LAMBDA_LEVELS,
    ModelSpec,
    confidence_label,
    imc_pid,
    lam_for,
    model_from_ident,
    qualitative_model,
    sensitivity,
    sensitivity_text,
)
from ..zn_tuning import ZNParams, zn_closed_loop, zn_open_loop
from .theme import COLORS

#: IMC 公式文案（系数与 ``imc_tuning.FORMULA_LINES`` 同一份，不另抄一遍）
IMC_FORMULAS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("SIMC", FORMULA_LINES["simc"] + ("λ = 档位 × τ（快 1 / 中 2 / 慢 3 倍）",)),
    ("RIVERA", FORMULA_LINES["rivera"]),
)

#: 闭环临界振荡法公式：(控制律, 公式行…)。系数与 zn_tuning.zn_closed_loop 一致。
#: 一行只写一个量，比例系数与积分时间分开放，避免"0.45Ku/Tu÷1.2"这种连除式。
CLOSED_FORMULAS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("P", ("Kp = 0.50 × Ku",)),
    ("PI", ("Kp = 0.45 × Ku", "Ti = Tu / 1.2")),
    ("PID", ("Kp = 0.60 × Ku", "Ti = Tu / 2", "Td = Tu / 8")),
)

#: 开环反应曲线法公式：(控制律, 公式行…)。系数与 zn_tuning.zn_open_loop 一致。
OPEN_FORMULAS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("P", ("Kp = T / (K × L)",)),
    ("PI", ("Kp = 0.90 × T / (K × L)", "Ti = 3.33 × L")),
    ("PID", ("Kp = 1.20 × T / (K × L)", "Ti = 2 × L", "Td = 0.5 × L")),
)

#: Ki / Kd 换算关系（三处口径之一：界面 · zn_tuning 注释 · 用户手册）
GAIN_CONVERSION = "Ki = Kp / Ti，Kd = Kp × Td（Ti、Td 单位 s）"

_NOT_READY_TEXT = "尚未计算，点击上方「计算 Z-N 参数」"
_LAWS = ("P", "PI", "PID")


def _make_spin(lo: float, hi: float, default: float, step: float, unit: str = "") -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(lo, hi)
    spin.setDecimals(4)
    spin.setSingleStep(step)
    spin.setValue(default)
    spin.setSuffix(f" {unit}" if unit else "")
    return spin


def _fmt(value: object) -> str:
    """表格里的数字：三位有效小数，缺失写 ``—``（不写 0 冒充测量值）。"""
    if value is None or isinstance(value, bool):
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if number != number:  # NaN
        return "—"
    return f"{number:.3g}"


class _WrappedLabel(QLabel):
    """可换行文本标签：首选高度按当前宽度算真实行数（空间够就不裁切），
    最小高度只报一行 —— 空间紧张时可以压缩，不会把左面板最小高度顶上去。
    """

    def sizeHint(self):  # noqa: N802 (Qt 命名)
        hint = super().sizeHint()
        width = self.width() if self.width() > 0 else hint.width()
        needed = self.heightForWidth(width) if width > 0 else -1
        height = needed if needed > 0 else hint.height()
        return QSize(hint.width(), max(height, self.fontMetrics().height()))

    def minimumSizeHint(self):  # noqa: N802 (Qt 命名)
        hint = super().minimumSizeHint()
        return QSize(hint.width(), self.fontMetrics().height())


def formula_lines(
    formulas: Sequence[Tuple[str, Tuple[str, ...]]],
    intro: str,
    conversion: str,
) -> list[str]:
    """把公式常数展开成逐行文案（构建标签与测试共用同一份拼法）。

    首行用 ``P`` / ``PI`` / ``PID`` 对齐到同一列，续行缩进到公式起始处，
    这样每行只放一个量，窄面板里不会被拆成参差的长短行。
    """
    lines = [intro]
    for law, body in formulas:
        for index, text in enumerate(body):
            prefix = law.ljust(4) if index == 0 else " " * 4
            lines.append(prefix + text)
    lines.append(conversion)
    return lines


def _build_formula_label(
    formulas: Sequence[Tuple[str, Tuple[str, ...]]],
    intro: str,
    conversion: str,
    name: str = "zn_formula",
) -> QLabel:
    """公式区：一段可换行纯文本，每个控制律一块，每行只写一个量。

    刻意用单段文本而不是表格：340 像素面板里 4 列表格的最小宽度会顶破面板
    （见 card19 风险段）；单段文本的最小高度与旧版相当，不会把左面板的最
    小高度再抬高，空间足够时又按真实行数展开、不裁切。
    """
    label = _WrappedLabel("\n".join(formula_lines(formulas, intro, conversion)))
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setObjectName(name)
    label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
    label.setStyleSheet(f"color: {COLORS['muted']};")
    policy = label.sizePolicy()
    policy.setHeightForWidth(True)
    label.setSizePolicy(policy)
    return label


class ZnPanel(QWidget):
    """Z-N / IMC 整定面板。``applied(Kp, Ki, Kd)`` 信号在点击下发时触发。"""

    applied = Signal(float, float, float)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._last_closed: Dict[str, ZNParams] = {}
        self._last_open: Dict[str, ZNParams] = {}
        #: IMC 页签：最近一次算出的参数（下发用）
        self._imc_result: Optional[object] = None
        #: 当前模型来源（manual / ok / low_confidence），决定标注文字
        self._imc_status = "manual"
        self._imc_source = "手动输入"
        #: 最近辨识结果的读取入口（由主窗口注入，见 main_window 的 set_ident_provider）
        self._ident_provider: Optional[Callable[[], Optional[Dict]]] = None
        #: 卡88：建议链入口（主窗口注入 ``ApiBridge.suggest`` 的 refresh 版）
        self._suggest_provider: Optional[Callable[[], Dict]] = None
        #: 卡88：最近一次建议报告（字典，测试与"只读"断言用）
        self._suggest_report: Optional[Dict] = None
        #: 卡92：建议历史读取入口（主窗口注入 ``ApiBridge.suggest_history``）
        self._history_provider: Optional[Callable[[], Dict]] = None
        #: 卡92：最近一次读到的历史摘要（叠加视图直接用这份，不再读盘）
        self._history_summary: Optional[Dict] = None
        #: 卡92：当前打开的叠加视图（测试用；同一时刻只留一个）
        self._drift_dialog: Optional[object] = None
        #: 卡98：建议比较入口（主窗口注入 ``ApiBridge.suggest_compare``）
        self._compare_provider: Optional[Callable[[], Dict]] = None
        #: 卡98：最近一次比较报告（对话框直接用这份，不再读盘）
        self._compare_summary: Optional[Dict] = None
        #: 卡98：当前打开的比较对话框
        self._compare_dialog: Optional[object] = None

        tabs = QTabWidget()
        tabs.addTab(self._build_closed_tab(), "闭环 · 临界振荡法")
        tabs.addTab(self._build_open_tab(), "开环 · 反应曲线法")
        tabs.addTab(self._build_imc_tab(), "模型基 · IMC")
        # 卡88：第四页是只读建议报告，**没有下发按钮**——只给建议，下发仍在
        # IMC 页签 / 参数面板由用户手动点。
        tabs.addTab(self._build_suggest_tab(), "建议 · 只读链")

        root = QVBoxLayout(self)
        root.addWidget(tabs)
        self._tabs = tabs
        # 卡92：第一次切到建议页时顺手读一次历史（只读一遍，之后走「刷新历史」按钮）。
        tabs.currentChanged.connect(self._on_tab_changed)

    def _on_tab_changed(self, index: int) -> None:
        if index != 3 or self._history_summary is not None:
            return
        if self._history_provider is not None:
            self._on_history()

    # -- 闭环临界振荡法 ----------------------------------------------------- #

    def _build_closed_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout()
        self._ku = _make_spin(0.001, 100000.0, 2.0, 0.1, "Ku")
        self._tu = _make_spin(0.001, 100.0, 2.0, 0.1, "s")
        form.addRow("临界增益 Ku", self._ku)
        form.addRow("临界周期 Tu", self._tu)

        btn = QPushButton("计算 Z-N 参数")
        btn.clicked.connect(self._on_closed_calc)

        self._closed_table = self._make_table()
        self._closed_stack = self._make_result_area(self._closed_table)

        self._closed_mode = QComboBox()
        self._closed_mode.addItems(list(_LAWS))
        self._closed_mode.currentTextChanged.connect(
            lambda mode: self._highlight(self._closed_table, self._last_closed, mode)
        )
        send = QPushButton("下发所选参数")
        send.clicked.connect(lambda: self._send(self._last_closed, self._closed_mode.currentText()))

        formulas = _build_formula_label(
            CLOSED_FORMULAS,
            "先用纯比例作用增大 Kp 至出现等幅振荡，记录此时的 Ku 与振荡周期 Tu。",
            GAIN_CONVERSION,
        )

        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.addLayout(form)
        lay.addWidget(btn)
        lay.addWidget(self._closed_stack)
        row = QHBoxLayout()
        row.addWidget(QLabel("选择控制律"))
        row.addWidget(self._closed_mode)
        row.addWidget(send)
        lay.addLayout(row)
        lay.addWidget(formulas)
        lay.addStretch(1)
        return page

    def _on_closed_calc(self) -> None:
        try:
            self._last_closed = zn_closed_loop(self._ku.value(), self._tu.value())
        except ValueError as exc:
            QMessageBox.warning(self, "输入无效", str(exc))
            return
        self._fill_table(self._closed_table, self._last_closed)
        self._closed_stack.setCurrentIndex(1)
        self._highlight(self._closed_table, self._last_closed, self._closed_mode.currentText())

    # -- 开环反应曲线法 ----------------------------------------------------- #

    def _build_open_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout()
        self._k = _make_spin(0.001, 100000.0, 1.0, 0.1, "K")
        self._l = _make_spin(0.001, 100.0, 0.5, 0.05, "s")
        self._t = _make_spin(0.001, 1000.0, 2.0, 0.1, "s")
        form.addRow("对象增益 K", self._k)
        form.addRow("纯滞后 L", self._l)
        form.addRow("时间常数 T", self._t)

        btn = QPushButton("计算 Z-N 参数")
        btn.clicked.connect(self._on_open_calc)

        self._open_table = self._make_table()
        self._open_stack = self._make_result_area(self._open_table)

        self._open_mode = QComboBox()
        self._open_mode.addItems(list(_LAWS))
        self._open_mode.currentTextChanged.connect(
            lambda mode: self._highlight(self._open_table, self._last_open, mode)
        )
        send = QPushButton("下发所选参数")
        send.clicked.connect(lambda: self._send(self._last_open, self._open_mode.currentText()))

        formulas = _build_formula_label(
            OPEN_FORMULAS,
            "对开环对象施加阶跃，由反应曲线切线法辨识 K、L、T。",
            GAIN_CONVERSION,
        )

        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.addLayout(form)
        lay.addWidget(btn)
        lay.addWidget(self._open_stack)
        row = QHBoxLayout()
        row.addWidget(QLabel("选择控制律"))
        row.addWidget(self._open_mode)
        row.addWidget(send)
        lay.addLayout(row)
        lay.addWidget(formulas)
        lay.addStretch(1)
        return page

    def _on_open_calc(self) -> None:
        try:
            self._last_open = zn_open_loop(self._k.value(), self._l.value(), self._t.value())
        except ValueError as exc:
            QMessageBox.warning(self, "输入无效", str(exc))
            return
        self._fill_table(self._open_table, self._last_open)
        self._open_stack.setCurrentIndex(1)
        self._highlight(self._open_table, self._last_open, self._open_mode.currentText())

    # -- 模型基整定（IMC / λ） ---------------------------------------------- #

    def set_ident_provider(self, provider: Callable[[], Optional[Dict]]) -> None:
        """注入"读最近一次辨识结果"的入口（主窗口传 ``ApiBridge.last_identify``）。

        用运行期回调而不是构造期对象：``ZnPanel`` 在 ``ApiBridge`` 之前构造，
        直接持有对象会拿到 None 并且永远不知道它后来被创建了。
        """
        self._ident_provider = provider

    def _build_imc_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout()
        self._imc_k = _make_spin(0.001, 100000.0, 0.193, 0.01, "K")
        self._imc_tau = _make_spin(0.001, 100000.0, 142.0, 5.0, "s")
        self._imc_l = _make_spin(0.0, 10000.0, 45.0, 1.0, "s")
        form.addRow("对象增益 K", self._imc_k)
        # τ 与 L 放一行：三个输入挤成三行会把面板最小高度顶上去（340 px 窄栏里
        # 每多一行就是一次滚动），两个自解释的输入框并排仍能读清。
        tau_l_row = QHBoxLayout()
        tau_l_row.addWidget(QLabel("τ"))
        tau_l_row.addWidget(self._imc_tau)
        tau_l_row.addWidget(QLabel("L"))
        tau_l_row.addWidget(self._imc_l)
        form.addRow("时间常数 / 纯滞后", tau_l_row)

        # 输入来源三选一：手填（默认）/ 最近辨识结果 / 定性模型
        from_ident = QPushButton("用最近辨识结果")
        from_ident.setToolTip("读本进程最近一次辨识结果；低置信模型会自动标注")
        from_ident.clicked.connect(self._on_imc_from_ident)
        from_qual = QPushButton("用定性模型")
        from_qual.setToolTip("真机定性模型（K=0.193 / τ=142 s / L=45 s，低置信）")
        from_qual.clicked.connect(self._on_imc_qualitative)
        source_row = QHBoxLayout()
        source_row.addWidget(from_ident)
        source_row.addWidget(from_qual)

        self._imc_note = _WrappedLabel("手动输入：未经辨识验证，参数只作参考")
        self._imc_note.setWordWrap(True)
        self._imc_note.setObjectName("imc_confidence")
        self._imc_note.setStyleSheet(f"color: {COLORS['warn']};")

        combo_row = QHBoxLayout()
        self._imc_level = QComboBox()
        for name, ratio in LAMBDA_LEVELS.items():
            self._imc_level.addItem(f"{name}（λ = {ratio:g} × τ）", name)
        self._imc_level.setCurrentIndex(list(LAMBDA_LEVELS).index(DEFAULT_LEVEL))
        self._imc_level.setToolTip("λ 越大越保守：快 = 1 × τ，中 = 2 × τ，慢 = 3 × τ")
        self._imc_form = QComboBox()
        self._imc_form.addItem("SIMC · 无微分", "simc")
        self._imc_form.addItem("Rivera · 带微分", "rivera")
        self._imc_form.setCurrentIndex(list(FORMS).index(DEFAULT_FORM))
        combo_row.addWidget(QLabel("响应档位"))
        combo_row.addWidget(self._imc_level)
        combo_row.addWidget(self._imc_form)

        calc = QPushButton("计算 IMC 参数")
        calc.clicked.connect(self._on_imc_calc)
        send = QPushButton("下发 IMC 参数")
        send.clicked.connect(self._send_imc)
        action_row = QHBoxLayout()
        action_row.addWidget(calc)
        action_row.addWidget(send)

        self._imc_table = QTableWidget(2, 6)
        self._imc_table.setHorizontalHeaderLabels(
            ["方案", "Kp", "Ki", "Kd", "Ti (s)", "Td (s)"]
        )
        self._imc_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._imc_table.horizontalHeader().setStretchLastSection(True)
        # 结果表只有两行：把最小高度压到"表头 + 两行"，别让 340 px 窄栏为了
        # 一张空表预留一大块高度（空间够时 sizeHint 仍按内容给）。
        self._imc_table.setMinimumHeight(52)
        self._imc_stack = self._make_result_area(self._imc_table)

        # 敏感度区间只在算完之后才有内容：初始隐藏，避免空占一行高度
        self._imc_sens = _WrappedLabel("")
        self._imc_sens.setWordWrap(True)
        self._imc_sens.setObjectName("imc_sensitivity")
        self._imc_sens.setStyleSheet(f"color: {COLORS['muted']};")
        self._imc_sens.setVisible(False)

        formulas = _build_formula_label(
            IMC_FORMULAS,
            "模型基整定按对象模型 K / τ / L 与期望闭环速度 λ 换参数，λ 越小越激进。",
            GAIN_CONVERSION,
            name="imc_formula",
        )

        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.addLayout(form)
        lay.addLayout(source_row)
        lay.addWidget(self._imc_note)
        lay.addLayout(combo_row)
        lay.addLayout(action_row)
        lay.addWidget(self._imc_stack)
        lay.addWidget(self._imc_sens)
        lay.addWidget(formulas)
        lay.addStretch(1)
        return page

    # -- 建议报告（卡88）：只读链 ------------------------------------------- #

    def set_suggest_provider(self, provider: Callable[[], Dict]) -> None:
        """注入「生成建议」入口；主窗口传 ``lambda: self._api.suggest(refresh=True)``。"""
        self._suggest_provider = provider

    def _build_suggest_tab(self) -> QWidget:
        page = QWidget()
        note = _WrappedLabel(
            "只读链：瞬态扫描 → 辨识 → IMC 三档（λ = 1 / 2 / 3 × τ）→ 建议报告。"
            "报告只给建议，不会自动下发；要下发请把数值带到「模型基 · IMC」或参数面板手动点。"
        )
        note.setWordWrap(True)
        note.setObjectName("suggest_scope")
        note.setStyleSheet(f"color: {COLORS['muted']};")

        self._suggest_btn = QPushButton("生成建议（辨识 → IMC）")
        self._suggest_btn.setToolTip(
            "读当前遥测缓冲跑一次辨识，再按三档 λ 算 IMC 参数并试跑闭环；只读，不下发"
        )
        self._suggest_btn.clicked.connect(self._on_suggest)

        self._suggest_hint = _WrappedLabel("还没有生成建议")
        self._suggest_hint.setWordWrap(True)
        self._suggest_hint.setObjectName("suggest_status")
        self._suggest_hint.setStyleSheet(f"color: {COLORS['muted']};")

        self._suggest_text = QPlainTextEdit()
        self._suggest_text.setReadOnly(True)
        self._suggest_text.setObjectName("suggest_report")
        self._suggest_text.setPlaceholderText(
            "点「生成建议」后，这里给出对象模型（K/τ/L、R²、置信等级）、"
            "三档 IMC 参数与当前 Kp/Ki/Kd 的对比。"
        )
        self._suggest_text.setMinimumHeight(140)

        # 卡92：历史表格（时间/置信/K/τ/L/R²/中档 Kp）+ 叠加视图入口。
        # 只读：表格不写盘、不下发，点「生成建议」才由 ApiBridge 追加一条历史。
        self._history_btn = QPushButton("刷新历史")
        self._history_btn.setToolTip("重新读一次建议历史 JSONL（只读，不触发辨识）")
        self._history_btn.clicked.connect(self._on_history)

        self._drift_btn = QPushButton("漂移 + 建议叠加视图")
        self._drift_btn.setToolTip("把多次建议的对象模型与三档 Kp 按相对首次的倍数画在一起")
        self._drift_btn.clicked.connect(self._on_drift_view)

        self._compare_btn = QPushButton("比较历史建议")
        self._compare_btn.setToolTip(
            "按新鲜度、模型漂移一致性、当前参数距离比较多次建议；只读，不选择、不下发"
        )
        self._compare_btn.clicked.connect(self._on_compare)

        history_row = QHBoxLayout()
        history_row.addWidget(self._history_btn)
        history_row.addWidget(self._drift_btn)
        history_row.addWidget(self._compare_btn)

        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.addWidget(note)
        lay.addWidget(self._suggest_btn)
        lay.addWidget(self._suggest_hint)
        lay.addWidget(self._suggest_text, 1)
        lay.addLayout(history_row)
        return page

    def set_history_provider(self, provider: Callable[[], Dict]) -> None:
        """注入建议历史入口；主窗口传 ``lambda: self._api.suggest_history()``。"""
        self._history_provider = provider

    def set_compare_provider(self, provider: Callable[[], Dict]) -> None:
        """注入建议比较入口；主窗口传 ``lambda: self._api.suggest_compare()``。"""
        self._compare_provider = provider

    def _on_history(self) -> None:
        """读一次历史并刷新表格（读失败只在提示行说，不弹窗、不清空表格）。"""
        if self._history_provider is None:
            self._history_hint("历史入口未接入（主窗口没有注入 ApiBridge.suggest_history）",
                               COLORS["err"])
            return
        try:
            summary = dict(self._history_provider() or {})
        except Exception as exc:  # noqa: BLE001 - 读历史失败不能炸界面
            self._history_hint(f"读建议历史失败：{exc}", COLORS["err"])
            return
        self._history_summary = summary
        count = int(summary.get("count") or 0)
        if count <= 0:
            self._history_hint(
                str(summary.get("message") or "还没有建议历史；生成一次建议就会记一条"),
                COLORS["muted"],
            )
        else:
            latest = (summary.get("history") or [{}])[-1]
            self._history_hint(
                f"共 {count} 条建议历史（表格与曲线在叠加视图里）；只读，不参与下发",
                COLORS["ok"] if latest.get("usable_for_tuning") else COLORS["warn"],
            )

    def _fill_history_table(self, summary: Dict) -> None:
        rows = list(summary.get("history") or [])
        self._history_table.setRowCount(0)
        for row in reversed(rows[-8:]):  # 最新在上
            index = self._history_table.rowCount()
            self._history_table.insertRow(index)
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
                self._history_table.setItem(index, column, item)
        self._history_table.resizeColumnsToContents()

    def _on_drift_view(self) -> None:
        """打开只读叠加视图（用最近一次读到的历史摘要，不重复读盘）。"""
        if self._history_summary is None:
            self._on_history()
        summary = self._history_summary or {}
        if not summary.get("available"):
            self._history_hint(
                "还没有可画的历史：先点「生成建议」，不同对象状态下多生成几次再来",
                COLORS["warn"],
            )
            return
        from .suggest_drift import SuggestDriftDialog

        dialog = SuggestDriftDialog(summary, self)
        self._drift_dialog = dialog
        dialog.show()

    def _history_hint(self, text: str, color: str) -> None:
        """历史提示复用建议状态行（面板窄，不另占一行）。"""
        self._suggest_hint.setText(text)
        self._suggest_hint.setStyleSheet(f"color: {color};")

    def _on_compare(self) -> None:
        """card98：读一次比较报告并打开只读对话框（不选、不下发）。"""
        if self._compare_provider is None:
            self._history_hint(
                "比较入口未接入（主窗口没有注入 ApiBridge.suggest_compare）",
                COLORS["err"],
            )
            return
        try:
            report = dict(self._compare_provider() or {})
        except Exception as exc:  # noqa: BLE001 - 读比较失败不能炸界面
            self._history_hint(f"生成建议比较失败：{exc}", COLORS["err"])
            return
        self._compare_summary = report
        if not report.get("available"):
            self._history_hint(
                str(report.get("message") or "还没有建议历史；先生成至少两次建议再来比较"),
                COLORS["muted"],
            )
            return
        count = int(report.get("count") or 0)
        nearest = report.get("nearest") or {}
        latest = report.get("latest") or {}
        self._history_hint(
            f"共 {count} 条建议；最近一次第 {latest.get('index', '—')} 次，"
            f"离当前最近第 {nearest.get('index', '—')} 次；只读，不参与下发",
            COLORS["ok"] if report.get("current") else COLORS["warn"],
        )
        from .suggest_compare_dialog import SuggestCompareDialog

        dialog = SuggestCompareDialog(report, self)
        self._compare_dialog = dialog
        dialog.show()

    def _on_suggest(self) -> None:
        if self._suggest_provider is None:
            self._suggest_hint.setText("建议链未接入（主窗口没有注入 ApiBridge.suggest）")
            self._suggest_hint.setStyleSheet(f"color: {COLORS['err']};")
            return

        from ..auto_tune_suggest import render_text

        self._suggest_btn.setEnabled(False)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            report = dict(self._suggest_provider() or {})
        except Exception as exc:  # noqa: BLE001 - 生成失败不能炸界面
            self._suggest_report = None
            self._suggest_text.setPlainText("")
            self._suggest_hint.setText(f"生成建议失败：{exc}")
            self._suggest_hint.setStyleSheet(f"color: {COLORS['err']};")
            return
        finally:
            QApplication.restoreOverrideCursor()
            self._suggest_btn.setEnabled(True)

        self._suggest_report = report
        self._suggest_text.setPlainText(render_text(report))
        if report.get("available"):
            conf = report.get("confidence") or {}
            label = str(conf.get("label") or "未知置信")
            usable = bool(conf.get("usable_for_tuning"))
            self._suggest_hint.setText(
                f"已生成：{label}；报告只读，不会下发"
                + ("" if usable else "（低置信：只作方向参考）")
            )
            self._suggest_hint.setStyleSheet(
                f"color: {COLORS['ok'] if usable else COLORS['warn']};"
            )
        else:
            self._suggest_hint.setText(
                str(report.get("reason") or "没有可用的辨识结果")
                + (f"｜{report['hint']}" if report.get("hint") else "")
            )
            self._suggest_hint.setStyleSheet(f"color: {COLORS['warn']};")

        # 卡92：可用报告已被 ApiBridge 追加进历史，这里顺手刷新表格（只读一次盘）。
        if report.get("available") and self._history_provider is not None:
            self._on_history()
            if report.get("history_error"):
                self._history_hint(
                    f"建议已生成，但历史写入失败：{report['history_error']}",
                    COLORS["err"],
                )

    def _apply_imc_model(self, model: ModelSpec, note: str, color: str) -> None:
        """把模型填进输入框并写清来源与置信（不静默替换已有值不报来路）。"""
        self._imc_k.setValue(max(model.k, self._imc_k.minimum()))
        self._imc_tau.setValue(max(model.tau, self._imc_tau.minimum()))
        self._imc_l.setValue(max(model.delay, self._imc_l.minimum()))
        self._imc_status = model.status
        self._imc_source = model.source
        self._imc_note.setText(note)
        self._imc_note.setStyleSheet(f"color: {color};")

    def _on_imc_from_ident(self) -> None:
        block = None
        if self._ident_provider is not None:
            try:
                block = self._ident_provider()
            except Exception as exc:  # noqa: BLE001 - 读缓存失败不该炸开界面
                self._imc_note.setText(f"读最近辨识结果失败：{exc}")
                self._imc_note.setStyleSheet(f"color: {COLORS['err']};")
                return
        if not block:
            self._imc_note.setText(
                "还没有辨识结果：先连上跑一段遥测，在「对象模型」里点「立即辨识」，再回来点这里"
            )
            self._imc_note.setStyleSheet(f"color: {COLORS['warn']};")
            return
        try:
            model = model_from_ident(block)
        except ValueError as exc:
            # 拒绝给数：表与敏感度都收回空态，别留下上一轮的旧数字
            self._imc_result = None
            self._imc_stack.setCurrentIndex(0)
            self._imc_sens.setVisible(False)
            self._imc_note.setText(str(exc))
            self._imc_note.setStyleSheet(f"color: {COLORS['err']};")
            return

        label = confidence_label(model.status)
        color = COLORS["ok"] if model.status == "ok" else COLORS["warn"]
        note = f"{label} · 来源：{model.source}"
        if model.notes:
            note += f"\n{model.notes[0]}"
        self._apply_imc_model(model, note, color)
        self._on_imc_calc()

    def _on_imc_qualitative(self) -> None:
        model = qualitative_model()
        self._apply_imc_model(
            model,
            f"{confidence_label(model.status)} · 真机定性模型 K=0.193 / τ=142 s / L=45 s"
            "（878 s 数据实验性拟合，只能看方向，别照抄）",
            COLORS["warn"],
        )
        self._on_imc_calc()

    def _on_imc_calc(self) -> None:
        level = str(self._imc_level.currentData() or DEFAULT_LEVEL)
        form = str(self._imc_form.currentData() or DEFAULT_FORM)
        k, tau, delay = self._imc_k.value(), self._imc_tau.value(), self._imc_l.value()
        try:
            lam = lam_for(tau, level)
            params = imc_pid(k, tau, delay, lam, form)
            sens = sensitivity(k, tau, delay, lam, form)
        except ValueError as exc:
            QMessageBox.warning(self, "输入无效", str(exc))
            return

        self._imc_result = params
        cells = ["IMC", f"{params.kp:.4g}", f"{params.ki:.4g}", f"{params.kd:.4g}",
                 f"{params.ti:.4g}", f"{params.td:.4g}"]
        for col, text in enumerate(cells):
            self._imc_table.setItem(0, col, QTableWidgetItem(text))

        # 对比行：同一模型的 Z-N 开环法（T 取 τ），看激进 vs 保守
        zn_cells = ["Z-N 开环 PID", "—", "—", "—", "—", "—"]
        if delay > 0:
            zn = zn_open_loop(k, delay, tau)["PID"]
            zn_cells = ["Z-N 开环 PID", f"{zn.kp:.4g}", f"{zn.ki:.4g}", f"{zn.kd:.4g}",
                        "—" if zn.ti is None else f"{zn.ti:.4g}",
                        "—" if zn.td is None else f"{zn.td:.4g}"]
        for col, text in enumerate(zn_cells):
            self._imc_table.setItem(1, col, QTableWidgetItem(text))

        self._imc_stack.setCurrentIndex(1)
        self._imc_sens.setText(
            f"λ = {lam:.4g} s；{sensitivity_text(sens)}"
            + ("" if delay > 0 else "；L = 0 时 Z-N 开环法不适用，对比行留空")
        )
        self._imc_sens.setVisible(True)
        if self._imc_status == "manual":
            self._imc_note.setText("手动输入：未经辨识验证，参数只作参考")
            self._imc_note.setStyleSheet(f"color: {COLORS['warn']};")

    def _send_imc(self) -> None:
        if self._imc_result is None:
            QMessageBox.information(self, "提示", "请先计算 IMC 参数，再下发。")
            return
        p = self._imc_result
        self.applied.emit(p.kp, p.ki, p.kd)

    # -- 结果区：未计算提示 ↔ 结果表格 -------------------------------------- #
    @staticmethod
    def _make_result_area(table: QTableWidget) -> QStackedWidget:
        """结果区两页：占位提示 / 结果表格。

        用 QStackedWidget 而不是直接隐藏控件：两页高度取最大值，切换时
        结果区不会跳高跳矮。
        """
        stack = QStackedWidget()
        placeholder = QLabel(_NOT_READY_TEXT)
        placeholder.setWordWrap(True)
        placeholder.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        placeholder.setStyleSheet(f"color: {COLORS['muted']};")
        placeholder.setObjectName("zn_placeholder")
        stack.addWidget(placeholder)
        stack.addWidget(table)
        stack.setCurrentIndex(0)
        return stack

    @staticmethod
    def _make_table() -> QTableWidget:
        table = QTableWidget(3, 6)
        table.setHorizontalHeaderLabels(["控制律", "Kp", "Ki", "Kd", "Ti (s)", "Td (s)"])
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    @staticmethod
    def _fill_table(table: QTableWidget, result: Dict[str, ZNParams]) -> None:
        for row, mode in enumerate(_LAWS):
            p = result[mode]
            cells = [
                mode, f"{p.kp:.4g}", f"{p.ki:.4g}", f"{p.kd:.4g}",
                "—" if p.ti is None else f"{p.ti:.4g}",
                "—" if p.td is None else f"{p.td:.4g}",
            ]
            for col, text in enumerate(cells):
                table.setItem(row, col, QTableWidgetItem(text))

    @staticmethod
    def _highlight(table: QTableWidget, result: Dict[str, ZNParams], mode: str) -> None:
        """高亮下拉框当前选中的控制律行（加粗 + 强调色）。"""
        if not result:
            return
        bold = QFont()
        bold.setBold(True)
        for row, law in enumerate(_LAWS):
            active = law == mode and law in result
            for col in range(table.columnCount()):
                item = table.item(row, col)
                if item is None:
                    continue
                font = QFont(item.font())
                font.setBold(active)
                item.setFont(font)
                item.setForeground(QColor(COLORS["accent"] if active else COLORS["text"]))

    def _send(self, result: Dict[str, ZNParams], mode: str) -> None:
        if mode not in result:
            QMessageBox.information(self, "提示", "请先计算参数，再选择控制律下发。")
            return
        p = result[mode]
        self.applied.emit(p.kp, p.ki, p.kd)


# 兼容别名：旧名 ZnTuningPanel 仍可导入
ZnTuningPanel = ZnPanel
