"""card68 验收：IMC / λ 模型基整定的公式、置信传递与模拟器效果。

覆盖：
    * 两套公式的**文献算例**（SIMC / Rivera 各一个手算对照）；
    * λ 三档（快 1×τ / 中 2×τ / 慢 3×τ）与 Ti = min(τ, 4 × (λ + L)) 的切换；
    * 延迟 ±50% 的敏感度区间（不许给假精确的单值）；
    * 辨识置信等级传递：ok → 可用，low_confidence → 仅供参考，
      not_identifiable → 拒绝给数字；
    * SOPDT 降档成一阶等效时，近似方式必须写在 notes 里；
    * 在模拟器对象上实测：IMC 比 Z-N 开环温和、λ 越小越快；
    * 界面 / 算法模块 / 用户手册三处公式写法一致。
"""

from __future__ import annotations

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from serialpid import imc_tuning as imc  # noqa: E402

DOCS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docs")


# --------------------------------------------------------------------------- #
# 1. 文献算例（手算对照）
# --------------------------------------------------------------------------- #


def test_simc_matches_literature_case() -> None:
    """SIMC（Skogestad 2003）：K=1、τ=10 s、L=1 s、λ=2 s。

    Kp = τ / (K × (λ + L)) = 10 / 3 = 3.3333
    Ti = min(τ, 4 × (λ + L)) = min(10, 12) = 10 s
    Td = 0，Ki = Kp / Ti = 0.33333，Kd = 0
    """
    p = imc.imc_pid(1.0, 10.0, 1.0, 2.0, "simc")
    assert math.isclose(p.kp, 10.0 / 3.0, rel_tol=1e-9)
    assert math.isclose(p.ti, 10.0, rel_tol=1e-9)
    assert p.td == 0.0
    assert math.isclose(p.ki, (10.0 / 3.0) / 10.0, rel_tol=1e-9)
    assert p.kd == 0.0


def test_rivera_matches_literature_case() -> None:
    """IMC-PID（Rivera 等 1986）：同一对象与 λ。

    Kp = (τ + L / 2) / (K × (λ + L / 2)) = 10.5 / 2.5 = 4.2
    Ti = τ + L / 2 = 10.5 s
    Td = τ × L / (2 × τ + L) = 10 / 21 ≈ 0.47619 s
    Ki = Kp / Ti = 0.4，Kd = Kp × Td = 2.0
    """
    p = imc.imc_pid(1.0, 10.0, 1.0, 2.0, "rivera")
    assert math.isclose(p.kp, 4.2, rel_tol=1e-9)
    assert math.isclose(p.ti, 10.5, rel_tol=1e-9)
    assert math.isclose(p.td, 10.0 / 21.0, rel_tol=1e-9)
    assert math.isclose(p.ki, 0.4, rel_tol=1e-9)
    assert math.isclose(p.kd, 2.0, rel_tol=1e-9)


def test_ti_switches_to_four_lambda_plus_l() -> None:
    """Ti = min(τ, 4 × (λ + L))：大滞后对象上 Ti 由 λ + L 决定，不是恒等于 τ。"""
    # τ=1、λ=0.2、L=0 → 4 × (λ + L) = 0.8 < τ，Ti 取 0.8
    p = imc.imc_pid(1.0, 1.0, 0.0, 0.2, "simc")
    assert math.isclose(p.ti, 0.8, rel_tol=1e-9)
    # 同一对象 λ=1.0 → 4 × 1.0 = 4 > τ，Ti 退回 τ
    q = imc.imc_pid(1.0, 1.0, 0.0, 1.0, "simc")
    assert math.isclose(q.ti, 1.0, rel_tol=1e-9)


# --------------------------------------------------------------------------- #
# 2. λ 三档
# --------------------------------------------------------------------------- #


def test_lambda_levels_are_one_two_three_tau() -> None:
    assert imc.LAMBDA_LEVELS == {"快": 1.0, "中": 2.0, "慢": 3.0}
    assert imc.DEFAULT_LEVEL == "中"
    tau = 142.0
    for level, ratio in imc.LAMBDA_LEVELS.items():
        assert math.isclose(imc.lam_for(tau, level), ratio * tau, rel_tol=1e-9)
    assert imc.lam_for(tau) == 2.0 * tau, "默认档位必须是 τ 的 2 倍"
    # 三档的 Kp 依次变小（λ 越大越保守）
    kps = [imc.imc_pid(0.193, tau, 45.0, imc.lam_for(tau, lv)).kp for lv in ("快", "中", "慢")]
    assert kps[0] > kps[1] > kps[2]


