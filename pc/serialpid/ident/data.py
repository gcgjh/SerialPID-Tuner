"""时间序列读取、重采样、平滑与阶跃段截取。

CSV 表头沿用真机遥测的 ``t_ms,SP,PV,OUT,err``（大小写不敏感，BOM 自动跳过）；
也接受 ``t,sp,pv,out`` / ``time_s`` 等别名。辨识只需要 ``t, PV, OUT``，
``SP`` 有则用于自动定位阶跃。
"""

from __future__ import annotations

import csv
import math
import os
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence

import numpy as np

#: 阶跃段默认最小幅度（SP / OUT 的单位），低于它不认为是激励
MIN_STEP_AMPLITUDE = 0.5
#: 自动定位阶跃时，窗口内一阶差分超过该倍数噪声才认
STEP_NOISE_MULT = 3.0

_T_KEYS = ("t_ms", "time_ms", "t", "time_s", "t_s", "timestamp_ms")
_SP_KEYS = ("sp", "setpoint", "sv")
_PV_KEYS = ("pv", "value", "measure", "measured")
_OUT_KEYS = ("out", "output", "u", "pwm")


class IdentDataError(ValueError):
    """输入数据不满足辨识前提（缺列 / 太短 / 非数值）。"""


@dataclass
class Series:
    """等间隔（或近似等间隔）的三列时间序列。"""

    t_s: np.ndarray
    u: np.ndarray
    y: np.ndarray
    sp: Optional[np.ndarray] = None
    name: str = ""

    def __len__(self) -> int:
        return int(self.y.shape[0])

    def subset(self, start: int, stop: int) -> "Series":
        sl = slice(max(0, int(start)), min(len(self), int(stop)))
        sp = None if self.sp is None else self.sp[sl]
        return Series(self.t_s[sl], self.u[sl], self.y[sl], sp,
                      f"{self.name}[{sl.start}:{sl.stop}]")

    def dt_s(self) -> float:
        if len(self) < 2:
            return float("nan")
        d = np.diff(self.t_s)
        d = d[d > 0]
        return float(np.median(d)) if d.size else float("nan")


def _finite_round(value: float, digits: int) -> Optional[float]:
    """四舍五入；NaN / Inf 返回 ``None``，避免 API 的 JSON 序列化直接 500。"""
    number = float(value)
    return round(number, digits) if math.isfinite(number) else None


@dataclass
class Segment:
    """一段用于辨识的数据（阶跃段或整段闭环数据）。"""

    series: Series
    source: str
    t_step_s: Optional[float] = None
    t_step_abs: Optional[float] = None
    delta_u: float = 0.0
    delta_y: float = 0.0
    closed_loop: bool = False
    step_index: Optional[int] = None
    notes: List[str] = field(default_factory=list)
    baseline_end_s: Optional[float] = None
    response_end_s: Optional[float] = None
    truncated: bool = False
    transient_index: Optional[int] = None

    def describe(self) -> dict:
        s = self.series
        return {
            "source": self.source,
            "rows": len(s),
            "duration_s": round(float(s.t_s[-1] - s.t_s[0]), 3) if len(s) else 0.0,
            "t_step_s": None if self.t_step_s is None else round(self.t_step_s, 3),
            "delta_u": _finite_round(self.delta_u, 4),
            "delta_y": _finite_round(self.delta_y, 4),
            "closed_loop": self.closed_loop,
            "baseline_end_s": (None if self.baseline_end_s is None
                               else round(self.baseline_end_s, 3)),
            "response_end_s": (None if self.response_end_s is None
                               else round(self.response_end_s, 3)),
            "truncated": self.truncated,
            "transient_index": self.transient_index,
            "notes": list(self.notes),
        }


def _pick(header: Sequence[str], keys: Sequence[str]) -> Optional[str]:
    """按别名找真实表头列名（大小写不敏感、去空白）。"""
    for k in keys:
        for actual in header:
            if actual and actual.strip().lower() == k:
                return actual
    return None


