# -*- coding: utf-8 -*-
"""瞬态自动辨识演示（卡 62）：读任意真机 CSV → 找瞬态 → 截窗 → 辨识 → Markdown。

用法（仓库根目录）::

    python tools/ident_demo.py docs/telemetry/2026-11-07/Ki015_878s.csv
    python tools/ident_demo.py <csv> --out docs/ident-transients.md --json

退出码：0 = 至少一次瞬态给出了可用/低置信模型；2 = 没有瞬态或全部不可辨识；
3 = 数据/参数错误。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PC_DIR = os.path.join(_REPO_ROOT, "pc")
if _PC_DIR not in sys.path:
    sys.path.insert(0, _PC_DIR)

from serialpid.ident import (  # noqa: E402
    IdentConfig,
    IdentDataError,
    TransientConfig,
    analyze_transients,
    identify_series,
    load_csv,
    to_uniform,
)
from serialpid.ident.report import markdown  # noqa: E402

LIMITATION = ("闭环辨识（PID 在环）：给出的是等效闭环模型，供趋势参考；"
              "精确开环辨识以专门阶跃测试为准。")


def build_report(csv_path: str, analyses, *, no_transient=None) -> str:
    """生成一份可读的 Markdown；无瞬态时把整段闭环结论也写进去。"""
    stem = os.path.splitext(os.path.basename(csv_path))[0]
    lines = [f"# 瞬态自动辨识报告 · {stem}", "",
             f"- 数据：`{csv_path}`"]
    if "bringup_telemetry" in os.path.basename(csv_path):
        lines.append("- 数据属性：**TCP 离线模拟器 telemetry（非真机）**")
    lines += [f"- 检测口径：SP 瞬态优先；没有 SP 才退回 OUT；多瞬态逐个截窗、互不混拟合。",
              f"- **限制**：{LIMITATION}", ""]
    if analyses:
        lines += [f"共检出 **{len(analyses)}** 次瞬态。", "",
                  "| # | 时刻 (s) | 方向 | ΔSP/ΔOUT | 窗口 (s) | 状态 | K (PV/OUT) | τ_eff (s) | R² |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for i, a in enumerate(analyses, start=1):
            d = a.transient.describe()
            seg = a.segment.describe()
            p = a.result.params or {}
            status = a.result.status
            k = "—" if p.get("gain") is None else f"{p['gain']:.4g}"
            tau = ("—" if a.result.fit is None
                   else f"{a.result.fit.tau_eff_s:.1f}")
            r2 = "—" if a.result.r2 is None else f"{a.result.r2:.4f}"
            lines.append(
                f"| {i} | {d['t_s']:.1f} | {d['direction']} | {d['delta']:+.3f} | "
                f"{seg.get('t_step_s', 0):.1f}–{seg.get('response_end_s', 0):.1f} | "
                f"{status} | {k} | {tau} | {r2} |"
            )
        lines.append("")
        for i, a in enumerate(analyses, start=1):
            lines += [f"## 瞬态 {i} · t={a.transient.t_s:.1f} s", ""]
            lines += [f"- 检测：{a.transient.signal.upper()} "
                      f"{a.transient.level_before:.3f} → {a.transient.level_after:.3f} "
                      f"（Δ={a.transient.delta:+.3f}，阈值 {a.transient.threshold:.3f}）"]
            lines += [f"- 窗口：{a.segment.describe()['rows']} 拍 / "
                      f"{a.segment.describe()['duration_s']:.1f} s；"
                      f"阶跃前基线结束于 {a.segment.baseline_end_s} s，"
                      f"响应结束于 {a.segment.response_end_s} s"]
            if a.segment.truncated:
                lines += ["- **截断**：响应在数据末尾被截断，本次不判参数。"]
            lines += ["", markdown(a.result, f"瞬态 {i} 辨识结果").replace("# ", "## ", 1)]
    else:
        lines += ["## 结果", "", "**未检测到 SP/OUT 瞬态。**", "",
                  "日常恒 SP 闭环数据没有外部激励，不能按瞬态给出对象参数；下面只是"
                  "整段闭环的定性参考（`low_confidence` 仅看趋势，`not_identifiable` 不给数字）。", ""]
        if no_transient is not None:
            lines += [f"- 整段闭环结论：{no_transient.summary()}", ""]
            lines += [markdown(no_transient, "整段闭环数据（无瞬态）")
                      .replace("# ", "## ", 1)]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python tools/ident_demo.py",
                                description="自动检测遥测 CSV 里的 SP/OUT 瞬态并辨识")
    p.add_argument("csv", help="遥测 CSV（t_ms,SP,PV,OUT,err）")
    p.add_argument("--out", default="", help="Markdown 报告输出路径")
    p.add_argument("--json", action="store_true", help="把结构化结果 JSON 打到标准输出")
    p.add_argument("--signal", default="auto", choices=("auto", "sp", "out"))
    p.add_argument("--min-step", type=float, default=0.5)
    p.add_argument("--smooth", type=int, default=5)
    p.add_argument("--model", default="auto", choices=("auto", "fopdt", "sopdt"))
    p.add_argument("--baseline-s", type=float, default=10.0)
    p.add_argument("--max-response-s", type=float, default=600.0)
    p.add_argument("--min-response-s", type=float, default=5.0)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    tcfg = TransientConfig(
        signal=args.signal, min_step=args.min_step,
        baseline_s=args.baseline_s, max_response_s=args.max_response_s,
        min_response_s=args.min_response_s,
    )
    icfg = IdentConfig(model=args.model, smooth=args.smooth,
                       min_step=args.min_step, allow_closed_loop=True)
    try:
        series = load_csv(args.csv)
        analyses = analyze_transients(series, tcfg, icfg)
        no_transient = None
        if not analyses:
            no_transient = identify_series(to_uniform(series), icfg)
    except IdentDataError as exc:
        print(f"[data] {exc}", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"[config] {exc}", file=sys.stderr)
        return 3

    report = build_report(args.csv, analyses, no_transient=no_transient)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(report)
        print(f"[report] {args.out}")
        print(f"[summary] 检出 {len(analyses)} 次瞬态"
              + ("" if analyses else "；整段闭环按无瞬态处理"))
    else:
        print(report)

    if args.json:
        payload = [a.describe() for a in analyses]
        if no_transient is not None:
            payload = [{"transient": None,
                        "result": no_transient.to_dict()}]
        print(json.dumps(payload, ensure_ascii=False, indent=2))

    ok = any(a.result.status != "not_identifiable" for a in analyses)
    if no_transient is not None:
        ok = no_transient.status != "not_identifiable"
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
