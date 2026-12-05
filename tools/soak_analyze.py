#!/usr/bin/env python3
"""把已跑完的长稳 CSV 复算成判定报告（不重新跑压测）。

背景：``tools/soak_test.py`` 的 ``summarize()`` / ``summarize_api()`` /
``format_summary_md()`` 只在跑测进程里、数据还在内存时才会被调用。长跑进程被
杀掉、或报告没落盘时，那份判定就丢了——数据还在 CSV 里，却没人能复算。

本脚本只读 CSV，按**同一套阈值**（直接从 soak_test.py 里取函数，不另抄一份）
重新出报告，因此可以和跑测当场的结论逐字对比：

    python tools/soak_analyze.py --csv docs/soak/soak-2h-20261117-2209.csv \
        --api docs/soak/soak-2h-20261117-2209.api.csv \
        --out docs/soak/soak-2h-20261117-2209.md --mode "标准长稳 2h"

``--api`` 省略时只出主表判定（不含 API / 辨识小节）。CSV 的列名沿用
``soak_test.COLUMNS``；多出来的列（如 ``t_s`` 之外的 ``wall``）原样保留。

卡93 起支持断点续跑的分段 CSV：传 ``--state``（或默认同基名
``.soak-state.json``）时按段各自判定，总时长只做达标判断；不传状态仍按
原来的单段口径复算。直接把多段 CSV 当单段分析会把不同基线拼成假斜率，不要这么做。
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import statistics
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))

_STRING_KEYS = {"event", "kind", "detail", "wall", "error", "label", "note"}


def _load_soak_test():
    """按文件路径加载 soak_test.py，拿它的阈值与判定函数（不复制实现）。"""
    path = os.path.join(_HERE, "soak_test.py")
    spec = importlib.util.spec_from_file_location("soak_test_analyze", path)
    if spec is None or spec.loader is None:  # pragma: no cover - 环境损坏
        raise RuntimeError(f"加载不了 {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _coerce(value: Any) -> Any:
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() and "." not in text and "e" not in text.lower() else number


def read_csv(path: str) -> List[Dict[str, Any]]:
    """读 CSV 成 soak_test 期望的行字典；数值列转 float，文本列原样。"""
    rows: List[Dict[str, Any]] = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for raw in reader:
            row: Dict[str, Any] = {}
            for key, value in raw.items():
                if key in _STRING_KEYS:
                    row[key] = None if value in (None, "") else str(value)
                else:
                    row[key] = _coerce(value)
            rows.append(row)
    return rows


def _sample_every(rows: List[Dict[str, Any]]) -> Optional[float]:
    times = [row.get("t_s") for row in rows if isinstance(row.get("t_s"), (int, float))]
    if len(times) < 2:
        return None
    deltas = [b - a for a, b in zip(times, times[1:]) if b > a]
    if not deltas:
        return None
    return round(statistics.median(deltas), 3)


def build_meta(path: str, mode: str, started_at: str, load: str,
               warmup_s: float, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    meta: Dict[str, Any] = {
        "mode": mode,
        "started_at": started_at or "（未记录）",
        "sample_every": "—",
        "warmup_s": float(warmup_s),
        "load": load or "（未记录）",
        "platform": "（未记录）",
        "python": "（未记录）",
        "qt": "（未记录）",
        "csv": path,
        "errors_log": "",
    }
    if extra:
        meta.update({key: value for key, value in extra.items() if value is not None})
    return meta


def main(argv: Optional[List[str]] = None) -> int:
    soak = _load_soak_test()
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--csv", required=True, help="主采样 CSV（soak_test 的输出）")
    parser.add_argument("--state", default="",
                        help="断点状态 JSON（分段累计时必填；默认同基名 .soak-state.json）")
    parser.add_argument("--api", default="", help="API 事件 CSV；省略则不出 API 小节（单段报告用）")
    parser.add_argument("--out", default="", help="Markdown 输出；省略打印到 stdout")
    parser.add_argument("--mode", default="标准长稳", help="报告标题里的模式名")
    parser.add_argument("--started-at", default="", help="起跑时间（CSV 里不含墙钟）")
    parser.add_argument("--load", default="", help="负载描述（一行）")
    parser.add_argument("--warmup-s", type=float, default=60.0, help="判定窗口跳过的启动预热秒数")
    parser.add_argument("--segment-warmup-s", type=float,
                        default=soak.DEFAULT_SEGMENT_WARMUP_S,
                        help="分段累计时每段自己的冷启动预热秒数")
    parser.add_argument("--meta-json", default="", help="可选 JSON，覆盖 meta 字段（platform/python/qt 等）")
    parser.add_argument("--sample-every", type=float, default=0.0,
                        help="采样间隔（秒）；0=按 CSV 时间列的中位间隔推断")
    parser.add_argument("--json", default="", help="可选：把 struct 化结果写成 JSON")
    args = parser.parse_args(argv)

    extra: Optional[Dict[str, Any]] = None
    if args.meta_json:
        with open(args.meta_json, encoding="utf-8") as fh:
            extra = json.load(fh)

    rows = read_csv(args.csv)
    state_path = args.state or soak.checkpoint_path_for(args.csv)
    state = soak.load_checkpoint(state_path) if os.path.exists(state_path) else None
    meta = build_meta(args.csv, args.mode, args.started_at, args.load,
                      args.warmup_s, extra)
    if state is not None:
        meta["target_s"] = state.get("target_s")
        try:
            meta["checkpoint"] = os.path.relpath(
                os.path.abspath(state_path), os.path.join(_HERE, "..")
            )
        except ValueError:
            # Windows 上 CSV / 断点文件在 C: 盘、仓库在 D: 盘时 relpath 会抛
            # "path is on mount 'C:', start on mount 'D:'"（CI runner 的 tmp_path
            # 与 checkout 就不在同一盘）。报告里退成绝对路径，不能因此不出报告。
            meta["checkpoint"] = os.path.abspath(state_path)
        meta["segment_warmup_s"] = args.segment_warmup_s
        meta["segmented"] = len(state.get("segments", [])) > 1
    if args.sample_every > 0:
        meta["sample_every"] = args.sample_every
    else:
        meta["sample_every"] = _sample_every(rows) or "—"

    if state is not None:
        summary = soak.summarize_segmented(
            rows, meta, state, segment_warmup_s=args.segment_warmup_s
        )
        text = soak.format_segmented_summary_md(meta, summary)
    else:
        summary = soak.summarize(rows, meta)
        if args.api:
            events = read_csv(args.api)
            summary["api"] = soak.summarize_api(events)
            summary["verdict"] = soak._overall_verdict(summary)
        text = soak.format_summary_md(meta, summary)

    text += "\n## 数据来源\n\n"
    text += f"- 主采样：`{args.csv}`（{len(rows)} 行）\n"
    if state is not None:
        text += f"- 断点状态：`{state_path}`（{len(state.get('segments', []))} 段）\n"
    elif args.api:
        text += f"- API 事件：`{args.api}`（{len(read_csv(args.api))} 行）\n"
    text += ("- 本报告由 `tools/soak_analyze.py` 用 `tools/soak_test.py` 的同一套阈值"
             "复算生成，阈值定义以该文件为准。\n")

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        print(text)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"meta": meta, "summary": summary}, fh, ensure_ascii=False,
                      indent=2, default=str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