def test_invalid_inputs_are_rejected() -> None:
    for args, kwargs in (
        ((1.0, 0.0, 1.0, 1.0), {}),          # τ = 0
        ((0.0, 1.0, 1.0, 1.0), {}),          # K = 0
        ((1.0, 1.0, -1.0, 1.0), {}),         # L < 0
        ((1.0, 1.0, 1.0, 0.0), {}),          # λ = 0
        ((1.0, 1.0, 1.0, 1.0), {"form": "zzz"}),
    ):
        try:
            imc.imc_pid(*args, **kwargs)
        except ValueError:
            continue
        raise AssertionError(f"非法输入 {args} {kwargs} 未被拒绝")
    try:
        imc.lam_for(10.0, "超快")
    except ValueError:
        pass
    else:
        raise AssertionError("未知档位未被拒绝")


# --------------------------------------------------------------------------- #
# 3. 敏感度区间
# --------------------------------------------------------------------------- #


def test_sensitivity_gives_interval_not_fake_precision() -> None:
    k, tau, delay, lam = 0.193, 142.0, 45.0, 284.0
    base = imc.imc_pid(k, tau, delay, lam)
    sens = imc.sensitivity(k, tau, delay, lam)
    assert sens["delta"]["ratio"] == 0.5
    # L 变小 -> 分母 (λ + L) 变小 -> Kp 变大；反之变小
    assert sens["low"]["kp"] > base.kp > sens["high"]["kp"]
    # 区间确实夹住基准值，且写成一句话
    text = imc.sensitivity_text(sens)
    assert "±50%" in text and "Kp" in text and "Ti" in text
    # 无纯滞后时明确说"不适用"，不硬造区间
    flat = imc.sensitivity(k, tau, 0.0, lam)
    assert "不适用" in imc.sensitivity_text(flat)


# --------------------------------------------------------------------------- #
# 4. 置信等级传递
# --------------------------------------------------------------------------- #

_MODEL = {"gain": 0.193, "tau1_s": 142.0, "tau2_s": 0.0, "delay_s": 45.0}


def _ident(status: str, **kw) -> dict:
    block = {"status": status, "kind": kw.pop("kind", "FOPDT"), "params": dict(_MODEL), **kw}
    return block


def test_confidence_ok_is_usable() -> None:
    ad = imc.advise_from_ident(_ident("ok"))
    assert ad.confidence == "可用"
    assert ad.usable_for_tuning is True
    assert ad.params.kp > 0


def test_confidence_low_is_reference_only() -> None:
    ad = imc.advise_from_ident(_ident("low_confidence"))
    assert ad.confidence == "仅供参考（基于低置信模型）"
    assert ad.usable_for_tuning is False
    assert any("别直接照抄下发" in n for n in ad.notes)


def test_not_identifiable_refuses_to_give_numbers() -> None:
    for status in ("not_identifiable", "", "whatever"):
        try:
            imc.advise_from_ident({"status": status, "kind": "FOPDT", "params": None})
        except ValueError as exc:
            assert "不给整定建议" in str(exc)
        else:
            raise AssertionError(f"status={status!r} 竟然给出了参数")


def test_sopdt_dowgrade_is_stated() -> None:
    block = {"status": "ok", "kind": "SOPDT",
             "params": {"gain": 1.0, "tau1_s": 142.0, "tau2_s": 44.0, "delay_s": 45.0}}
    ad = imc.advise_from_ident(block)
    assert math.isclose(ad.model.tau, 186.0)
    assert any("SOPDT 降档" in n and "τ1 + τ2" in n for n in ad.notes)
    # 等效 τ 进公式：Kp = 186 / (1 × (λ + 45))，λ = 2 × 186 = 372
    assert math.isclose(ad.params.kp, 186.0 / (372.0 + 45.0), rel_tol=1e-9)


