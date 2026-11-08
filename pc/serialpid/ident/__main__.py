"""命令行入口：``python -m serialpid.ident <csv> [选项]``。

退出码：0 = 辨识成功（含低置信）；2 = 不可辨识；3 = 数据/参数错误。
"""

from __future__ import annotations

import argparse
import os
import sys

from .data import IdentDataError, load_csv
from .fit import IdentConfig, identify_series
from .report import export_all, markdown


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m serialpid.ident",
                                description="从 (t, OUT, PV) 遥测序列辨识 FOPDT / SOPDT 模型")
    p.add_argument("csv", help="遥测 CSV（t_ms,SP,PV,OUT,err）")
    p.add_argument("--model", default="auto", choices=("auto", "fopdt", "sopdt"))
    p.add_argument("--smooth", type=int, default=5, help="平滑窗口（拍），<=2 不平滑")
    p.add_argument("--min-step", type=float, default=0.5, help="阶跃最小幅度")
    p.add_argument("--step-signal", default="auto", choices=("auto", "sp", "out"))
    p.add_argument("--max-delay-steps", type=int, default=200)
    p.add_argument("--no-closed-loop", action="store_true",
                   help="没有阶跃就不辨识（不给闭环实验性结果）")
    p.add_argument("--out", default="", help="导出目录（JSON/Markdown/残差 CSV）")
    p.add_argument("--json", action="store_true", help="把结果 JSON 打到标准输出")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    cfg = IdentConfig(model=args.model, smooth=args.smooth, min_step=args.min_step,
                      step_signal=args.step_signal,
                      max_delay_steps=args.max_delay_steps,
                      allow_closed_loop=not args.no_closed_loop)
    try:
        series = load_csv(args.csv)
        result = identify_series(series, cfg)
    except IdentDataError as exc:
        print(f"[data] {exc}", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"[config] {exc}", file=sys.stderr)
        return 3

    print(result.summary())
    if args.json:
        import json
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    if args.out:
        stem = os.path.splitext(os.path.basename(args.csv))[0]
        paths = export_all(result, args.out, stem, title=f"辨识报告 · {stem}")
        for name, path in paths.items():
            if path:
                print(f"[{name}] {path}")
    elif result.status != "not_identifiable":
        print(markdown(result, os.path.basename(args.csv)))
    return 0 if result.status != "not_identifiable" else 2


if __name__ == "__main__":
    raise SystemExit(main())
