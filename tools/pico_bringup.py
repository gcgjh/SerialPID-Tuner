"""Pico（RP2040）真机首联：PING/PONG → PID_SET ACK → 50 ms 遥测。

与 ``esp32_bringup.py`` 同源的部分直接 import，不复制第二份判据：
* ``bringup_check.step2_ping``
* ``esp32_bringup.step3_pid_set``（把 ACK 回显与越界 KNOWN-GAP 拆行）
* ``bringup_check.step4_telemetry``

Pico 的差别只在第 1 步：裸板 USB CDC 没有外接 USB-TTL 探针，无法做物理
TX↔RX 短接回环；链路通的证据是**打开 CDC 后能收到遥测帧**。

用法::

    python tools/pico_bringup.py --port COM6 --seconds 12
    python tools/pico_bringup.py --port COM6 --out docs/telemetry/2026-11-18/pico-run1

退出码：0 = 全 PASS；1 = 有 FAIL；2 = 端口打不开。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import List, Optional

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pc"))

import bringup_check as bc  # noqa: E402
from esp32_bringup import step3_pid_set  # noqa: E402
from serialpid.protocol import PacketType  # noqa: E402

PICO_VID = 0x2E8A
PICO_PID = 0x0005


def find_pico_port() -> Optional[str]:
    """优先按 Raspberry Pi VID/PID 找；找不到再退回第一个串口。"""
    try:
        from serial.tools import list_ports

        ports = list(list_ports.comports())
        for port in ports:
            if port.vid == PICO_VID and port.pid == PICO_PID:
                return port.device
        return ports[0].device if ports else None
    except Exception:  # noqa: BLE001 - 端口枚举失败按“没找到”处理
        return None


def step1_link(link: bc.Link, seconds: float = 3.0) -> dict:
    """Pico 版第 1 步：USB CDC 打开后是否能收到遥测。"""
    if link._ser is not None:  # noqa: SLF001 - Link 故意只暴露最小接口
        try:
            link._ser.dtr = True
        except Exception:  # noqa: BLE001 - 某些虚拟串口不支持 DTR
            pass

    frames = link.collect(seconds)
    tele = [frame for _, frame in frames if frame.type == PacketType.TELEMETRY]
    if not tele:
        return bc._result(
            "1 链路通路（Pico USB CDC）", "FAIL",
            f"{seconds:g}s 内 0 帧遥测（总帧 {len(frames)}）",
            "确认固件已烧录、CDC 已枚举、上位机没有占用端口；"
            "Pico 裸板没有物理回环探针，不能靠 TX-RX 短接判链路",
            "收到 TELEMETRY 才说明 USB CDC 收发与 10ms 主循环都在跑",
        )
    return bc._result(
        "1 链路通路（Pico USB CDC）", "PASS",
        f"{seconds:g}s 内收到 {len(tele)} 帧遥测（总帧 {len(frames)}）",
        "无",
        "USB CDC 虚拟串口，无外接 USB-TTL；收到遥测即证明设备→主机方向通路",
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Pico 真机首联（前三步 + 遥测节拍）")
    parser.add_argument("--port", default=None,
                        help="COM 口；不传则按 VID:PID 2E8A:0005 自动找")
    parser.add_argument("--baud", type=int, default=115200,
                        help="USB CDC 波特率仅占位，TinyUSB 不按它分频")
    parser.add_argument("--seconds", type=float, default=12.0,
                        help="第 4 步遥测统计时长")
    parser.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "docs"))
    args = parser.parse_args(argv)

    port = args.port or find_pico_port()
    if not port:
        print("没有找到串口。先确认 Pico 已插 USB，设备管理器里出现 CDC 串口。")
        return 2

    link = bc.Link(port=port, baud=args.baud)
    try:
        name = link.open()
    except Exception as exc:  # noqa: BLE001 - 端口占用/不存在都属环境问题
        print(f"打开 {port} 失败：{exc}")
        print("先确认设备管理器里出现 Pico 的 USB 串行设备，且没有其他程序占用该端口。")
        return 2

    stamp = time.strftime("%Y%m%d_%H%M%S")
    os.makedirs(args.out, exist_ok=True)
    frames_path = os.path.join(args.out, f"pico_frames_{stamp}.jsonl")
    tele_path = os.path.join(args.out, f"pico_telemetry_{stamp}.csv")
    report_path = os.path.join(args.out, f"pico_report_{stamp}.md")

    results: List[dict] = []
    try:
        results.append(step1_link(link))
        results.append(bc.step2_ping(link))
        row_ack, row_gap = step3_pid_set(link)
        results.append(row_ack)
        if row_gap is not None:
            results.append(row_gap)
        results.append(bc.step4_telemetry(link, args.seconds))
    finally:
        link.close()

    bc.write_frames(link, frames_path)
    rows = bc.write_telemetry(link, tele_path)
    bc.write_report(results, report_path, name, "Pico 真机（RP2040 / USB CDC，无外接探针）")

    print(f"\n链路：{name}")
    for row in results:
        print(f"[{row['status']:>8}] {row['step']}：{row['measured']}")
        if row["status"] == "FAIL":
            print(f"           下一步：{row['diff']}")
    print(f"\n帧留痕：{os.path.abspath(frames_path)}")
    print(f"遥测 CSV：{os.path.abspath(tele_path)}（{rows} 行）")
    print(f"报告：{os.path.abspath(report_path)}")

    return 1 if any(row["status"] == "FAIL" for row in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