def load_csv(path: str) -> Series:
    """读真机/仿真导出的 CSV。缺 ``PV`` 或 ``OUT`` 列直接报错。"""
    if not os.path.exists(path):
        raise IdentDataError(f"找不到数据文件：{path}")
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames or []
        keys = {name: _pick(header, aliases)
                for name, aliases in (("t", _T_KEYS), ("pv", _PV_KEYS),
                                      ("out", _OUT_KEYS), ("sp", _SP_KEYS))}
        missing = [n for n in ("t", "pv", "out") if keys[n] is None]
        if missing:
            raise IdentDataError(
                f"CSV 缺列 {missing}；表头是 {header}，需要 t + PV + OUT（SP 可选）"
            )
        t_ms = "ms" in keys["t"].lower() or "ms" in str(keys["t"]).lower()
        rows = list(reader)

    if not rows:
        raise IdentDataError("CSV 没有数据行")
    t, u, y, sp = [], [], [], []
    for i, row in enumerate(rows, start=1):
        try:
            tv = float(row[keys["t"]])
            yv = float(row[keys["pv"]])
            uv = float(row[keys["out"]])
        except (TypeError, ValueError) as exc:
            raise IdentDataError(f"第 {i} 行不是数值：{exc}") from exc
        t.append(tv)
        y.append(yv)
        u.append(uv)
        if keys["sp"] is not None:
            try:
                sp.append(float(row[keys["sp"]]))
            except (TypeError, ValueError):
                sp.append(float("nan"))
    t_arr = np.asarray(t, dtype=float)
    t_arr = (t_arr - t_arr[0]) / (1000.0 if t_ms else 1.0)
    sp_arr = np.asarray(sp, dtype=float) if sp else None
    if sp_arr is not None and sp_arr.size and not np.all(np.isfinite(sp_arr)):
        sp_arr = np.where(np.isfinite(sp_arr), sp_arr, np.nan)
    return Series(t_arr, np.asarray(u, float), np.asarray(y, float), sp_arr,
                  os.path.basename(path))


def series_from_arrays(t: Iterable[float], out: Iterable[float],
                       pv: Iterable[float], sp: Optional[Iterable[float]] = None,
                       t_unit: str = "s", name: str = "arrays") -> Series:
    """从内存数组构造序列；``t_unit`` 支持 ``s`` / ``ms``。"""
    t_arr = np.asarray(list(t), dtype=float)
    scale = 1000.0 if str(t_unit).lower() == "ms" else 1.0
    t_arr = (t_arr - t_arr[0]) / scale
    sp_arr = None if sp is None else np.asarray(list(sp), dtype=float)
    return Series(t_arr, np.asarray(list(out), dtype=float),
                  np.asarray(list(pv), dtype=float), sp_arr, name)


def to_uniform(series: Series) -> Series:
    """把不等间隔序列线性插值到中位间隔；本来就均匀则原样返回。"""
    dt = series.dt_s()
    if not np.isfinite(dt) or dt <= 0.0:
        raise IdentDataError("时间列没有可用的正间隔")
    d = np.diff(series.t_s)
    d = d[d > 0]
    if d.size == 0 or (np.max(np.abs(d - dt)) <= 0.25 * dt):
        return series
    n = int(np.floor((series.t_s[-1] - series.t_s[0]) / dt)) + 1
    t_new = series.t_s[0] + np.arange(n) * dt
    u_new = np.interp(t_new, series.t_s, series.u)
    y_new = np.interp(t_new, series.t_s, series.y)
    sp_new = None if series.sp is None else np.interp(t_new, series.t_s, series.sp)
    return Series(t_new, u_new, y_new, sp_new, series.name + "(均匀化)")


def smooth(y: np.ndarray, window: int) -> np.ndarray:
    """居中滑动平均；``window <= 2`` 不平滑。

    平滑窗口是显式参数而不是常量：带噪声数据不平滑会低估时间常数
    （噪声被当成动态），窗口开太大又会把阶跃前沿抹平、延迟估偏。
    """
    w = int(window)
    if w <= 2 or y.size < 3:
        return np.asarray(y, dtype=float).copy()
    kernel = np.ones(w, dtype=float)
    num = np.convolve(y, kernel, mode="same")
    den = np.convolve(np.ones_like(y, dtype=float), kernel, mode="same")
    return num / np.maximum(den, 1.0)


def _noise_std(y: np.ndarray, window: int = 7) -> float:
    """用滑动平均残差估噪声，避免阶跃本身被当成噪声。"""
    if y.size < 5:
        return 0.0
    resid = y - smooth(y, window)
    return float(np.std(resid))


