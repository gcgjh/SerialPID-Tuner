#!/usr/bin/env python3
"""B-13：四段 |err| / OUT 斜率与积分饱和判据。

输入可以是对外遥测 CSV（SP/PV/OUT/err，历史文件），也可以是 soak 运行期间
`tools/b13_telemetry_sampler.py` 采到的旁路 CSV，或
`tools/b13_saturation_probe.py` 生成的仿真 CSV。脚本只读 CSV，不启动界面、
不改产品代码，便于事后复查原始证据。

判据（写死在 `evaluate()`，不在报告里另抄一份）:
* 执行器饱和：最后两段 OUT 有 >= 90% 的样本处在满量程上沿（或下沿）；
* 误差不再下降：末段平均 |err| 不低于倒数第二段的 90%（即末段没有 >=10%
  的改善）；
* 积分限幅：若 CSV 有 `integral` 列，末段至少 90% 的样本在 ±INTEGRAL_LIMIT
  上，且同样满足"误差不再下降"。

原 B-13 的"OUT 长期触顶 100 且 |err| 不降"由 `actuator_saturation` 覆盖；
`integral_clamp` 是这次仿真补出来的盲区（执行器已退饱和、但积分限幅先卡死，
误差停在非零值）。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

INTEGRAL_LIMIT = 50.0
TOP_EPS = 0.01
BOTTOM_EPS = 0.01
SATURATION_FRACTION = 0.90
NEAR_TOP_FRACTION = 0.90
ERR_STALL_RATIO = 0.90
INTEGRAL_PIN_FRACTION = 0.90


def _number(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _key(row: Dict[str, str], *names: str) -> Optional[str]:
    lowered = {str(k).strip().lower(): k for k in row}
    for name in names:
        if name in lowered:
            return lowered[name]
    return None


def read_samples(path: str) -> Tuple[List[Dict[str, float]], Dict[str, int]]:
    """读 CSV，返回统一字段的样本与过滤计数。

    支持历史遥测（``t_ms,SP,PV,OUT,err``）、soak 旁路（``t_s,...,sp,pv,out``）
    与仿真探针（``...,integral``）。缺 ``err`` 时用 ``SP-PV`` 计算；缺时间列
    时用样本序号作为秒（只影响斜率单位，不改变四段均值）。
    """
    rows: List[Dict[str, float]] = []
    total = skipped = disconnected = 0
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        t_key = _key(reader.fieldnames or [], "t_s", "t_ms", "time_s", "time_ms")
        sp_key = _key(reader.fieldnames or [], "sp", "setpoint")
        pv_key = _key(reader.fieldnames or [], "pv", "process")
        out_key = _key(reader.fieldnames or [], "out", "output", "u")
        err_key = _key(reader.fieldnames or [], "err", "error")
        integral_key = _key(reader.fieldnames or [], "integral", "i")
        connected_key = _key(reader.fieldnames or [], "connected")
        if not (sp_key and pv_key and out_key):
            raise ValueError(f"{path}: 缺少 SP/PV/OUT 列")
        for index, row in enumerate(reader):
            total += 1
            connected = _number(row.get(connected_key)) if connected_key else None
            if connected is not None and connected < 0.5:
                disconnected += 1
                continue
            t = _number(row.get(t_key)) if t_key else float(index)
            if t is not None and t_key and "ms" in t_key.lower():
                t /= 1000.0
            sp = _number(row.get(sp_key))
            pv = _number(row.get(pv_key))
            out = _number(row.get(out_key))
            err = _number(row.get(err_key)) if err_key else None
            if err is None and sp is not None and pv is not None:
                err = sp - pv
            integral = _number(row.get(integral_key)) if integral_key else None
            if None in (sp, pv, out, err):
                skipped += 1
                continue
            rows.append({
                "t_s": float(index if t is None else t),
                "sp": sp,
                "pv": pv,
                "out": out,
                "err": err,
                "integral": integral if integral is not None else float("nan"),
            })
    counts = {"total": total, "used": len(rows), "skipped": skipped,
              "disconnected": disconnected}
    return rows, counts


def _slope(times: Sequence[float], values: Sequence[float]) -> float:
    """最小二乘斜率；样本不足或全部同刻返回 0。"""
    if len(times) < 2:
        return 0.0
    mean_t = statistics.fmean(times)
    mean_v = statistics.fmean(values)
    denom = sum((t - mean_t) ** 2 for t in times)
    if denom <= 1e-12:
        return 0.0
    return sum((t - mean_t) * (v - mean_v) for t, v in zip(times, values)) / denom


def segment_stats(rows: Sequence[Dict[str, float]], segments: int = 4,
                  out_max: float = 100.0, out_min: float = 0.0) -> List[Dict[str, float]]:
    """把样本按数量四等分，逐段算 B-13 指标。"""
    if not rows:
        return []
    count = len(rows)
    result: List[Dict[str, float]] = []
    for part in range(segments):
        start = part * count // segments
        end = (part + 1) * count // segments if part < segments - 1 else count
        chunk = rows[start:end]
        if not chunk:
            continue
        times = [r["t_s"] for r in chunk]
        outs = [r["out"] for r in chunk]
        errs = [r["err"] for r in chunk]
        integrals = [r.get("integral", float("nan")) for r in chunk]
        top = sum(1 for o in outs if abs(o - out_max) <= TOP_EPS) / len(outs)
        bottom = sum(1 for o in outs if abs(o - out_min) <= BOTTOM_EPS) / len(outs)
        finite_i = [i for i in integrals if math.isfinite(i)]
        pinned = (sum(1 for i in finite_i if abs(abs(i) - INTEGRAL_LIMIT) <= TOP_EPS)
                  / len(finite_i)) if finite_i else None
        result.append({
            "n": float(len(chunk)),
            "t_start": times[0],
            "t_end": times[-1],
            "mean_abs_err": statistics.fmean(abs(e) for e in errs),
            "mean_err": statistics.fmean(errs),
            "mean_out": statistics.fmean(outs),
            "out_first": outs[0],
            "out_last": outs[-1],
            "max_out": max(outs),
            "min_out": min(outs),
            "out_slope_per_s": _slope(times, outs),
            "top_fraction": top,
            "bottom_fraction": bottom,
            "integral_pinned_fraction": pinned,
        })
    return result


def evaluate(segments: Sequence[Dict[str, float]],
             out_max: float = 100.0) -> Dict[str, Any]:
    """按模块 docstring 的判据给出结论；只依赖 `segment_stats` 的字段。"""
    if len(segments) < 4:
        return {"verdict": "insufficient_data", "reason": "需要至少四段",
                "actuator_saturation": False, "integral_clamp": False}
    last_two = segments[-2:]
    last = segments[-1]
    prev_err = segments[-2]["mean_abs_err"]
    err_stall = last["mean_abs_err"] >= prev_err * ERR_STALL_RATIO
    last_top = statistics.fmean(s["top_fraction"] for s in last_two)
    last_bottom = statistics.fmean(s["bottom_fraction"] for s in last_two)
    upper = last_top >= SATURATION_FRACTION
    lower = last_bottom >= SATURATION_FRACTION
    actuator = bool(upper or lower)
    pinned = last["integral_pinned_fraction"]
    integral_clamp = bool(pinned is not None and pinned >= INTEGRAL_PIN_FRACTION
                          and err_stall)
    near_top = last["mean_out"] >= NEAR_TOP_FRACTION * out_max
    if actuator and err_stall:
        verdict = "actuator_saturation"
        reason = "末两段 OUT 长期满量程，且末段 |err| 未再下降"
    elif integral_clamp:
        verdict = "integral_clamp"
        reason = "末段积分持续在 ±INTEGRAL_LIMIT，且 |err| 未再下降"
    elif near_top and err_stall:
        verdict = "near_top_stall"
        reason = "末段 OUT 高位平台（>=90% 满量程），且 |err| 未再下降；无积分列，待复核"
    else:
        verdict = "clear"
        reason = "末段 |err| 仍有改善，或 OUT 未长期满量程"
    return {
        "verdict": verdict,
        "reason": reason,
        "err_stall": err_stall,
        "last_half_top_fraction": last_top,
        "last_half_bottom_fraction": last_bottom,
        "actuator_saturation": actuator,
        "integral_pinned_fraction": pinned,
        "integral_clamp": integral_clamp,
        "near_top": near_top,
    }


def render_markdown(path: str, rows: Sequence[Dict[str, float]], counts: Dict[str, int],
                    segments: Sequence[Dict[str, float]], verdict: Dict[str, Any],
                    label: str = "", out_max: float = 100.0, out_min: float = 0.0) -> str:
    title = f"# B-13 四段判据 · {label}" if label else "# B-13 四段判据"
    lines = [title, "", f"- 来源：`{path}`", f"- 样本：{counts['used']} 用 / "
             f"{counts['total']} 总；跳过 {counts['skipped']}；断线剔除 {counts['disconnected']}"]
    if rows:
        lines.append(f"- 时间：{rows[0]['t_s']:.3f} s → {rows[-1]['t_s']:.3f} s")
    lines += ["", "## 四段", "",
              "| 段 | 样本 | mean\\|err\\| | mean err | OUT 段首 | OUT 段末 | OUT 均值 | OUT 斜率 (/s) | 顶到上沿 | 顶到下沿 | 积分限幅 |",
              "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for index, seg in enumerate(segments, 1):
        pinned = seg["integral_pinned_fraction"]
        pinned_text = "—" if pinned is None else f"{pinned:.1%}"
        lines.append(
            f"| {index} | {int(seg['n'])} | {seg['mean_abs_err']:.4g} | "
            f"{seg['mean_err']:+.4g} | {seg['out_first']:.4g} | "
            f"{seg['out_last']:.4g} | {seg['mean_out']:.4g} | "
            f"{seg['out_slope_per_s']:+.4g} | {seg['top_fraction']:.1%} | "
            f"{seg['bottom_fraction']:.1%} | {pinned_text} |"
        )
    lines += ["", "## 判据", "", f"- 结论：**{verdict['verdict']}** — {verdict['reason']}",
              f"- 末段 |err| 不再下降：{verdict['err_stall']}",
              f"- 末两段上沿占比（均值）：{verdict['last_half_top_fraction']:.1%}",
              f"- 末两段下沿占比（均值）：{verdict['last_half_bottom_fraction']:.1%}",
              f"- 执行器饱和（上/下沿）：{verdict['actuator_saturation']}",
              f"- 积分限幅：{verdict['integral_clamp']}"]
    if verdict["integral_pinned_fraction"] is not None:
        lines.append(f"- 末段积分限幅占比：{verdict['integral_pinned_fraction']:.1%}")
    lines += ["", "> OUT 斜率用段内最小二乘（单位：OUT/s）；满量程上沿按 "
              f"{out_max:g}，下沿按 {out_min:g}，容差 {TOP_EPS:g}。"]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", required=True, help="待分析 CSV")
    parser.add_argument("--label", default="")
    parser.add_argument("--out", default="", help="Markdown 输出；省略打印到 stdout")
    parser.add_argument("--json", default="", help="可选 JSON 输出")
    parser.add_argument("--out-max", type=float, default=100.0)
    parser.add_argument("--out-min", type=float, default=0.0)
    args = parser.parse_args()

    rows, counts = read_samples(args.csv)
    segs = segment_stats(rows, out_max=args.out_max, out_min=args.out_min)
    verdict = evaluate(segs, out_max=args.out_max)
    text = render_markdown(args.csv, rows, counts, segs, verdict, args.label,
                           args.out_max, args.out_min)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        print(text)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"source": args.csv, "counts": counts, "segments": segs,
                       "verdict": verdict}, fh, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
