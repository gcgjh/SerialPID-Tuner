"""卡 67 · 闭环两步辨识用例。

覆盖三件事：
1. 重建的控制器输出必须与固件 ``pid_update_dt`` 的语义同源（位置式、
   微分先行、积分分离、限幅冻结积分）；
2. 用仿真 Plant 造“已知 PID 的闭环数据”，两步法必须显著优于直接法；
3. 三级标签语义：闭环数据不能被自封为 ``validated``，缺 SP / 缺 PID 必须报错。
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from serialpid.ident import (
    IdentDataError,
    PidParams,
    closed_loop_identify,
    detect_pid_changes,
    reconstruct_controller_output,
    series_from_arrays,
    split_series_at_changes,
)
from serialpid.sim.plant import Plant, PlantParams

REPO = Path(__file__).resolve().parents[2]


def _series(sp, y, u, dt=1.0):
    t = [i * dt for i in range(len(y))]
    return series_from_arrays(t, u, y, sp)


def test_reconstruct_p_only_matches_positional_pid():
    s = _series([10.0] * 5, [8.0] * 5, [0.0] * 5)
    u = reconstruct_controller_output(s, PidParams(kp=2.0, ki=0.0, dt_s=1.0))
    assert np.allclose(u, 4.0)


def test_d_on_pv_avoids_setpoint_derivative_kick():
    sp = [10.0, 20.0, 20.0, 20.0]
    s = _series(sp, [10.0] * 4, [0.0] * 4)
    on_pv = reconstruct_controller_output(
        s, PidParams(kp=1.0, ki=0.0, kd=1.0, d_on_pv=True, dt_s=1.0))
    on_err = reconstruct_controller_output(
        s, PidParams(kp=1.0, ki=0.0, kd=1.0, d_on_pv=False, dt_s=1.0))
    assert on_pv[1] == pytest.approx(10.0)
    assert on_err[1] == pytest.approx(20.0)


def test_i_clamp_freezes_integral_at_output_limit():
    s = _series([100.0, 100.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0])
    pid = PidParams(kp=1.0, ki=1.0, i_clamp=True, out_max=10.0, dt_s=1.0)
    u = reconstruct_controller_output(s, pid)
    assert u[0] == pytest.approx(10.0)
    assert u[1] == pytest.approx(10.0)
    # 误差反向时冻结积分应立刻退出饱和；若不冻结，积分已经积到 200，
    # 输出还会被顶在 10。
    assert u[2] == pytest.approx(0.0)


def test_integral_separation_stops_integration():
    s = _series([10.0, 10.0, 10.0, 10.0], [0.0] * 4, [0.0] * 4)
    pid = PidParams(kp=0.0, ki=1.0, i_sep_err=5.0, dt_s=1.0)
    u = reconstruct_controller_output(s, pid)
    assert np.allclose(u, 0.0)


def test_pid_mapping_rejects_unknown_fields():
    with pytest.raises(ValueError):
        PidParams.from_mapping({"kp": 1.0, "ki": 0.1, "typo": 1})
    with pytest.raises(ValueError):
        PidParams.from_mapping({"kp": 1.0})


def test_pid_validation_rejects_bad_mode_and_limits():
    with pytest.raises(ValueError):
        PidParams(kp=1.0, ki=0.1, mode="bang-bang").validate()
    with pytest.raises(ValueError):
        PidParams(kp=1.0, ki=0.1, out_min=100.0, out_max=0.0).validate()


def test_closed_loop_identify_requires_sp():
    s = series_from_arrays([0.0, 1.0], [1.0, 2.0], [0.0, 1.0])
    with pytest.raises(IdentDataError):
        closed_loop_identify(s, PidParams(kp=1.0, ki=0.1))


def _run_daily_no_step(*, n=2400, dt=1.0):
    """日常无 SP 阶跃：SP 恒 32，对象从 20 起步，靠初始偏差被 PID 拉上来。"""
    params = PlantParams(gain=1.0, tau1_s=12.0, tau2_s=45.0,
                         delay_steps=0, noise_std=0.0, quantum=0.0)
    plant = Plant(params, dt_s=dt)
    kp, ki, kd = 0.5, 0.02, 0.0
    sp0 = 32.0
    integ = 0.0
    last = plant.pv
    ts, us, ys, sps = [], [], [], []
    for k in range(n):
        t = k * dt
        pv = plant.pv
        err = sp0 - pv
        integ += err * dt
        rate = -(pv - last) / dt
        raw = kp * err + ki * integ + kd * rate
        out = min(100.0, max(0.0, raw))
        if (raw > 100.0 and err > 0.0) or (raw < 0.0 and err < 0.0):
            integ -= err * dt
        plant.step(out)
        ts.append(t)
        us.append(out)
        ys.append(pv)
        sps.append(sp0)
        last = pv
    return series_from_arrays(ts, us, ys, sps), PidParams(
        kp=kp, ki=ki, kd=kd, dt_s=dt,
    )


def _run_closed_loop(*, noise=0.0, delay=0, n=1800, dt=1.0):
    params = PlantParams(gain=1.0, tau1_s=12.0, tau2_s=45.0,
                         delay_steps=delay, noise_std=noise, quantum=0.0)
    plant = Plant(params, dt_s=dt)
    kp, ki, kd = 0.5, 0.02, 0.0
    sp0, step = 32.0, 40.0
    integ = 0.0
    last = plant.pv
    ts, us, ys, sps = [], [], [], []
    for k in range(n):
        t = k * dt
        sp = step if t >= 300.0 else sp0
        pv = plant.pv
        err = sp - pv
        integ += err * dt
        rate = -(pv - last) / dt
        raw = kp * err + ki * integ + kd * rate
        out = min(100.0, max(0.0, raw))
        if (raw > 100.0 and err > 0.0) or (raw < 0.0 and err < 0.0):
            integ -= err * dt
        plant.step(out)
        ts.append(t)
        us.append(out)
        ys.append(pv)
        sps.append(sp)
        last = pv
    return series_from_arrays(ts, us, ys, sps), PidParams(
        kp=kp, ki=ki, kd=kd, dt_s=dt,
    )


def test_reconstructed_output_matches_simulated_pid():
    s, pid = _run_closed_loop()
    u_ref = reconstruct_controller_output(s, pid)
    assert np.max(np.abs(u_ref - np.asarray(s.u))) < 1e-9


def test_two_stage_beats_direct_on_simulated_closed_loop():
    s, pid = _run_closed_loop()
    result = closed_loop_identify(s, pid)
    assert result.grade == "experimental", result.reason
    assert result.stage2 is not None
    assert result.stage2.rmse < 0.5 * result.direct.rmse
    assert result.improvement["rmse_reduction_pct"] > 50.0
    # 真值 K=1、tau1+tau2 约 57 s；两步法应明显比直接法的 58 s 更接近。
    assert abs(result.stage2.params["gain"] - 1.0) < 0.05
    assert abs(result.stage2.fit.tau_eff_s - 57.0) < 3.0


def test_pid_change_is_detected_and_split():
    n = 1000
    t = np.arange(n, dtype=float)
    sp = np.full(n, 10.0)
    y = np.zeros(n)
    # 前 500 拍控制器输出 10（与 kp=1 一致），之后跳到 30（实际 Kp 变成 3）。
    u = np.where(t < 500.0, 10.0, 30.0)
    s = series_from_arrays(t, u, y, sp)
    changes = detect_pid_changes(s, PidParams(kp=1.0, ki=0.0, dt_s=1.0))
    assert len(changes) == 1
    assert abs(changes[0].t_s - 500.0) < 25.0
    segments = split_series_at_changes(s, changes)
    assert len(segments) == 2
    assert len(segments[0]) + len(segments[1]) == n


def test_no_sp_step_daily_loop_uses_fallback_seed():
    """直接法对'无阶跃但有大初始偏差'判不可辨识时，两步法仍能给出实验性模型。"""
    s, pid = _run_daily_no_step()
    result = closed_loop_identify(s, pid)
    assert result.direct.status == "not_identifiable"
    assert result.stage2 is not None
    assert result.stage2.r2 > 0.95
    assert result.grade == "experimental", result.reason
    assert abs(result.stage2.params["gain"] - 1.0) < 0.35
    assert abs(result.stage2.fit.tau_eff_s - 57.0) < 25.0


def test_closed_loop_is_not_self_validated():
    s, pid = _run_closed_loop()
    result = closed_loop_identify(s, pid)
    assert result.grade != "validated"
    assert result.grade in {"low_confidence", "experimental", "not_identifiable"}


def test_stage1_is_audit_trace_not_second_estimator():
    s, pid = _run_closed_loop()
    result = closed_loop_identify(s, pid)
    assert result.stage1 is not None
    assert result.stage1.params == result.direct.params


def test_two_stage_with_noise_and_delay_still_improves():
    s, pid = _run_closed_loop(noise=0.5, delay=3)
    result = closed_loop_identify(s, pid)
    assert result.stage2 is not None
    assert result.stage2.rmse < result.direct.rmse
    assert result.grade == "experimental", result.reason
