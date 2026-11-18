# -*- coding: utf-8 -*-
"""卡91（B0 独立验收）：端到端真值 / 低置信边界 / 首份真机建议。

与卡88 的 ``test_auto_tune_suggest.py`` 不同，这组**不手工构造 ``confidence``
子字典**，直接喂 ``IdentResult.to_dict()`` 的真实形状（r2/rmse/n/dt 在顶层），
用来抓“编排层拿错字段”的串接错误；A 面还把建议参数放回**真实仿真对象**上跑，
不是只看报告里自己算的模型。

运行：仓库根目录 ``python -m pytest pc/tests/test_b0_validation.py -q``。
"""

from __future__ import annotations

import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from serialpid.auto_tune_suggest import build_suggestion, render_text  # noqa: E402
from serialpid.ident import (  # noqa: E402
    IdentConfig,
    identify,
    identify_series,
    load_csv,
    series_from_arrays,
    to_uniform,
)
from serialpid.imc_tuning import simulate_closed_loop  # noqa: E402
from serialpid.sim.plant import Plant, PlantParams  # noqa: E402

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_REAL_CSV = os.path.join(_ROOT, "docs", "telemetry", "2026-11-07", "Ki015_878s.csv")

_CURRENT = {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0, "source": "ack"}


def _run_plant_step(gain: float, tau1_s: float, delay_s: float, *,
                    amp: float = 40.0, dt: float = 0.05, u0: float = 20.0):
    """开环阶跃数据：足够覆盖 6τ 稳定段 + 10τ 响应段。"""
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


def _real_878s():
    if not os.path.exists(_REAL_CSV):
        pytest.fail(f"缺少真机归档数据：{_REAL_CSV}")
    series = load_csv(_REAL_CSV)
    result = identify_series(to_uniform(series),
                             IdentConfig(smooth=5, allow_closed_loop=True,
                                         model="auto"))
    return result


# --------------------------------------------------------------------------- #
# A. 端到端正确性：真值 → 辨识 → 建议 → 在真值对象上复跑
# --------------------------------------------------------------------------- #


def test_a_identified_model_is_close_to_true_plant():
    series = _run_plant_step(2.0, 60.0, 20.0)
    result = identify(series, smooth=5, model="auto")
    assert result.status == "ok", result.reason
    report = build_suggestion(result.to_dict(), {"kp": 0.4, "ki": 0.03,
                                                 "kd": 0.0, "sp": 30.0,
                                                 "source": "ack"})

    assert report["available"] is True
    assert report["confidence"]["status"] == "ok"
    assert report["confidence"]["r2"] > 0.99
    assert report["confidence"]["n"] >= 500

    model = report["model"]
    assert model["k"] == pytest.approx(2.0, rel=0.05)
    assert model["tau"] == pytest.approx(60.0, rel=0.10)
    assert model["l"] == pytest.approx(20.0, abs=4.0)


def test_a_report_confidence_reads_real_ident_dict_shape():
    """回归：``IdentResult.to_dict()`` 的 r2/rmse/n/dt 在顶层，不能渲染成 —。"""
    result = identify(_run_plant_step(2.0, 60.0, 20.0), smooth=5, model="auto")
    ident = result.to_dict()
    report = build_suggestion(ident, {"kp": 0.4, "ki": 0.03, "kd": 0.0,
                                     "sp": 30.0, "source": "ack"})
    conf = report["confidence"]
    assert conf["r2"] == pytest.approx(ident["r2"])
    assert conf["rmse"] == pytest.approx(ident["rmse"])
    assert conf["n"] == ident["n"]
    assert conf["dt_s"] == pytest.approx(ident["dt_s"])
    assert report["identify"]["n"] == ident["n"]
    assert report["identify"]["dt_s"] == pytest.approx(ident["dt_s"])


def test_a_suggested_mid_params_beat_current_on_true_plant():
    """建议参数放回真实对象：中档应无大超调、能进 2% 带，且明显优于当前参数。"""
    series = _run_plant_step(2.0, 60.0, 20.0)
    result = identify(series, smooth=5, model="auto")
    report = build_suggestion(result.to_dict(), {"kp": 0.4, "ki": 0.03,
                                                 "kd": 0.0, "sp": 30.0,
                                                 "source": "ack"})
    mid = report["suggestions"]["中"]["params"]
    horizon = 686.77

    recommended = simulate_closed_loop(
        2.0, 60.0, 20.0, mid["kp"], mid["ki"], mid["kd"],
        sp_step=10.0, horizon_s=horizon,
    )
    baseline = simulate_closed_loop(
        2.0, 60.0, 20.0, 0.4, 0.03, 0.0,
        sp_step=10.0, horizon_s=horizon,
    )

    assert recommended["overshoot_pct"] <= 5.0, recommended
    assert recommended["settling_s"] is not None, recommended
    assert recommended["settling_s"] <= 650.0, recommended
    assert abs(recommended["ss_error"]) <= 0.1, recommended
    # 当前参数在这个对象上明显更差：大超调 / 拖到窗口末尾还没收住
    assert baseline["overshoot_pct"] >= 20.0 or baseline["settling_s"] is None, baseline
    assert recommended["iae"] < baseline["iae"], (recommended, baseline)


