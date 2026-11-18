"""card68 验收：IMC 页签的接入行为（带入辨识结果、置信标注、下发通道）。

覆盖：
    * 第三个页签存在且标题写明 IMC；
    * 手填 → 结果两行（IMC / 同模型 Z-N 对比）+ 敏感度区间一句话；
    * 「用最近辨识结果」走注入的回调：低置信自动标注"仅供参考"，不可辨识拒绝给数；
    * 没有结果时是提示，不是空表；
    * SOPDT 降档说明出现在标注里；
    * 下发复用 ``applied`` 信号（只到建议，不自动下发）。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from serialpid.gui.zn_panel import ZnPanel  # noqa: E402

_IDENT_OK = {
    "status": "ok", "kind": "FOPDT", "source": "session",
    "params": {"gain": 0.193, "tau1_s": 142.0, "tau2_s": 0.0, "delay_s": 45.0},
}


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_third_tab_is_imc() -> None:
    _app()
    panel = ZnPanel()
    assert panel._tabs.count() == 4, "IMC 之后还有 card88 的「建议 · 只读链」页"
    assert "IMC" in panel._tabs.tabText(2)
    assert "建议" in panel._tabs.tabText(3)


def test_manual_calc_fills_two_rows_and_sensitivity() -> None:
    _app()
    panel = ZnPanel()
    assert panel._imc_stack.currentIndex() == 0, "未计算时应是提示页"
    panel._imc_k.setValue(0.193)
    panel._imc_tau.setValue(142.0)
    panel._imc_l.setValue(45.0)
    panel._on_imc_calc()
    assert panel._imc_stack.currentIndex() == 1
    for col in range(6):
        assert panel._imc_table.item(0, col).text() != "", "IMC 行缺格"
        assert panel._imc_table.item(1, col).text() != "", "Z-N 对比行缺格"
    assert panel._imc_table.item(1, 0).text().startswith("Z-N")
    assert "±50%" in panel._imc_sens.text(), panel._imc_sens.text()
    assert "手动输入" in panel._imc_note.text()


def test_bring_in_low_confidence_is_labelled() -> None:
    _app()
    panel = ZnPanel()
    block = dict(_IDENT_OK, status="low_confidence")
    panel.set_ident_provider(lambda: block)
    panel._on_imc_from_ident()
    assert "仅供参考" in panel._imc_note.text()
    assert panel._imc_k.value() == 0.193
    assert panel._imc_tau.value() == 142.0
    assert panel._imc_l.value() == 45.0
    assert panel._imc_stack.currentIndex() == 1, "带入模型后应当自动算一遍"


def test_bring_in_ok_is_marked_usable() -> None:
    _app()
    panel = ZnPanel()
    panel.set_ident_provider(lambda: dict(_IDENT_OK))
    panel._on_imc_from_ident()
    assert panel._imc_note.text().startswith("可用")


def test_no_ident_result_shows_hint_not_numbers() -> None:
    _app()
    panel = ZnPanel()
    panel.set_ident_provider(lambda: None)
    panel._on_imc_from_ident()
    assert "还没有辨识结果" in panel._imc_note.text()
    assert panel._imc_stack.currentIndex() == 0
    assert panel._imc_result is None


def test_not_identifiable_refuses_and_keeps_table_empty() -> None:
    _app()
    panel = ZnPanel()
    panel.set_ident_provider(lambda: {"status": "not_identifiable", "kind": "FOPDT", "params": None})
    panel._on_imc_from_ident()
    assert "不给整定建议" in panel._imc_note.text()
    assert panel._imc_stack.currentIndex() == 0
    assert panel._imc_result is None


def test_sopdt_bring_in_states_the_approximation() -> None:
    _app()
    panel = ZnPanel()
    block = {"status": "ok", "kind": "SOPDT",
             "params": {"gain": 1.0, "tau1_s": 142.0, "tau2_s": 44.0, "delay_s": 45.0}}
    panel.set_ident_provider(lambda: block)
    panel._on_imc_from_ident()
    assert "SOPDT 降档" in panel._imc_note.text()
    assert panel._imc_tau.value() == 186.0


def test_send_emits_applied_signal() -> None:
    _app()
    panel = ZnPanel()
    caught = []
    panel.applied.connect(lambda kp, ki, kd: caught.append((kp, ki, kd)))
    panel._on_imc_calc()
    panel._send_imc()
    assert len(caught) == 1
    kp, ki, kd = caught[0]
    assert kp > 0 and ki > 0 and kd >= 0


def test_qualitative_button_fills_known_model() -> None:
    _app()
    panel = ZnPanel()
    panel._on_imc_qualitative()
    assert panel._imc_k.value() == 0.193
    assert panel._imc_tau.value() == 142.0
    assert "仅供参考" in panel._imc_note.text()
    assert panel._imc_stack.currentIndex() == 1


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
