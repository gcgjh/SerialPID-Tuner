"""重新生成「IMC / Z-N 在同一模拟器对象上的响应对比」——文档里的数字来自这里。

用法::

    python tools/imc_tuning_demo.py            # 打印 markdown 表格
    python tools/imc_tuning_demo.py --json     # 机器可读（测试核对文档用）

两个对象：
1. 真机定性模型 K=0.193 / τ=142 s / L=45 s（docs/IDENTIFICATION.md 的低置信拟合）；
2. 文献算例 K=1 / τ=10 s / L=1 s（便于与教材数据对读）。

闭环用 ``serialpid.imc_tuning.simulate_closed_loop``，PID 按 ``mcu/Src/pid_calc.c``
的位置式 + 条件积分抗饱和实现；对象是 ``serialpid.sim.plant.Plant``。
**这是模拟器数据，不是真机数据**——报告里必须这么写。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pc"))

from serialpid import imc_tuning as imc  # noqa: E402
from serialpid import zn_tuning as zn  # noqa: E402

MODELS = (
    ("真机定性（低置信）", 0.193, 142.0, 45.0),
    ("文献算例", 1.0, 10.0, 1.0),
)


def _row(name: str, params, metrics) -> dict:
    return {
        "方案": name,
        "Kp": round(params["kp"], 4),
        "Ki": round(params["ki"], 4),
        "Kd": round(params["kd"], 4),
        "Ti_s": round(params["ti"], 4),
        "Td_s": round(params["td"], 4),
        "超调_%": metrics["overshoot_pct"],
        "调节时间_s": metrics["settling_s"],
        "IAE": metrics["iae"],
        "稳态误差": metrics["ss_error"],
    }


def collect() -> list[dict]:
    out = []
    for label, k, tau, delay in MODELS:
        model = imc.ModelSpec(k=k, tau=tau, delay=delay)
        for level in ("快", "中", "慢"):
            p = imc.advise(model, level).params
            m = imc.simulate_closed_loop(k, tau, delay, p.kp, p.ki, p.kd, sp_step=10.0)
            out.append({"对象": label, "档位": f"IMC {level}(simc)", **_row("", p.to_dict(), m)})
        p = imc.advise(model, "中", form="rivera").params
        m = imc.simulate_closed_loop(k, tau, delay, p.kp, p.ki, p.kd, sp_step=10.0)
        out.append({"对象": label, "档位": "IMC 中(rivera)", **_row("", p.to_dict(), m)})
        z = zn.zn_open_loop(k, delay, tau)["PID"]
        m = imc.simulate_closed_loop(k, tau, delay, z.kp, z.ki, z.kd, sp_step=10.0)
        out.append({"对象": label, "档位": "Z-N 开环 PID",
                    **_row("", {"kp": z.kp, "ki": z.ki, "kd": z.kd, "ti": z.ti, "td": z.td}, m)})
        sens = imc.sensitivity(k, tau, delay, imc.lam_for(tau, "中"))
        out.append({"对象": label, "档位": "IMC 中 延迟 ±50%", "区间": {
            "Kp": [round(sens["low"]["kp"], 4), round(sens["high"]["kp"], 4)],
            "Ti": [round(sens["low"]["ti"], 4), round(sens["high"]["ti"], 4)],
        }})
    return out


def render(rows: list[dict]) -> str:
    lines = []
    for label, k, tau, delay in MODELS:
        lines.append(f"### {label}：K={k:g} / τ={tau:g} s / L={delay:g} s\n")
        lines.append("| 方案 | Kp | Ki | Kd | Ti (s) | Td (s) | 超调 | 调节时间 (s) | IAE | 稳态误差 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for row in rows:
            if row["对象"] != label or "方案" not in row:
                continue
            lines.append(
                f"| {row['档位']} | {row['Kp']:g} | {row['Ki']:g} | {row['Kd']:g} | "
                f"{row['Ti_s']:g} | {row['Td_s']:g} | {row['超调_%']:g}% | "
                f"{row['调节时间_s']:g} | {row['IAE']:g} | {row['稳态误差']:g} |"
            )
        lines.append("")
        for row in rows:
            if row["对象"] == label and "区间" in row:
                kp_pair, ti_pair = row["区间"]["Kp"], row["区间"]["Ti"]
                lines.append(f"延迟 ±50% 区间（IMC 中）：Kp {kp_pair[0]:g} → {kp_pair[1]:g}；"
                             f"Ti {ti_pair[0]:g} s → {ti_pair[1]:g} s")
                lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="IMC / Z-N 模拟器响应对比")
    parser.add_argument("--json", action="store_true", help="输出 JSON（测试核对文档用）")
    args = parser.parse_args(argv)
    rows = collect()
    print(json.dumps(rows, ensure_ascii=False, indent=2) if args.json else render(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