def test_qualitative_model_is_explicitly_low_confidence() -> None:
    m = imc.qualitative_model()
    assert m.k == 0.193 and m.tau == 142.0 and m.delay == 45.0
    assert m.status == "low_confidence"
    ad = imc.advise(m)
    assert ad.confidence == "仅供参考（基于低置信模型）"
    assert ad.usable_for_tuning is False


# --------------------------------------------------------------------------- #
# 5. 模拟器实测（看得见的效果）
# --------------------------------------------------------------------------- #


def test_imc_is_gentler_than_zn_on_simulator() -> None:
    """同一对象（K=1 / τ=10 s / L=1 s）：Z-N 开环 PID 激进，IMC(中) 无超调。"""
    from serialpid.zn_tuning import zn_open_loop

    k, tau, delay, step = 1.0, 10.0, 1.0, 10.0
    ad = imc.advise(imc.ModelSpec(k=k, tau=tau, delay=delay), "中")
    imc_metrics = imc.simulate_closed_loop(k, tau, delay, ad.params.kp, ad.params.ki,
                                           ad.params.kd, sp_step=step)
    zn = zn_open_loop(k, delay, tau)["PID"]
    zn_metrics = imc.simulate_closed_loop(k, tau, delay, zn.kp, zn.ki, zn.kd, sp_step=step)

    assert imc_metrics["overshoot_pct"] < 5.0, imc_metrics
    assert zn_metrics["overshoot_pct"] > imc_metrics["overshoot_pct"] + 10.0, zn_metrics
    # 两者都收敛到设定值（稳态误差按 PV 单位判定）
    assert abs(imc_metrics["ss_error"]) < 0.2, imc_metrics
    assert abs(zn_metrics["ss_error"]) < 0.2, zn_metrics


def test_faster_lambda_settles_sooner() -> None:
    k, tau, delay, step = 1.0, 10.0, 1.0, 10.0
    model = imc.ModelSpec(k=k, tau=tau, delay=delay)
    metrics = {}
    for level in ("快", "慢"):
        p = imc.advise(model, level).params
        metrics[level] = imc.simulate_closed_loop(k, tau, delay, p.kp, p.ki, p.kd,
                                                  sp_step=step)
    assert metrics["快"]["settling_s"] < metrics["慢"]["settling_s"], metrics
    # IMC 本身基本无超调，两档都不该出现大超调
    assert metrics["快"]["overshoot_pct"] < 5.0 and metrics["慢"]["overshoot_pct"] < 5.0


# --------------------------------------------------------------------------- #
# 6. 三处口径一致（界面 / 算法模块 / 用户手册）
# --------------------------------------------------------------------------- #


def _read_doc(name: str) -> str:
    with open(os.path.join(DOCS, name), encoding="utf-8") as handle:
        return handle.read()


def test_formula_text_agrees_in_three_places() -> None:
    from serialpid.gui.zn_panel import IMC_FORMULAS, formula_lines

    guide = _read_doc("user_guide.md")
    module_doc = imc.__doc__ or ""
    panel_text = "\n".join(formula_lines(IMC_FORMULAS, "", ""))

    for label, text in (("用户手册", guide), ("算法模块注释", module_doc), ("界面", panel_text)):
        assert "÷" not in text, f"{label}出现除号"
        for literal in imc.FORMULA_LINES["simc"] + imc.FORMULA_LINES["rivera"]:
            assert literal in text, f"{label}缺少或写法不一致：{literal}"


def test_report_numbers_match_a_fresh_run() -> None:
    """IMC_TUNING.md 里的实测数字必须和现在跑出来的一致（文档不许漂）。"""
    doc = _read_doc("IMC_TUNING.md")
    ad = imc.advise(imc.qualitative_model(), "中")
    metrics = imc.simulate_closed_loop(0.193, 142.0, 45.0, ad.params.kp, ad.params.ki,
                                       ad.params.kd, sp_step=10.0)
    assert f"{ad.params.kp:.4f}" in doc, "IMC 中档 Kp 与文档不一致"
    assert f"{metrics['settling_s']:g}" in doc, "IMC 中档调节时间与文档不一致"
    assert "tools/imc_tuning_demo.py" in doc, "文档没写复现命令"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
