"""闭环两步辨识：已知 PID 时，把“日常闭环数据”从低置信抬到实验性可用。

卡 51 的直接法把 ``OUT`` 当作外生输入，``OUT = C(SP - PV)`` 又把 PV 代回输入，
反馈会让 ``u`` 与 ``y`` 互相解释；闭环数据因此一律降级为 ``low_confidence``。
本模块补的是**利用已知控制器**的两步：

1. **参考轨迹**：按 ``mcu/Src/pid_calc.c::pid_update_dt`` 的语义，用现场 PID
   参数从 ``SP / PV`` 重建控制器输出 ``u_ref``（微分先行、可选一阶低通、
   积分分离、输出限幅与 ``i_clamp`` 冻结积分）。``u_ref`` 仍按现有
   ``identify_series`` 做一次开环形式拟合，得到第一步模型。
2. **闭环一致性细化**：既然控制器参数已知，就把候选 FOPDT/SOPDT 放进同一个
   PID 闭环里仿真，拿仿真 PV 与实测 PV 对齐。只在前一步模型附近、限定带宽内
   细化增益与时间常数，延迟沿用第一步（闭环下延迟与 τ 强相关，放开会过拟合）。

为什么第二步不能只把 ``u_ref`` 再喂一次拟合器：控制器精确时 ``u_ref`` 与实测
``OUT`` 逐点相等，第二步等价于直接法（``test_reconstructed_output_matches_pid``
会锁住这个事实）。真正能消掉反馈偏差的是“候选对象 + 已知控制器”的闭环一致性，
而不是换一个输入列。

置信级别（不改动 ``fit.py`` 既有三态判据）：

* ``validated``：只有显式 OUT 阶跃、非闭环、直接法 ``ok`` 且两步结果一致时才给；
* ``experimental``：闭环数据、两步法 R² ≥ 0.85 且相对直接法 RMSE 至少降 2%；
* ``low_confidence``：能给参数但未达到上面两条（闭环无阶跃的日常数据默认落这里）；
* ``not_identifiable``：数据不足 / 激励不足 / R² < 0.45。

``experimental`` 只表示“在这套已知控制器假设下自洽”，**不是**真机开环精度；
``validated`` 必须另有独立阶跃考卷（卡 66），本函数不会自封。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from .data import (
    IdentDataError,
    Series,
    closed_loop_segment,
    smooth,
    step_segment,
    to_uniform,
)
from .fit import (
    IdentConfig,
    IdentResult,
    ModelFit,
    R2_LOW,
    R2_UNIDENTIFIABLE,
    identify_series,
)
from .models import Fopdt, Sopdt, time_to_63

#: 第二步允许相对第一步模型走多远（增益 / 时间常数）
DEFAULT_BOUND = 0.5
#: 第二步至少降这么多 RMSE 才算实验性改进（相对直接法）
MIN_RMSE_REDUCTION = 0.02
#: 第二步至少多少点才值得做（与 fit.py 的 MIN_ROWS 同口径）
MIN_ROWS = 30


@dataclass
class PidParams:
    """现场 PID 参数（默认按固件位置式 + 微分先行）。"""

    kp: float
    ki: float
    kd: float = 0.0
    dt_s: Optional[float] = None       # None -> 用数据的中位采样间隔
    mode: str = "positional"           # positional / incremental
    d_on_pv: bool = True               # 微分先行：-dPV/dt，SP 突变不计入
    d_lpf_tau: float = 0.0             # 微分一阶低通时间常数（0=不滤）
    i_sep_err: float = 0.0             # 误差大于它就暂停积分（0=不分离）
    i_clamp: bool = True               # 输出顶到限幅时冻结积分
    out_min: float = 0.0
    out_max: float = 100.0
    integral0: Optional[float] = None  # 第一拍之前的积分状态（None=从 OUT 反推）

    def validate(self) -> "PidParams":
        for name in ("kp", "ki", "kd"):
            v = float(getattr(self, name))
            if not math.isfinite(v):
                raise ValueError(f"PID 参数 {name} 非有限值：{v!r}")
        if self.mode not in ("positional", "incremental"):
            raise ValueError(
                f"PID mode 只能是 positional/incremental，收到 {self.mode!r}"
            )
        if not (math.isfinite(float(self.out_min)) and math.isfinite(float(self.out_max))):
            raise ValueError("PID 输出限幅必须有限")
        if float(self.out_max) <= float(self.out_min):
            raise ValueError("PID out_max 必须大于 out_min")
        if self.dt_s is not None and float(self.dt_s) <= 0.0:
            raise ValueError("PID dt_s 必须为正")
        if float(self.d_lpf_tau) < 0.0:
            raise ValueError("d_lpf_tau 不能为负")
        if float(self.i_sep_err) < 0.0:
            raise ValueError("i_sep_err 不能为负")
        return self

    @classmethod
    def from_mapping(cls, data: Mapping[str, object]) -> "PidParams":
        known = set(cls.__dataclass_fields__)
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"未知 PID 字段：{unknown}")
        missing = sorted({"kp", "ki"} - set(data))
        if missing:
            raise ValueError(f"缺少 PID 字段：{missing}")
        return cls(**{k: data[k] for k in data}).validate()


def reconstruct_controller_output(series: Series, pid: PidParams) -> np.ndarray:
    """按固件 ``pid_update_dt`` 语义重建控制器输出。

    输入必须带 SP；``OUT`` 只用于反推第一拍积分状态（若 ``pid.integral0``
    未显式给出）。返回与 ``series`` 同长的参考轨迹。
    """
    p = pid.validate()
    if series.sp is None:
        raise IdentDataError("闭环两步法需要 SP 列（没有 SP 无法重建控制器输出）")
    s = to_uniform(series)
    n = len(s)
    if n == 0:
        return np.zeros(0, dtype=float)
    dt = float(p.dt_s) if p.dt_s is not None else s.dt_s()
    if not math.isfinite(dt) or dt <= 0.0:
        raise IdentDataError("时间间隔无效，无法重建控制器输出")

    sp = np.asarray(s.sp, dtype=float)
    pv = np.asarray(s.y, dtype=float)
    out_meas = np.asarray(s.u, dtype=float)

    # 第一拍之前的积分状态：由实测 OUT 反推；限幅时反推不可信，置 0。
    integ = 0.0 if p.integral0 is None else float(p.integral0)
    if p.integral0 is None and p.mode == "positional" and abs(float(p.ki)) > 1e-12:
        u0 = float(out_meas[0]) if n else float("nan")
        e0 = float(sp[0] - pv[0])
        candidate = (u0 - float(p.kp) * e0) / float(p.ki) - e0 * dt
        if (math.isfinite(candidate)
                and not (u0 <= float(p.out_min) or u0 >= float(p.out_max))):
            integ = candidate

    prev_pv = float(pv[0])
    prev_err = float(sp[0] - pv[0])
    d_state = 0.0
    d_state_prev = 0.0
    out_prev = float(out_meas[0]) if n else 0.0
    u_ref: List[float] = []

    for k in range(n):
        err = float(sp[k] - pv[k])
        if k == 0:
            rate = 0.0
        elif p.d_on_pv:
            rate = -(float(pv[k]) - prev_pv) / dt
        else:
            rate = (err - prev_err) / dt

        if float(p.d_lpf_tau) > 0.0:
            alpha = dt / (float(p.d_lpf_tau) + dt)
            d_state += alpha * (rate - d_state)
            d_now = d_state
        else:
            d_state = rate
            d_now = rate

        integrate = True
        if float(p.i_sep_err) > 0.0 and abs(err) > float(p.i_sep_err):
            integrate = False
        integ_step = err * dt if integrate else 0.0

        if p.mode == "incremental":
            du = (float(p.kp) * (err - prev_err) + float(p.ki) * integ_step
                  + float(p.kd) * (d_now - d_state_prev))
            out_raw = out_prev + du
            out = min(float(p.out_max), max(float(p.out_min), out_raw))
            out_prev = out
        else:
            integ_new = integ + integ_step
            out_raw = (float(p.kp) * err + float(p.ki) * integ_new
                       + float(p.kd) * d_now)
            if p.i_clamp and (
                (out_raw > float(p.out_max) and integ_step > 0.0)
                or (out_raw < float(p.out_min) and integ_step < 0.0)
            ):
                integ_new = integ
                out_raw = (float(p.kp) * err + float(p.ki) * integ_new
                           + float(p.kd) * d_now)
            integ = integ_new
            out = min(float(p.out_max), max(float(p.out_min), out_raw))

        u_ref.append(float(out))
        prev_err = err
        prev_pv = float(pv[k])
        d_state_prev = d_now

    return np.asarray(u_ref, dtype=float)


def _closed_loop_predict(
    sp: np.ndarray,
    pid: PidParams,
    *,
    dt: float,
    y0: float,
    gain: float,
    tau1_s: float,
    tau2_s: float,
    delay_s: float,
    integral0: float,
    u_init: float = 0.0,
) -> np.ndarray:
    """用候选对象 + 已知 PID 闭环仿真，返回预测 PV（不含测量噪声）。

    ``u_init`` 是录段第一拍之前的执行量。真机日常数据开始录制时对象已经
    在稳态附近，延迟缓冲不能从 0 起（否则前 ``delay_s`` 秒预测被硬压平）。
    """
    n = sp.shape[0]
    delay_steps = max(0, int(round(float(delay_s) / dt)))
    # 与 sim.plant 同口径：后向欧拉，a=min(1, dt/tau)
    a1 = min(1.0, dt / tau1_s) if tau1_s > 0.0 else 1.0
    a2 = min(1.0, dt / tau2_s) if tau2_s > 0.0 else 1.0
    has_tau2 = tau2_s > 0.0

    x1 = 0.0
    x2 = 0.0
    delay_buf: List[float] = [float(u_init)] * (delay_steps + 1)
    integ = float(integral0)
    prev_pv = float(y0)
    prev_err = float(sp[0] - prev_pv) if n else 0.0
    d_state = 0.0
    d_state_prev = 0.0
    out_prev = 0.0
    pred = np.zeros(n, dtype=float)

    for k in range(n):
        pv_now = float(y0 + x2)
        err = float(sp[k] - pv_now)
        if k == 0:
            rate = 0.0
        elif pid.d_on_pv:
            rate = -(pv_now - prev_pv) / dt
        else:
            rate = (err - prev_err) / dt

        if float(pid.d_lpf_tau) > 0.0:
            alpha = dt / (float(pid.d_lpf_tau) + dt)
            d_state += alpha * (rate - d_state)
            d_now = d_state
        else:
            d_state = rate
            d_now = rate

        integrate = True
        if float(pid.i_sep_err) > 0.0 and abs(err) > float(pid.i_sep_err):
            integrate = False
        integ_step = err * dt if integrate else 0.0

        if pid.mode == "incremental":
            du = (float(pid.kp) * (err - prev_err) + float(pid.ki) * integ_step
                  + float(pid.kd) * (d_now - d_state_prev))
            out_raw = out_prev + du
            out = min(float(pid.out_max), max(float(pid.out_min), out_raw))
            out_prev = out
        else:
            integ_new = integ + integ_step
            out_raw = (float(pid.kp) * err + float(pid.ki) * integ_new
                       + float(pid.kd) * d_now)
            if pid.i_clamp and (
                (out_raw > float(pid.out_max) and integ_step > 0.0)
                or (out_raw < float(pid.out_min) and integ_step < 0.0)
            ):
                integ_new = integ
                out_raw = (float(pid.kp) * err + float(pid.ki) * integ_new
                           + float(pid.kd) * d_now)
            integ = integ_new
            out = min(float(pid.out_max), max(float(pid.out_min), out_raw))

        delay_buf.append(float(out))
        delayed = delay_buf[0]
        delay_buf.pop(0)
        x1 += a1 * (float(gain) * delayed - x1)
        if has_tau2:
            x2 += a2 * (x1 - x2)
        else:
            x2 = x1
        pred[k] = y0 + x2
        prev_pv = pv_now
        prev_err = err
        d_state_prev = d_now

    return pred


def _initial_integral(series: Series, pid: PidParams) -> float:
    """从实测 OUT 反推 PID 第一拍前积分状态；不可信时返回 0。"""
    if pid.integral0 is not None:
        return float(pid.integral0)
    if pid.mode != "positional" or abs(float(pid.ki)) <= 1e-12:
        return 0.0
    dt = float(pid.dt_s) if pid.dt_s is not None else series.dt_s()
    if not math.isfinite(dt) or dt <= 0.0 or series.sp is None:
        return 0.0
    e0 = float(series.sp[0] - series.y[0])
    u0 = float(series.u[0])
    if u0 <= float(pid.out_min) or u0 >= float(pid.out_max):
        return 0.0
    return float((u0 - float(pid.kp) * e0) / float(pid.ki) - e0 * dt)


def _fallback_fit(series: Series) -> Optional[ModelFit]:
    """直接法不可辨识时，用一个保守的 FOPDT 种子启动闭环细化。

    只从数据本身取三条粗信息：首/末段中位数（增益与基线）、PV 走完 63.2%
    的时刻（τ_eff 量级）。不假设真值，后续仍由闭环仿真细化解决定。
    """
    y = np.asarray(series.y, dtype=float)
    u = np.asarray(series.u, dtype=float)
    n = len(y)
    if n < 10 or float(np.nanmax(y) - np.nanmin(y)) < 1e-9:
        return None
    head = max(3, min(10, n // 10))
    tail = max(3, n // 10)
    y0 = float(np.median(y[:head]))
    y_end = float(np.median(y[-tail:]))
    u0 = float(np.median(u[:head]))
    u_end = float(np.median(u[-tail:]))
    dy = y_end - y0
    du = u_end - u0
    gain = dy / du if abs(du) > 1e-9 else 1.0
    gain = float(np.clip(gain, 0.02, 20.0))
    target = y0 + 0.632 * dy
    idx = int(np.argmax(y >= target)) if dy > 0 else int(np.argmax(y <= target))
    if idx <= 0:
        idx = max(1, n // 3)
    t63 = float(series.t_s[min(idx, n - 1)]) - float(series.t_s[0])
    tau1 = max(2.0, t63)
    model = Fopdt(gain=gain, tau_s=tau1, delay_s=0.0)
    return ModelFit(kind="FOPDT", gain=gain, tau1_s=tau1, tau2_s=0.0,
                    delay_s=0.0, r2=float("nan"), rmse=float("nan"), n=n,
                    tau_eff_s=float(time_to_63(model, series.dt_s(), u_amp=1.0)),
                    aic=float("nan"), y0_fit=y0, params=model)


@dataclass(frozen=True)
class PidChange:
    """u_ref 与实测 OUT 的残差中位窗发生持续跳变的位置。"""

    index: int
    t_s: float
    delta: float


def detect_pid_changes(series: Series, pid: PidParams,
                       *, min_gap_s: Optional[float] = None) -> List[PidChange]:
    """检测窗口内 PID 参数/工作点是否中途变化。

    不尝试猜新参数，只回答“这条窗口里控制器的行为变过没有”：重建
    ``u_ref`` 与实测 ``u`` 的残差在滑窗中位值上出现持续跳变，即判为
    一个变化点。真机参数与假设不一致时通常表现为整段固定偏置，不会
    被误判为中途变化；中途换 Kp/Ki 才会。
    """
    s = to_uniform(series)
    n = len(s)
    if n < 2 * MIN_ROWS:
        return []
    u_ref = reconstruct_controller_output(s, pid)
    resid = u_ref - np.asarray(s.u, dtype=float)
    win = max(20, min(500, n // 10))
    step = max(1, win // 2)
    starts = list(range(0, n - win + 1, step))
    if not starts:
        return []
    centers = [float(s.t_s[min(n - 1, start + win // 2)]) for start in starts]
    med = [float(np.median(resid[start:start + win])) for start in starts]
    diffs = [abs(med[i] - med[i - 1]) for i in range(1, len(med))]
    mad = float(np.median(np.abs(np.diff(resid))) * 1.4826)
    u_span = float(np.nanmax(s.u) - np.nanmin(s.u))
    threshold = max(0.5, 0.02 * u_span, 4.0 * mad)
    gap_s = min_gap_s if min_gap_s is not None else 2.0 * (win * s.dt_s())
    changes: List[PidChange] = []
    for i, d in enumerate(diffs, start=1):
        if d <= threshold:
            continue
        # 只保留局部最大，且与上一个变化点至少隔 min_gap_s。
        if i + 1 < len(diffs) and diffs[i] > d:
            continue
        idx = starts[i + 1]
        if changes and abs(float(s.t_s[min(n - 1, idx)]) - changes[-1].t_s) < gap_s:
            continue
        changes.append(PidChange(index=idx, t_s=float(s.t_s[min(n - 1, idx)]),
                                 delta=float(d)))
    return changes


def split_series_at_changes(series: Series,
                            changes: Sequence[PidChange]) -> List[Series]:
    """按 ``detect_pid_changes`` 的时刻切窗；每段保留原 SP/OUT/PV。"""
    s = to_uniform(series)
    cuts = sorted({int(c.index) for c in changes if 0 < int(c.index) < len(s)})
    if not cuts:
        return [s]
    bounds = [0] + cuts + [len(s)]
    out: List[Series] = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        if b - a < MIN_ROWS:
            continue
        out.append(Series(
            t_s=np.asarray(s.t_s[a:b], dtype=float),
            u=np.asarray(s.u[a:b], dtype=float),
            y=np.asarray(s.y[a:b], dtype=float),
            sp=None if s.sp is None else np.asarray(s.sp[a:b], dtype=float),
            name=f"{s.name}[{a}:{b}]",
        ))
    return out or [s]


def _golden(f, lo: float, hi: float, iters: int = 16) -> float:
    """一维黄金分割；区间内假定单峰。"""
    lo = float(lo)
    hi = float(hi)
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        return lo
    for _ in range(max(1, int(iters))):
        m1 = lo + 0.382 * (hi - lo)
        m2 = lo + 0.618 * (hi - lo)
        if f(m1) < f(m2):
            hi = m2
        else:
            lo = m1
    return 0.5 * (lo + hi)


def _refine_closed_loop(series: Series, pid: PidParams, initial: ModelFit,
                        cfg: IdentConfig,
                        bound: float = DEFAULT_BOUND,
                        eval_indices: Optional[np.ndarray] = None) -> Optional[ModelFit]:
    """在第一步模型附近做闭环一致性细化，返回新的 ModelFit。

    ``series`` 用于闭环仿真（应从数据真正开始处起算，避免把“已经在爬升”的
    隐藏状态当成静止初值）；``eval_indices`` 是残差/指标要落到的样本下标，
    由调用方按直接法的同一 Segment + 抽稀网格给出。
    """
    s = to_uniform(series)
    n = len(s)
    if n < MIN_ROWS or s.sp is None:
        return None
    dt = float(pid.dt_s) if pid.dt_s is not None else s.dt_s()
    if not math.isfinite(dt) or dt <= 0.0:
        return None
    sp = np.asarray(s.sp, dtype=float)
    y_raw = np.asarray(s.y, dtype=float)
    y_fit = smooth(y_raw, cfg.smooth) if cfg.smooth > 2 else y_raw.copy()
    if eval_indices is None:
        stride = max(1, int(math.ceil(n / max(1, int(cfg.fit_points))))
                     if n > cfg.fit_points else 1)
        eval_idx = np.arange(0, n, stride, dtype=int)
    else:
        eval_idx = np.clip(np.asarray(eval_indices, dtype=int), 0, n - 1)
    if eval_idx.size == 0:
        return None
    y_eval = y_fit[eval_idx]
    # 基线必须取实测起始段，不能拿第一步的 y0_fit：开环拟合会把阶跃前的
    # 残余暂态吸收进基线（仿真里 y0_fit=31.7，而对象实际从 20 起步）。
    y0 = float(np.median(y_raw[:max(3, min(n, 10))]))
    integral0 = _initial_integral(s, pid)

    kind = initial.kind
    gain = float(initial.gain)
    tau1 = float(initial.tau1_s)
    tau2 = float(initial.tau2_s) if kind == "SOPDT" else 0.0
    delay = float(initial.delay_s)
    if gain <= 0.0 or tau1 <= 0.0:
        return None

    def predict(g: float, t1: float, t2: float) -> np.ndarray:
        return _closed_loop_predict(
            sp, pid, dt=dt, y0=y0, gain=g, tau1_s=t1, tau2_s=t2,
            delay_s=delay, integral0=integral0, u_init=float(s.u[0]),
        )

    def loss(g: float, t1: float, t2: float) -> float:
        if not (math.isfinite(g) and math.isfinite(t1) and math.isfinite(t2)):
            return float("inf")
        if g <= 0.0 or t1 <= 0.0 or (kind == "SOPDT" and t2 <= 0.0):
            return float("inf")
        pred = predict(g, t1, t2)
        return float(np.mean((pred[eval_idx] - y_eval) ** 2))

    base = loss(gain, tau1, tau2)
    if not math.isfinite(base):
        return None

    # 限定在第一步模型附近：闭环里增益与 τ 的可辨识性弱，放开会跑到
    # “另一个同样能拟合”的解（本模块原型里延迟就曾从 0 漂到 2 s）。
    g_lo, g_hi = gain * (1.0 - bound), gain * (1.0 + bound)
    t1_lo, t1_hi = tau1 * (1.0 - bound), tau1 * (1.0 + bound)
    t2_lo, t2_hi = tau2 * (1.0 - bound), tau2 * (1.0 + bound)

    for _ in range(3):
        changed = False

        g_new = _golden(lambda x: loss(x, tau1, tau2), g_lo, g_hi, 18)
        g_loss = loss(g_new, tau1, tau2)
        if g_loss < base - 1e-12:
            gain, base, changed = g_new, g_loss, True

        log1_new = _golden(lambda x: loss(gain, math.exp(x), tau2),
                           math.log(t1_lo), math.log(t1_hi), 18)
        t1_new = math.exp(log1_new)
        t1_loss = loss(gain, t1_new, tau2)
        if t1_loss < base - 1e-12:
            tau1, base, changed = t1_new, t1_loss, True

        if kind == "SOPDT" and tau2 > 0.0:
            log2_new = _golden(lambda x: loss(gain, tau1, math.exp(x)),
                               math.log(t2_lo), math.log(t2_hi), 18)
            t2_new = math.exp(log2_new)
            t2_loss = loss(gain, tau1, t2_new)
            if t2_loss < base - 1e-12:
                tau2, base, changed = t2_new, t2_loss, True

        if not changed:
            break

    pred = predict(gain, tau1, tau2)
    resid = y_eval - pred[eval_idx]
    sst = float(np.dot(y_eval - float(np.mean(y_eval)), y_eval - float(np.mean(y_eval))))
    r2 = 1.0 - float(np.dot(resid, resid)) / sst if sst > 0 else 0.0
    rmse = float(np.sqrt(np.mean(resid ** 2)))
    if kind == "SOPDT":
        params_model = Sopdt(gain=gain, tau1_s=tau1, tau2_s=tau2, delay_s=delay)
    else:
        params_model = Fopdt(gain=gain, tau_s=tau1, delay_s=delay)
    tau_eff = float(time_to_63(params_model, dt, u_amp=1.0))
    return ModelFit(kind=kind, gain=gain, tau1_s=tau1, tau2_s=tau2,
                    delay_s=delay, r2=float(r2), rmse=rmse, n=len(eval_idx),
                    tau_eff_s=tau_eff, aic=float("nan"), y0_fit=y0,
                    params=params_model)


@dataclass
class ClosedLoopResult:
    """两步法结果：保留直接法 / 第一步 / 第二步三份，便于审计。"""

    grade: str
    result: Optional[IdentResult]
    direct: IdentResult
    stage1: Optional[IdentResult]
    stage2: Optional[IdentResult]
    pid: PidParams
    improvement: Dict[str, object] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    reason: str = ""
    u_ref: Optional[np.ndarray] = None
    pid_changes: List[PidChange] = field(default_factory=list)

    def summary(self) -> str:
        if self.result is None:
            return f"不可辨识（{self.grade}）：{self.reason}"
        return (f"[{self.grade}] {self.result.summary()}  "
                f"两步相对直接法 RMSE 降幅 "
                f"{self.improvement.get('rmse_reduction_pct', 0.0):.1f}%")

    def to_dict(self) -> dict:
        return {
            "grade": self.grade,
            "status": (self.result.status if self.result is not None
                       else "not_identifiable"),
            "reason": self.reason,
            "notes": list(self.notes),
            "pid": {
                "kp": self.pid.kp, "ki": self.pid.ki, "kd": self.pid.kd,
                "dt_s": self.pid.dt_s, "mode": self.pid.mode,
                "d_on_pv": self.pid.d_on_pv, "d_lpf_tau": self.pid.d_lpf_tau,
                "i_sep_err": self.pid.i_sep_err, "i_clamp": self.pid.i_clamp,
                "out_min": self.pid.out_min, "out_max": self.pid.out_max,
            },
            "improvement": dict(self.improvement),
            "pid_changes": [
                {"index": c.index, "t_s": c.t_s, "delta": c.delta}
                for c in self.pid_changes
            ],
            "direct": self.direct.to_dict(),
            "stage1": None if self.stage1 is None else self.stage1.to_dict(),
            "stage2": None if self.stage2 is None else self.stage2.to_dict(),
            "result": None if self.result is None else self.result.to_dict(),
        }


def closed_loop_identify(series: Series, pid: PidParams,
                         config: Optional[IdentConfig] = None, *,
                         bound: float = DEFAULT_BOUND) -> ClosedLoopResult:
    """闭环两步辨识主入口。

    参数:
        series: 带 ``SP`` 的遥测序列（真机 CSV 或仿真数据）。
        pid: 已知 PID 参数；传 ``PidParams`` 或同名字段 dict。
        config: 与 ``identify`` 共用的 ``IdentConfig``（平滑、模型族、点数）。
        bound: 第二步相对第一步允许的增益 / τ 相对带宽，默认 0.5。
    """
    if not isinstance(pid, PidParams):
        if isinstance(pid, Mapping):
            pid = PidParams.from_mapping(pid)
        else:
            raise TypeError("pid 必须是 PidParams 或同名字段 dict")
    pid.validate()
    if not (0.0 < float(bound) < 1.0):
        raise ValueError("bound 必须在 (0, 1) 内（第二步相对第一步的带宽）")
    cfg = (config or IdentConfig()).validate()
    if series.sp is None:
        raise IdentDataError("闭环两步法需要 SP 列")
    s = to_uniform(series)
    if len(s) < cfg.min_rows:
        direct = IdentResult(
            status="not_identifiable", kind=None, params=None, r2=None, rmse=None,
            n=len(s), dt_s=s.dt_s(), smooth=cfg.smooth,
            segment={"rows": len(s), "source": "none"},
            reason=f"数据不足：只有 {len(s)} 行，至少 {cfg.min_rows} 行",
        )
        return ClosedLoopResult(
            grade="not_identifiable", result=None, direct=direct,
            stage1=None, stage2=None, pid=pid, reason=direct.reason,
        )

    direct = identify_series(s, cfg)
    u_ref = reconstruct_controller_output(s, pid)
    pid_changes = detect_pid_changes(s, pid)
    # 直接法可能在阶跃段上拟合（sim 闭环 1800 点只用了 863 点）；第二步必须
    # 落在同一个 Segment 上，否则两边的 RMSE/R² 仍是不同数据窗口。
    seg = step_segment(s, signal=cfg.step_signal, min_step=cfg.min_step)
    if seg is None:
        seg = closed_loop_segment(s)
    fit_series = seg.series
    stage1_series = Series(s.t_s, u_ref, s.y, s.sp, name=s.name + "(controller-ref)")
    stage1 = identify_series(stage1_series, cfg)

    stage2: Optional[IdentResult] = None
    stage2_fit: Optional[ModelFit] = None
    seed = direct.fit
    if seed is None and stage1 is not None:
        seed = stage1.fit
    if seed is None:
        seed = _fallback_fit(fit_series)
    # 直接法的样本是“Segment 上再抽稀”；第二步在完整序列上跑闭环仿真
    # （保留 t=0 起的隐藏状态），但指标只落在直接法同一批下标上。
    seg_idx = np.searchsorted(s.t_s, fit_series.t_s, side="left")
    seg_idx = np.clip(seg_idx, 0, len(s) - 1)
    stride = max(1, int(math.ceil(len(fit_series) / max(1, int(cfg.fit_points))))
                 if len(fit_series) > cfg.fit_points else 1)
    eval_idx = seg_idx[::stride]
    if seed is not None:
        stage2_fit = _refine_closed_loop(
            s, pid, seed, cfg, bound=bound, eval_indices=eval_idx,
        )
    if stage2_fit is not None:
        y_fit = (smooth(s.y, cfg.smooth) if cfg.smooth > 2
                 else np.asarray(s.y, dtype=float))
        pred = _closed_loop_predict(
            np.asarray(s.sp, dtype=float), pid,
            dt=float(pid.dt_s) if pid.dt_s is not None else s.dt_s(),
            y0=stage2_fit.y0_fit, gain=stage2_fit.gain,
            tau1_s=stage2_fit.tau1_s, tau2_s=stage2_fit.tau2_s,
            delay_s=stage2_fit.delay_s, integral0=_initial_integral(s, pid),
            u_init=float(s.u[0]),
        )
        resid = y_fit - pred
        stage2 = IdentResult(
            status="low_confidence", kind=stage2_fit.kind,
            params=stage2_fit.params.as_dict(), r2=stage2_fit.r2,
            rmse=stage2_fit.rmse, n=stage2_fit.n, dt_s=s.dt_s(),
            smooth=cfg.smooth, segment=direct.segment,
            models_tried=[t.as_dict() for t in (direct.fit, stage1.fit if stage1 is not None else None,
                                                 stage2_fit) if t is not None],
            notes=["闭环两步法（已知 PID 闭环一致性细化）"],
            fit=stage2_fit, residuals=resid[eval_idx], t_s=s.t_s[eval_idx],
            y_meas=y_fit[eval_idx], y_model=pred[eval_idx],
        )

    chosen = stage2 if stage2 is not None else direct
    improvement = _improvement(direct, stage2)
    grade, reason = _grade(direct, stage2, improvement)
    notes: List[str] = []
    if grade == "experimental":
        notes.append("两步法实验性结果：依赖已知 PID 参数，不能直接当开环模型")
    elif grade == "low_confidence":
        notes.append("闭环数据 + 两步法未达到实验性门槛：参数只作趋势参考")
    if stage1 is not None and stage1.params and direct.params:
        notes.append("第一步控制器参考轨迹与直接法相同/接近时，第二步才是增益来源")
    if pid_changes:
        notes.append(
            "检测到控制器行为中途变化（u_ref 残差持续跳变）："
            + "、".join(f"{c.t_s:.1f}s" for c in pid_changes)
            + "；按 pid_changes 切窗后应分段重跑，整段结果只作趋势"
        )
        if grade == "experimental":
            grade = "low_confidence"
            reason = (reason + "；但窗口内检测到 PID 参数/工作点变化嫌疑，"
                      "不把整段结果升到 experimental")
    return ClosedLoopResult(
        grade=grade, result=None if grade == "not_identifiable" else chosen,
        direct=direct, stage1=stage1, stage2=stage2, pid=pid,
        improvement=improvement, notes=notes, reason=reason, u_ref=u_ref,
        pid_changes=pid_changes,
    )


def _improvement(direct: IdentResult, stage2: Optional[IdentResult]) -> Dict[str, object]:
    """量化直接法与两步法的差异（同一条 PV、同一个平滑窗口）。"""
    out: Dict[str, object] = {}
    dr = direct.rmse
    sr = stage2.rmse if stage2 is not None else None
    out["direct_rmse"] = None if dr is None else float(dr)
    out["two_stage_rmse"] = None if sr is None else float(sr)
    if dr is not None and sr is not None and dr > 0:
        out["rmse_reduction_pct"] = float((dr - sr) / dr * 100.0)
    else:
        out["rmse_reduction_pct"] = 0.0
    out["direct_r2"] = direct.r2
    out["two_stage_r2"] = None if stage2 is None else stage2.r2
    dp = direct.params or {}
    sp = (stage2.params if stage2 is not None else None) or {}
    if dp and sp:
        if dp.get("gain"):
            out["gain_change_pct"] = float(
                (sp["gain"] - dp["gain"]) / dp["gain"] * 100.0
            )
        if direct.fit and stage2.fit:
            out["tau_eff_change_pct"] = float(
                (stage2.fit.tau_eff_s - direct.fit.tau_eff_s)
                / direct.fit.tau_eff_s * 100.0
            )
    return out


def _grade(direct: IdentResult, stage2: Optional[IdentResult],
           improvement: Dict[str, object]) -> Tuple[str, str]:
    """把既有三态与两步法证据映射成 low/experimental/validated。"""
    if stage2 is None or stage2.params is None or stage2.r2 is None:
        if direct.status == "not_identifiable" or direct.params is None:
            return "not_identifiable", direct.reason or "两步法未能得到可用模型"
        return "low_confidence", "两步法未完成闭环细化，保留直接法结果"
    if stage2.r2 < R2_UNIDENTIFIABLE:
        return "not_identifiable", (
            f"两步法 R²={stage2.r2:.3f} < {R2_UNIDENTIFIABLE}，不硬给参数"
        )
    seg = direct.segment or {}
    # validated 只留给“显式 OUT 阶跃 + 非闭环 + 直接法 ok + 两步一致”；
    # 闭环数据没有独立真值，不能自封。
    if (direct.status == "ok" and seg.get("source") == "out_step"
            and not seg.get("closed_loop")):
        dp = stage2.params or {}
        direct_gain = float((direct.params or {}).get("gain", 0.0))
        if (stage2.r2 >= 0.97 and direct.r2 is not None and direct.r2 >= 0.97
                and abs(float(dp.get("gain", 0.0)) - direct_gain)
                <= 0.2 * max(1e-9, abs(direct_gain))):
            return "validated", "显式 OUT 阶跃 + 两步结果一致，可作为验证级"
        return "experimental", "显式 OUT 阶跃但两步一致性未达 validated 门槛"
    reduction = float(improvement.get("rmse_reduction_pct", 0.0) or 0.0)
    if direct.fit is None and stage2.r2 >= R2_LOW:
        return "experimental", (
            f"闭环数据；直接法不可辨识（{direct.reason or '无可用参数'}），"
            f"两步法以已知 PID + 闭环仿真得到 R²={stage2.r2:.3f}"
        )
    if stage2.r2 >= R2_LOW and reduction >= MIN_RMSE_REDUCTION:
        return "experimental", (
            f"闭环数据；两步法 R²={stage2.r2:.3f}，"
            f"RMSE 比直接法降 {reduction:.1f}%"
        )
    return "low_confidence", (
        f"闭环数据；两步法 R²={stage2.r2:.3f}、RMSE 降幅 {reduction:.1f}% "
        f"未同时达到 {R2_LOW:.2f} / {MIN_RMSE_REDUCTION * 100:.0f}%"
    )


__all__ = [
    "ClosedLoopResult",
    "DEFAULT_BOUND",
    "MIN_RMSE_REDUCTION",
    "PidChange",
    "PidParams",
    "closed_loop_identify",
    "detect_pid_changes",
    "reconstruct_controller_output",
    "split_series_at_changes",
]
