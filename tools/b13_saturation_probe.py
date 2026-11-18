#!/usr/bin/env python3
"""在模拟器里制造 B-13 的执行器饱和场景，并留原始 SP/PV/OUT/err。

用法::

    python tools/b13_saturation_probe.py --out-dir docs/soak

默认跑两档，都使用内置“执行器饱和”预设（gain=30, tau1=3s, tau2=8s）：
* ``unreachable``：SP=5000，超过对象最大稳态（20+30*100=3020），OUT 会
  100% 顶在上沿，用来验证原判据“OUT 长期触顶且 |err| 不降”；
* ``near_limit``：SP=3000，目标本身可达，但 OUT 先饱和、随后积分限幅
  卡在 ±50，误差停在非零平台，用来检查原判据的盲区。

脚本只调用 `serialpid.sim.engine.SimEngine` 与 `Plant`，不另写一套 PID /
对象模型；CSV 可直接交给 `tools/b13_analyze.py`。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from typing import Dict, Iterable, List

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pc"))

from serialpid.protocol import PacketType, pack_pid_set  # noqa: E402
from serialpid.sim.engine import SimEngine  # noqa: E402
from serialpid.sim.plant import Plant, PlantParams  # noqa: E402
from serialpid.sim.presets import PRESETS  # noqa: E402
from serialpid.transport import Transport  # noqa: E402


class _Sink(Transport):
    """只接收、不真发帧的通道；探针只关心引擎状态。"""

    def open(self, target: str = "sink", baud: int = 115200) -> None:
        return None

    def read(self, n: int = 1024) -> bytes:
        return b""

    def write(self, data: bytes) -> None:
        return None

    def close(self) -> None:
        return None

    def is_open(self) -> bool:
        return True

    def emit(self, data: bytes) -> bool:
        return True


def run_scenario(sp: float, ticks: int = 6000, kp: float = 2.0,
                 ki: float = 0.5, kd: float = 0.1,
                 preset: str = "执行器饱和") -> List[Dict[str, float]]:
    """跑一档饱和场景并返回逐拍记录（20 Hz，默认 300 s）。"""
    values = PRESETS[preset]
    plant = Plant(PlantParams(
        gain=values["gain"], tau1_s=values["tau1"], tau2_s=values["tau2"],
        delay_steps=int(values["delay"]), noise_std=values["noise"],
        quantum=values["quant"],
    ), dt_s=0.05)
    engine = SimEngine(transport=_Sink(), plant=plant, period_s=0.05, manual=True)
    engine.start()
    engine.handle_frame(PacketType.PID_SET, pack_pid_set(kp, ki, kd, sp))
    rows: List[Dict[str, float]] = []
    for index in range(max(1, int(ticks))):
        engine.step(1, 0.05)
        rows.append({
            "t_s": round(index / 20.0, 3),
            "sp": float(engine.sp),
            "pv": float(engine.pv),
            "out": float(engine.out),
            "err": float(engine.sp - engine.pv),
            "integral": float(engine._integral),
        })
    engine.stop()
    return rows


def write_csv(path: str, rows: Iterable[Dict[str, float]]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fields = ["t_s", "sp", "pv", "out", "err", "integral"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=os.path.join("docs", "soak"))
    parser.add_argument("--ticks", type=int, default=6000,
                        help="每档拍数；20 Hz 下 6000=300 s")
    parser.add_argument("--kp", type=float, default=2.0)
    parser.add_argument("--ki", type=float, default=0.5)
    parser.add_argument("--kd", type=float, default=0.1)
    args = parser.parse_args()

    stamp = "20261117"
    scenarios = (
        ("unreachable", 5000.0),
        ("near_limit", 3000.0),
    )
    for name, sp in scenarios:
        rows = run_scenario(sp, ticks=args.ticks, kp=args.kp, ki=args.ki, kd=args.kd)
        base = os.path.join(args.out_dir, f"b13-saturation-{stamp}-{name}.csv")
        write_csv(base, rows)
        meta = {
            "scenario": name,
            "preset": "执行器饱和",
            "sp": sp,
            "ticks": args.ticks,
            "period_s": 0.05,
            "kp": args.kp,
            "ki": args.ki,
            "kd": args.kd,
            "csv": base,
        }
        with open(os.path.splitext(base)[0] + ".json", "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2)
        print(f"{name}: {base} ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
