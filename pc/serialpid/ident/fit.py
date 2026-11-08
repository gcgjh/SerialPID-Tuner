"""拟合核心：对数均匀粗网格定位初值 + 坐标下降细化。

不引 scipy：模型是线性时不变，u→y 的响应基底用卷积算（numpy 的 C 循环），
增益在固定 tau/delay 下有闭式最小二乘解，所以坐标下降只需要在
tau（对数轴）、delay（整数拍）两个维度上走动，速度足够跑自验证套件。

流程：
    1. 预处理（均匀化、按参数平滑、阶跃段截取）；
    2. 粗网格：tau × delay（FOPDT），必要时再加 tau2 比例（SOPDT）；
    3. 坐标下降：delay ±N 拍、tau 在对数区间内黄金分割；
    4. 质量指标：R² / RMSE / 残差序列，并给出 status。

status 三态：
    ok             数据与拟合都够格，参数可用；
    low_confidence 能拟合但优度或激励偏弱，参数只能定性参考；
    not_identifiable 数据不足 / 响应太小 / 拟合优度太低——**不给数字**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from .data import (
    IdentDataError,
    Segment,
    Series,
    closed_loop_segment,
    step_segment,
    to_uniform,
)
from .models import Fopdt, Sopdt, basis, simulate, time_to_63

#: 最少拍数：少于它连一条响应曲线都拼不出来
MIN_ROWS = 30
#: 残差合格线：R² < 该值时 FOPDT 不合格，尝试 SOPDT
R2_ESCALATE = 0.97
#: R² 低于该值判"不可辨识"（不硬给数字）
R2_UNIDENTIFIABLE = 0.45
#: R² 低于该值即使能给数也只算低置信
R2_LOW = 0.85
#: 拟合时最多用多少点（对长数据抽稀，保证几百毫秒内收敛）
FIT_POINTS = 900


@dataclass
class IdentConfig:
    model: str = "auto"            # auto / fopdt / sopdt
    smooth: int = 5                # 平滑窗口（拍）；<=2 不平滑
    min_rows: int = MIN_ROWS
    min_step: float = 0.5          # 阶跃最小幅度（SP/OUT 单位）
    max_delay_steps: int = 200     # 延迟搜索上限
    fit_points: int = FIT_POINTS
    step_signal: str = "auto"      # auto / sp / out
    allow_closed_loop: bool = True  # 无阶跃时是否退化为闭环整段（实验性）

    def validate(self) -> "IdentConfig":
        if self.model.lower() not in ("auto", "fopdt", "sopdt"):
            raise ValueError(f"model 只能是 auto/fopdt/sopdt，收到 {self.model!r}")
        if self.smooth < 0:
            raise ValueError("smooth 不能为负")
        if self.min_rows < 10:
            raise ValueError("min_rows 至少 10")
        return self


@dataclass
class ModelFit:
    kind: str
    gain: float
    tau1_s: float
    tau2_s: float
    delay_s: float
    r2: float
    rmse: float
    n: int
    tau_eff_s: float
    aic: float = 0.0
    y0_fit: float = 0.0
    params: object = None

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "gain": round(self.gain, 6),
            "tau1_s": round(self.tau1_s, 4),
            "tau2_s": round(self.tau2_s, 4),
            "delay_s": round(self.delay_s, 4),
            "tau_eff_s": round(self.tau_eff_s, 4),
            "r2": round(self.r2, 5),
            "rmse": round(self.rmse, 5),
            "aic": round(self.aic, 2),
            "n": self.n,
        }


@dataclass
class IdentResult:
    status: str
    kind: Optional[str]
    params: Optional[dict]
    r2: Optional[float]
    rmse: Optional[float]
    n: int
    dt_s: float
    smooth: int
    segment: dict
    models_tried: List[dict] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    reason: str = ""
    fit: Optional[ModelFit] = None
    residuals: Optional[np.ndarray] = None
    t_s: Optional[np.ndarray] = None
    y_meas: Optional[np.ndarray] = None
    y_model: Optional[np.ndarray] = None

    # ---------------------------------------------------------------- #
    def summary(self) -> str:
        if self.status == "not_identifiable":
            return f"不可辨识：{self.reason}"
        p = self.params or {}
        head = (f"{self.kind}  K={p.get('gain')}  tau1={p.get('tau1_s')} s  "
                f"tau2={p.get('tau2_s')} s  delay={p.get('delay_s')} s")
        return (f"{head}  R²={self.r2:.4f}  RMSE={self.rmse:.4g}  "
                f"[{self.status}]{(' / ' + '; '.join(self.notes)) if self.notes else ''}")

    def to_dict(self, include_residuals: bool = False) -> dict:
        out = {
            "status": self.status,
            "kind": self.kind,
            "params": self.params,
            "r2": None if self.r2 is None else round(self.r2, 6),
            "rmse": None if self.rmse is None else round(self.rmse, 6),
            "n": self.n,
            "dt_s": round(self.dt_s, 6),
            "smooth": self.smooth,
            "segment": self.segment,
            "models_tried": self.models_tried,
            "notes": self.notes,
            "reason": self.reason,
        }
        if include_residuals and self.residuals is not None:
            out["residuals"] = [
                {"t_s": round(float(t), 4),
                 "pv": round(float(ym), 4),
                 "model": round(float(yf), 4),
                 "resid": round(float(r), 4)}
                for t, ym, yf, r in zip(self.t_s, self.y_meas,
                                        self.y_model, self.residuals)
            ]
        return out


# -------------------------------------------------------------------- #
# 工具
# -------------------------------------------------------------------- #

def _decimate(series: Series, limit: int) -> Series:
    """按总长抽稀到 <= limit 点，间隔取整数倍，保持时间单位一致。"""
    n = len(series)
    if n <= limit:
        return series
    stride = int(np.ceil(n / limit))
    sl = slice(0, n, stride)
    sp = None if series.sp is None else series.sp[sl]
    return Series(series.t_s[sl], series.u[sl], series.y[sl], sp, series.name)


def _log_grid(lo: float, hi: float, count: int) -> np.ndarray:
    lo = max(lo, 1e-9)
    hi = max(hi, lo * 1.0001)
    return np.geomspace(lo, hi, max(2, int(count)))


def _gain_for(y: np.ndarray, b: np.ndarray, y0: float) -> Tuple[float, float, float]:
    """固定基底下 (增益, 基线) 的闭式最小二乘解，返回 (增益, SSE, 基线)。

    基线当自由参数一起解：阶跃前对象未必完全停在稳态，把基线钉死会让
    增益替残余暂态背锅。
    """
    b_c = b - float(np.mean(b))
    y_c = y - float(np.mean(y))
    denom = float(np.dot(b_c, b_c))
    if denom <= 1e-12:
        y_fit0 = float(np.mean(y))
        return 0.0, float(np.dot(y_c, y_c)), y_fit0
    gain = float(np.dot(y_c, b_c) / denom)
    if gain < 0.0:
        gain = 0.0
    y_fit0 = float(np.mean(y) - gain * np.mean(b))
    resid = y - (y_fit0 + gain * b)
    return gain, float(np.dot(resid, resid)), y_fit0


def _eval(kind: str, tau1: float, tau2: float, delay_s: float, u: np.ndarray,
          y: np.ndarray, y0: float, dt: float) -> Tuple[float, float, np.ndarray, np.ndarray]:
    b = basis(kind, u, dt, tau1, tau2, delay_s)
    gain, sse, y_fit0 = _gain_for(y, b, y0)
    pred = y_fit0 + gain * b
    return gain, sse, b, pred


def _fit_once(kind: str, u: np.ndarray, y: np.ndarray, y0: float, dt: float,
              tau_lo: float, tau_hi: float, max_delay: int,
              tau2_guess: Optional[float] = None) -> ModelFit:
    """粗网格 + 坐标下降。返回带增益的 ModelFit（未经 auto 选择）。"""
    n = u.shape[0]
    span = (n - 1) * dt
    max_delay = int(min(max_delay, max(0, n - 5)))
    taus = _log_grid(tau_lo, tau_hi, 12)
    delays = np.unique(np.linspace(0, max_delay, min(9, max_delay + 1)).round().astype(int))
    best = None

    for tau1 in taus:
        if kind == "SOPDT":
            tau2s = [max(dt, tau1 * r) for r in (0.5, 1.0, 2.0, 4.0, 8.0)]
        else:
            tau2s = [0.0]
        for tau2 in tau2s:
            for d in delays:
                gain, sse, _, _ = _eval(kind, float(tau1), float(tau2), d * dt,
                                        u, y, y0, dt)
                if best is None or sse < best[0]:
                    best = (sse, float(tau1), float(tau2), int(d), gain)

    sse, tau1, tau2, d, gain = best
    # 延迟在粗网格上只有 9 档，间隔可能是几十拍；先在该档 ±1 格内逐拍细扫，
    # 否则坐标下降的 ±2 拍根本够不到真正的延迟（真机 456 的 116 s 就是这样漏掉的）。
    span = max(1, int(np.ceil(max_delay / 8.0)))
    for _ in range(3):
        best_d = (sse, d)
        for dd in range(max(0, d - span), min(max_delay, d + span) + 1):
            _, s, _, _ = _eval(kind, tau1, tau2, dd * dt, u, y, y0, dt)
            if s < best_d[0]:
                best_d = (s, dd)
        if best_d[0] >= sse - 1e-12:
            break
        sse, d = best_d
    # 坐标下降：先 delay ±2/±1，再 tau 在对数区间内黄金分割
    def sse_at(t1: float, t2: float, dd: int) -> float:
        _, s, _, _ = _eval(kind, t1, t2, dd * dt, u, y, y0, dt)
        return s

    for _ in range(6):
        improved = False
        for step in (2, 1):
            for d_new in (d - step, d + step):
                if 0 <= d_new <= max_delay:
                    s = sse_at(tau1, tau2, d_new)
                    if s < sse - 1e-12:
                        sse, d, improved = s, d_new, True
        if kind == "SOPDT":
            lo2, hi2 = tau2 * 0.5, tau2 * 2.0
            for _ in range(12):
                m1 = float(np.exp(0.382 * np.log(lo2) + 0.618 * np.log(hi2)))
                m2 = float(np.exp(0.618 * np.log(lo2) + 0.382 * np.log(hi2)))
                s1, s2 = sse_at(tau1, m1, d), sse_at(tau1, m2, d)
                if s1 < s2:
                    hi2 = m2
                else:
                    lo2 = m1
            cand2 = float(np.sqrt(lo2 * hi2))
            s = sse_at(tau1, cand2, d)
            if s < sse - 1e-12:
                sse, tau2, improved = s, cand2, True
        # tau1 黄金分割（对数轴，区间 ±factor）
        lo, hi = tau1 * 0.5, tau1 * 2.0
        for _ in range(14):
            m1 = float(np.exp(0.382 * np.log(lo) + 0.618 * np.log(hi)))
            m2 = float(np.exp(0.618 * np.log(lo) + 0.382 * np.log(hi)))
            s1, s2 = sse_at(m1, tau2, d), sse_at(m2, tau2, d)
            if s1 < s2:
                hi = m2
            else:
                lo = m1
        cand = float(np.sqrt(lo * hi))
        s = sse_at(cand, tau2, d)
        if s < sse - 1e-12:
            sse, tau1, improved = s, cand, True
        if not improved:
            break

    # 二维细扫：坐标下降容易卡在 tau1/tau2 的脊线上（两时间常数可互换，
    # 单轴移动会先变差），这里在 log 空间做几轮 ±50% 的联合细扫。
    for _ in range(3):
        t1s = _log_grid(tau1 * 0.6, tau1 * 1.6, 7)
        t2s = _log_grid(tau2 * 0.6, tau2 * 1.6, 7) if kind == "SOPDT" else np.array([0.0])
        best_polish = (sse, tau1, tau2, d)
        for t1 in t1s:
            for t2 in t2s:
                for dd in (d - 2, d - 1, d, d + 1, d + 2):
                    if not (0 <= dd <= max_delay):
                        continue
                    s = sse_at(float(t1), float(t2), dd)
                    if s < best_polish[0]:
                        best_polish = (s, float(t1), float(t2), dd)
        if best_polish[0] >= sse - 1e-12:
            break
        sse, tau1, tau2, d = best_polish

    if kind == "SOPDT" and tau1 > tau2:
        tau1, tau2 = tau2, tau1

    gain, sse, _, pred = _eval(kind, tau1, tau2, d * dt, u, y, y0, dt)
    b = basis(kind, u, dt, tau1, tau2, d * dt)
    y_fit0 = float(np.mean(y - gain * b))
    sst = float(np.dot(y - float(np.mean(y)), y - float(np.mean(y))))
    r2 = 1.0 - sse / sst if sst > 0 else 0.0
    rmse = float(np.sqrt(sse / max(1, n)))
    k_params = 3 if kind == "FOPDT" else 4
    aic = float(n * np.log(max(sse / max(1, n), 1e-12)) + 2.0 * k_params)
    if kind == "SOPDT":
        model = Sopdt(gain=gain, tau1_s=tau1, tau2_s=tau2, delay_s=d * dt)
    else:
        model = Fopdt(gain=gain, tau_s=tau1, delay_s=d * dt)
    tau_eff = time_to_63(model, dt, u_amp=1.0)
    return ModelFit(kind=kind, gain=gain, tau1_s=tau1, tau2_s=tau2,
                    delay_s=d * dt, r2=float(r2), rmse=rmse, n=n,
                    tau_eff_s=float(tau_eff), aic=aic, y0_fit=y_fit0, params=model)


# -------------------------------------------------------------------- #
# 主入口
# -------------------------------------------------------------------- #

def identify_series(series: Series, config: Optional[IdentConfig] = None,
                    *, segment: Optional[Segment] = None) -> IdentResult:
    """对一条时间序列做辨识（自动截阶跃段；找不到阶跃退化闭环整段）。"""
    cfg = (config or IdentConfig()).validate()
    if len(series) < cfg.min_rows:
        return IdentResult(status="not_identifiable", kind=None, params=None,
                           r2=None, rmse=None, n=len(series),
                           dt_s=series.dt_s(), smooth=cfg.smooth,
                           segment={"rows": len(series), "source": "none"},
                           reason=f"数据不足：只有 {len(series)} 行，至少 {cfg.min_rows} 行")
    series = to_uniform(series)
    if segment is None:
        segment = step_segment(series, signal=cfg.step_signal, min_step=cfg.min_step)
        if segment is None:
            if not cfg.allow_closed_loop:
                return IdentResult(
                    status="not_identifiable", kind=None, params=None, r2=None,
                    rmse=None, n=len(series), dt_s=series.dt_s(), smooth=cfg.smooth,
                    segment={"rows": len(series), "source": "none"},
                    reason=f"未找到幅度 ≥ {cfg.min_step:g} 的阶跃，且不允许闭环辨识",
                )
            segment = closed_loop_segment(series)

    seg = _decimate(segment.series, cfg.fit_points)
    if len(seg) < cfg.min_rows:
        return IdentResult(status="not_identifiable", kind=None, params=None,
                           r2=None, rmse=None, n=len(seg), dt_s=seg.dt_s(),
                           smooth=cfg.smooth, segment=segment.describe(),
                           reason=f"阶跃段太短：{len(seg)} 行 < {cfg.min_rows}")
    dt = seg.dt_s()
    if not np.isfinite(dt) or dt <= 0:
        return IdentResult(status="not_identifiable", kind=None, params=None,
                           r2=None, rmse=None, n=len(seg), dt_s=dt,
                           smooth=cfg.smooth, segment=segment.describe(),
                           reason="时间间隔无效")

    y_all = seg.y.astype(float)
    y_fit = np.asarray(y_all, dtype=float)
    if cfg.smooth > 2:
        from .data import smooth
        y_fit = smooth(y_all, cfg.smooth)
    u_all = seg.u.astype(float)

    # 基线：任何带 step_index 的段（专门阶跃测试或自动瞬态）取阶跃前中位数；
    # 闭环整段没有 step_index，取前 5%。
    if segment.step_index is not None:
        if segment.t_step_abs is not None:
            k0 = int(np.searchsorted(seg.t_s, segment.t_step_abs))
        else:
            k0 = int(segment.step_index)
        k0 = int(max(0, min(k0, len(seg) - 1)))
        notes = list(segment.notes)
    else:
        k0 = max(3, len(y_fit) // 10)
        notes = list(segment.notes)
    base = y_fit[:k0] if k0 >= 3 else y_fit[:3]
    y0 = float(np.median(base))
    u_ref = float(np.median(u_all[:k0])) if k0 >= 1 else float(u_all[0])
    # 模型吃的是"相对阶跃前工作点"的执行量偏差：稳态偏移 = K * (u - u_ref)
    u = u_all - u_ref

    # 激励检查：响应幅度 vs 噪声
    noise = float(np.std(y_all[: max(3, len(y_all) // 10)] - y_fit[: max(3, len(y_all) // 10)]))
    dy = float(np.max(y_fit) - np.min(y_fit))
    du = float(np.max(u) - np.min(u))
    if du < 0.1:
        return IdentResult(status="not_identifiable", kind=None, params=None,
                           r2=None, rmse=None, n=len(seg), dt_s=dt,
                           smooth=cfg.smooth, segment=segment.describe(),
                           reason=f"OUT 几乎没有变化（Δu={du:.3g}），没有可识别输入")
    if dy < 3.0 * noise:
        return IdentResult(status="not_identifiable", kind=None, params=None,
                           r2=None, rmse=None, n=len(seg), dt_s=dt,
                           smooth=cfg.smooth, segment=segment.describe(),
                           reason=(f"PV 响应太小：Δy={dy:.3g}，噪声约 {noise:.3g}，"
                                   "信噪比不足"))

    post_span = max(1e-6, float((len(seg) - k0) * dt))
    tau_lo = max(2.0 * dt, post_span / 1000.0)
    tau_hi = max(tau_lo * 1.5, post_span / 2.0)
    max_delay = min(cfg.max_delay_steps, int(0.3 * len(seg)))

    tried: List[dict] = []
    want = cfg.model.lower()
    if want in ("fopdt", "auto"):
        f1 = _fit_once("FOPDT", u, y_fit, y0, dt, tau_lo, tau_hi, max_delay)
        tried.append(f1.as_dict())
    else:
        f1 = None
    if want == "sopdt" or (want == "auto" and f1 is not None and len(seg) >= 60):
        f2 = _fit_once("SOPDT", u, y_fit, y0, dt, tau_lo, tau_hi, max_delay)
        tried.append(f2.as_dict())
        if f1 is None:
            chosen = f2
        elif want == "sopdt":
            chosen = f2
        elif f2.aic < f1.aic:
            # AIC 自带参数惩罚：多两个自由度必须换来显著残差下降才算赢
            chosen = f2
        else:
            chosen = f1
    else:
        chosen = f1

    assert chosen is not None
    notes = list(notes)
    if segment.closed_loop:
        notes.append("闭环数据（PID 在环）：参数仅实验性，别直接当开环模型用")
    if cfg.smooth > 2:
        notes.append(f"拟合前做了 {cfg.smooth} 拍滑动平均")
    if noise > 0 and dy / max(noise, 1e-12) < 8.0:
        notes.append(f"信噪比偏低（Δy/σ≈{dy / noise:.1f}），时间常数可能被低估")

    pred = simulate(chosen.params, u, dt, chosen.y0_fit)
    resid = y_fit - pred
    sst = float(np.dot(y_fit - float(np.mean(y_fit)), y_fit - float(np.mean(y_fit))))
    r2 = 1.0 - float(np.dot(resid, resid)) / sst if sst > 0 else 0.0

    if chosen.r2 < R2_UNIDENTIFIABLE:
        status = "not_identifiable"
        if segment.closed_loop:
            reason = (f"闭环数据没有阶跃激励，PV 被 PID 压在设定值附近，"
                      f"OUT 与 PV 的相关性只反映闭环（R²={chosen.r2:.3f}）；"
                      "开环增益/时间常数不可信，不硬给参数")
        else:
            reason = f"拟合优度太低（R²={chosen.r2:.3f} < {R2_UNIDENTIFIABLE}），不硬给参数"
        return IdentResult(status=status, kind=None, params=None, r2=chosen.r2,
                           rmse=chosen.rmse, n=len(seg), dt_s=dt, smooth=cfg.smooth,
                           segment=segment.describe(), models_tried=tried,
                           notes=notes, reason=reason)
    # 闭环数据即使拟合得好也只给低置信：反馈会让 u 与 y 互相解释
    status = "ok" if (chosen.r2 >= R2_LOW and not segment.closed_loop) else "low_confidence"

    return IdentResult(
        status=status,
        kind=chosen.kind,
        params=chosen.params.as_dict(),
        r2=chosen.r2,
        rmse=chosen.rmse,
        n=len(seg),
        dt_s=dt,
        smooth=cfg.smooth,
        segment=segment.describe(),
        models_tried=tried,
        notes=notes,
        fit=chosen,
        residuals=resid,
        t_s=seg.t_s,
        y_meas=y_fit,
        y_model=pred,
    )


def identify(series: Series, config: Optional[IdentConfig] = None, **kwargs) -> IdentResult:
    """``identify`` 的同义入口；也接受 ``smooth=`` / ``model=`` 等简写。"""
    if kwargs:
        cfg = config or IdentConfig()
        for k, v in kwargs.items():
            if not hasattr(cfg, k):
                raise TypeError(f"IdentConfig 没有字段 {k!r}")
            setattr(cfg, k, v)
        config = cfg
    return identify_series(series, config)