def _find_step(signal: np.ndarray, min_step: float) -> Optional[int]:
    """定位单次阶跃的起点；噪声用局部差分中位数兜底。"""
    if signal.size < 6:
        return None
    diff = np.diff(signal)
    finite = diff[np.isfinite(diff)]
    if finite.size == 0:
        return None
    base = float(np.median(np.abs(finite - np.median(finite))))
    thr = max(float(min_step), STEP_NOISE_MULT * base * 1.4826)
    idx = np.where(np.abs(diff) >= thr)[0]
    if idx.size == 0:
        return None
    # 取最早一次超过阈值的位置，避免把后续振荡当成阶梯
    return int(idx[0])


def step_segment(series: Series, *, signal: str = "auto",
                 min_step: float = MIN_STEP_AMPLITUDE,
                 pre_frac: float = 0.15) -> Optional[Segment]:
    """截取阶跃段：阶跃前基线 + 阶跃后全部响应。

    ``signal='sp'`` 认 SP 阶跃（闭环阶跃测试），``'out'`` 认 OUT 阶跃
    （手动/开环阶跃），``'auto'`` 先看 SP、再看 OUT，取相对量程更大的那个。
    找不到幅度足够的阶跃返回 ``None``（由调用方决定是否退化为闭环整段）。
    """
    candidates = []
    if signal in ("auto", "sp") and series.sp is not None:
        k = _find_step(series.sp, min_step)
        if k is not None:
            pred = series.sp[: k + 5]
            post = series.sp[k + 1:]
            amp = abs(float(np.median(post) - np.median(pred)))
            if amp >= min_step:
                candidates.append(("sp", k, amp))
    if signal in ("auto", "out"):
        k = _find_step(series.u, min_step)
        if k is not None:
            pred = series.u[: k + 5]
            post = series.u[k + 1:]
            amp = abs(float(np.median(post) - np.median(pred)))
            if amp >= min_step:
                candidates.append(("out", k, amp))
    if not candidates:
        return None
    if len(candidates) == 2 and candidates[1][2] > candidates[0][2]:
        src, k0, _ = candidates[1]
    else:
        src, k0, _ = candidates[0]

    n = len(series)
    post_len = n - k0
    pre_n = max(10, min(k0, int(pre_frac * post_len)))
    start = max(0, k0 - pre_n)
    seg = series.subset(start, n)
    t_step = float(series.t_s[k0] - series.t_s[0])
    pre_u = float(np.median(series.u[start:k0])) if k0 > start else float("nan")
    post_u = float(np.median(series.u[k0:])) if post_len > 0 else float("nan")
    pre_y = float(np.median(series.y[start:k0])) if k0 > start else float("nan")
    tail = max(3, post_len // 10)
    # 稳态值取末尾 10%：整段中位数会把"还在爬"的过渡段算进去，Δy 偏小
    post_y = float(np.median(series.y[-tail:])) if post_len > 0 else float("nan")
    notes = []
    if post_len < 10:
        notes.append("阶跃后数据不足 10 拍，响应未成形")
    if post_len > 4 * tail:
        mid = float(np.median(series.y[-2 * tail: -tail]))
        end = float(np.median(series.y[-tail:]))
        total_move = abs(post_y - pre_y)
        if total_move > 0 and abs(end - mid) > 0.15 * total_move:
            notes.append("末尾仍在明显移动，阶跃可能未完成")
    return Segment(
        series=seg,
        source=f"{src}_step",
        t_step_s=t_step,
        t_step_abs=float(series.t_s[k0]),
        delta_u=abs(post_u - pre_u),
        delta_y=abs(post_y - pre_y),
        closed_loop=(src == "sp"),
        step_index=k0 - start,
        notes=notes,
    )


def closed_loop_segment(series: Series, note: str = "") -> Segment:
    """整段闭环数据（无外部阶跃）——辨识结果只能算实验性。"""
    dy = float(np.max(series.y) - np.min(series.y)) if len(series) else 0.0
    du = float(np.max(series.u) - np.min(series.u)) if len(series) else 0.0
    notes = ["无阶跃激励：PID 在环，u 与 y 互相耦合"]
    if note:
        notes.append(note)
    return Segment(series=series, source="closed_loop", delta_u=du, delta_y=dy,
                   closed_loop=True, notes=notes)
