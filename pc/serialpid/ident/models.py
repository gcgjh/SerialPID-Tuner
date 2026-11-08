"""模型族：FOPDT / SOPDT 的离散仿真与阶跃指标。

离散化与 ``serialpid.sim.plant`` 同源（后向欧拉，``a = min(1, dt/tau)``），
这样辨识出来的参数可以直接回灌模拟器做"换参数前先仿真预判"。
纯 numpy：线性模型的阶跃响应用卷积算，不做 Python 逐点积分。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np


def _alpha(dt_s: float, tau_s: float) -> float:
    """后向欧拉系数，与 sim.plant._alpha 同一口径。"""
    if tau_s <= 0.0:
        return 1.0
    return min(1.0, dt_s / tau_s)


def _first_order_basis(n: int, dt_s: float, tau_s: float) -> np.ndarray:
    """单位增益一阶惯性的脉冲响应（前 n 点）。"""
    a = _alpha(dt_s, tau_s)
    k = np.arange(n, dtype=float)
    return a * np.power(1.0 - a, k)


def _shift_convolve(u: np.ndarray, h: np.ndarray, delay_samples: int) -> np.ndarray:
    """u 先滞后整数拍，再与脉冲响应卷积，取前 len(u) 点。"""
    n = u.shape[0]
    delay = max(0, int(delay_samples))
    u_d = np.zeros(n, dtype=float)
    if delay < n:
        u_d[delay:] = u[: n - delay]
    return np.convolve(u_d, h)[:n]


@dataclass
class Fopdt:
    gain: float
    tau_s: float
    delay_s: float = 0.0

    kind = "FOPDT"

    def as_dict(self) -> dict:
        return {"kind": self.kind, "gain": self.gain, "tau1_s": self.tau_s,
                "tau2_s": 0.0, "delay_s": self.delay_s}


@dataclass
class Sopdt:
    gain: float
    tau1_s: float
    tau2_s: float
    delay_s: float = 0.0

    kind = "SOPDT"

    def as_dict(self) -> dict:
        return {"kind": self.kind, "gain": self.gain, "tau1_s": self.tau1_s,
                "tau2_s": self.tau2_s, "delay_s": self.delay_s}


Model = object  # Fopdt | Sopdt，仅用于类型注释的口语化表达


def basis(model_kind: str, u: np.ndarray, dt_s: float, tau1_s: float,
          tau2_s: float, delay_s: float) -> np.ndarray:
    """单位增益下该激励 u 的响应基底（不含 y0 与增益）。"""
    u = np.asarray(u, dtype=float)
    n = u.shape[0]
    d = int(round(max(0.0, delay_s) / dt_s))
    h1 = _first_order_basis(n, dt_s, tau1_s)
    if model_kind.upper() == "SOPDT":
        h2 = _first_order_basis(n, dt_s, tau2_s)
        h = np.convolve(h1, h2)[:n]
    else:
        h = h1
    return _shift_convolve(u, h, d)


def simulate(model, u: np.ndarray, dt_s: float, y0: float = 0.0) -> np.ndarray:
    """按模型参数仿真 u 激励下的 PV（不含测量噪声）。"""
    u = np.asarray(u, dtype=float)
    n = u.shape[0]
    if model.kind == "SOPDT":
        tau1 = float(model.tau1_s)
        tau2 = float(model.tau2_s)
        h = np.convolve(_first_order_basis(n, dt_s, tau1),
                        _first_order_basis(n, dt_s, tau2))[:n]
    else:
        tau1 = float(model.tau_s)
        h = _first_order_basis(n, dt_s, tau1)
    d = int(round(max(0.0, float(model.delay_s)) / dt_s))
    return y0 + float(model.gain) * _shift_convolve(u, h, d)


def time_to_63(model, dt_s: float, u_amp: float = 1.0, max_s: Optional[float] = None) -> float:
    """模型阶跃响应的 63.2% 时间（含延迟）。

    一阶对象等于 tau + delay；二阶对象按数值响应量出来，避免用近似公式
    把"两个时间常数之和"当成等效时间常数。
    """
    if max_s is None:
        total = float(model.tau_s) if model.kind == "FOPDT" else float(
            model.tau1_s + model.tau2_s
        )
        max_s = max(10.0 * total, 1.0) + float(model.delay_s)
    n = max(2, int(np.ceil(max_s / dt_s)) + 1)
    u = np.full(n, u_amp, dtype=float)
    y = simulate(model, u, dt_s, y0=0.0)
    steady = model.gain * u_amp
    if steady <= 0.0:
        return float("nan")
    idx = int(np.argmax(y >= 0.632 * steady))
    return idx * dt_s
