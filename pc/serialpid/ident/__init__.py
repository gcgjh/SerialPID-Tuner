"""系统辨识：从 (t, OUT, PV) 遥测序列反推被控对象传递函数参数。

与通信层 / GUI 同级，**不依赖 Qt**，只依赖 numpy：输入三列时间序列，
输出 FOPDT / SOPDT 模型参数、拟合优度与残差。

典型用法::

    from serialpid.ident import load_csv, identify
    series = load_csv("docs/telemetry/2026-11-07/Ki015_19.6min_20000frames.csv")
    result = identify(series, smooth=5)
    print(result.summary())

命令行::

    python -m serialpid.ident <csv> --smooth 5 --out docs/ident

模型约定（与 ``serialpid.sim.plant`` 一致）::

    FOPDT:  y(s) = y0 + K * exp(-s * D) / (tau * s + 1) * u(s)
    SOPDT:  y(s) = y0 + K * exp(-s * D) / ((tau1 * s + 1)(tau2 * s + 1)) * u(s)

``y0`` 是阶跃前的基线（环境偏置），``K`` 是稳态增益（PV 每单位 OUT 的偏移）。
"""

from __future__ import annotations

from .data import (
    IdentDataError,
    Segment,
    Series,
    load_csv,
    series_from_arrays,
    smooth,
    step_segment,
    to_uniform,
)
from .fit import (
    IdentConfig,
    IdentResult,
    ModelFit,
    identify,
    identify_series,
)
from .models import Fopdt, Sopdt, simulate, time_to_63
from .transients import (
    Transient,
    TransientAnalysis,
    TransientConfig,
    analyze_transient,
    analyze_transients,
    detect_transients,
    extract_window,
)
from .two_stage import (
    ClosedLoopResult,
    PidChange,
    PidParams,
    closed_loop_identify,
    detect_pid_changes,
    reconstruct_controller_output,
    split_series_at_changes,
)

__all__ = [
    "ClosedLoopResult",
    "Fopdt",
    "IdentConfig",
    "IdentDataError",
    "IdentResult",
    "ModelFit",
    "PidChange",
    "PidParams",
    "Segment",
    "Series",
    "Sopdt",
    "Transient",
    "TransientAnalysis",
    "TransientConfig",
    "analyze_transient",
    "analyze_transients",
    "closed_loop_identify",
    "detect_pid_changes",
    "detect_transients",
    "extract_window",
    "identify",
    "identify_series",
    "load_csv",
    "reconstruct_controller_output",
    "series_from_arrays",
    "smooth",
    "simulate",
    "split_series_at_changes",
    "step_segment",
    "time_to_63",
    "to_uniform",
]
