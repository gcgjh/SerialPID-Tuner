"""从日常闭环遥测里自动找 SP / OUT 瞬态，截窗后交给辨识引擎（卡 62）。

设计边界：

* **只做数据供给**：检测、截窗、充分性检查；拟合仍然调用 ``fit.identify_series``，
  本模块不重算增益/时间常数，也不改平滑口径。
* **宁可不判**：响应在数据末尾被截断、基线不足、阶跃后样本不够，直接返回
  ``not_identifiable``，不拿半截响应硬拟合。
* **闭环诚实**：SP 阶跃时 PID 在环，结果只标 ``low_confidence``，报告固定带
  “闭环辨识，供趋势参考；精确开环辨识以专门阶跃测试为准”。
* **多瞬态分开**：一次导出里的每次瞬态单独截窗、单独辨识、单独报告，不混拟合。

检测用“滑动差分 + 稳定窗确认”：

1. 对 SP（没有 SP 时退回 OUT）做一阶差分；
2. 阈值 ``max(min_step, noise_mult × 稳健σ, range_frac × 量程)``；
3. 连续超过阈值的差分归为一次跳变，累计幅度必须过阈值且方向一致；
4. 跳变后 ``stable_s`` 窗口的中位数与跳变前中位数之差必须过阈值；
5. 该窗口的 std 不能太大（排除毛刺/慢漂移），再往后一个窗口不能又回到原水平
   （排除单点尖峰）；
6. 相邻瞬态至少隔 ``min_gap_s``，否则只保留幅度更大的那个。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence

import numpy as np

from .data import (
    IdentDataError,
    Segment,
    Series,
    smooth,
    to_uniform,
)
from .fit import IdentConfig, IdentResult, identify_series


# -------------------------------------------------------------------- #
# 配置与结果
# -------------------------------------------------------------------- #

@dataclass
class TransientConfig:
    """瞬态检测与截窗参数；默认值针对 50 ms 遥测、慢热对象。"""

    signal: str = "auto"          # auto / sp / out
    min_step: float = 0.5         # 最小跳变幅度（SP / OUT 单位）
    noise_mult: float = 4.0       # 稳健噪声倍数
    range_frac: float = 0.01      # 相对量程的最小阈值
    max_rise_s: float = 1.0       # 一次跳变允许跨过的最大时间
    stable_s: float = 2.0         # 判“站稳”的窗口
    min_gap_s: float = 3.0        # 两次瞬态的最小间隔（再近只保留幅度大的）
    baseline_s: float = 10.0      # 阶跃前基线段
    max_response_s: float = 600.0 # 阶跃后最长观察窗
    settle_band_frac: float = 0.02
    min_response_s: float = 5.0
    min_rows: int = 30

    def validate(self) -> "TransientConfig":
        if self.signal.lower() not in ("auto", "sp", "out"):
            raise ValueError(f"signal 只能是 auto/sp/out，收到 {self.signal!r}")
        for name in ("min_step", "noise_mult", "range_frac", "max_rise_s",
                     "stable_s", "min_gap_s", "baseline_s", "max_response_s",
                     "settle_band_frac", "min_response_s"):
            if float(getattr(self, name)) <= 0.0:
                raise ValueError(f"{name} 必须为正")
        if self.min_rows < 3:
            raise ValueError("min_rows 至少 3")
        return self


@dataclass
class Transient:
    """一次被确认的瞬态（编号、时刻、方向、幅度）。"""

    index: int                 # 新电平第一拍在原始序列中的下标
    t_s: float                 # 相对序列起点的时间
    signal: str                # sp / out
    direction: int             # +1 上升 / -1 下降
    delta: float               # 跳变幅度（带符号）
    level_before: float
    level_after: float
    threshold: float
    score: float = 0.0

    def describe(self) -> dict:
        return {
            "index": self.index,
            "t_s": round(float(self.t_s), 3),
            "signal": self.signal,
            "direction": "up" if self.direction > 0 else "down",
            "delta": round(float(self.delta), 4),
            "level_before": round(float(self.level_before), 4),
            "level_after": round(float(self.level_after), 4),
            "threshold": round(float(self.threshold), 4),
            "score": round(float(self.score), 3),
        }


@dataclass
class TransientAnalysis:
    """一次瞬态的截窗 + 辨识结果。"""

    transient: Transient
    segment: Segment
    result: IdentResult
    reason: str = ""

    def describe(self) -> dict:
        out = self.transient.describe()
        out["segment"] = self.segment.describe()
        out["status"] = self.result.status
        out["params"] = self.result.params
        out["r2"] = self.result.r2
        out["reason"] = self.result.reason or self.reason
        return out


# -------------------------------------------------------------------- #
# 检测
# -------------------------------------------------------------------- #

def _choose_signal(series: Series, mode: str) -> tuple[np.ndarray, str]:
    mode = mode.lower()
    if mode == "sp":
        if series.sp is None:
            raise IdentDataError("要求按 SP 检测，但数据没有 SP 列")
        return series.sp, "sp"
    if mode == "out":
        return series.u, "out"
    # auto 的“先 SP 再 OUT”由 detect_transients 做；这里只处理显式模式。
    if mode == "out":
        return series.u, "out"
    if series.sp is not None:
        return series.sp, "sp"
    return series.u, "out"


def _fill_nan(arr: np.ndarray) -> np.ndarray:
    """SP 偶发 NaN：按时间线性补齐；整列都空则报错。"""
    a = np.asarray(arr, dtype=float).copy()
    good = np.isfinite(a)
    if not good.any():
        raise IdentDataError("选作瞬态检测的信号整列为空")
    if not good.all():
        idx = np.arange(a.size)
        a[~good] = np.interp(idx[~good], idx[good], a[good])
    return a


def _robust_sigma(diff: np.ndarray) -> float:
    """一阶差分的稳健标准差（MAD），阶跃本身不会把它抬高太多。"""
    finite = diff[np.isfinite(diff)]
    if finite.size == 0:
        return 0.0
    med = float(np.median(finite))
    mad = float(np.median(np.abs(finite - med)))
    return 1.4826 * mad


def _groups(indices: np.ndarray, max_gap: int) -> List[np.ndarray]:
    """把相邻（差 <= max_gap）的下标并成一组，处理被滤波拆开的阶跃沿。"""
    if indices.size == 0:
        return []
    groups: List[np.ndarray] = []
    start = 0
    for i in range(1, indices.size):
        if indices[i] - indices[i - 1] > max_gap:
            groups.append(indices[start:i])
            start = i
    groups.append(indices[start:])
    return groups


def detect_transients(series: Series,
                      config: Optional[TransientConfig] = None) -> List[Transient]:
    """检测序列里的 SP/OUT 瞬态；没有瞬态返回空列表，不抛异常。

    ``auto`` 先按 SP 找；SP 没有瞬态再按 OUT 找（只在 OUT 有明确阶跃时才会留下），
    这样既不会把日常闭环 OUT 的正常调节当阶跃，也能接住“SP 恒定的手动 OUT 阶跃”。
    """
    cfg = (config or TransientConfig()).validate()
    s = to_uniform(series)
    n = len(s)
    if n < max(6, cfg.min_rows):
        return []
    dt = s.dt_s()
    if not np.isfinite(dt) or dt <= 0.0:
        return []

    if cfg.signal == "auto":
        names = ("sp", "out") if s.sp is not None else ("out",)
    else:
        _choose_signal(s, cfg.signal)          # 显式 sp 但无列时直接报错
        names = (cfg.signal,)
    for name in names:
        found = _detect_core(s, cfg, name)
        if found:
            return found
    return []


def _detect_core(s: Series, cfg: TransientConfig, sig_name: str) -> List[Transient]:
    """在单一信号上跑完整检测；返回空列表表示这次没有瞬态。"""
    if sig_name == "sp":
        if s.sp is None:
            raise IdentDataError("要求按 SP 检测，但数据没有 SP 列")
        sig = s.sp
    else:
        sig = s.u
    dt = s.dt_s()
    n = len(s)
    sig = _fill_nan(sig)
    diff = np.diff(sig)
    sigma = _robust_sigma(diff)
    finite = sig[np.isfinite(sig)]
    span = float(np.max(finite) - np.min(finite)) if finite.size else 0.0
    threshold = max(float(cfg.min_step),
                    float(cfg.noise_mult) * sigma,
                    float(cfg.range_frac) * abs(span))

    # 候选沿：单拍差分达到阈值一半即可，累加后再判；这样被一阶滤波摊到
    # 两拍的阶跃不会因为每拍都不够阈值而漏掉。
    raw = np.where(np.abs(diff) >= 0.5 * threshold)[0]
    if raw.size == 0:
        return []
    max_gap = max(1, int(round(cfg.max_rise_s / dt)))
    groups = _groups(raw, max_gap)

    stable_n = max(3, int(round(cfg.stable_s / dt)))
    min_gap_n = max(1, int(round(cfg.min_gap_s / dt)))
    candidates: List[Transient] = []

    for group in groups:
        signed = float(np.sum(diff[group]))
        if abs(signed) < threshold:
            continue
        pos = float(np.sum(diff[group] > 0))
        neg = float(np.sum(diff[group] < 0))
        if max(pos, neg) < 0.8 * float(group.size):
            continue                      # 来回抖，不是一次阶跃
        step_index = int(group[0]) + 1
        if step_index >= n:
            continue
        post_n = min(stable_n, n - step_index)
        pre_n = min(stable_n, step_index)
        if post_n < 3 or pre_n < 3:
            continue

        before = float(np.median(sig[step_index - pre_n:step_index]))
        after = float(np.median(sig[step_index:step_index + post_n]))
        delta = after - before
        if abs(delta) < threshold:
            continue
        # 站稳：窗口内 std 不能接近跳变幅度；毛刺/慢漂移会在这里被刷掉。
        post_std = float(np.std(sig[step_index:step_index + post_n]))
        if post_std > max(2.0 * sigma, 0.2 * abs(delta)):
            continue
        # 不能“跳上去又回来”：再往后一个稳定窗，中位数必须仍在 after 附近。
        later_start = step_index + post_n
        later_n = min(stable_n, n - later_start)
        if later_n >= 3:
            later = float(np.median(sig[later_start:later_start + later_n]))
            if abs(later - after) > 0.25 * abs(delta):
                continue
        if n - step_index < cfg.min_rows:
            continue

        candidates.append(Transient(
            index=step_index,
            t_s=float(s.t_s[step_index]),
            signal=sig_name,
            direction=1 if delta > 0 else -1,
            delta=delta,
            level_before=before,
            level_after=after,
            threshold=threshold,
            score=abs(delta) / max(threshold, 1e-12),
        ))

    # 间隔太近的两次跳变：只保留幅度更大的那个（例如设定值连按两下）。
    kept: List[Transient] = []
    for cand in candidates:
        if kept and cand.index - kept[-1].index < min_gap_n:
            if abs(cand.delta) > abs(kept[-1].delta):
                kept[-1] = cand
            continue
        kept.append(cand)
    return kept


# -------------------------------------------------------------------- #
# 截窗
# -------------------------------------------------------------------- #

def _noise_std(y: np.ndarray) -> float:
    if y.size < 5:
        return 0.0
    return float(np.std(y - smooth(y, 7)))


def extract_window(series: Series, transient: Transient,
                   config: Optional[TransientConfig] = None) -> Segment:
    """按瞬态截取“基线段 + 响应段”，返回可直接喂引擎的 Segment。"""
    cfg = (config or TransientConfig()).validate()
    s = to_uniform(series)
    n = len(s)
    idx = int(transient.index)
    idx = max(1, min(idx, n - 1))
    dt = s.dt_s()
    if not np.isfinite(dt) or dt <= 0.0:
        raise IdentDataError("时间间隔无效，无法截窗")

    pre_n = min(int(round(cfg.baseline_s / dt)) + 1, idx)
    start = max(0, idx - pre_n)
    max_post_n = max(cfg.min_rows, int(round(cfg.max_response_s / dt)))
    end = min(n, idx + max_post_n)
    seg = s.subset(start, end)
    post_start = idx - start
    post_rows = len(seg) - post_start

    y_pre = seg.y[:post_start]
    y_post = seg.y[post_start:]
    before_y = float(np.median(y_pre)) if y_pre.size else float("nan")
    tail_n = max(5, int(0.1 * post_rows)) if post_rows >= 5 else max(1, post_rows)
    after_y = float(np.median(y_post[-tail_n:])) if post_rows else float("nan")
    delta_y = after_y - before_y
    noise = _noise_std(y_pre) if y_pre.size >= 5 else 0.0
    band = max(3.0 * noise, float(cfg.settle_band_frac) * abs(delta_y), 1e-12)

    settled = False
    if post_rows >= 10:
        q = max(5, post_rows // 4)
        early = float(np.median(y_post[-2 * q:-q]))
        late = float(np.median(y_post[-q:]))
        settled = abs(late - early) <= band
    elif post_rows >= 3:
        settled = float(np.max(y_post) - np.min(y_post)) <= band

    # 数据在最长观察窗前就结束，且末尾仍在动：响应被截断，不能硬判。
    data_truncated = end >= n and not settled
    window_capped = (not data_truncated) and end >= n \
        and (n - idx) < max_post_n
    at_max_window = (len(seg) - post_start) >= max_post_n and not settled

    notes: List[str] = [
        f"基线段 {post_start} 拍 / {(post_start * dt):.1f} s",
        f"响应段 {post_rows} 拍 / {(post_rows * dt):.1f} s",
    ]
    if post_start < 3:
        notes.append("基线段不足 3 拍，无法建立阶跃前基线")
    if data_truncated:
        notes.append("响应窗口在数据末尾被截断：尚未确认进入稳态带")
    elif at_max_window:
        notes.append(f"响应段达到最长观察窗 {cfg.max_response_s:g} s，仍未确认稳态；参数只作趋势参考")
    elif window_capped:
        notes.append("响应窗口在数据末尾结束，但末尾已基本平稳")
    if not settled and post_rows >= 10:
        notes.append("响应段末尾仍在明显移动，阶跃可能未完成")

    pre_u = float(np.median(seg.u[:post_start])) if post_start else float("nan")
    post_u = float(np.median(seg.u[post_start:])) if post_rows else float("nan")
    return Segment(
        series=seg,
        source=f"{transient.signal}_transient",
        t_step_s=float(transient.t_s),
        t_step_abs=float(seg.t_s[post_start]),
        delta_u=abs(post_u - pre_u),
        delta_y=abs(delta_y),
        closed_loop=(transient.signal == "sp"),
        step_index=post_start,
        notes=notes,
        baseline_end_s=float(seg.t_s[post_start]),
        response_end_s=float(seg.t_s[-1]),
        truncated=data_truncated,
        transient_index=int(transient.index),
    )


# -------------------------------------------------------------------- #
# 辨识
# -------------------------------------------------------------------- #

def _not_identifiable(segment: Segment, reason: str,
                      config: IdentConfig) -> IdentResult:
    return IdentResult(
        status="not_identifiable", kind=None, params=None, r2=None, rmse=None,
        n=len(segment.series), dt_s=segment.series.dt_s(), smooth=config.smooth,
        segment=segment.describe(), notes=list(segment.notes), reason=reason,
    )


def analyze_transient(series: Series, transient: Transient,
                      config: Optional[TransientConfig] = None,
                      ident_config: Optional[IdentConfig] = None) -> TransientAnalysis:
    """截窗 → 充分性检查 → 调引擎；不充分就明确 not_identifiable。"""
    cfg = (config or TransientConfig()).validate()
    icfg = (ident_config or IdentConfig()).validate()
    segment = extract_window(series, transient, cfg)
    post_rows = len(segment.series) - int(segment.step_index or 0)
    post_s = post_rows * max(segment.series.dt_s(), 0.0)

    reason = ""
    if len(segment.series) < icfg.min_rows:
        reason = f"窗口太短：{len(segment.series)} 行 < {icfg.min_rows}"
    elif post_rows < icfg.min_rows:
        reason = f"响应段太短：{post_rows} 行 < {icfg.min_rows}"
    elif segment.truncated:
        reason = "响应在数据末尾被截断，未确认进入稳态带；不硬给参数"
    elif post_s < cfg.min_response_s:
        reason = f"响应段只有 {post_s:.2f} s，短于 {cfg.min_response_s:g} s 的最小观察时间"

    if reason:
        result = _not_identifiable(segment, reason, icfg)
    else:
        # 显式传 segment，避免引擎再对整段做一次单阶跃检测。
        result = identify_series(to_uniform(series), icfg, segment=segment)

    if segment.closed_loop:
        msg = "闭环 SP 瞬态辨识，供趋势参考；精确开环辨识以专门阶跃测试为准"
        if msg not in result.notes:
            result.notes.append(msg)
    return TransientAnalysis(transient=transient, segment=segment,
                             result=result, reason=reason)


def analyze_transients(series: Series,
                       config: Optional[TransientConfig] = None,
                       ident_config: Optional[IdentConfig] = None) -> List[TransientAnalysis]:
    """一次导出里所有瞬态逐个截窗、逐个辨识，互不混拟合。"""
    cfg = (config or TransientConfig()).validate()
    found = detect_transients(series, cfg)
    return [analyze_transient(series, tr, cfg, ident_config) for tr in found]
