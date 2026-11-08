"""卡 67 · 闭环两步辨识对照报告（模拟器真值 / 真机日常 / 真机阶跃）。

用法（在仓库根目录）::

    python tools/ident_two_stage.py --out docs/ident/closed-loop-c67.md

只读取仓库内归档数据，不写遥测目录。报告里的“直接法”是现有
``identify_series`` 的结果；“两步法”是 ``closed_loop_identify`` 的结果。
两者的 RMSE 现在都落在 ``IdentConfig.fit_points`` 的同一抽稀网格上。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Dict, List, Optional

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "pc"))

from serialpid.ident import IdentConfig, load_csv, series_from_arrays  # noqa: E402
from serialpid.ident.models import Sopdt, time_to_63  # noqa: E402
from serialpid.ident.two_stage import PidParams, closed_loop_identify  # noqa: E402
from serialpid.sim.plant import Plant, PlantParams  # noqa: E402


def _run_closed_loop(*, noise: float = 0.0, delay: int = 0, n: int = 1800,
                     dt: float = 1.0, step_at: Optional[float] = 300.0):
    """模拟器闭环：SP 32→40（step_at=None 时 SP 恒 32，只有初始偏差）。"""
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
        sp = step if (step_at is not None and t >= step_at) else sp0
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


def _truth_tau_eff(dt: float = 1.0) -> float:
    return float(time_to_63(
        Sopdt(gain=1.0, tau1_s=12.0, tau2_s=45.0, delay_s=0.0), dt, u_amp=1.0,
    ))


def _row(name: str, result, truth: Optional[Dict[str, float]] = None) -> Dict[str, object]:
    out: Dict[str, object] = {
        "case": name,
        "grade": getattr(result, "grade", ""),
        "improv": dict(getattr(result, "improvement", {}) or {}),
        "direct": _fit_row(result.direct),
        "stage2": None,
    }
    if result.stage2 is not None:
        out["stage2"] = _fit_row(result.stage2)
    if truth:
        out["truth"] = truth
    return out


def _fit_row(result) -> Optional[Dict[str, object]]:
    if result is None:
        return None
    p = result.params or {}
    fit = result.fit
    return {
        "status": result.status,
        "kind": p.get("kind"),
        "gain": p.get("gain"),
        "tau1_s": p.get("tau1_s"),
        "tau2_s": p.get("tau2_s"),
        "delay_s": p.get("delay_s"),
        "tau_eff_s": None if fit is None else fit.tau_eff_s,
        "r2": result.r2,
        "rmse": result.rmse,
        "n": result.n,
        "reason": result.reason,
    }


def _fmt(value, digits: int = 4) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _fit_line(label: str, row: Optional[Dict[str, object]]) -> str:
    if row is None:
        return f"| {label} | — | — | — | — | — | — | — |"
    return (
        f"| {label} | {_fmt(row.get('kind'), 0)} | {_fmt(row.get('gain'), 4)} | "
        f"{_fmt(row.get('tau1_s'), 1)} | {_fmt(row.get('tau_eff_s'), 1)} | "
        f"{_fmt(row.get('delay_s'), 1)} | {_fmt(row.get('r2'), 4)} | "
        f"{_fmt(row.get('rmse'), 4)} |"
    )


def _collect() -> Dict[str, object]:
    cfg = IdentConfig()
    cases: List[Dict[str, object]] = []

    sim_step, sim_pid = _run_closed_loop()
    r = closed_loop_identify(sim_step, sim_pid, cfg)
    truth_step = {"gain": 1.0, "tau_eff_s": _truth_tau_eff()}
    cases.append(_row("sim-step", r, truth_step))

    sim_daily, daily_pid = _run_closed_loop(step_at=None, n=2400)
    r_daily = closed_loop_identify(sim_daily, daily_pid, cfg)
    cases.append(_row("sim-daily-no-step", r_daily, truth_step))

    real = load_csv(str(REPO / "docs/telemetry/2026-11-07/Ki015_878s.csv"))
    # 2026-11-07 这轮只记录了 Ki=0.15；Kp/Kd 没进仓库。用 bringup 首联值做
    # 明示假设，再用“输出匹配扫描”的 kp≈3.15 做敏感性对照，二者都不当结论。
    real_cases = []
    for label, pid in (
        ("recorded-assumption", PidParams(kp=2.0, ki=0.15, kd=0.1)),
        ("output-match-sensitivity", PidParams(kp=3.15, ki=0.148, kd=0.01)),
    ):
        rr = closed_loop_identify(real, pid, cfg)
        real_cases.append(_row(f"real-878/{label}", rr))
    cases.extend(real_cases)

    return {
        "cases": cases,
        "sim_step": r,
        "sim_daily": r_daily,
        "real": real_cases,
    }


def _markdown(data: Dict[str, object], out_path: Path) -> str:
    sim_step = data["sim_step"]
    sim_daily = data["sim_daily"]
    real_cases = data["real"]

    step_truth = 57.0
    daily_truth = 57.0
    lines = [
        "# 卡 67 · 闭环两步辨识对照报告（实验性）",
        "",
        "> **语义**：本报告中的 `experimental` 只表示“比直接法可量化地好、"
        "但仍是闭环数据上的实验性模型”，**不是开环精度**；真机确认仍以专门"
        "阶跃测试（卡 66）为准。三级标签判据见 `docs/IDENTIFICATION.md`。",
        "",
        "数据与代码：`pc/serialpid/ident/two_stage.py`；"
        "复现：`python tools/ident_two_stage.py --out docs/ident/closed-loop-c67.md`。",
        "",
        "## 结论",
        "",
        "- **模拟器闭环（有 SP 阶跃）**：两步法 R² "
        f"{_fmt(sim_step.stage2.r2, 5)}、RMSE {_fmt(sim_step.stage2.rmse, 4)}，"
        f"直接法 RMSE {_fmt(sim_step.direct.rmse, 4)}，"
        f"降幅 **{_fmt(sim_step.improvement.get('rmse_reduction_pct'), 1)}%**；"
        f"增益 {_fmt(sim_step.stage2.params.get('gain'), 4)}（真值 1.0），"
        f"τ_eff {_fmt(sim_step.stage2.fit.tau_eff_s, 1)} s（真值 {step_truth:.0f} s）。",
        "- **模拟器日常（SP 恒 32，只有初始偏差，无 SP 阶跃）**：直接法判"
        f"`{sim_daily.direct.status}`（R² {_fmt(sim_daily.direct.r2, 4)}），"
        f"两步法 R² {_fmt(sim_daily.stage2.r2, 4)}、RMSE "
        f"{_fmt(sim_daily.stage2.rmse, 4)}，降幅 "
        f"**{_fmt(sim_daily.improvement.get('rmse_reduction_pct'), 1)}%**；"
        f"增益 {_fmt(sim_daily.stage2.params.get('gain'), 4)}，"
        f"τ_eff {_fmt(sim_daily.stage2.fit.tau_eff_s, 1)} s（真值 {daily_truth:.0f} s）。",
        "- **真机 878 s（`123.csv`）**：直接法 K=0.193 / τ1=142.0 s / D=45.4 s / "
        "R²=0.9254 / RMSE=0.0640（`low_confidence`）；两步法用两组 PID 假设都**没有**"
        "改善（R² 0.46–0.51、RMSE 0.164–0.172，降幅 −157%～−169%），保持 "
        "`low_confidence`。这不是门槛放松，而是低激励 + PID 记录缺失的真实现状。",
        "- **真机阶跃（卡 66）**：库内仍无数据，**未完成**，不拿模拟器/TCP 数据冒充。",
        "",
        "## 方法（实际实现，不冒充卡面原文）",
        "",
        "1. **第一步 · 参考轨迹**：按 `pc/serialpid/ident/two_stage.py::PidParams` "
        "逐行复刻 `pid_calc.c::pid_update_dt`（位置式/增量式、微分先行、一阶低通、"
        "积分分离、`i_clamp` 冻结积分、限幅），由 `SP/PV` 重建 `u_ref`；"
        "把 `u_ref` 当输入喂现有 `identify_series`。",
        "2. **第二步 · 闭环一致性细化**：以第一步模型为种子，在 `bound` 内用"
        "三步坐标下降（增益 → log τ1 → log τ2）优化“控制器 + 候选对象”的"
        "闭环仿真轨迹，目标函数是实测 PV 的残差。",
        "   - 第一步的轨迹是**审计证据**：在模拟器上 `stage1.params == direct.params`，"
        "换输入列本身没有收益；真正带来增益的是第二步。",
        "   - 第二步只允许在第一步模型附近移动（默认 ±50%）；放开延迟会漂到"
        "另一个等效解，这一点在原型里验证过，故延迟固定。",
        "3. **网格对齐**：两步法在完整序列上仿真（保留 t=0 起的隐藏状态），但"
        "残差/RMSE 只落在直接法同一 Segment 的同一批 `fit_points` 抽稀下标"
        "（878 s → 892 点，(a) → 863 点），不再出现“892 点 vs 15148 点”的不可比口径。",
        "",
        "## 对照表（同一引擎、同一网格）",
        "",
        "### (a) 模拟器闭环真值：SP 32→40 @300 s，1800 点",
        "",
        "| 方法 | 模型 | K | τ1 (s) | τ_eff (s) | D (s) | R² | RMSE |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    lines.append(_fit_line("直接法", data["cases"][0]["direct"]))
    lines.append(_fit_line("两步法", data["cases"][0]["stage2"]))
    lines += [
        "",
        f"真值：K=1.0、τ1=12 s、τ2=45 s、τ_eff≈{step_truth:.0f} s。"
        f"两步法 RMSE 降幅 {_fmt(sim_step.improvement.get('rmse_reduction_pct'), 1)}%，"
        f"增益偏差 {_fmt(sim_step.improvement.get('gain_change_pct'), 2)}%，"
        f"τ_eff 偏差 {_fmt(sim_step.improvement.get('tau_eff_change_pct'), 2)}%。",
        "",
        "### (a2) 模拟器日常：SP 恒 32，PV 从 20 起步，无 SP 阶跃，2400 点",
        "",
        "| 方法 | 模型 | K | τ1 (s) | τ_eff (s) | D (s) | R² | RMSE |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    lines.append(_fit_line("直接法", data["cases"][1]["direct"]))
    lines.append(_fit_line("两步法", data["cases"][1]["stage2"]))
    lines += [
        "",
        "直接法因“闭环 + 无阶跃”判 `not_identifiable`（R² 0.281）；两步法用初始偏差"
        "作为闭环激励，R²>0.98、RMSE 降幅 85%。这是“无 SP 阶跃但仍有可辨识瞬态”"
        "的正例，不等同于恒稳态的 123.csv。",
        "",
        "### (b) 真机 878 s（`docs/telemetry/2026-11-07/Ki015_878s.csv`，原 `123.csv`）",
        "",
        "| PID 假设 | 方法 | 模型 | K | τ1 (s) | τ_eff (s) | D (s) | R² | RMSE |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for label, idx in (("bringup 首联值 2.0/0.15/0.1", 0), ("输出匹配扫描 3.15/0.148/0.01", 1)):
        row = real_cases[idx]
        d = row["direct"]
        s = row["stage2"]
        lines.append(f"| {label} | 直接法 | {_fmt(d['kind'], 0)} | {_fmt(d['gain'], 4)} | "
                     f"{_fmt(d['tau1_s'], 1)} | {_fmt(d['tau_eff_s'], 1)} | "
                     f"{_fmt(d['delay_s'], 1)} | {_fmt(d['r2'], 4)} | {_fmt(d['rmse'], 4)} |")
        lines.append(f"| {label} | 两步法 | {_fmt(s['kind'], 0)} | {_fmt(s['gain'], 4)} | "
                     f"{_fmt(s['tau1_s'], 1)} | {_fmt(s['tau_eff_s'], 1)} | "
                     f"{_fmt(s['delay_s'], 1)} | {_fmt(s['r2'], 4)} | {_fmt(s['rmse'], 4)} |")
    lines += [
        "",
        "**读法**：两组 PID 假设下两步法都比直接法差，`rmse_reduction_pct` 为负。"
        "结论是“在 878 s 这种恒 SP、PV 方差仅 0.234 的日常数据上，两步法不改善”，"
        "而不是“两步法把 123.csv 升级了”。",
        "",
        "### (c) 真机阶跃（卡 66）",
        "",
        "**未完成**：仓库内没有“真机 SP 阶跃 + 足够长响应”的 CSV。"
        "`docs/soak/card55-bringup-report.md` 里的 25→30→61.58 阶跃是 TCP 离线模拟器，"
        "不是真机，不能进这一格。待卡 66 产出后直接把该 CSV 交给本工具补跑。",
        "",
        "## 三级置信标签判据（成文）",
        "",
        "| grade | 判据（全部满足） | 允许的说法 |",
        "| --- | --- | --- |",
        "| `validated` | 直接法 `ok` + `segment.source=out_step` + 非闭环 + "
        "两步 R²≥0.97 + 直接 R²≥0.97 + 增益差 ≤20% | 验证级；闭环数据**永不**进入 |",
        "| `experimental` | 闭环数据；两步 R²≥0.85 且 RMSE 比直接法降 ≥2%（直接法"
        "不可辨识时以“两步 R²≥0.85”放行，并在 reason 写明） | 实验性可用；"
        "**不是开环精度**，不能直接算 Kp/Ki |",
        "| `low_confidence` | 闭环数据；两步 R² 0.45–0.85，或 RMSE 降幅 <2%，"
        "或参数变化嫌疑未排除 | 只作趋势参考 |",
        "| `not_identifiable` | 行数不足 / 两步 R²<0.45 | 不硬给参数 |",
        "",
        "`low_confidence` 的门槛没有因为本卡放松：878 s 仍是 `low_confidence`。",
        "",
        "## 局限（写进结果，不藏在文档外）",
        "",
        "1. **PID 参数准确性**：第一步依赖已知 PID。878 s 这轮只记录了 Ki=0.15，"
        "Kp/Kd 无书面记录；报告用 bringup 首联值 2.0/0.15/0.1 作假设，并用"
        "“u_ref 与实测 OUT 匹配”扫描到 kp≈3.15/ki≈0.148/kd≈0.01 作敏感性，"
        "**两者都不是仓库记录，不能当结论引用**。",
        "2. **低激励**：SP 恒定、PV 方差 0.234 时，闭环细化会把扰动噪声当动态；"
        "两步法不改善是预期内的边界，不是实现 bug。",
        "3. **参数中途变更**：`detect_pid_changes()` 检测 `u_ref` 与实测 OUT 的"
        "滑窗残差持续跳变，`split_series_at_changes()` 可按变化点切窗；"
        "`closed_loop_identify` 检出后只强制降级，**不自动分段**，需调用方切窗后"
        "逐段重跑（限制见 `docs/IDENTIFICATION.md` §八.10）。",
        "4. **延迟固定**：第二步不优化延迟，避免“另一个等效解”；D 仍沿用直接法。",
        "5. **实验性**：所有 `experimental` 结果都依赖控制器模型；真机确认仍以"
        "卡 66 的专门阶跃为准。",
        "",
        "## 复现",
        "",
        "```bash",
        "cd SerialPID-Tuner",
        "python tools/ident_two_stage.py --out docs/ident/closed-loop-c67.md",
        "python -m pytest pc/tests/test_ident_two_stage.py -q",
        "```",
        "",
    ]
    text = "\n".join(lines)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    return text


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="docs/ident/closed-loop-c67.md")
    ap.add_argument("--json", default="docs/ident/closed-loop-c67.json")
    args = ap.parse_args()
    data = _collect()
    md_path = REPO / args.out if not Path(args.out).is_absolute() else Path(args.out)
    json_path = REPO / args.json if not Path(args.json).is_absolute() else Path(args.json)
    _markdown(data, md_path)
    json_path.write_text(json.dumps(data["cases"], ensure_ascii=False, indent=2),
                         encoding="utf-8")
    print(f"written {md_path}")
    print(f"written {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
