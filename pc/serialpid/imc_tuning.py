"""IMC / Lambda 模型基整定（纯 PC 侧解析计算，不改动 MCU）。

与 ``zn_tuning.py`` 并列：Z-N 用"临界振荡"或"反应曲线切线"换参数（激进），
IMC 用**对象模型 + 期望闭环速度 λ** 换参数（保守、无振荡风险）。两者都只到
"建议"为止，下发仍走既有 ``PID_SET`` 通道。

模型约定（与 ``serialpid.ident`` / ``serialpid.sim.plant`` 同一套）::

    FOPDT:  y(s) / u(s) = K × exp(-L s) / (τ s + 1)

两套公式都按文献原文实现，**不自行改系数**：

1. ``simc``（Skogestad 2003，SIMC-PI）：默认形式
       Kp = τ / (K × (λ + L))
       Ti = min(τ, 4 × (λ + L))
       Td = 0
2. ``rivera``（Rivera 等 1986，IMC-PID，带一阶 Padé 近似）：需要微分作用时用
       Kp = (τ + L / 2) / (K × (λ + L / 2))
       Ti = τ + L / 2
       Td = τ × L / (2 × τ + L)

换算关系与 Z-N 一致：``Ki = Kp / Ti``，``Kd = Kp × Td``（Ti、Td 单位为秒）。

λ（期望闭环时间常数）取 τ 的倍数：**快 = 1 × τ、中 = 2 × τ（默认）、慢 = 3 × τ**。
λ 越小越激进；λ ≥ τ 时基本无超调，这是 IMC"保守"的来源。

诚实性约束（写进代码，不是文档口号）：

* 辨识状态 ``not_identifiable`` **拒绝给任何数字**（抛 ``ValueError``）；
* ``low_confidence`` 的建议一律带"仅供参考（基于低置信模型）"标注，并且
  ``Advice.usable_for_tuning`` 为 False；
* SOPDT 模型降档成一阶等效时，把"τ = τ1 + τ2"这个近似写进 notes，不静默替换；
* IMC 分母含 (λ + L)，对延迟敏感，所以 ``sensitivity()`` 必须给出 L ±50% 的
  参数区间——让用户看到不确定度，而不是一个假精确的数。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Tuple

#: λ 三档：名称 -> λ / τ 的倍数（快 / 中 / 慢）
LAMBDA_LEVELS: Dict[str, float] = {"快": 1.0, "中": 2.0, "慢": 3.0}
DEFAULT_LEVEL = "中"

#: 公式形式：simc（默认，无微分）/ rivera（IMC-PID，带微分）
FORMS: Tuple[str, ...] = ("simc", "rivera")
DEFAULT_FORM = "simc"

#: 公式文案（界面与文档共用同一份写法，避免"代码对、说明错"）
FORMULA_LINES: Dict[str, Tuple[str, ...]] = {
    "simc": ("Kp = τ / (K × (λ + L))", "Ti = min(τ, 4 × (λ + L))", "Td = 0"),
    "rivera": ("Kp = (τ + L / 2) / (K × (λ + L / 2))", "Ti = τ + L / 2",
               "Td = τ × L / (2 × τ + L)"),
}

#: 置信标注：辨识状态 -> 建议标注
CONFIDENCE_LABELS: Dict[str, str] = {
    "ok": "可用",
    "low_confidence": "仅供参考（基于低置信模型）",
}

#: 真机定性模型（docs/IDENTIFICATION.md：878 s 数据的实验性拟合，低置信）
QUALITATIVE_MODEL = {
    "kind": "FOPDT",
    "gain": 0.193,
    "tau1_s": 142.0,
    "tau2_s": 0.0,
    "delay_s": 45.0,
    "status": "low_confidence",
    "source": "真机定性（K=0.193 / τ=142 s / L=45 s，R²≈0.925，低置信）",
}


@dataclass
class IMCParams:
    """一组 IMC 整定结果（与 ``zn_tuning.ZNParams`` 字段同名，便于并排显示）。"""

    mode: str            # 固定 "PID"（simc 形式下 Td=0，等价 PI）
    kp: float
    ki: float
    kd: float
    ti: float
    td: float
    lam: float
    form: str
    source: str = "imc"

    def to_dict(self) -> dict:
        return self.__dict__.copy()

    def summary(self) -> str:
        return (f"IMC/{self.form}: Kp={self.kp:.4g}  Ki={self.ki:.4g}  "
                f"Kd={self.kd:.4g}  Ti={self.ti:.4g}s  Td={self.td:.4g}s  λ={self.lam:.4g}s")


@dataclass
class ModelSpec:
    """IMC 的输入模型（FOPDT 等效参数 + 来源说明）。"""

    k: float
    tau: float
    delay: float
    kind: str = "FOPDT"
    status: str = "ok"          # ok / low_confidence
    source: str = ""
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"k": self.k, "tau": self.tau, "l": self.delay,
                "kind": self.kind, "status": self.status, "source": self.source,
                "notes": list(self.notes)}


@dataclass
class Advice:
    """给用户看的整定建议：参数 + 置信标注 + 敏感度区间。"""

    params: IMCParams
    confidence: str
    usable_for_tuning: bool
    model: ModelSpec
    sensitivity: Dict[str, Dict[str, float]]
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "params": self.params.to_dict(),
            "confidence": self.confidence,
            "usable_for_tuning": self.usable_for_tuning,
            "model": self.model.as_dict(),
            "sensitivity": self.sensitivity,
            "notes": list(self.notes),
        }


# --------------------------------------------------------------------------- #
# 解析公式
# --------------------------------------------------------------------------- #


def confidence_label(status: str) -> str:
    """辨识状态 -> 建议标注（未知状态按"未知来源"处理，绝不当成可用）。"""
    return CONFIDENCE_LABELS.get(str(status), "未知来源（按低置信对待）")


def lam_for(tau: float, level: str = DEFAULT_LEVEL) -> float:
    """把响应档位（快 / 中 / 慢）换成 λ（s）。"""
    if level not in LAMBDA_LEVELS:
        raise ValueError(f"响应档位只能是 {'/'.join(LAMBDA_LEVELS)}，收到 {level!r}")
    if tau <= 0:
        raise ValueError("时间常数 τ 必须大于 0")
    return float(LAMBDA_LEVELS[level]) * float(tau)


def imc_pid(k: float, tau: float, delay: float, lam: float,
            form: str = DEFAULT_FORM) -> IMCParams:
    """FOPDT + λ 的 IMC 参数（``form`` 见 :data:`FORMS`）。"""
    if form not in FORMS:
        raise ValueError(f"公式形式只能是 {'/'.join(FORMS)}，收到 {form!r}")
    for name, value in (("K", k), ("τ", tau), ("L", delay), ("λ", lam)):
        if not math.isfinite(value):
            raise ValueError(f"{name} 必须是有限数值")
    if k <= 0:
        raise ValueError("对象增益 K 必须大于 0（负增益对象需先取反再整定）")
    if tau <= 0:
        raise ValueError("时间常数 τ 必须大于 0")
    if delay < 0:
        raise ValueError("纯滞后 L 不能为负")
    if lam <= 0:
        raise ValueError("λ 必须大于 0")

    if form == "simc":
        kp = tau / (k * (lam + delay))
        ti = min(tau, 4.0 * (lam + delay))
        td = 0.0
    else:  # rivera
        kp = (tau + delay / 2.0) / (k * (lam + delay / 2.0))
        ti = tau + delay / 2.0
        td = tau * delay / (2.0 * tau + delay) if delay > 0 else 0.0

    ki = kp / ti if ti > 0 else 0.0
    kd = kp * td
    return IMCParams(mode="PID", kp=kp, ki=ki, kd=kd, ti=ti, td=td,
                     lam=lam, form=form, source="imc")


def sensitivity(k: float, tau: float, delay: float, lam: float,
                form: str = DEFAULT_FORM, delta: float = 0.5) -> Dict[str, Dict[str, float]]:
    """延迟 ±``delta``（默认 ±50%）时各参数的区间——IMC 对 L 敏感，必须给出来。"""
    if delay <= 0:
        # 无纯滞后时 L 的 ±50% 没有物理意义，直接返回同一组值并标记
        base = imc_pid(k, tau, delay, lam, form)
        return {"low": base.to_dict(), "high": base.to_dict(), "delta": {"ratio": 0.0}}
    lo = imc_pid(k, tau, delay * (1.0 - delta), lam, form)
    hi = imc_pid(k, tau, delay * (1.0 + delta), lam, form)
    return {"low": lo.to_dict(), "high": hi.to_dict(), "delta": {"ratio": delta}}


def sensitivity_text(sens: Dict[str, Dict[str, float]]) -> str:
    """把敏感度区间压成一行中文（界面与报告共用）。"""
    ratio = sens.get("delta", {}).get("ratio", 0.0)
    if ratio <= 0:
        return "无纯滞后：L 的 ±50% 无意义，参数区间不适用"
    low, high = sens["low"], sens["high"]
    return (f"延迟 ±{ratio * 100:.0f}%：Kp {low['kp']:.3g} → {high['kp']:.3g}；"
            f"Ti {low['ti']:.3g} s → {high['ti']:.3g} s；"
            f"Kd {low['kd']:.3g} → {high['kd']:.3g}")


# --------------------------------------------------------------------------- #
# 从辨识结果接入
# --------------------------------------------------------------------------- #


def model_from_ident(ident: Dict[str, object]) -> ModelSpec:
    """把 API/界面共用的 ``identify`` 块（或 ``IdentResult.to_dict``）转成 IMC 模型。

    * ``not_identifiable`` 直接抛 ``ValueError``——不给数字，避免"拿空参数算出一组
      看起来很专业的 Kp"；
    * SOPDT 降档时 τ 取 ``τ1 + τ2``，并把近似方式写进 notes；
    * 定性模型（``QUALITATIVE_MODEL``）同样走这条路径，status 传 low_confidence。
    """
    status = str(ident.get("status") or "")
    params = ident.get("params")
    if status not in CONFIDENCE_LABELS:
        raise ValueError(
            "辨识状态不可用，不给整定建议"
            f"（status={status or '缺失'}）。请先补一次开环阶跃再重新辨识。"
        )
    if not isinstance(params, dict):
        raise ValueError("辨识结果里没有模型参数，无法计算 IMC")

    gain = float(params.get("gain") or 0.0)
    tau1 = float(params.get("tau1_s") or 0.0)
    tau2 = float(params.get("tau2_s") or 0.0)
    delay = float(params.get("delay_s") or 0.0)
    kind = str(ident.get("kind") or "FOPDT").upper()
    notes: List[str] = []
    if kind.startswith("SOPDT"):
        tau = tau1 + tau2
        notes.append(
            f"SOPDT 降档为一阶等效：τ = τ1 + τ2 = {tau1:.4g} + {tau2:.4g} = {tau:.4g} s"
            "（IMC 公式只对 FOPDT 严格成立，这里按滞后时间相加近似）"
        )
    else:
        tau = tau1
    return ModelSpec(k=gain, tau=tau, delay=delay, kind=kind,
                     status=status, source=str(ident.get("source") or "辨识结果"),
                     notes=notes)


def advise(model: ModelSpec, level: str = DEFAULT_LEVEL,
           form: str = DEFAULT_FORM) -> Advice:
    """模型 + 档位 -> 带置信标注与敏感度区间的建议。"""
    lam = lam_for(model.tau, level)
    params = imc_pid(model.k, model.tau, model.delay, lam, form)
    sens = sensitivity(model.k, model.tau, model.delay, lam, form)
    confidence = CONFIDENCE_LABELS[model.status]
    usable = model.status == "ok"
    notes = list(model.notes)
    if not usable:
        notes.append("模型置信不足：参数只作方向性参考，别直接照抄下发")
    if form == "simc":
        notes.append("SIMC 形式不含微分（Td = 0），等价 PI；需要微分时切到 rivera 形式")
    return Advice(params=params, confidence=confidence, usable_for_tuning=usable,
                  model=model, sensitivity=sens, notes=notes)


def advise_from_ident(ident: Dict[str, object], level: str = DEFAULT_LEVEL,
                      form: str = DEFAULT_FORM) -> Advice:
    """一步到位：``identify`` 块 -> :class:`Advice`（状态不可辨识时抛 ValueError）。"""
    return advise(model_from_ident(ident), level=level, form=form)


def qualitative_model() -> ModelSpec:
    """真机定性模型（低置信），供"没有辨识结果时也能试一下"的入口。"""
    return ModelSpec(k=float(QUALITATIVE_MODEL["gain"]),
                     tau=float(QUALITATIVE_MODEL["tau1_s"]),
                     delay=float(QUALITATIVE_MODEL["delay_s"]),
                     kind=str(QUALITATIVE_MODEL["kind"]),
                     status=str(QUALITATIVE_MODEL["status"]),
                     source=str(QUALITATIVE_MODEL["source"]))


# --------------------------------------------------------------------------- #
# 闭环验证（模拟器对象上跑一遍，只为"看得见效果"，不参与判定）
# --------------------------------------------------------------------------- #


def simulate_closed_loop(k: float, tau: float, delay: float, kp: float, ki: float,
                         kd: float, *, sp_step: float = 10.0, dt_s: float = 0.05,
                         horizon_s: Optional[float] = None, ambient: float = 0.0,
                         band: float = 0.02) -> Dict[str, float]:
    """在 ``serialpid.sim.plant`` 的 FOPDT 等效对象上跑一次闭环阶跃。

    PID 实现照 ``mcu/Src/pid_calc.c`` 的位置式：``out = Kp·e + Ki·∫e + Kd·de/dt``，
    **条件积分抗饱和**（输出顶到 0..100 且本拍积分还在往同方向推时冻结积分），
    微分对误差（``d_on_pv = 0``）。刻意不照搬 ``sim/engine.py`` 的固定积分限幅
    ±50：那个上限是按默认 Ki=0.5 配的，IMC 的 Ki 常小一个数量级（示例对象
    Ki≈0.016），固定限幅会把积分贡献压到 0.8 个输出单位、稳态永远到不了设定值。
    固件本身没有固定限幅（见 pid_calc.c 的 ``i_clamp``），这里按固件走。

    返回指标：``overshoot_pct``（相对阶跃幅度）、``settling_s``（2% 带）、
    ``rise_s``（10%→90%）、``iae``、``ss_error``、``peak``、``final``。
    """
    from .sim.plant import Plant, PlantParams

    dt_s = float(dt_s)
    delay_steps = int(round(max(0.0, delay) / dt_s))
    plant = Plant(PlantParams(gain=k, tau1_s=tau, tau2_s=0.0, delay_steps=delay_steps,
                              ambient=ambient, noise_std=0.0), dt_s=dt_s)
    if horizon_s is None:
        horizon_s = max(600.0, 8.0 * tau + 10.0 * max(delay, 1.0))

    n = int(horizon_s / dt_s)
    sp = ambient + sp_step
    integ = 0.0
    last_err = sp - plant.pv
    out = 0.0
    pv0 = plant.pv

    peak = pv0
    t_cross10 = t_cross90 = None
    last_out_of_band = 0.0
    iae = 0.0
    for i in range(n):
        t = i * dt_s
        err = sp - plant.pv
        deriv = (err - last_err) / dt_s
        last_err = err
        integ_new = integ + err * dt_s
        out_raw = kp * err + ki * integ_new + kd * deriv
        # 条件积分：输出已顶到限幅且积分还在同方向推 -> 冻结（同 pid_calc.c 的 i_clamp）
        if (out_raw > 100.0 and err > 0.0) or (out_raw < 0.0 and err < 0.0):
            integ_new = integ
            out_raw = kp * err + ki * integ_new + kd * deriv
        integ = integ_new
        out = max(0.0, min(100.0, out_raw))
        pv = plant.step(out, dt_s)
        peak = max(peak, pv)
        iae += abs(err) * dt_s
        frac = (pv - pv0) / sp_step
        if t_cross10 is None and frac >= 0.10:
            t_cross10 = t
        if t_cross90 is None and frac >= 0.90:
            t_cross90 = t
        if abs(pv - sp) > band * abs(sp_step):
            last_out_of_band = t

    overshoot = max(0.0, (peak - sp) / abs(sp_step) * 100.0)
    rise = (t_cross90 - t_cross10) if (t_cross10 is not None and t_cross90 is not None) else float("nan")
    return {
        "overshoot_pct": round(overshoot, 3),
        "settling_s": round(last_out_of_band, 2),
        "rise_s": round(rise, 2) if rise == rise else float("nan"),
        "iae": round(iae, 2),
        "ss_error": round(plant.pv - sp, 4),
        "peak": round(peak, 4),
        "final": round(plant.pv, 4),
        "dt_s": dt_s,
        "horizon_s": horizon_s,
    }
