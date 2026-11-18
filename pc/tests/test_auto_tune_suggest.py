# -*- coding: utf-8 -*-
"""卡88（0.3.0 主线 B0）验收：辨识 → IMC 三档 → 建议报告的只读编排。

这一组只验**编排**（算法本身在 ``test_ident`` / ``test_imc_tuning``）：

* 三档建议必须与 ``imc_pid`` 逐项一致（编排不能私自改公式）；
* 与当前参数对比给倍数与方向，不是"看起来差不多"；
* ``not_identifiable`` 一个数字都不给，``low_confidence`` 给数但必须标"仅供参考"；
* 报告永远 ``auto_apply=False`` / ``writes_device=False``；
* 仿真对象端到端：已知模型 → 辨识 → IMC 建议，建议参数在闭环试跑里响应合理。

运行：cd pc && python -m pytest tests/test_auto_tune_suggest.py -q
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from serialpid.auto_tune_suggest import (  # noqa: E402
    build_suggestion,
    render_text,
    summarize_transients,
)
from serialpid.imc_tuning import LAMBDA_LEVELS, imc_pid, lam_for  # noqa: E402

_IDENT_OK = {
    "status": "ok",
    "kind": "FOPDT",
    "source": "session",
    "at": "2026-11-18T10:00:00+08:00",
    "params": {"gain": 2.0, "tau1_s": 60.0, "tau2_s": 0.0, "delay_s": 20.0},
    "confidence": {"r2": 0.98, "rmse": 0.4, "n": 900, "dt_s": 0.2},
    "segment": {"rows": 900, "duration_s": 180.0, "t_step_s": 3.0,
                "delta_u": 40.0, "delta_y": 80.0},
}


def _current(kp: float = 1.2, ki: float = 0.05, kd: float = 0.0,
             sp: float = 500.0, source: str = "ack"):
    return {"kp": kp, "ki": ki, "kd": kd, "sp": sp, "source": source, "age_s": 12.0}


# --------------------------------------------------------------------------- #
# 三档建议 = imc_tuning 的同一组数
# --------------------------------------------------------------------------- #


def test_three_levels_match_imc_formula():
    report = build_suggestion(_IDENT_OK, _current())

    assert report["available"] is True
    assert report["level_order"] == list(LAMBDA_LEVELS)
    for name in ("快", "中", "慢"):
        block = report["suggestions"][name]
        expected = imc_pid(2.0, 60.0, 20.0, lam_for(60.0, name), "simc")
        assert block["lam_s"] == pytest.approx(expected.lam)
        for key, want in (("kp", expected.kp), ("ki", expected.ki),
                          ("kd", expected.kd), ("ti", expected.ti), ("td", expected.td)):
            assert block["params"][key] == pytest.approx(want, rel=1e-9), key

    kps = [report["suggestions"][n]["params"]["kp"] for n in ("快", "中", "慢")]
    assert kps[0] > kps[1] > kps[2], "λ 越大必须越保守（Kp 递减）"


def test_report_states_model_confidence_and_segment():
    report = build_suggestion(_IDENT_OK, _current())
    model = report["model"]
    assert model["k"] == pytest.approx(2.0)
    assert model["tau"] == pytest.approx(60.0)
    assert model["l"] == pytest.approx(20.0)
    assert report["confidence"]["label"] == "可用"
    assert report["confidence"]["usable_for_tuning"] is True
    assert report["confidence"]["r2"] == pytest.approx(0.98)
    assert report["identify"]["segment"]["rows"] == 900


def test_comparison_gives_ratio_and_direction():
    report = build_suggestion(_IDENT_OK, _current(kp=1.2))
    comp = report["comparison"]
    assert comp["available"] is True
    assert comp["current"]["kp"] == pytest.approx(1.2)
    mid = comp["levels"]["中"]
    assert mid["kp"]["ratio"] == pytest.approx(
        report["suggestions"]["中"]["params"]["kp"] / 1.2, abs=1e-3
    )
    assert "×" in mid["verdict"]
    assert comp["default_level"] == "中"
    assert comp["default"]["verdict"] == mid["verdict"]


def test_comparison_without_current_params_is_honest():
    report = build_suggestion(_IDENT_OK, None)
    assert report["available"] is True
    assert report["comparison"]["available"] is False
    assert "未知" in report["comparison"]["reason"]


def test_report_is_read_only_by_construction():
    report = build_suggestion(_IDENT_OK, _current())
    assert report["auto_apply"] is False
    assert report["writes_device"] is False
    text = render_text(report)
    assert "只读" in text
    assert "不会自动改设备" in text
    assert "auto_apply=False" in " ".join(report["notes"])


def test_render_text_covers_all_four_sections():
    text = render_text(build_suggestion(_IDENT_OK, _current()))
    for title in ("对象模型", "IMC 三档建议", "与当前参数对比", "边界与下一步"):
        assert title in text, title
    for level in ("快档（", "中档（", "慢档（"):
        assert level in text


# --------------------------------------------------------------------------- #
# 边界：不可辨识 / 低置信 / 缺输入
# --------------------------------------------------------------------------- #


def test_not_identifiable_gives_no_numbers_at_all():
    report = build_suggestion({"status": "not_identifiable", "params": None,
                               "reason": "窗口内没有可用的阶跃段"}, _current())
    assert report["available"] is False
    assert report["reason_code"] == "not_identifiable"
    assert report["suggestions"] == {}
    assert report["comparison"] is None
    assert report["model"] is None
    assert "阶跃段" in report["reason"]
    text = render_text(report)
    assert "没有可用的建议" in text
    assert "Kp=" not in text


def test_missing_identify_is_explained_not_guessed():
    report = build_suggestion(None, _current())
    assert report["available"] is False
    assert report["reason_code"] == "no_identify"
    assert "先跑一次辨识" in report["reason"]


def test_low_confidence_still_numbers_but_flagged():
    low = dict(_IDENT_OK, status="low_confidence")
    report = build_suggestion(low, _current())
    assert report["available"] is True
    assert report["confidence"]["usable_for_tuning"] is False
    assert any("仅供参考" in w for w in report["warnings"])
    assert report["suggestions"]["中"]["params"]["kp"] > 0, "低置信仍给方向性数字"
    assert "别直接照抄" in " ".join(report["warnings"])


def test_unknown_status_is_refused():
    report = build_suggestion({"status": "weird", "params": {"gain": 1.0}}, _current())
    assert report["available"] is False
    assert report["reason_code"] == "identify_unusable"


def test_sopdt_downgrade_is_stated():
    sopdt = {
        "status": "ok", "kind": "SOPDT",
        "params": {"gain": 1.0, "tau1_s": 142.0, "tau2_s": 44.0, "delay_s": 45.0},
        "confidence": {"r2": 0.9, "rmse": 0.5, "n": 600, "dt_s": 0.5},
    }
    report = build_suggestion(sopdt, _current())
    assert report["model"]["tau"] == pytest.approx(186.0)
    assert "SOPDT 降档" in " ".join(report["notes"])


def test_invalid_level_or_form_is_rejected():
    with pytest.raises(ValueError):
        build_suggestion(_IDENT_OK, _current(), level="fast")
    with pytest.raises(ValueError):
        build_suggestion(_IDENT_OK, _current(), form="pid")


# --------------------------------------------------------------------------- #
# 闭环试跑：建议参数要"看起来能用"
# --------------------------------------------------------------------------- #


def test_simulation_metrics_are_reasonable():
    report = build_suggestion(_IDENT_OK, _current())
    for name in ("快", "中"):
        sim = report["suggestions"][name]["simulation"]
        assert "error" not in sim, sim
        assert sim["overshoot_pct"] == pytest.approx(0.0, abs=10.0)
        assert abs(sim["ss_error"]) < 0.5, sim
        assert sim["settled"] is True, sim


def test_slow_level_notes_when_not_settled():
    report = build_suggestion(_IDENT_OK, _current())
    slow = report["suggestions"]["慢"]["simulation"]
    text = render_text(report)
    if slow.get("settled") is False:
        assert "还没进 2% 带" in text


# --------------------------------------------------------------------------- #
# 端到端：仿真对象 → 辨识 → 建议
# --------------------------------------------------------------------------- #


def _run_plant_step(gain: float, tau1_s: float, delay_s: float, *,
                    amp: float = 40.0, dt: float = 0.05, u0: float = 20.0):
    from serialpid.ident import series_from_arrays
    from serialpid.sim.plant import Plant, PlantParams

    plant = Plant(PlantParams(gain=gain, tau1_s=tau1_s, tau2_s=0.0,
                              delay_steps=int(round(delay_s / dt)),
                              noise_std=0.0, quantum=0.0))
    settle_s = 6.0 * tau1_s + 2.0
    post_s = 10.0 * tau1_s + 5.0
    n = int((settle_s + post_s) / dt)
    ts, us, pvs, sps = [], [], [], []
    for i in range(n):
        t = i * dt
        u = u0 + amp if t >= settle_s else u0
        ts.append(t)
        us.append(u)
        pvs.append(plant.step(u))
        sps.append(30.0)
    return series_from_arrays(ts, us, pvs, sps)


def test_simulator_end_to_end_suggestion_is_usable():
    from serialpid.ident import identify

    series = _run_plant_step(2.0, 60.0, 20.0)
    result = identify(series, smooth=5, model="auto")
    assert result.status == "ok", result.reason
    ident = result.to_dict()
    report = build_suggestion(ident, _current(kp=0.4, ki=0.03, kd=0.0))

    assert report["available"] is True
    assert report["model"]["k"] == pytest.approx(2.0, rel=0.05)
    assert report["model"]["tau"] == pytest.approx(60.0, rel=0.10)
    assert report["model"]["l"] == pytest.approx(20.0, abs=4.0)

    mid = report["suggestions"]["中"]
    expected = imc_pid(report["model"]["k"], report["model"]["tau"],
                       report["model"]["l"], lam_for(report["model"]["tau"], "中"), "simc")
    assert mid["params"]["kp"] == pytest.approx(expected.kp, rel=1e-9)
    sim = mid["simulation"]
    assert "error" not in sim
    assert sim["overshoot_pct"] == pytest.approx(0.0, abs=15.0)
    assert abs(sim["ss_error"]) < 1.0, sim
    assert report["auto_apply"] is False


def test_transient_summary_counts_and_limits():
    series = _run_plant_step(1.0, 5.0, 1.0, amp=20.0)
    summary = summarize_transients(series, limit=2)
    assert summary["count"] >= 1
    assert len(summary["segments"]) <= 2
    assert "卡62" in summary["note"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