# --------------------------------------------------------------------------- #
# B. 低置信边界：没激励就不给数；低置信给方向但必须标明边界
# --------------------------------------------------------------------------- #


def test_b_constant_data_refuses_all_numbers():
    n, dt = 2000, 0.5
    ts = [i * dt for i in range(n)]
    series = series_from_arrays(ts, [20.0] * n, [50.0] * n, [50.0] * n)
    result = identify(series, smooth=5, model="auto")
    assert result.status == "not_identifiable", result.status

    report = build_suggestion(result.to_dict(), {"kp": 0.4, "ki": 0.03,
                                                 "kd": 0.0, "sp": 50.0,
                                                 "source": "ack"})
    assert report["available"] is False
    assert report["reason_code"] == "not_identifiable"
    assert report["suggestions"] == {}
    assert report["comparison"] is None
    assert "Kp=" not in render_text(report)


def test_b_closed_loop_without_excitation_refuses_all_numbers():
    """闭环恒定（PID 在环、SP 不变）不能靠噪声硬拟合出对象参数。"""
    random.seed(1)
    ts, us, pvs, sps = [], [], [], []
    y = 30.0
    for i in range(4000):
        t = i * 0.25
        sp = 32.0
        u = 8.0 + 0.01 * (sp - y)
        y += 0.05 * (u - 8.0) - (y - 30.0) * 0.001 + random.gauss(0, 0.001)
        ts.append(t)
        us.append(u)
        pvs.append(y)
        sps.append(sp)
    result = identify(series_from_arrays(ts, us, pvs, sps), smooth=5, model="auto")
    assert result.status == "not_identifiable", result.status

    report = build_suggestion(result.to_dict(), _CURRENT)
    assert report["available"] is False
    assert report["suggestions"] == {}
    assert "Kp=" not in render_text(report)


def test_b_low_confidence_is_reference_only_and_points_to_step_test():
    report = build_suggestion(_real_878s().to_dict(), _CURRENT)
    assert report["available"] is True
    assert report["confidence"]["status"] == "low_confidence"
    assert report["confidence"]["usable_for_tuning"] is False
    assert "仅供参考" in report["confidence"]["label"]
    assert any("仅供参考" in w for w in report["warnings"])
    assert any("别直接照抄" in w for w in report["warnings"])
    assert "阶跃" in report["hint"]
    text = render_text(report)
    assert "先看这一节" in text
    assert "别直接照抄" in text


# --------------------------------------------------------------------------- #
# C. 首份真机建议：878 s 历史数据（任务卡里的 123.csv 归档名）
# --------------------------------------------------------------------------- #


def test_c_real_878s_is_low_confidence_with_real_fit_metrics():
    result = _real_878s()
    assert result.status == "low_confidence"
    report = build_suggestion(result.to_dict(), _CURRENT)
    conf = report["confidence"]
    assert conf["status"] == "low_confidence"
    assert conf["usable_for_tuning"] is False
    assert conf["r2"] == pytest.approx(0.925426, rel=1e-5)
    assert conf["rmse"] == pytest.approx(0.064028, rel=1e-5)
    assert conf["n"] == 892
    assert conf["dt_s"] == pytest.approx(0.986)
    assert report["identify"]["source"] == "closed_loop"


def test_c_real_878s_compares_current_params_and_shows_ki_kd():
    report = build_suggestion(_real_878s().to_dict(), _CURRENT)
    comp = report["comparison"]
    assert comp["available"] is True
    assert comp["current"]["kp"] == pytest.approx(3.2)
    assert comp["current"]["ki"] == pytest.approx(0.15)
    assert comp["current"]["kd"] == pytest.approx(0.4)

    mid = comp["levels"]["中"]
    assert mid["kp"]["ratio"] == pytest.approx(2.2307506635284446 / 3.2, abs=1e-3)
    assert mid["ki"]["ratio"] == pytest.approx(0.015708921262341174 / 0.15, abs=1e-3)
    assert mid["kd"]["ratio"] == 0.0

    text = render_text(report)
    assert "Ki " in text and "Kd " in text
    assert "相对当前" in text


def test_c_real_878s_gives_delay_pm50_interval_for_all_three_levels():
    report = build_suggestion(_real_878s().to_dict(), _CURRENT)
    for name in ("快", "中", "慢"):
        block = report["suggestions"][name]
        sens = block["sensitivity"]
        assert sens["delta"]["ratio"] == pytest.approx(0.5)
        assert sens["low"]["kp"] > sens["high"]["kp"]
        assert "延迟 ±50%" in block["sensitivity_text"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
