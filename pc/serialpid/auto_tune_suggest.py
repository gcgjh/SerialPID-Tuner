"""卡88（0.3.0 主线 B0）：辨识 → IMC 三档 → 建议报告的**只读编排**。

链路：一段数据（遥测窗口 / 阶跃段 CSV）→（可选）瞬态检测 → 辨识结果 →
IMC 三档建议（λ = 1/2/3 τ）→ 一页建议报告。

本模块刻意只做"编排"：

* 不引入新的辨识或整定算法——辨识走 :mod:`serialpid.ident`，IMC 走
  :mod:`serialpid.imc_tuning`，瞬态检测走 :mod:`serialpid.ident.transients`；
* 不碰串口、不写设备：报告里 ``writes_device`` / ``auto_apply`` 恒为 ``False``，
  下发仍只能由用户点界面按钮或显式调用写端点（卡47 的规范）；
* 低置信（``low_confidence``）与不可辨识（``not_identifiable``）不粉饰：
  前者给数但标"仅供参考"，后者**一个数字都不给**，只说明为什么。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .imc_tuning import (
    CONFIDENCE_LABELS,
    DEFAULT_FORM,
    DEFAULT_LEVEL,
    FORMS,
    LAMBDA_LEVELS,
    ModelSpec,
    advise,
    model_from_ident,
    sensitivity_text,
)
from .model_drift import now_iso

#: 报告里的档位顺序：快 / 中 / 慢（与 ``LAMBDA_LEVELS`` 插入顺序一致）
LEVEL_ORDER: tuple = tuple(LAMBDA_LEVELS)

#: 闭环试跑的设定值阶跃幅度（PV 单位）；只用于"看得见响应"，不参与判定
SIM_SP_STEP = 10.0

#: 建议报告里允许出现的档位名（防止调用方传 "fast" 之类别名）
ALLOWED_LEVELS = tuple(LAMBDA_LEVELS)


# --------------------------------------------------------------------------- #
# 生成
# --------------------------------------------------------------------------- #


def build_suggestion(
    ident: Optional[Dict[str, Any]],
    current: Optional[Dict[str, Any]] = None,
    *,
    level: str = DEFAULT_LEVEL,
    form: str = DEFAULT_FORM,
    transient: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """把一次辨识结果编排成建议报告（纯函数，不做任何 I/O）。

    ``ident``：``ApiBridge.identify()`` / ``GET /api/model`` 的 ``identify`` 块，
    或 ``tools/ident_demo.py`` 导出的同形字典；
    ``current``：当前生效参数 ``{kp, ki, kd, sp, source, age_s}``（可缺）；
    ``transient``：``summarize_transients()`` 的输出（可缺，缺就写"未执行"）。
    """
    if level not in LAMBDA_LEVELS:
        raise ValueError(f"未知档位 {level!r}；可用：{'/'.join(LEVEL_ORDER)}")
    if form not in FORMS:
        raise ValueError(f"未知形式 {form!r}；可用：{'/'.join(FORMS)}")

    report: Dict[str, Any] = {
        "ok": True,
        "available": False,
        "writes_device": False,
        "auto_apply": False,
        "generated_at": now_iso(),
        "level": level,
        "form": form,
        "level_order": list(LEVEL_ORDER),
        "identify": _ident_block(ident),
        "transient": transient,
        "current": _current_block(current),
        "suggestions": {},
        "comparison": None,
        "confidence": None,
        "model": None,
        "warnings": [],
        "notes": [],
        "reason": "",
        "hint": "",
    }

    if not ident:
        return _unavailable(report, "还没有辨识结果：先跑一次辨识（界面「立即辨识」"
                            "或 POST /api/model/identify），建议链没有输入")
    status = str(ident.get("status") or "")
    params = ident.get("params")
    if status == "not_identifiable":
        return _unavailable(
            report,
            str(ident.get("reason") or "数据不满足辨识前提"),
            reason_code="not_identifiable",
        )
    if status not in CONFIDENCE_LABELS or not isinstance(params, dict):
        return _unavailable(
            report,
            f"辨识结果不可用（status={status or '缺失'}）；建议链不给参数",
            reason_code="identify_unusable",
        )

    try:
        model = model_from_ident(ident)
    except (ValueError, KeyError, TypeError) as exc:
        return _unavailable(report, f"辨识结果转模型失败：{exc}",
                            reason_code="identify_unusable")

    label = CONFIDENCE_LABELS[model.status]
    usable = model.status == "ok"
    report["available"] = True
    report["model"] = model.as_dict()
    report["confidence"] = _confidence_block(ident, model)

    advice_by_level = {}
    for name in LEVEL_ORDER:
        advice = advise(model, level=name, form=form)
        advice_by_level[name] = advice

    threshold = 0.8 * abs(model.k) if model.k else 0.0
    for name, advice in advice_by_level.items():
        report["suggestions"][name] = _advice_block(advice, model, threshold)

    report["comparison"] = _comparison_block(current, advice_by_level, level)

    if usable:
        report["notes"] = list(advice_by_level[level].notes)
    else:
        report["warnings"].append(
            f"模型置信等级：{label}（R²={_fmt(report['confidence'].get('r2'), 4)}）——"
            "下面的数字只能看方向，别直接照抄下发"
        )
        report["notes"] = list(advice_by_level[level].notes)
        report["hint"] = (
            "先把辨识做成 —— 可用（status=ok）：加长阶跃窗口、减少闭环数据混入、"
            "或先做一次开环阶跃测试，再回来生成建议"
        )
    report["notes"].append(
        f"报告只是建议：auto_apply={report['auto_apply']}、"
        f"writes_device={report['writes_device']}；下发请用参数面板或 IMC 页签手动操作"
    )
    if transient is None:
        report["notes"].append("瞬态检测未执行（本次直接用辨识窗口），链路上不重复跑算法")
    return report


def _unavailable(report: Dict[str, Any], reason: str,
                 *, reason_code: str = "no_identify") -> Dict[str, Any]:
    report["available"] = False
    report["reason"] = reason
    report["reason_code"] = reason_code
    report["hint"] = "建议链需要一次可用的辨识结果；没有结果时不给任何参数"
    report["suggestions"] = {}
    report["comparison"] = None
    return report


def _confidence_block(ident: Dict[str, Any], model) -> Dict[str, Any]:
    """归一化置信字段：``IdentResult.to_dict()`` 把 r2/rmse/n/dt 放顶层，
    只有部分调用方（如旧测试 / API 包装）才给 ``confidence`` 子字典。

    报告不能因为来源形状不同就把真实拟合指标渲染成 ``—``；两处都认，
    子字典优先，缺的用顶层补。
    """
    raw = ident.get("confidence") if isinstance(ident.get("confidence"), dict) else {}

    def pick(key: str) -> Any:
        value = raw.get(key)
        return ident.get(key) if value is None else value

    r2 = _finite_or_none(pick("r2"))
    rmse = _finite_or_none(pick("rmse"))
    n = _finite_or_none(pick("n"))
    dt_s = _finite_or_none(pick("dt_s"))
    return {
        "status": model.status,
        "label": CONFIDENCE_LABELS[model.status],
        "usable_for_tuning": model.status == "ok",
        "r2": r2,
        "rmse": rmse,
        "n": None if n is None else int(n),
        "dt_s": dt_s,
        "smooth": ident.get("smooth") if ident.get("smooth") is not None else raw.get("smooth"),
    }


def _ident_block(ident: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """只留报告需要的字段：来源、时间、状态、参数、拟合优度、窗口与数据段。"""
    if not ident:
        return None
    params = ident.get("params") if isinstance(ident.get("params"), dict) else None
    segment = ident.get("segment") if isinstance(ident.get("segment"), dict) else {}
    source = ident.get("source") or segment.get("source")
    keep = {
        "source": source,
        "at": ident.get("at"),
        "status": ident.get("status"),
        "kind": ident.get("kind") or ident.get("family"),
        "params": params,
        "r2": (ident.get("confidence") or {}).get("r2"),
        "rmse": (ident.get("confidence") or {}).get("rmse"),
        "n": ident.get("n"),
        "dt_s": ident.get("dt_s"),
        "smooth": ident.get("smooth"),
        "window": ident.get("window"),
        "segment": ident.get("segment"),
        "reason": ident.get("reason"),
        "notes": list(ident.get("notes") or []),
    }
    if keep["r2"] is None:
        keep["r2"] = ident.get("r2")
    if keep["rmse"] is None:
        keep["rmse"] = ident.get("rmse")
    return keep


def _current_block(current: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(current, dict):
        return None
    values = {k: _num(current.get(k)) for k in ("kp", "ki", "kd", "sp")}
    if all(v is None for v in values.values()):
        return None
    return {
        **values,
        "source": current.get("source"),
        "age_s": current.get("age_s"),
    }


def _advice_block(advice, model: ModelSpec, threshold: float) -> Dict[str, Any]:
    p = advice.params
    block: Dict[str, Any] = {
        "level": None,
        "lam_s": p.lam,
        "form": p.form,
        "params": {"kp": p.kp, "ki": p.ki, "kd": p.kd, "ti": p.ti, "td": p.td},
        "confidence": advice.confidence,
        "usable_for_tuning": advice.usable_for_tuning,
        "sensitivity": advice.sensitivity,
        "sensitivity_text": sensitivity_text(advice.sensitivity),
        "notes": list(advice.notes),
    }
    # 闭环试跑：报告里给"看得见的响应"，不改判定口径
    try:
        from .imc_tuning import simulate_closed_loop

        horizon = max(600.0, 8.0 * model.tau + 10.0 * max(model.delay, 1.0))
        sim = simulate_closed_loop(model.k, model.tau, model.delay,
                                   p.kp, p.ki, p.kd, sp_step=SIM_SP_STEP,
                                   horizon_s=horizon)
        settling = _finite_or_none(sim.get("settling_s"))
        block["simulation"] = {
            "sp_step": SIM_SP_STEP,
            "horizon_s": round(horizon, 2),
            "overshoot_pct": sim.get("overshoot_pct"),
            "settling_s": settling,
            "settled": None if settling is None else settling < horizon * 0.99,
            "rise_s": _finite_or_none(sim.get("rise_s")),
            "ss_error": _finite_or_none(sim.get("ss_error")),
            "saturated": bool(
                abs(sim.get("ss_error") or 0.0) > max(threshold, 0.0)
                and threshold > 0.0
            ),
        }
    except Exception as exc:  # noqa: BLE001 - 试跑失败不该毁掉整份报告
        block["simulation"] = {"error": str(exc)[:120]}
    return block


def _comparison_block(
    current: Optional[Dict[str, Any]],
    advice_by_level: Dict[str, Any],
    default_level: str,
) -> Dict[str, Any]:
    cur = _current_block(current)
    if cur is None:
        return {"available": False, "reason": "当前生效参数未知（未连接 / 还没收到 ACK）"}
    rows = {}
    for name, advice in advice_by_level.items():
        p = advice.params
        rows[name] = {
            "kp": _diff(cur.get("kp"), p.kp),
            "ki": _diff(cur.get("ki"), p.ki),
            "kd": _diff(cur.get("kd"), p.kd),
            "verdict": _verdict(cur, p, name),
        }
    return {
        "available": True,
        "current": cur,
        "default_level": default_level,
        "default": rows.get(default_level),
        "levels": rows,
    }


def _diff(current: Optional[float], suggested: float) -> Dict[str, Any]:
    if current is None:
        return {"suggested": suggested, "current": None, "ratio": None, "delta": None}
    ratio = None
    if abs(float(current)) > 1e-12:
        ratio = suggested / float(current)
    return {
        "suggested": suggested,
        "current": float(current),
        "ratio": None if ratio is None else round(ratio, 3),
        "delta": round(suggested - float(current), 6),
    }


def _verdict(cur: Dict[str, Any], params, level: str) -> str:
    kp = cur.get("kp")
    if kp is None:
        return "当前 Kp 未知，无法给出倍数对比"
    if abs(float(kp)) <= 1e-12:
        return (f"{level}档建议 Kp={params.kp:.4g}，当前 Kp=0（比例作用关闭），"
                "只能从零起算，没有倍数可比")
    ratio = params.kp / float(kp)
    if ratio >= 2.0:
        return f"{level}档建议 Kp ≈ 当前 {ratio:.2f}×（明显更激进，先小步试）"
    if ratio <= 0.5:
        return f"{level}档建议 Kp ≈ 当前 {ratio:.2f}×（明显更保守）"
    return f"{level}档建议 Kp ≈ 当前 {ratio:.2f}×（同一量级）"


# --------------------------------------------------------------------------- #
# 瞬态检测（卡62）摘要：只报"看到几段、最大一段多大"，不重复跑辨识
# --------------------------------------------------------------------------- #


def summarize_transients(series, limit: int = 3) -> Dict[str, Any]:
    """把 :func:`serialpid.ident.detect_transients` 的结果压成报告用的小字典。"""
    from .ident import detect_transients

    found = list(detect_transients(series) or [])
    segments: List[Dict[str, Any]] = []
    for item in found[: max(1, int(limit))]:
        try:
            segments.append(item.describe())
        except Exception:  # noqa: BLE001 - 单段描述失败不毁掉整条链
            continue
    return {
        "count": len(found),
        "segments": segments,
        "note": ("瞬态检测（卡62）只做窗口切分与幅度统计；辨识仍按整段做，"
                 "扫描结果不参与拟合"),
    }


# --------------------------------------------------------------------------- #
# 渲染（GUI 报告区 / 终端）
# --------------------------------------------------------------------------- #


def render_text(report: Dict[str, Any]) -> str:
    """建议报告的人读版本（纯文本，供 QPlainTextEdit / 终端显示）。"""
    if not report.get("available"):
        lines = ["调参建议报告（只读）", "",
                 f"没有可用的建议：{report.get('reason') or '未知原因'}"]
        if report.get("hint"):
            lines.append(f"提示：{report['hint']}")
        lines += ["", "本报告不会下发任何参数。"]
        return "\n".join(lines) + "\n"

    model = report.get("model") or {}
    conf = report.get("confidence") or {}
    ident = report.get("identify") or {}

    body: List[str] = [
        f"- 模型族：{model.get('kind')}；K={_fmt(model.get('k'))} PV/OUT，"
        f"τ={_fmt(model.get('tau'))} s，L={_fmt(model.get('l'))} s",
        f"- 拟合：R²={_fmt(conf.get('r2'))}，RMSE={_fmt(conf.get('rmse'))}，"
        f"样本 {conf.get('n')} 拍（dt={_fmt(conf.get('dt_s'))} s）",
        f"- 置信：{conf.get('label')}",
        f"- 来源：{ident.get('source') or '未知'} / {ident.get('at') or '—'}",
    ]
    seg = ident.get("segment") or {}
    if seg:
        body.append(
            f"- 数据段：{seg.get('rows')} 拍 / {seg.get('duration_s')} s，"
            f"阶跃 t={seg.get('t_step_s')} s，Δu={seg.get('delta_u')}，"
            f"Δy={seg.get('delta_y')}"
        )
    tr = report.get("transient")
    body.append(f"- 瞬态检测：{tr.get('count')} 段" if isinstance(tr, dict)
                else "- 瞬态检测：未执行（本次直接用辨识窗口）")
    sections: List[tuple] = [("对象模型", body)]

    if report.get("warnings"):
        sections.append(("置信边界（先看这一节）",
                         [f"- {w}" for w in report["warnings"]]))

    suggestions: List[str] = []
    for name in report.get("level_order") or []:
        block = (report.get("suggestions") or {}).get(name)
        if not block:
            continue
        p = block["params"]
        suggestions.append(
            f"{name}档（λ={_fmt(block.get('lam_s'))} s，{block.get('form')}）"
        )
        suggestions.append(
            f"  Kp={_fmt(p.get('kp'))}  Ki={_fmt(p.get('ki'))}  "
            f"Kd={_fmt(p.get('kd'))}  Ti={_fmt(p.get('ti'))} s  "
            f"Td={_fmt(p.get('td'))} s"
        )
        if block.get("sensitivity_text"):
            suggestions.append(f"  {block['sensitivity_text']}")
        sim = block.get("simulation") or {}
        if "error" in sim:
            suggestions.append(f"  闭环试跑失败：{sim['error']}")
        elif sim:
            line = (
                f"  闭环试跑（SP 阶跃 +{_fmt(sim.get('sp_step'))}）："
                f"超调 {_fmt(sim.get('overshoot_pct'), 1)}%，"
                f"调节时间（2% 带）{_fmt(sim.get('settling_s'), 1)} s，"
                f"上升 {_fmt(sim.get('rise_s'), 1)} s，"
                f"稳态误差 {_fmt(sim.get('ss_error'))}"
            )
            if sim.get("settled") is False:
                line += (f"（仿真窗口 {_fmt(sim.get('horizon_s'), 1)} s 内"
                         "还没进 2% 带，说明这一档偏慢）")
            suggestions.append(line)
        suggestions.append("")
    if suggestions and suggestions[-1] == "":
        suggestions.pop()
    sections.append(("IMC 三档建议（同一模型，λ = 档位 × τ）", suggestions))

    comp = report.get("comparison") or {}
    compare: List[str] = []
    if not comp.get("available"):
        compare.append(f"- {comp.get('reason') or '当前参数未知'}")
    else:
        cur = comp.get("current") or {}
        compare.append(
            f"- 当前：Kp={_fmt(cur.get('kp'))}  Ki={_fmt(cur.get('ki'))}  "
            f"Kd={_fmt(cur.get('kd'))}  SP={_fmt(cur.get('sp'))}"
            f"（来源 {cur.get('source') or '—'}）"
        )
        for name in report.get("level_order") or []:
            row = (comp.get("levels") or {}).get(name)
            if row:
                compare.append(f"- {row.get('verdict')}")
                extras = []
                for key, label in (("ki", "Ki"), ("kd", "Kd")):
                    diff = row.get(key) or {}
                    ratio = diff.get("ratio")
                    if ratio is not None:
                        extras.append(f"{label} {ratio:.3g}×")
                if extras:
                    compare.append(f"  —— 相对当前：{'；'.join(extras)}")
    sections.append(("与当前参数对比", compare))

    tail: List[str] = [f"- {note}" for note in (report.get("notes") or [])]
    if report.get("hint"):
        tail.append(f"- {report['hint']}")
    tail.append("")
    tail.append("结论仅作建议：下发必须由你手动点按钮（参数面板 / IMC 页签）"
                "或显式写端点；本链路不会自动改设备。")
    sections.append(("边界与下一步", tail))

    lines: List[str] = ["调参建议报告（只读）", ""]
    numerals = "一二三四五六七八"
    for index, (title, content) in enumerate(sections):
        numeral = numerals[index] if index < len(numerals) else str(index + 1)
        lines += [f"{numeral}、{title}", ""] + list(content) + [""]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _finite_or_none(value: Any) -> Optional[float]:
    v = _num(value)
    if v is None or v != v or v in (float("inf"), float("-inf")):
        return None
    return v


def _fmt(value: Any, digits: int = 4) -> str:
    """短数字：默认 4 位有效、不用科学计数法（"2e+02 s" 这种没人看得懂）。"""
    v = _num(value)
    if v is None or v != v or v in (float("inf"), float("-inf")):
        return "—"
    magnitude = abs(v)
    if magnitude != 0.0 and (magnitude < 1e-3 or magnitude >= 1e5):
        return f"{v:.{digits}g}"
    text = f"{v:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
