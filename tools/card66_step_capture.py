# -*- coding: utf-8 -*-
"""卡 66 真机阶跃采集：SP 基线 → 上阶跃 → 回阶跃 → 尾基线，导出一份可辨识 CSV。

为什么单独做入口：
    卡 66 要的是“整段 CSV（两次阶跃前后各 ≥60 s 基线）”，而现有
    ``bringup_check.py`` 只做单次 5 s 阶跃验收，``esp32_bringup.py`` 只做首联。
    手工在界面里改 SP 再导 CSV 容易漏基线、也难保证两次阶跃的时间戳可追溯，
    所以这里把时序固定下来，并把每次 SP 下发时刻写进同名的 JSON 元数据。

用法（仓库根目录）::

    # 真机（板子已烧 SerialPID 固件、界面未占用串口）
    python tools/card66_step_capture.py --port COM5 \
        --sp0 32 --sp1 40 --sp2 32 --baseline 60 --hold 300 --tail 60

    # 没有真板子时先验证脚本本身（TCP 模拟器，产物只能标“非真机”）
    python tools/fake_mcu.py --port 19017
    python tools/card66_step_capture.py --tcp 127.0.0.1:19017 \
        --sp0 32 --sp1 36 --sp2 32 --baseline 3 --hold 8 --tail 3

产物（默认写 ``docs/ident/``）：
    card66_step_<时间>.csv    pc_time_s,t_ms,SP,PV,OUT,err
    card66_step_<时间>.json   端口/时序/每次 SP 下发时刻/行数

退出码：0 = 采集完成；2 = 链路打不开或收不到遥测；3 = SP 下发后未生效。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from typing import List, Optional, Tuple

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pc"))

import bringup_check as bc  # noqa: E402
from serialpid.protocol import (  # noqa: E402
    PacketType,
    encode,
    pack_sp_set,
    unpack_telemetry,
)


def _telemetry(frames) -> List[Tuple[float, int, float, float, float, float]]:
    rows = []
    for recv_s, frame in frames:
        if frame.type != PacketType.TELEMETRY:
            continue
        t_ms, sp, pv, out, err = unpack_telemetry(frame.payload)
        rows.append((recv_s, t_ms, sp, pv, out, err))
    return rows


def _pump(link: bc.Link, seconds: float, t0: float, rows: list,
          label: str) -> None:
    """按 0.5 s 一片收帧，直到该阶段结束；逐片打印进度。"""
    deadline = time.monotonic() + max(0.0, seconds)
    last_report = time.monotonic()
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        frames = link.collect(min(0.5, left))
        rows.extend(_telemetry(frames))
        now = time.monotonic()
        if now - last_report >= 10.0:
            elapsed = now - t0
            print(f"[{label}] {elapsed:6.1f}s / {seconds:6.1f}s，样本 {len(rows)}")
            last_report = now


def _last_sp(rows: list) -> Optional[float]:
    return rows[-1][2] if rows else None


def _set_sp_and_check(link: bc.Link, target: float, t0: float, rows: list,
                      timeout_s: float = 3.0) -> Tuple[float, bool]:
    """下发 SP 并确认遥测里的 SP 已变；返回（下发时刻, 是否生效）。"""
    t_write = time.monotonic() - t0
    link.write(encode(PacketType.SP_SET, pack_sp_set(target)))
    print(f"[sp] -> {target:g}（t={t_write:.1f}s）")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        frames = link.collect(0.25)
        rows.extend(_telemetry(frames))
        if _last_sp(rows) is not None and abs(_last_sp(rows) - target) <= 0.01:
            return t_write, True
    return t_write, False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python tools/card66_step_capture.py",
        description="卡 66：SP 基线上阶跃/回阶跃，导出可辨识 CSV")
    parser.add_argument("--port", default="COM5", help="串口，如 COM5")
    parser.add_argument("--tcp", default="", help="TCP 模拟器 host:port（优先于 --port）")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--sp0", type=float, default=32.0, help="起始/回退设定值")
    parser.add_argument("--sp1", type=float, default=40.0, help="上阶跃设定值")
    parser.add_argument("--sp2", type=float, default=32.0, help="回阶跃设定值")
    parser.add_argument("--baseline", type=float, default=60.0, help="两次阶跃前基线秒数")
    parser.add_argument("--hold", type=float, default=300.0,
                        help="每个阶跃后的采集秒数；τ≈142 s 时建议 600")
    parser.add_argument("--tail", type=float, default=60.0, help="回阶跃后尾基线秒数")
    parser.add_argument("--out-dir", default=os.path.join(
        os.path.dirname(__file__), "..", "docs", "ident"))
    parser.add_argument("--label", default="card66_step")
    parser.add_argument("--start-timeout", type=float, default=5.0,
                        help="等待首帧遥测的超时")
    args = parser.parse_args(argv)

    link = bc.Link(port=None if args.tcp else args.port,
                   baud=args.baud, tcp=args.tcp or None)
    try:
        name = link.open()
    except Exception as exc:  # noqa: BLE001 - 端口占用/不存在都属环境问题
        print(f"打开链路失败：{exc}")
        print("确认板子已烧 SerialPID 固件、界面没有占用该串口，或改用 --tcp。")
        return 2

    stamp = time.strftime("%Y%m%d_%H%M%S")
    os.makedirs(args.out_dir, exist_ok=True)
    csv_path = os.path.join(args.out_dir, f"{args.label}_{stamp}.csv")
    json_path = os.path.join(args.out_dir, f"{args.label}_{stamp}.json")

    rows: list = []
    t0 = time.monotonic()
    events: list = []
    try:
        print(f"[link] {name}")
        print(f"[seq] SP {args.sp0:g} → {args.sp1:g} → {args.sp2:g}；"
              f"基线 {args.baseline:g}s / 每段 {args.hold:g}s / 尾 {args.tail:g}s")

        # 0. 等首帧遥测；没有遥测就不是 PID 固件，别把它当“零基线”继续跑
        while time.monotonic() - t0 < args.start_timeout and not rows:
            rows.extend(_telemetry(link.collect(0.5)))
        if not rows:
            print(f"{args.start_timeout:g}s 内没有遥测帧：链路或固件不对")
            return 2

        # 1. 起始基线：先把 SP0 稳定下来，丢弃这段“从旧 SP 拉到 SP0”的过渡，
        #    否则辨识会把这次归一化当成第三次阶跃。
        t_sp, ok = _set_sp_and_check(link, args.sp0, t0, rows)
        rows.clear()
        events.append({"phase": "baseline", "sp": args.sp0, "t_s": round(t_sp, 3),
                       "sp_ok": ok})
        _pump(link, args.baseline, t0, rows, "baseline")

        # 2. 上阶跃
        t_sp, ok = _set_sp_and_check(link, args.sp1, t0, rows)
        events.append({"phase": "step_up", "sp": args.sp1, "t_s": round(t_sp, 3),
                       "sp_ok": ok})
        _pump(link, args.hold, t0, rows, "step_up")

        # 3. 回阶跃
        t_sp, ok = _set_sp_and_check(link, args.sp2, t0, rows)
        events.append({"phase": "step_down", "sp": args.sp2, "t_s": round(t_sp, 3),
                       "sp_ok": ok})
        _pump(link, args.hold, t0, rows, "step_down")

        # 4. 尾基线
        _pump(link, args.tail, t0, rows, "tail")
    finally:
        link.close()

    if not rows:
        print("采集结束但没有遥测样本，不写文件")
        return 2
    if not all(e["sp_ok"] for e in events):
        print("有 SP 下发未在遥测里生效；文件仍写出，供排查")
        code = 3
    else:
        code = 0

    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["pc_time_s", "t_ms", "SP", "PV", "OUT", "err"])
        for recv_s, t_ms, sp, pv, out, err in rows:
            writer.writerow([f"{recv_s - t0:.3f}", t_ms,
                             f"{sp:.6f}", f"{pv:.6f}", f"{out:.6f}", f"{err:.6f}"])

    meta = {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": name,
        "sp_sequence": [args.sp0, args.sp1, args.sp2],
        "baseline_s": args.baseline,
        "hold_s": args.hold,
        "tail_s": args.tail,
        "events": events,
        "rows": len(rows),
        "first_t_ms": rows[0][1],
        "last_t_ms": rows[-1][1],
        "duration_s": round(rows[-1][0] - rows[0][0], 3),
        "csv": os.path.basename(csv_path),
        "note": "真机/模拟器属性以 source 为准；TCP 模拟器产物不能当物理考卷",
    }
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)

    print(f"[csv] {os.path.abspath(csv_path)}（{len(rows)} 行）")
    print(f"[meta] {os.path.abspath(json_path)}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
