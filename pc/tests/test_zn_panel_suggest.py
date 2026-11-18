# -*- coding: utf-8 -*-
"""卡88 验收：Z-N 面板「建议 · 只读链」页签的界面行为。

覆盖：
    * 第四页签存在，标题写明"建议"；
    * 点「生成建议」把编排器的报告渲染出来（模型/三档/对比都在），
      并且**不**触发 ``applied`` 信号（面板里没有下发按钮，也不会自动下发）；
    * 没有注入 provider / provider 抛错 / 报告不可用 三种失败路径都有可读提示，
      不是空白；
    * 低置信报告在状态行明确标注"只作方向参考"。

运行：cd pc && python -m pytest tests/test_zn_panel_suggest.py -q
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from serialpid.auto_tune_suggest import build_suggestion  # noqa: E402
from serialpid.gui.zn_panel import ZnPanel  # noqa: E402

_IDENT_OK = {
    "status": "ok", "kind": "FOPDT", "source": "session",
    "params": {"gain": 2.0, "tau1_s": 60.0, "tau2_s": 0.0, "delay_s": 20.0},
    "confidence": {"r2": 0.98, "rmse": 0.4, "n": 900, "dt_s": 0.2},
}
_CURRENT = {"kp": 1.2, "ki": 0.05, "kd": 0.0, "sp": 500.0, "source": "ui", "age_s": None}


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _report():
    return build_suggestion(_IDENT_OK, _CURRENT)


def test_suggest_tab_exists_after_imc() -> None:
    _app()
    panel = ZnPanel()
    assert panel._tabs.count() == 4
    assert "IMC" in panel._tabs.tabText(2)
    assert "建议" in panel._tabs.tabText(3)


def test_generate_renders_report_and_never_auto_applies() -> None:
    _app()
    panel = ZnPanel()
    caught = []
    panel.applied.connect(lambda kp, ki, kd: caught.append((kp, ki, kd)))
    panel.set_suggest_provider(_report)

    panel._on_suggest()

    text = panel._suggest_text.toPlainText()
    assert "对象模型" in text
    assert "IMC 三档建议" in text
    assert "与当前参数对比" in text
    assert "不会自动改设备" in text
    assert panel._suggest_report is not None
    assert panel._suggest_report["auto_apply"] is False
    assert caught == [], "建议链绝不能自动下发"
    assert "已生成" in panel._suggest_hint.text()


def test_low_confidence_is_marked_in_status_line() -> None:
    _app()
    panel = ZnPanel()
    report = build_suggestion(dict(_IDENT_OK, status="low_confidence"), _CURRENT)
    panel.set_suggest_provider(lambda: report)
    panel._on_suggest()
    assert "只作方向参考" in panel._suggest_hint.text()
    assert "仅供参考" in panel._suggest_text.toPlainText()


def test_provider_error_shows_reason_not_blank() -> None:
    _app()
    panel = ZnPanel()

    def boom():
        raise RuntimeError("遥测缓冲里没有任何样本")

    panel.set_suggest_provider(boom)
    panel._on_suggest()
    assert "生成建议失败" in panel._suggest_hint.text()
    assert "没有任何样本" in panel._suggest_hint.text()
    assert panel._suggest_text.toPlainText() == ""
    assert panel._suggest_btn.isEnabled(), "失败后按钮必须恢复可点"


def test_unavailable_report_shows_hint() -> None:
    _app()
    panel = ZnPanel()
    report = build_suggestion({"status": "not_identifiable", "params": None,
                               "reason": "窗口内没有可用的阶跃段"}, _CURRENT)
    panel.set_suggest_provider(lambda: report)
    panel._on_suggest()
    text = panel._suggest_text.toPlainText()
    assert "没有可用的建议" in text
    assert "阶跃段" in panel._suggest_hint.text()
    assert panel._suggest_report["available"] is False


def test_missing_provider_is_reported() -> None:
    _app()
    panel = ZnPanel()
    panel._on_suggest()
    assert "未接入" in panel._suggest_hint.text()
    assert panel._suggest_text.toPlainText() == ""


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
