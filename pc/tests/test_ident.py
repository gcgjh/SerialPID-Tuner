"""卡 51 · 辨识引擎用例：自验证套件 + 阶跃段 + 不可辨识 + 导出 + 真机数据。

"考卷和答案都是现成的"：用 ``serialpid.sim.plant.Plant`` 的真值参数生成数据，
辨识值与真值的偏差就是引擎的考试分数。误差口径：
    * 稳态增益 K：相对误差；
    * 时间常数 τ：用**等效 63% 时间**（模型自身阶跃响应的 63.2% 时刻），
      不拿两级 tau 逐个比——两级时间常数在阶跃数据上天然可互换。
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pytest

from serialpid.ident import (
    IdentConfig,
    IdentDataError,
    Sopdt,
    TransientConfig,
    analyze_transients,
    detect_transients,
    identify,
    load_csv,
    series_from_arrays,
    step_segment,
    time_to_63,
)
from serialpid.ident.report import export_all, markdown, residuals_csv_text
from serialpid.ident.data import Segment
from serialpid.sim.plant import Plant, PlantParams

REPO = Path(__file__).resolve().parents[2]
TELEMETRY = REPO / "docs" / "telemetry" / "2026-11-07"
REAL_456 = TELEMETRY / "Ki015_19.6min_20000frames.csv"
REAL_878 = TELEMETRY / "Ki015_878s.csv"


# ------------------------------------------------------------------ #
# 仿真数据
# ------------------------------------------------------------------ #

def run_plant(params: dict, *, dt: float = 0.05, u0: float = 20.0,
              amp: float = 30.0, settle_s: float = None,
              post_s: float = None, step_signal: str = "out") -> object:
    """用仿真 Plant 生成一次阶跃测试；阶跃前后都留足够的稳定/响应时间。"""
    p = dict(params)
    tau = float(p.get("tau1_s", 1.0)) + float(p.get("tau2_s", 0.0))
    settle_s = (6.0 * tau + 2.0) if settle_s is None else settle_s
    post_s = (10.0 * tau + 5.0) if post_s is None else post_s
    plant = Plant(PlantParams(**p))
    n = int((settle_s + post_s) / dt)
    ts, us, pvs, sps = [], [], [], []
    for k in range(n):
        t = k * dt
        step = t >= settle_s
        u = (u0 + amp) if step else u0
        if step_signal == "sp":
            sp = (u0 + amp) if step else u0
        else:
            sp = 30.0
        y = plant.step(u)
        ts.append(t)
        us.append(u)
        ys_val = y
        pvs.append(ys_val)
        sps.append(sp)
    return series_from_arrays(ts, us, pvs, sps)


def truth_model(params: dict) -> Sopdt:
    return Sopdt(gain=float(params["gain"]), tau1_s=float(params["tau1_s"]),
                 tau2_s=float(params["tau2_s"]),
                 delay_s=float(params.get("delay_steps", 0)) * 0.05)


CASES = {
    "快速小惯性": dict(gain=1.0, tau1_s=0.3, tau2_s=0.8, delay_steps=0,
                       noise_std=0.0, quantum=0.0),
    "慢速大惯性": dict(gain=1.0, tau1_s=12.0, tau2_s=45.0, delay_steps=0,
                       noise_std=0.0, quantum=0.0),
    "大延迟": dict(gain=1.0, tau1_s=2.0, tau2_s=5.0, delay_steps=10,
                   noise_std=0.0, quantum=0.0),
    "带噪声": dict(gain=1.0, tau1_s=1.2, tau2_s=3.0, delay_steps=0,
                   noise_std=1.2, quantum=0.05),
    "粗糙量化": dict(gain=1.0, tau1_s=1.2, tau2_s=3.0, delay_steps=0,
                     noise_std=0.8, quantum=0.5),
}
SMOOTH = {"快速小惯性": 5, "慢速大惯性": 5, "大延迟": 5, "带噪声": 9, "粗糙量化": 9}
NOISELESS = {"快速小惯性", "慢速大惯性", "大延迟"}


@pytest.mark.parametrize("name", list(CASES))
def test_simulator_truth_within_bounds(name):
    """五组仿真真值：τ 误差 <10%，无噪声组 <2%；增益误差 <2%。"""
    params = CASES[name]
    series = run_plant(params)
    result = identify(series, smooth=SMOOTH[name], model="auto")
    assert result.status == "ok", result.reason
    assert result.params is not None
    truth = truth_model(params)
    tau_truth = time_to_63(truth, 0.05)
    tau_err = abs(result.fit.tau_eff_s - tau_truth) / tau_truth
    gain_err = abs(result.params["gain"] - params["gain"]) / params["gain"]
    if name in NOISELESS:
        assert tau_err < 0.02, f"{name}: 无噪声 τ 误差 {tau_err:.1%}"
    else:
        assert tau_err < 0.10, f"{name}: τ 误差 {tau_err:.1%}"
    assert gain_err < 0.02, f"{name}: 增益误差 {gain_err:.1%}"
    assert result.r2 > 0.98
    # 大延迟组必须抓住延迟，不能被时间常数吃掉
    if name == "大延迟":
        assert abs(result.params["delay_s"] - 0.5) <= 0.1


def test_sopdt_wins_when_two_lags_are_separated():
    """两级时间常数差得远（12 s / 45 s）时，AIC 要选 SOPDT 并显著降低残差。"""
    params = CASES["慢速大惯性"]
    series = run_plant(params)
    result = identify(series, smooth=5, model="auto")
    assert result.status == "ok"
    assert result.kind == "SOPDT"
    tried = {m["kind"]: m for m in result.models_tried}
    assert tried["SOPDT"]["r2"] > tried["FOPDT"]["r2"]
    assert result.r2 > 0.99


def test_forced_sopdt_beats_fopdt_on_same_data():
    params = dict(gain=1.0, tau1_s=1.0, tau2_s=9.0, delay_steps=0,
                  noise_std=0.0, quantum=0.0)
    series = run_plant(params)
    fopdt = identify(series, smooth=5, model="fopdt")
    sopdt = identify(series, smooth=5, model="sopdt")
    assert sopdt.r2 >= fopdt.r2
    assert sopdt.params["tau2_s"] > 0.0


def test_force_fopdt_still_runs():
    params = CASES["快速小惯性"]
    series = run_plant(params)
    result = identify(series, smooth=5, model="fopdt")
    assert result.kind == "FOPDT"
    assert result.status == "ok"


def test_smoothing_window_is_exposed_and_helps():
    params = CASES["带噪声"]
    series = run_plant(params)
    raw = identify(series, smooth=1, model="auto")
    smoothed = identify(series, smooth=9, model="auto")
    assert raw.r2 < smoothed.r2
    assert smoothed.smooth == 9
    assert abs(smoothed.params["gain"] - 1.0) < 0.05


# ------------------------------------------------------------------ #
# 阶跃段截取
# ------------------------------------------------------------------ #

def test_step_segment_from_sp_step():
    """SP 阶跃：段起点在阶跃前、阶跃时刻正确、Δu 与响应都在段内。"""
    params = CASES["快速小惯性"]
    series = run_plant(params, settle_s=20.0, post_s=30.0, step_signal="sp")
    seg = step_segment(series, signal="sp")
    assert seg is not None
    assert seg.source == "sp_step"
    assert seg.closed_loop is True
    assert abs(seg.t_step_s - 20.0) < 0.2
    assert seg.step_index is not None and 0 < seg.step_index < len(seg.series)
    # Δu 是阶跃后的执行量变化，不是 SP 幅度
    assert seg.delta_u > 0.0
    # 段首必须是阶跃前的数据（执行量还在基线）
    assert seg.series.u[0] == pytest.approx(20.0, abs=1e-6)
    assert seg.series.t_s[-1] > 45.0


def test_step_segment_none_when_flat():
    series = series_from_arrays(np.arange(0, 20, 0.05), np.full(400, 30.0),
                                np.full(400, 32.0), np.full(400, 32.0))
    assert step_segment(series) is None


def test_segment_describe_non_finite_delta_is_none():
    """段从窗口第一拍就开始变、没有阶跃前基线时 Δu/Δy 是 NaN。

    这种段仍可能出现在报告里；``describe()`` 必须把它落成 None，否则
    ``/api/model/identify`` 的 ``allow_nan=False`` 会把整条响应打成 500。
    """
    series = series_from_arrays(np.arange(0, 10, 0.5), np.full(20, 10.0),
                                np.full(20, 20.0), np.full(20, 25.0))
    seg = Segment(series=series, source="out_step", delta_u=float("nan"),
                  delta_y=float("inf"), t_step_s=0.0)
    data = seg.describe()
    assert data["delta_u"] is None
    assert data["delta_y"] is None


def test_too_short_is_not_identifiable():
    series = series_from_arrays(np.arange(0, 1.0, 0.05), np.full(20, 30.0),
                                np.full(20, 32.0))
    result = identify(series, smooth=1)
    assert result.status == "not_identifiable"
    assert "数据不足" in result.reason
    assert result.params is None


def test_flat_input_is_not_identifiable():
    n = 400
    t = np.arange(n) * 0.05
    series = series_from_arrays(t, np.full(n, 30.0), np.full(n, 32.0))
    result = identify(series, smooth=5)
    assert result.status == "not_identifiable"
    assert ("OUT 几乎没有变化" in result.reason) or ("阶跃" in result.reason)


def test_weak_response_is_not_identifiable():
    """阶跃幅度 0.6 而噪声 1.0：响应被噪声埋住，宁可不说话。"""
    params = dict(gain=1.0, tau1_s=1.2, tau2_s=3.0, delay_steps=0,
                  noise_std=1.0, quantum=0.0)
    series = run_plant(params, amp=0.6)
    result = identify(series, smooth=9)
    assert result.status == "not_identifiable"
    assert "响应太小" in result.reason or "信噪比" in result.reason


# ------------------------------------------------------------------ #
# 闭环 & 导出
# ------------------------------------------------------------------ #

def test_closed_loop_flagged_experimental():
    """无阶跃、PID 在环：要退化到整段、标闭环，最多只给低置信。"""
    n = 1500
    t = np.arange(n) * 0.05
    u = np.linspace(8.0, 16.0, n)
    y = 32.0 + 0.06 * np.sin(np.arange(n) / 120.0) + np.random.default_rng(7).normal(0, 0.02, n)
    series = series_from_arrays(t, u, y)
    result = identify(series, smooth=9)
    assert result.segment["source"] == "closed_loop"
    assert result.segment["closed_loop"] is True
    assert result.status in ("low_confidence", "not_identifiable")
    assert any("闭环" in n_ for n_ in result.notes)


def test_residuals_and_export(tmp_path):
    series = run_plant(CASES["快速小惯性"])
    result = identify(series, smooth=5)
    assert result.residuals is not None
    assert len(result.residuals) == result.n
    assert len(result.t_s) == result.n
    d = result.to_dict(include_residuals=True)
    assert d["residuals"][0].keys() == {"t_s", "pv", "model", "resid"}
    paths = export_all(result, str(tmp_path), "demo")
    assert os.path.exists(paths["json"]) and os.path.exists(paths["md"])
    assert os.path.exists(paths["residuals"])
    payload = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
    assert payload["status"] == "ok"
    # 残差默认只进 CSV（不让逐点数组把 JSON 撑大）；要进 JSON 显式开参数
    assert "residuals" not in payload
    text = residuals_csv_text(result).strip().splitlines()
    assert text[0] == "t_s,pv,model,resid"
    assert len(text) == result.n + 1


def test_identify_kwargs_and_config_validation():
    series = run_plant(CASES["大延迟"])
    result = identify(series, smooth=5, model="fopdt")
    assert result.kind == "FOPDT"
    with pytest.raises(ValueError):
        identify(series, model="arx")
    with pytest.raises(ValueError):
        identify(series, smooth=-1)


def test_csv_loader_aliases_and_missing_columns(tmp_path):
    p = tmp_path / "mini.csv"
    p.write_text("t_ms,SP,PV,OUT\n0,32,20,10\n50,32,20.3,11\n", encoding="utf-8")
    s = load_csv(str(p))
    assert len(s) == 2
    assert s.t_s[-1] == pytest.approx(0.05)
    assert s.sp is not None
    bad = tmp_path / "bad.csv"
    bad.write_text("t_ms,SP,PV\n0,32,20\n", encoding="utf-8")
    with pytest.raises(IdentDataError):
        load_csv(str(bad))


def test_no_scipy_dependency():
    pkg = Path(__file__).resolve().parents[1] / "serialpid" / "ident"
    for py in pkg.glob("*.py"):
        text = py.read_text(encoding="utf-8")
        assert "import scipy" not in text and "from scipy" not in text, py.name


# ------------------------------------------------------------------ #
# 真机数据（456.csv = 卡49 归档后的 19.6 分钟数据）
# ------------------------------------------------------------------ #

@pytest.mark.skipif(not REAL_456.exists(), reason="真机 19.6 分钟数据不在库内")
def test_real_456_closed_loop_is_explicitly_not_identifiable():
    """456 是闭环、SP 恒 32、PV 被压住：要明确返回不可辨识而不是伪参数。"""
    series = load_csv(str(REAL_456))
    assert len(series) == 20000
    result = identify(series, smooth=15)
    assert result.segment["source"] == "closed_loop"
    assert result.status == "not_identifiable"
    assert result.params is None
    assert "闭环" in result.reason
    assert result.r2 is not None and result.r2 < 0.45
    # 不可辨识的 Markdown 只展示优度，不把候选参数当结论摆出来
    md = markdown(result, "456")
    assert "稳态增益" not in md
    assert "不要引用" in md


@pytest.mark.skipif(not REAL_878.exists(), reason="真机 878 秒数据不在库内")
def test_real_878_gives_experimental_slow_model():
    """同对象 878 s 段 PV 跟随更多：只能给实验性模型，但量级要像慢热对象。"""
    series = load_csv(str(REAL_878))
    result = identify(series, smooth=5)
    assert result.segment["closed_loop"] is True
    assert result.status in ("low_confidence", "not_identifiable")
    if result.status == "low_confidence":
        assert result.params["gain"] > 0.0
        assert result.fit.tau_eff_s > 60.0      # 慢热对象，不是几十毫秒的小惯性
        assert result.r2 > 0.5
        assert any("闭环" in n_ for n_ in result.notes)


# ------------------------------------------------------------------ #
# 卡 62 · 日常数据里的瞬态自动检测与截窗
# ------------------------------------------------------------------ #

def _closed_loop_series(n=1600, dt=0.05, steps=(20.0,), amp=20.0,
                        tau=5.0, kp=2.0, bias=30.0) -> object:
    """一阶对象 + 比例闭环：SP 在 steps 处阶跃，OUT 随误差变化。"""
    t = np.arange(n) * dt
    sp = np.full(n, 30.0)
    for ts in steps:
        sp[t >= ts] += amp
    pv = np.empty(n)
    u = np.empty(n)
    pv[0] = 30.0
    for i in range(n):
        u[i] = float(np.clip(bias + kp * (sp[i] - pv[i]), 0.0, 100.0))
        if i + 1 < n:
            pv[i + 1] = pv[i] + dt / tau * (u[i] - pv[i])
    return series_from_arrays(t, u, pv, sp)


def test_detect_synthetic_sp_transient_and_identify():
    series = _closed_loop_series()
    found = detect_transients(series)
    assert len(found) == 1
    assert found[0].signal == "sp"
    assert found[0].direction == 1
    assert found[0].delta == pytest.approx(20.0, abs=0.1)
    assert found[0].t_s == pytest.approx(20.0, abs=0.2)

    analyses = analyze_transients(series, TransientConfig(max_response_s=40.0),
                                  IdentConfig(smooth=5))
    assert len(analyses) == 1
    a = analyses[0]
    assert a.result.status in ("low_confidence", "ok")
    assert a.segment.closed_loop is True
    assert a.segment.t_step_s == pytest.approx(20.0, abs=0.2)
    assert a.result.params is not None
    assert any("闭环 SP 瞬态" in n_ for n_ in a.result.notes)


def test_open_loop_known_transient_matches_truth():
    """合成已知对象 + OUT 阶跃：自动截窗后的增益/τ 必须落在卡 51 的验收界内。"""
    params = CASES["快速小惯性"]
    series = run_plant(params, settle_s=20.0, post_s=30.0, step_signal="out")
    found = detect_transients(series, TransientConfig(signal="out"))
    assert len(found) == 1
    assert found[0].signal == "out"
    a = analyze_transients(series, TransientConfig(signal="out"),
                           IdentConfig(smooth=5))[0]
    assert a.result.status == "ok", a.result.reason
    truth = truth_model(params)
    gain_err = abs(a.result.params["gain"] - params["gain"]) / params["gain"]
    tau_err = abs(a.result.fit.tau_eff_s - time_to_63(truth, 0.05)) / time_to_63(truth, 0.05)
    assert gain_err < 0.02, f"增益误差 {gain_err:.1%}"
    assert tau_err < 0.10, f"τ 误差 {tau_err:.1%}"
    assert a.result.r2 > 0.98


def test_glitch_is_not_a_transient():
    """单点尖峰必须在稳定窗确认时被刷掉，不能当成阶跃。"""
    n = 600
    t = np.arange(n) * 0.05
    sp = np.full(n, 30.0)
    sp[300] = 40.0
    series = series_from_arrays(t, np.full(n, 20.0), np.full(n, 30.0), sp)
    assert detect_transients(series) == []


def test_slow_drift_is_not_a_transient():
    """60 s 从 30 缓慢漂到 35：单拍差分远低于阈值，不应报瞬态。"""
    n = 1200
    t = np.arange(n) * 0.05
    sp = np.linspace(30.0, 35.0, n)
    series = series_from_arrays(t, np.full(n, 20.0), np.full(n, 30.0), sp)
    assert detect_transients(series) == []


def test_multiple_transients_are_separate():
    series = _closed_loop_series(n=2400, steps=(20.0, 60.0), amp=20.0)
    found = detect_transients(series)
    assert len(found) == 2
    assert [round(x.t_s, 1) for x in found] == [20.0, 60.0]
    analyses = analyze_transients(series, TransientConfig(max_response_s=40.0),
                                  IdentConfig(smooth=5))
    assert len(analyses) == 2
    # 两次各自的窗口只覆盖自己的阶跃，不把两次混成一次拟合
    assert analyses[0].segment.response_end_s < 60.0
    assert analyses[1].segment.t_step_s > 59.0


def test_truncated_response_is_not_identifiable():
    """阶跃后只给 2 s 数据：检测得到，但截断，明确不判参数。"""
    series = _closed_loop_series(n=1000, steps=(48.0,))
    found = detect_transients(series, TransientConfig(min_response_s=10.0))
    assert len(found) == 1
    a = analyze_transients(series, TransientConfig(min_response_s=10.0),
                           IdentConfig(smooth=1))[0]
    assert a.segment.truncated is True
    assert a.result.status == "not_identifiable"
    assert "截断" in a.result.reason or "短于" in a.result.reason
    assert a.result.params is None


def test_no_sp_falls_back_to_out_step():
    n = 600
    t = np.arange(n) * 0.05
    u = np.full(n, 20.0)
    u[t >= 15.0] += 25.0
    pv = np.full(n, 30.0)
    series = series_from_arrays(t, u, pv)   # 没有 SP 列
    found = detect_transients(series)
    assert len(found) == 1
    assert found[0].signal == "out"
    assert found[0].direction == 1


@pytest.mark.skipif(not REAL_456.exists(), reason="真机 19.6 分钟数据不在库内")
def test_real_456_has_no_transient():
    """456 是恒 SP 闭环：瞬态检测必须为空，不能硬找一次阶跃。"""
    assert detect_transients(load_csv(str(REAL_456))) == []


@pytest.mark.skipif(not REAL_878.exists(), reason="真机 878 秒数据不在库内")
def test_real_878_has_no_sp_transient():
    """库内 878 s 数据 SP 恒 32；卡 62 所称的 123.csv 阶跃并不在这份归档里。"""
    series = load_csv(str(REAL_878))
    assert detect_transients(series) == []


def test_ident_demo_cli_one_click(tmp_path):
    """``tools/ident_demo.py`` 要从一份普通 CSV 一路跑到 Markdown 落盘。"""
    import importlib.util
    path = Path(__file__).resolve().parents[2] / "tools" / "ident_demo.py"
    spec = importlib.util.spec_from_file_location("ident_demo_cli", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    series = _closed_loop_series()
    csv_path = tmp_path / "telemetry.csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        fh.write("t_ms,SP,PV,OUT\n")
        for k in range(len(series)):
            fh.write(f"{int(round(series.t_s[k] * 1000))},"
                     f"{series.sp[k]:.6f},{series.y[k]:.6f},{series.u[k]:.6f}\n")
    out_path = tmp_path / "report.md"
    rc = mod.main([str(csv_path), "--out", str(out_path),
                   "--max-response-s", "40"])
    assert rc == 0
    text = out_path.read_text(encoding="utf-8")
    assert "瞬态" in text and "闭环辨识" in text
    assert "精确开环辨识以专门阶跃测试为准" in text


def test_demo_report_contains_closed_loop_limit():
    """报告必须带闭环局限，不允许只给数字。"""
    import importlib.util
    path = Path(__file__).resolve().parents[2] / "tools" / "ident_demo.py"
    spec = importlib.util.spec_from_file_location("ident_demo", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    series = _closed_loop_series()
    analyses = analyze_transients(series, TransientConfig(max_response_s=40.0),
                                  IdentConfig(smooth=5))
    text = mod.build_report("synthetic.csv", analyses)
    assert "闭环辨识" in text
    assert "精确开环辨识以专门阶跃测试为准" in text
    assert "稳态增益 K" in text or "稳态增益" in text
