"""卡72：一次插板会话跑完五张历史卡的真机验证积压。

这个脚本不是"又一个检查工具"，而是把已经存在的四套工具压进**同一条会话**：

* ``bringup_check`` 的第 1–4 步与第 7 步（链路 / PONG / ACK / 遥测 / 闭环阶跃）；
* ``bringup_wizard`` 的第 5 / 6 / 8 步（PV 方向、OUT 三档、掉电保持）；
* ``card66_step_capture`` 的 32 → 40 → 32 两次阶跃考卷（产出可辨识 CSV）；
* ``serialpid.ident`` + ``serialpid.imc_tuning`` 的第 3 段 IMC 参数与响应记录；
* B-01 的 PONG.status 三态确认（RESET → IDLE、运行 → RUNNING、阶跃 → STEPPING）。

五段与卡 72 的对应关系：

====  ==================  ==================================================
段    名称                目的
====  ==================  ==================================================
0     前置                端口/链路、当前 SP/PV/OUT、PONG fw_ver、原参数记录
1     八步                第 1–4 步自动、5/6 向导、7 自动阶跃、8 掉电向导
2     阶跃考卷            SP 32 → 40 → 32，全程录制，产出卡66正样本 CSV
3     IMC                 用第 2 段辨识模型算 IMC → 下发 → 录制 → OBSERVED
4     PONG IDLE           RESET / 运行 / 阶跃三态确认（B-01）
====  ==================  ==================================================

硬约束（写进代码，不是口号）：

* **任何一段失败都继续下一段**；失败行进报告，另出一份 ``*_defects_<时间>.md``
  给人工登记 ``docs/BUGS.md``，本脚本**不修改任何产品代码**；
* 每段结束把状态写进 ``--session-file``（JSON）。``--only 2`` 可以只重跑一段，
  不用从头插板；
* 非真机链路（``--tcp``）一律不给 PASS：第 1 段的物理步降为 OBSERVED/SKIP，
  第 2/3/4 段只判 OBSERVED，报告头部写清"非真机"。这是卡59 教训的延续；
* 第 3 段辨识 ``not_identifiable`` 时降级到 ``imc_tuning.qualitative_model()``，
  建议标"仅供参考（基于低置信模型）"，且默认不下发（要人显式 y）；
* 第 6 / 7 步会驱动执行器，会话开头统一做一次负载安全确认；
* 第 3 段会覆盖 PID 增益。前置段记录操作人手填的原增益，收尾时回写；
  没填就只能在报告里标"原增益未知，未回滚"。

用法::

    # 真机（COM 号以设备管理器为准；重插后 COM 号可能变，用 VID:PID 找）
    python tools/real_session.py --port COM5

    # 只重跑第 2 段（沿用上次会话文件；不用重新插板/重跑前置）
    python tools/real_session.py --port COM5 --only 2 \
        --session-file docs/telemetry/2026-11-08/real_session_<时间>.json

    # 无板离线干跑（TCP 模拟器，报告会标"非真机"）
    python tools/fake_mcu.py --port 19023
    python tools/real_session.py --tcp 127.0.0.1:19023 \
        --baseline 3 --hold 8 --tail 3 --out %TEMP%\real_session

    # 卡94 全流程预演：必须配 --tcp；自动回答、固定短时、五段全跑
    python tools/fake_mcu.py --port 19094
    python tools/real_session.py --tcp 127.0.0.1:19094 --rehearsal \
        --out docs/telemetry/2026-11-18/rehearsal-19094

    # 生成/刷新插板执行卡（不连链路）
    python tools/real_session.py --card docs/PLUG_IN_CARD.md

产物（默认 ``docs/telemetry/<YYYY-MM-DD>/``）：

* ``real_session_frames_<时间>.jsonl``：全段原始收发帧；
* ``real_session_telemetry_<时间>.csv``：全段遥测六列；
* ``real_session_steps_<时间>.jsonl``：每步判定、回答、统计；
* ``card72_step_<时间>.csv/.json``：第 2 段阶跃考卷；
* ``real_session_report_<时间>.md``：五张历史卡回填表 + 本段结论；
* ``real_session_defects_<时间>.md``：有 FAIL 时才出，供登记 BUGS。

退出码：0 = 跑到的段没有 FAIL（OBSERVED/SKIP 不算失败）；1 = 有 FAIL/中断；
2 = 环境问题（无串口 / 连不上 / 前置无遥测）。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pc"))
sys.path.insert(0, os.path.dirname(__file__))

import bringup_check as base  # noqa: E402
import bringup_wizard as guide  # noqa: E402
from serialpid import imc_tuning as imc  # noqa: E402
from serialpid.ident import IdentDataError, identify_series, load_csv  # noqa: E402
from serialpid.protocol import (  # noqa: E402
    Frame,
    PacketType,
    encode,
    pack_pid_set,
    pack_reset,
    pack_sp_set,
    pack_step_start,
    pack_step_stop,
    parse_fw_version,
    unpack_pong,
    unpack_step_event,
    unpack_telemetry,
)

SEGMENTS: Dict[int, str] = {
    0: "前置",
    1: "八步",
    2: "阶跃考卷",
    3: "IMC",
    4: "PONG IDLE",
}
STATUS_ORDER = {"SKIP": 0, "OBSERVED": 1, "PASS": 2, "WARN": 3, "FAIL": 4}
IDLE_LABELS = {0: "IDLE", 1: "RUNNING", 2: "STEPPING"}

# 卡97：Pico（RP2040）走 USB CDC，不吃真实波特率，端口按 VID:PID 认。
PICO_VID = 0x2E8A
PICO_PIDS = {
    0x0003: "BOOTSEL（UF2 拖拽态，不是应用 CDC）",
    0x0005: "本仓库 Pico 固件（卡96 实现值；MicroPython 也可能复用同一 PID，以 PONG 为准）",
    0x000A: "旧卡面口径，不是本仓库实现值",
}
PICO_BAUD_NOMINAL = 115200

# 卡97：30 分钟预算下的保守口径（SP 32→36，不是卡72 的 32→40）。
# 时间按段分配：2 + 3 + 8 + 5 + 3 + 5 = 26，余 4 分钟机动。
PICO30_PROFILE: Dict[str, float] = {
    "sp0": 32.0, "sp1": 36.0, "sp2": 32.0,
    "baseline": 20.0, "hold": 90.0, "tail": 30.0,
    "telemetry": 10.0, "imc_step": 4.0, "imc_hold": 60.0,
    "budget_min": 30.0,
}
PICO30_SEGMENTS: List[Tuple[int, str, int]] = [
    (0, "前置（枚举/连接/原参数）", 2),
    (1, "首联复核（PING·ACK·遥测）+ 5/6/8", 3),
    (2, "阶跃考卷（32→36→32）", 8),
    (3, "IMC 验证（辨识→下发→录制）", 5),
    (4, "PONG IDLE（RESET 三态）", 3),
    (-1, "掉电恢复（步骤 8 人工断电 10 s）", 5),
    (-2, "机动（补跑某段或记录）", 4),
]

# 卡94：把"哪些能在 TCP 预演、哪些必须真机、失败先查什么"固化成数据，
# 报告、插板卡和 FAIL 提示都从这里取，避免文档与脚本各写一份。
STEP_GUIDE: List[dict] = [
    {
        "step": "0 前置",
        "scope": "模拟器可预验",
        "sim": "PONG、遥测、SP/PV/OUT 可读",
        "real": "真实端口、板号、固件版本",
        "checks": [
            "端口/波特率选错：按 VID:PID 认 CH340，不按旧 COM 号",
            "无 PONG：固件没跑或复位异常；先看板子是否在启动",
            "有 PONG 无遥测：第 4 步节拍或上报路径未跑起来",
        ],
    },
    {
        "step": "1 UART 回环",
        "scope": "真机专属",
        "sim": "TCP 无 TX-RX 短接，不能预演",
        "real": "USB-TTL TX/RX 交叉 + GND 共地，手工短接回环",
        "checks": [
            "TX/RX 没交叉或 GND 没共地（只接两根信号线）",
            "端口选错：CH340 与板载 ST-Link 虚拟串口同名时最容易错",
            "固件没执行到 HAL_UART_Receive_IT（初始化前 HardFault/中断未使能）",
        ],
    },
    {
        "step": "2 心跳 PONG",
        "scope": "模拟器可预验",
        "sim": "PING→PONG、CRC、fw_ver/status 字节",
        "real": "真实固件版本与中断收发路径",
        "checks": [
            "CRC 范围错（应覆盖 LEN+TYPE+PAYLOAD，不含帧头帧尾）",
            "在中断里解析/打印，字节被吃掉或帧拼不起来",
            "USART1 中断被更高频中断压住，ORE 溢出表现为能发不能收",
        ],
    },
    {
        "step": "3 参数下发 ACK",
        "scope": "模拟器可预验",
        "sim": "PID_SET→ACK 回显与越界拒绝",
        "real": "真实应用层量程、限幅与回写",
        "checks": [
            "收不到 ACK：send_frame 忙/超时，或主循环没跑到 pid_app_poll",
            "ACK 数值差一点：上位机 float32→float64 往返后不能用相等比较",
            "越界值没被拒：界面与固件量程判据不一致，两边要一起改",
        ],
    },
    {
        "step": "4 遥测节拍",
        "scope": "模拟器可预验",
        "sim": "20 Hz 帧序列、t_ms 单调、帧计数",
        "real": "真实调度抖动、ORE 与长任务阻塞",
        "checks": [
            "帧率明显偏低：主循环有 >50 ms 阻塞（HAL_Delay/长 printf/Flash 擦写）",
            "帧率忽高忽低：PID_CTRL_PERIOD_MS 被改，或 SysTick/TIM6 时基配错",
            "偶发缺帧：HAL_UART_Transmit 20 ms 超时失败，低波特率/长帧下改 DMA",
        ],
    },
    {
        "step": "5 反馈 PV",
        "scope": "真机专属",
        "sim": "无传感器/ADC，不能预演物理 PV",
        "real": "接传感器，捏热敏/挡光/移动被测量，PV 方向正确、噪声 <1% FS",
        "checks": [
            "PV 差固定倍数/偏移：PV_SCALE/PV_OFFSET 还是 0..4095→0..100 占位",
            "PV 恒定或满量程：ADC 通道与引脚不对应，或引脚没设 Analog",
            "读数偏低且不稳：采样时间太短、源阻抗高，采样保持电容充不满",
        ],
    },
    {
        "step": "6 输出 OUT",
        "scope": "真机专属",
        "sim": "无 PWM/执行器，不能预演驱动侧",
        "real": "示波器/万用表测 PWM 1 kHz、50%±0.5%、3.3 V 与驱动侧",
        "checks": [
            "ACK 有但引脚没波形：只调 MX_TIM3_Init，没调 HAL_TIM_PWM_Start",
            "占空比反了：驱动低有效，bsp_write_output 需要取反",
            "波形有但不动作：驱动供电缺失、功率地/逻辑地未共地、栅极没到阈值",
        ],
    },
    {
        "step": "7 闭环阶跃",
        "scope": "模拟器可预验 + 真机确认",
        "sim": "STEP 状态机、SP 叠加、指标计算与事件顺序",
        "real": "真实对象响应形态、超调/调节时间/稳态误差",
        "checks": [
            "SP 不动：amplitude 被限幅，或上位机与固件阶跃字段不一致",
            "PV 不动但 OUT 在变：第 5 步传感器或第 6 步执行器没接通",
            "指标区空着：PV 噪声太大/采样点太少，先看第 4 步帧率",
        ],
    },
    {
        "step": "8 掉电重启",
        "scope": "真机专属",
        "sim": "模拟器状态在进程内存，不能断电",
        "real": "写 NVM→等 5 s→断电→上电→读回 SP；不拿内存冒充 Flash",
        "checks": [
            "io.nvm_load/io.nvm_save 仍是 NULL，示例默认没挂 NVM",
            "存放地址落在程序区或被链接脚本占用，擦写把代码擦了",
            "CRC/魔数不过被当空 Flash，静默回默认参数（参数看起来丢了）",
        ],
    },
    {
        "step": "2 阶跃考卷",
        "scope": "模拟器可预验 + 真机确认",
        "sim": "SP 32→40→32、CSV 列名、时序与两次阶跃完整",
        "real": "真实对象阶跃响应；模拟器数字不能贴 §8.3",
        "checks": [
            "阶跃不下发：STEP_START 字段/长度与固件协议不一致",
            "CSV 空或列缺：链路断开、out 目录不可写或采集提前退出",
            "两次阶跃不完整：hold/tail 太短，先加 --hold 覆盖对象时间常数",
        ],
    },
    {
        "step": "3 IMC 验证",
        "scope": "模拟器可预验 + 真机确认",
        "sim": "辨识→IMC→下发→录制→OBSERVED 全链路",
        "real": "真实对象模型与响应；卡 68 口径最高只到 OBSERVED",
        "checks": [
            "辨识 not_identifiable：hold 没覆盖对象时间常数，回第 2 段加 --hold",
            "下发无 ACK：PID_SET 被拒/量程不符，先看 ERROR 帧",
            "响应无变化：SP 被限幅或对象未接通，先回第 5/6 步",
        ],
    },
    {
        "step": "4 PONG.status 三态",
        "scope": "模拟器可预验 + 真机确认",
        "sim": "RESET/PING/STEP 的 PONG.status 字节序列",
        "real": "真实固件 RESET 后必须回 IDLE，不能拿 STEP_EVENT 冒充",
        "checks": [
            "RESET 后仍回 RUNNING：固件还是 B-01 之前版本，需重烧",
            "三态缺 STEPPING：STEP_START 未执行或事件在 1 s 内被漏采",
            "PONG 完全不应答：链路/固件没跑，先回第 2 步",
        ],
    },
]
FAILURE_CHECKS: Dict[str, List[str]] = {row["step"]: row["checks"] for row in STEP_GUIDE}


def failure_hints(step: str) -> List[str]:
    """返回该步的三条失败先查；未收录返回空列表（不编）。"""
    return list(FAILURE_CHECKS.get(step, []))


def build_plug_in_card() -> str:
    """生成一页纸插板执行卡；--card 落盘，报告口径与 STEP_GUIDE 同源。"""
    lines = [
        "# 插板执行卡（一页）",
        "",
        "> 卡94 · 真机离线准备。**模拟器口径 PASS ≠ 真机 PASS**；预演只验证脚本、"
        "协议和判定，物理量仍以插板实测为准。",
        "",
        "## 插板前 60 秒",
        "",
        "- 只接 3.3 V TTL：TX/RX 交叉、GND 共地；不要直连 RS232/5 V。",
        "- 端口按 VID:PID 认板子（CH340 常见 `1A86:7523`），不按上次 COM 号。",
        "- 先记当前 SP 与原 PID 增益；第 3 段会覆盖 PID，没记就不能自动回滚。",
        "- 第 3/6/7 步会写 PID/SP、驱动执行器：人手远离、周围无杂物、驱动供电正常。",
        "",
        "## 固定命令",
        "",
        "```bash",
        "# 真机：一次跑五段（约 50–60 分钟）",
        "python tools/real_session.py --port COMx",
        "",
        "# 无板预演：先起模拟器，再全流程短时跑",
        "python tools/fake_mcu.py --port 19094",
        "python tools/real_session.py --tcp 127.0.0.1:19094 --rehearsal \\",
        "  --out docs/telemetry/<日期>/rehearsal-19094",
        "```",
        "",
        "## 顺序与判定",
        "",
        "预计：0 前置 5 min → 1 八步 20 min → 2 阶跃考卷 10 min → 3 IMC 10 min "
        "→ 4 PONG 5 min；总计 **50–60 min**。八步里 1–4/7 自动，5/6/8 要人动手。",
        "",
        "| 步 | 谁做 | 模拟器能预验 | 真机才验 | 失败先查三条 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in STEP_GUIDE:
        if row["step"] in ("2 阶跃考卷", "3 IMC 验证", "4 PONG.status 三态"):
            # 段 2/3 与 PONG 三态放到后面的加跑表；八步表保留 1–8。
            continue
        who = "自动" if row["step"] in ("0 前置", "2 心跳 PONG", "3 参数下发 ACK",
                                          "4 遥测节拍", "7 闭环阶跃") else "手动"
        checks = "；".join(f"{idx + 1}) {text}" for idx, text in enumerate(row["checks"]))
        lines.append(f"| {row['step']} | {who} | {row['sim']} | {row['real']} | {checks} |")
    lines += [
        "",
        "### 八步之后加跑三段（同一命令自动执行）",
        "",
        "| 段 | 谁做 | 模拟器能预验 | 真机才验 | 失败先查三条 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in STEP_GUIDE:
        if row["step"] in ("2 阶跃考卷", "3 IMC 验证", "4 PONG.status 三态"):
            checks = "；".join(f"{idx + 1}) {text}" for idx, text in enumerate(row["checks"]))
            lines.append(f"| {row['step']} | 自动 | {row['sim']} | {row['real']} | {checks} |")
    lines += [
        "",
        "## 判定口径",
        "",
        "- 真机五段：每段 PASS/OBSERVED/SKIP 分开记；**PASS+SKIP 不能合成整体 PASS**。",
        "- 第 5/6/8 步、段 2/3/4 的物理部分为真机专属；TCP 预演只出 OBSERVED/SKIP。",
        "- 任一段 FAIL 不带走整场；脚本继续下一段，另出 `real_session_defects_*.md`，人工登记 BUGS。",
        "- 第 3 段 IMC 最高只到 OBSERVED；低置信模型默认不下发，必须人显式回答 `y`。",
        "- 收尾会回写 SP；原 PID 只有插板前记了三个数才自动回滚。",
        "",
        "## 失败时先看哪里",
        "",
        "- 完整三层排查树见 `docs/bringup.md` §6；本卡每一步的“失败先查三条”已写进脚本，"
        "FAIL 时会打印并进报告。",
        "- 第 1–4 步先保链路/心跳/ACK/节拍；第 5–8 步才谈传感器、执行器、闭环和 NVM。"
        "前一步不通，后一步的现象一定是假的。",
        "",
    ]
    return "\n".join(lines)



# --------------------------------------------------------------------------- #
# 结果与判定（纯函数，单测直接打）
# --------------------------------------------------------------------------- #


def _result(step: str, status: str, measured: str, diff: str = "无",
            evidence: str = "无") -> dict:
    row = {"step": step, "status": status, "measured": measured,
           "diff": diff, "evidence": evidence}
    hints = failure_hints(step)
    if hints:
        row["hints"] = hints
    return row


def overall_status(rows: Iterable[dict]) -> str:
    """把若干步的判定合成一段/整场的判定：FAIL > WARN > OBSERVED > PASS > SKIP。

    有 PASS 也有 SKIP 时给 OBSERVED，不给 PASS——八步只完成了其中几步，
    这种"部分完成"正是卡59 要求不能写成整体 PASS 的场景。
    """
    statuses = [str(row.get("status") or "SKIP") for row in rows]
    if not statuses:
        return "SKIP"
    for name in ("FAIL", "WARN", "OBSERVED"):
        if name in statuses:
            return name
    if "PASS" in statuses and "SKIP" in statuses:
        return "OBSERVED"
    if "PASS" in statuses:
        return "PASS"
    return "SKIP"


def judge_pong_trace(trace: Sequence[dict], real_machine: bool) -> dict:
    """B-01 三态判定：RESET 的应答必须是 IDLE，随后 RUNNING / STEPPING 都要出现。

    ``trace`` 是 ``[{name, status, raw}]``。旧固件（B-01 前）RESET 后仍回
    RUNNING，``statuses`` 里根本看不到 0，这里必须判 FAIL，不能"看到 1 和 2
    就当成三态都对"。
    """
    statuses = [int(row.get("status", -1)) for row in trace]
    have = ",".join(IDLE_LABELS.get(value, f"未知({value})") for value in statuses) or "无"
    if 0 not in statuses:
        return _result(
            "4 PONG.status 三态", "FAIL",
            f"实际序列 {have}",
            "未观测到 IDLE：固件可能仍是 B-01 之前版本，RESET 后直接回 RUNNING",
            "; ".join(str(row.get("raw", "")) for row in trace) or "无 PONG",
        )
    if len(set(statuses)) < 3:
        return _result(
            "4 PONG.status 三态", "OBSERVED",
            f"实际序列 {have}",
            "三态未齐（缺少 RUNNING 或 STEPPING）：记录后继续下一段，不当 PASS",
            "; ".join(str(row.get("raw", "")) for row in trace) or "无 PONG",
        )
    verdict = "PASS" if real_machine else "OBSERVED"
    diff = ("无；显式停机（app_stop）不走协议，这一路仍由固件 host test 覆盖"
            if real_machine else "非真机链路：三态字节对，但不能当物理 PASS")
    return _result("4 PONG.status 三态", verdict, f"实际序列 {have}", diff,
                   "; ".join(str(row.get("raw", "")) for row in trace))


def _parse_gains(text: str) -> Optional[Tuple[float, float, float]]:
    parts = (text or "").replace(",", " ").split()
    if len(parts) != 3:
        return None
    try:
        values = tuple(float(item) for item in parts)
    except ValueError:
        return None
    if not all(math.isfinite(value) for value in values):
        return None
    return values  # type: ignore[return-value]


def _write_json(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8", newline="") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


def _read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _mean(values: Sequence[float]) -> float:
    return statistics.fmean(values) if values else 0.0


def port_identities() -> List[str]:
    """列出串口 + VID:PID，板子被拔过/COM 号变了时按它定位。"""
    try:
        from serial.tools import list_ports

        rows = []
        for port in list_ports.comports():
            vid = f"{port.vid:04X}" if port.vid is not None else "----"
            pid = f"{port.pid:04X}" if port.pid is not None else "----"
            rows.append(f"{port.device}（VID:PID={vid}:{pid}，{port.description}）")
        return rows
    except Exception:  # noqa: BLE001 - 没装 pyserial 时与"无串口"同样处理
        return []


# --------------------------------------------------------------------------- #
# 第 2 段：阶跃考卷（复用卡66 的 SP 时序与 CSV 列名）
# --------------------------------------------------------------------------- #


def pico_ports() -> List[dict]:
    """只读枚举 Raspberry Pi VID（2E8A）的串口；不打开端口、不发帧。"""
    try:
        from serial.tools import list_ports

        rows = []
        for port in list_ports.comports():
            if int(port.vid or 0) == PICO_VID:
                pid = int(port.pid or 0)
                rows.append({"device": port.device, "vid": PICO_VID, "pid": pid,
                             "description": port.description,
                             "role": PICO_PIDS.get(pid, "未知 Pico CDC")})
        return rows
    except Exception:  # noqa: BLE001 - 没装 pyserial 时按无设备处理
        return []


def pick_pico_port(ports: Sequence[dict]) -> Tuple[Optional[dict], str]:
    """挑唯一的应用 CDC；BOOTSEL / 多个候选都明说不猜。"""
    if not ports:
        return None, "没有枚举到 Raspberry Pi（VID 2E8A）串口"
    boot = [p for p in ports if int(p["pid"]) == 0x0003]
    if len(boot) == len(ports):
        return None, ("只看到 BOOTSEL（2E8A:0003）：板子在 UF2 拖拽态，不是应用 CDC；"
                      "先烧固件、松 BOOTSEL 重启后再跑")
    usable = [p for p in ports if int(p["pid"]) != 0x0003]
    if len(usable) > 1:
        names = "、".join(f"{p['device']}({p['pid']:04X})" for p in usable)
        return None, f"有多个 Pico CDC（{names}）：用 --port 指定，脚本不替你猜"
    return usable[0], ""


def build_pico_plan(port: Optional[str], baud: int, budget_min: float,
                    skip_peripherals: bool) -> str:
    """30 分钟会话的计划卡（不连链路），给主人在插板前看一眼。"""
    lines = ["# Pico 真机会话计划（卡97，30 分钟预算）", ""]
    lines.append("## 前置（缺一项就别开场）")
    lines.append("")
    lines.append("1. 卡96 固件已烧进 Pico（`mcu/pico/` 的 UF2），且 USB CDC 首联 PASS；")
    lines.append("2. 只插目标 Pico，没有第二个 2E8A 设备（多个会让脚本拒绝猜端口）；")
    lines.append("3. 主人在场：第 8 步要人工断电/上电，任何写参数的操作都要人看着；")
    lines.append("4. 负载安全：阶跃会写 SP，执行器/被控对象周围清空。")
    lines.append("")
    lines.append("## 载体")
    lines.append("")
    lines.append(f"- 端口：`{port or '（未指定，--pico 时按 VID:PID=2E8A 自动找）'}`")
    lines.append(f"- 波特率：`{baud}`（**名义值**：USB CDC 没有真实波特率，上位机设什么都通）")
    lines.append("- 识别口径：`2E8A:0005` 是本仓库 Pico 固件（卡96 实现值；MicroPython 也可能"
                 "复用同一 PID，PONG 能回 0x02 才是本固件）；`2E8A:0003` 是 BOOTSEL，"
                 "不能跑协议；`2E8A:000A` 只是旧卡面口径，不是实现值。")
    lines.append("")
    lines.append(f"## 时间预算：{budget_min:g} 分钟（硬约束，超时记 SKIP 跳下一段）")
    lines.append("")
    lines.append("| 顺序 | 段 | 分钟 | 备注 |")
    lines.append("|---|---|---|---|")
    for index, name, minutes in PICO30_SEGMENTS:
        note = ""
        if index == 1 and skip_peripherals:
            note = "步骤 5/6 标「待外设」，不强行凑"
        if index == -2:
            note = "前面超时的段用 `--only N` 补跑；补不了就如实记录"
        lines.append(f"| {index if index >= 0 else '—'} | {name} | {minutes} | {note} |")
    lines.append("")
    lines.append("## 会话内口径")
    lines.append("")
    lines.append("- 无真实被控对象时，阶跃只观察 OUT/PV 走仿真植物或悬空 ADC，报告标"
                 "「无真实被控对象，阶跃为开环演示」，不当闭环 PASS；")
    lines.append("- 第 3 段 IMC 只到 OBSERVED（卡68 口径），低置信模型默认不下发；")
    lines.append("- 第 4 段 RESET 的 PONG 必须是 IDLE，随后 RUNNING / STEPPING 要出现；")
    lines.append("- 第 8 步由人断电 10 s 再上电，脚本只比对参数是否恢复；")
    lines.append("- 任何一段失败/超时：记录后继续，收尾出报告与 defects 草稿，不用重试掩盖。")
    lines.append("")
    lines.append("## 验收（报告里能逐条对上的）")
    lines.append("")
    lines.append("- 首联复核 PASS（PONG fw_ver / PID_ACK / 遥测节拍）；")
    lines.append("- 阶跃考卷 CSV 产出（或如实写「无外设，未取得」）；")
    lines.append("- IMC OBSERVED 记录；PONG IDLE 三态确认；掉电恢复判定；")
    lines.append("- 原始数据归档 `docs/telemetry/<date>/`，报告回填 `docs/bringup.md` 主表。")
    return "\n".join(lines)


def _telemetry_rows(frames: Sequence[Tuple[float, Frame]],
                    zero: Optional[float] = None) -> List[dict]:
    rows = []
    for recv_t, frame in frames:
        if frame.type != PacketType.TELEMETRY:
            continue
        t_ms, sp, pv, out, err = unpack_telemetry(frame.payload)
        rows.append({"pc_time_s": round(recv_t - (zero if zero is not None else recv_t), 3),
                     "t_ms": t_ms, "SP": sp, "PV": pv, "OUT": out, "err": err})
    return rows


def _pump(link, rows: List[dict], seconds: float, zero: float,
          label: str, say) -> None:
    if seconds <= 0:
        return
    frames = link.collect(seconds)
    rows.extend(_telemetry_rows(frames, zero=zero))
    stats = base._telemetry_stats(frames)
    if stats.get("count"):
        say(f"  [{label}] {stats['count']} 帧，PV {stats['pv_min']:.2f}..{stats['pv_max']:.2f}，"
            f"OUT {stats['out_min']:.2f}..{stats['out_max']:.2f}")
    else:
        say(f"  [{label}] 0 帧（链路可能已断）")


def _set_sp_and_check(link, sp: float, timeout: float = 3.0) -> bool:
    link.write(encode(PacketType.SP_SET, pack_sp_set(sp)))
    deadline = time.monotonic() + max(0.5, timeout)
    seen: List[float] = []
    while time.monotonic() < deadline:
        frames = link.collect(0.25, until=lambda got: any(
            f.type == PacketType.TELEMETRY
            and abs(unpack_telemetry(f.payload)[1] - sp) <= 1e-3
            for _, f in got))
        seen.extend(unpack_telemetry(f.payload)[1] for _, f in frames
                    if f.type == PacketType.TELEMETRY)
        if seen and abs(seen[-1] - sp) <= 1e-3:
            return True
    return False


def run_step_capture(link, out_dir: str, stamp: str, sp0: float, sp1: float,
                     sp2: float, baseline_s: float, hold_s: float, tail_s: float,
                     say) -> dict:
    """SP 32 → 40 → 32 两次阶跃；产物列名与 ``card66_step_capture`` 一致。"""
    start = time.monotonic()
    first = link.collect(3.0)
    zero = first[0][0] if first else time.monotonic()
    if not base._telemetry_stats(first).get("count"):
        return {"step": "2 阶跃考卷", "status": "FAIL", "csv": "", "json": "", "rows": 0,
                "measured": "3 s 内无遥测，未开始阶跃", "sp_ok": False,
                "diff": "链路未通：先跑第 0/1 段",
                "hints": failure_hints("2 阶跃考卷")}

    rows: List[dict] = []
    events: List[dict] = []

    def mark(name: str, sp: float, ok: bool) -> None:
        events.append({"event": name, "sp": sp, "ok": ok,
                       "t_s": round(time.monotonic() - start, 3),
                       "t_ms": rows[-1]["t_ms"] if rows else None})

    ok0 = _set_sp_and_check(link, sp0)
    mark("sp0", sp0, ok0)
    say(f"  基准 SP={sp0:g} {'已生效' if ok0 else '未确认生效'}")
    rows.clear()
    _pump(link, rows, baseline_s, zero, "baseline", say)

    ok1 = _set_sp_and_check(link, sp1)
    mark("sp1", sp1, ok1)
    say(f"  阶跃 SP={sp0:g} → {sp1:g} {'已生效' if ok1 else '未确认生效'}")
    _pump(link, rows, hold_s, zero, "hold1", say)

    ok2 = _set_sp_and_check(link, sp2)
    mark("sp2", sp2, ok2)
    say(f"  回落 SP={sp1:g} → {sp2:g} {'已生效' if ok2 else '未确认生效'}")
    _pump(link, rows, hold_s, zero, "hold2", say)
    _pump(link, rows, tail_s, zero, "tail", say)

    sp_ok = bool(ok0 and ok1 and ok2)
    csv_path = os.path.join(out_dir, f"card72_step_{stamp}.csv")
    json_path = os.path.join(out_dir, f"card72_step_{stamp}.json")
    with open(csv_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["pc_time_s", "t_ms", "SP", "PV", "OUT", "err"])
        writer.writeheader()
        writer.writerows(rows)
    _write_json(json_path, {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": getattr(link, "_name", getattr(link, "name", "unknown")),
        "sp_sequence": [sp0, sp1, sp2],
        "baseline_s": baseline_s, "hold_s": hold_s, "tail_s": tail_s,
        "events": events, "rows": len(rows),
        "first_t_ms": rows[0]["t_ms"] if rows else None,
        "last_t_ms": rows[-1]["t_ms"] if rows else None,
        "duration_s": round(time.monotonic() - start, 3),
        "csv": os.path.basename(csv_path),
        "note": "卡72 第 2 段；真机 CSV 才可作阶跃辨识正样本，非真机只验证时序",
    })

    if not rows:
        status, measured = "FAIL", "阶跃过程中没有收到遥测"
    elif not sp_ok:
        status, measured = "FAIL", f"{len(rows)} 行，但 SP 下发未全部确认生效"
    else:
        status = "PASS" if getattr(link, "_name", "").startswith(("COM", "/dev/")) else "OBSERVED"
        measured = (f"SP {sp0:g}→{sp1:g}→{sp2:g}，{len(rows)} 行，"
                    f"{rows[-1]['pc_time_s']:.1f}s；CSV={os.path.basename(csv_path)}")
    diff = "无" if status in ("PASS", "OBSERVED") else "SP 未生效或遥测中断；用 --only 2 重跑"
    return {"step": "2 阶跃考卷", "status": status, "csv": csv_path, "json": json_path,
            "rows": len(rows), "measured": measured, "diff": diff, "sp_ok": sp_ok,
            "hints": failure_hints("2 阶跃考卷")}


# --------------------------------------------------------------------------- #
# 第 3 段：辨识 → IMC（纯函数先算，下发和录制在 Session 里）
# --------------------------------------------------------------------------- #


def identify_and_advise(csv_path: str, level: str = "中",
                        form: str = "simc") -> dict:
    """读第 2 段 CSV 做辨识；不可辨识时降级到定性模型并明确标注。"""
    if not csv_path or not os.path.exists(csv_path):
        raise IdentDataError(f"找不到第 2 段阶跃 CSV：{csv_path}")
    series = load_csv(csv_path)
    result = identify_series(series)
    payload = result.to_dict()
    degraded = False
    reason = ""
    try:
        model = imc.model_from_ident(payload)
    except ValueError as exc:
        degraded = True
        reason = str(exc)
        model = imc.qualitative_model()
    advice = imc.advise(model, level=level, form=form)
    return {
        "ident": payload,
        "model": model.as_dict(),
        "advice": advice.as_dict(),
        "degraded": degraded,
        "degrade_reason": reason,
    }


def observed_step_metrics(rows: Sequence[dict], base_sp: float, step: float) -> dict:
    """从第 3 段响应里算"看到了什么"，只作 OBSERVED 描述，不冒充验证级指标。"""
    pv = [float(row["PV"]) for row in rows]
    sp = [float(row["SP"]) for row in rows]
    if not pv:
        return {"samples": 0}
    before = [row for row in rows if abs(float(row["SP"]) - base_sp) <= 1e-3]
    after = [row for row in rows if abs(float(row["SP"]) - (base_sp + step)) <= 1e-3]
    pv_before = _mean([float(row["PV"]) for row in before])
    pv_after = _mean([float(row["PV"]) for row in after])
    peak = max(pv)
    overshoot = max(0.0, (peak - (base_sp + step)) / abs(step) * 100.0) if step else 0.0
    final = pv_after if after else pv[-1]
    return {
        "samples": len(pv),
        "sp_min": min(sp), "sp_max": max(sp),
        "pv_before": round(pv_before, 4),
        "pv_after": round(pv_after, 4),
        "pv_peak": round(peak, 4),
        "overshoot_pct": round(overshoot, 2),
        "final": round(final, 4),
        "delta": round(final - pv_before, 4),
    }


# --------------------------------------------------------------------------- #
# 会话
# --------------------------------------------------------------------------- #


class Session:
    """五段整合会话。``link`` / ``ask`` / ``say`` 全部注入，便于离线单测。"""

    def __init__(self, link, ask, say, out_dir: str, real_machine: bool,
                 only: Sequence[int] = (0, 1, 2, 3, 4), operator: str = "",
                 port: Optional[str] = None, baud: int = 115200,
                 tcp: Optional[str] = None, session_file: Optional[str] = None,
                 loopback: bool = False, rehearsal: bool = False,
                 sp0: float = 32.0, sp1: float = 40.0, sp2: float = 32.0,
                 baseline_s: float = 60.0, hold_s: float = 240.0,
                 tail_s: float = 60.0, telemetry_s: float = 20.0,
                 imc_step: float = 5.0, imc_hold_s: float = 180.0,
                 carrier: str = "", budget_s: float = 0.0,
                 skip_peripherals: bool = False) -> None:
        self.link = link
        self.ask = ask
        self.say = say
        self.out_dir = out_dir
        self.real_machine = real_machine
        self.only = tuple(sorted({int(item) for item in only}))
        self.operator = operator
        self.port = port
        self.baud = baud
        self.tcp = tcp
        self.session_file = session_file
        self.loopback = loopback
        self.rehearsal = bool(rehearsal)
        self.sp0, self.sp1, self.sp2 = sp0, sp1, sp2
        self.baseline_s, self.hold_s, self.tail_s = baseline_s, hold_s, tail_s
        self.telemetry_s = telemetry_s
        self.imc_step, self.imc_hold_s = imc_step, imc_hold_s
        self.carrier = carrier
        self.budget_s = float(budget_s or 0.0)
        self.deadline: Optional[float] = None
        self.skip_peripherals = bool(skip_peripherals)

        self.stamp = time.strftime("%Y%m%d_%H%M%S")
        if rehearsal:
            self.mode = "非真机（TCP 全流程预演，固定短时；仅验证脚本与判定）"
        else:
            self.mode = "真机" if real_machine else "非真机（TCP 离线模拟器，仅验证脚本）"
        if carrier:
            self.mode = f"{self.mode}｜载体：{carrier}"
        self.state: dict = {
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": self.mode,
            "operator": operator,
            "rehearsal": self.rehearsal,
            "original": {},
            "current": {},
            "segments": {},
            "artifacts": {},
        }
        self.results: List[dict] = []
        self.steps: List[dict] = []
        self.baseline_sp: Optional[float] = None
        self.wizard = guide.Wizard(link=link, ask=ask, say=say, out_dir=out_dir,
                                   real_machine=real_machine, port=port, baud=baud,
                                   tcp=tcp)
        if session_file and os.path.exists(session_file):
            try:
                self.state.update(_read_json(session_file))
            except (OSError, ValueError) as exc:
                self.say(f"  !! 会话文件读不出来，按新会话继续：{exc}")
        if self.state.get("operator"):
            self.operator = str(self.state["operator"])
        if self.state.get("rehearsal"):
            self.rehearsal = True

    # ---- 小工具 ---------------------------------------------------------- #

    def _save(self) -> None:
        if not self.session_file:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.session_file)), exist_ok=True)
        self.state["mode"] = self.mode
        self.state["operator"] = self.operator
        self.state["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write_json(self.session_file, self.state)

    def _record(self, name: str, payload: dict) -> None:
        row = {"step": name, "t_wall": time.strftime("%Y-%m-%d %H:%M:%S"),
               "t_mono": round(time.monotonic(), 3)}
        row.update(payload)
        self.steps.append(row)

    def _choice(self, prompt: str, allowed: Tuple[str, ...], default: str) -> str:
        while True:
            raw = (self.ask(prompt) or "").strip().lower()
            if not raw:
                return default
            if raw in allowed:
                return raw
            self.say(f"  只认 {'/'.join(allowed)}（回车={default}）")

    def _announce_hints(self, row: dict) -> None:
        """FAIL 时把该步的三条先查打印出来；报告里也会带。"""
        if row.get("status") != "FAIL":
            return
        hints = list(row.get("hints") or failure_hints(str(row.get("step", ""))))
        if not hints:
            return
        self.say("  失败先查三条：")
        for index, hint in enumerate(hints, 1):
            self.say(f"    {index}) {hint}")

    def _sync_wizard(self) -> None:
        """向导重开过链路就把旧链路已采的帧接过去，并让会话指向新链路。"""
        old = self.link
        if self.wizard.link is not old:
            try:
                self.wizard.link.records = list(old.records) + list(self.wizard.link.records)
            except AttributeError:
                pass
            self.link = self.wizard.link
            self.wizard.link = self.link

    def _drain_wizard_steps(self) -> None:
        if self.wizard.steps:
            self.steps.extend(self.wizard.steps)
            self.wizard.steps = []

    def _ping_status(self, timeout: float = 1.5) -> Optional[int]:
        pongs, _all = self.link.transact(base.GOLDEN_PING, (PacketType.PONG,),
                                         timeout=timeout)
        if not pongs:
            return None
        return int(unpack_pong(pongs[0].payload)[1])

    def _sample(self, seconds: float = 1.5) -> dict:
        return guide.sample(self.link.collect(seconds))

    def _restore(self) -> dict:
        """收尾回写：SP 一定能恢复；PID 只有人填了原值才能恢复。"""
        restored = {"sp": False, "pid": False}
        baseline = self.baseline_sp
        if baseline is not None:
            try:
                restored["sp"] = _set_sp_and_check(self.link, float(baseline), timeout=2.0)
            except Exception as exc:  # noqa: BLE001 - 恢复失败只记录，不掩盖主结果
                self.say(f"  !! 恢复 SP 失败：{exc}")
        gains = self.state.get("original", {}).get("gains")
        if gains and len(gains) == 3 and baseline is not None:
            try:
                self.link.write(encode(PacketType.PID_SET,
                                      pack_pid_set(float(gains[0]), float(gains[1]),
                                                   float(gains[2]), float(baseline))))
                self.link.collect(0.5)
                restored["pid"] = True
            except Exception as exc:  # noqa: BLE001
                self.say(f"  !! 恢复原 PID 失败：{exc}")
        self.say(f"  收尾回写：SP {'已恢复' if restored['sp'] else '未恢复'}"
                 f"（{baseline if baseline is not None else '未知'}）；"
                 f"PID {'已恢复' if restored['pid'] else '未回滚'}")
        return restored

    def _budget_left(self) -> Optional[float]:
        """剩余秒数；没设预算返回 None（不限制）。"""
        if self.deadline is None:
            return None
        return self.deadline - time.monotonic()

    def _skip_for_budget(self, index: int) -> dict:
        """预算用尽：记 SKIP 行，不执行该段；报告里能看出是"没时间"不是"失败"。"""
        name = f"{index} {SEGMENTS[index]}"
        row = _result(name, "SKIP",
                      f"时间预算用尽（--budget-min {self.budget_s / 60:g}）：本段未执行",
                      "另开一次会话用 --only 补跑；不要把 SKIP 写成失败或通过")
        self._record(name, {"result": row, "budget_skipped": True})
        self.state.setdefault("segments", {})[str(index)] = {
            "status": "SKIP", "budget_skipped": True, "rows": [row],
        }
        self.say(f"  !! 预算用尽，第 {index} 段（{SEGMENTS[index]}）跳过未执行")
        self._save()
        return row

    # ---- 第 0 段 --------------------------------------------------------- #

    def preflight(self) -> bool:
        self.say("=" * 72)
        self.say("真机会话整合包（卡72）—— 五段一条会话；任何一段失败可 --only 重跑")
        self.say("=" * 72)
        self.say(f"链路：{getattr(self.link, '_name', '') or '(已打开)'}")
        self.say(f"模式：{self.mode}")
        self.say("安全提示：第 3/6/7 步会改 PID/SP、驱动执行器。先确认负载周围安全。")

        if not self.operator:
            name = (self.ask("操作人（写进报告，可留空回车）：") or "").strip()
            self.operator = name or "无（未填写）"
        self.state["operator"] = self.operator

        current_gains = self.state.get("original", {}).get("gains")
        if not current_gains:
            raw = (self.ask("当前 PID 增益 Kp Ki Kd（空格分隔，留空=不记录/不回滚）：") or "").strip()
            gains = _parse_gains(raw)
            if gains:
                self.state["original"]["gains"] = list(gains)
                self.say(f"  已记录原增益 Kp={gains[0]:g} Ki={gains[1]:g} Kd={gains[2]:g}")
            elif raw:
                self.say("  没解析出三个数，按未记录处理（报告会标'原增益未知'）")

        pongs, _all = self.link.transact(base.GOLDEN_PING, (PacketType.PONG,), timeout=1.5)
        if not pongs:
            self.say("  !! 1.5 s 内没有 PONG：先查端口/波特率/固件是否在跑。")
            self.state["current"] = {"pong": False}
            return False
        fw_ver, status = unpack_pong(pongs[0].payload)
        major, minor = parse_fw_version(fw_ver)
        sample = self._sample(3.0)
        if not sample.get("count"):
            self.say("  !! 3 秒内没有遥测：PONG 有但遥测没上报，先查第 4 步节拍。")
            self.state["current"] = {"pong": True, "fw_ver": fw_ver, "status": status}
            return False
        self.baseline_sp = float(sample["sp_last"])
        self.state["current"] = {
            "pong": True, "fw_ver": fw_ver, "fw_major": major, "fw_minor": minor,
            "status": status, "sp": self.baseline_sp, "pv": sample["pv_last"],
            "out": sample["out_last"], "frames": sample["count"], "t_wall":
            time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        measured = (f"PONG fw_ver=0x{fw_ver:02X}（v{major}.{minor}）"
                    f"status={status}（{IDLE_LABELS.get(status, '未知')}）；"
                    f"SP={sample['sp_last']:.2f} PV={sample['pv_last']:.2f} "
                    f"OUT={sample['out_last']:.2f}；{sample['count']} 帧/3s")
        self.say("  " + measured)
        row = _result("0 前置", "PASS" if self.real_machine else "OBSERVED", measured,
                      "无" if self.real_machine else "非真机链路：只证明脚本与协议通路",
                      pongs[0].payload.hex())
        self._record("0 前置", {"verdict": row, "current": self.state["current"]})
        if 0 in self.only:
            self.results.append(row)
        self._save()
        return True

    # ---- 第 1 段 --------------------------------------------------------- #

    def segment_bringup(self) -> List[dict]:
        self.say("\n[1] 八步自测（卡34/48/59）：1–4 自动、5/6 向导、7 自动阶跃、8 掉电向导")
        rows: List[dict] = []
        allow = self._choice(
            "  第 3/6/7 步会写 PID/SP 并驱动执行器，负载安全确认？(y/n，默认 n)",
            ("y", "n"), "n") == "y"

        if self.loopback:
            rows.append(base.step1_loopback(self.link))
        else:
            rows.append(_result("1 UART 回环", "SKIP", "未传 --loopback（TX-RX 未短接）",
                                "需要时把 TX-RX 短接后用 --only 1 重跑"))
        rows.append(base.step2_ping(self.link))
        if allow:
            rows.append(base.step3_pid_set(self.link))
            rows.append(base.step4_telemetry(self.link, self.telemetry_s))
        else:
            rows.append(_result("3 参数下发 ACK", "SKIP", "用户未确认负载安全",
                                "确认后重跑 --only 1"))
            rows.append(base.step4_telemetry(self.link, self.telemetry_s))

        if self.skip_peripherals:
            sensor = False
            self.say("  第 5 步：按 --skip-peripherals 标「待外设」（Pico 裸板没有传感器）")
        else:
            sensor = self._choice("  第 5 步需要传感器/可改变的被测量，具备吗？(y/n，默认 n)",
                                  ("y", "n"), "n") == "y"
        if sensor:
            verdict = self.wizard.step5()
            self._sync_wizard()
            self._drain_wizard_steps()
            rows.append(verdict)
        else:
            rows.append(_result("5 反馈 PV", "SKIP", "无传感器/无可改变被测量，未执行",
                                "接传感器后用 --only 1 重跑（卡59 已确认当前无硬件）"))

        if self.skip_peripherals:
            rows.append(_result("6 输出 OUT", "SKIP",
                                "Pico 裸板无执行器/负载，按 --skip-peripherals 标「待外设」",
                                "接执行器后重跑 --only 1；不要用 GPIO 空转冒充 OUT 验证"))
        elif allow:
            verdicts = self.wizard.step6()
            self._sync_wizard()
            self._drain_wizard_steps()
            rows.extend(verdicts)
        else:
            rows.append(_result("6 输出 OUT", "SKIP", "用户未确认负载安全，未驱动执行器",
                                "确认后重跑 --only 1"))

        if allow:
            rows.append(base.step7_step(self.link))
        else:
            rows.append(_result("7 闭环阶跃", "SKIP", "用户未确认负载安全，未发 STEP_START",
                                "确认后重跑 --only 1"))

        verdict = self.wizard.step8()
        self._sync_wizard()
        self._drain_wizard_steps()
        rows.append(verdict)

        if not self.real_machine:
            # bringup_check 的 2/3/4/7 步在 TCP 下也回 PASS；会话这一层统一降级，
            # 免得报告把"模拟器协议对"写成物理 PASS（卡59 的核心教训）。
            for row in rows:
                if row.get("status") == "PASS":
                    row["status"] = "OBSERVED"
                    note = "非真机链路：协议通路成立，但不能当物理 PASS"
                    row["diff"] = note if row.get("diff") == "无" else f"{row.get('diff')}；{note}"

        for row in rows:
            self._announce_hints(row)
        restored = self._restore()
        for row in rows:
            self._record("1 八步", {"verdict": row, "restored": restored})
        self._save()
        return rows

    # ---- 第 2 段 --------------------------------------------------------- #

    def segment_step_capture(self) -> dict:
        self.say("\n[2] 阶跃考卷（卡66）：SP 32 → 40 → 32，两次阶跃全程录制")
        self.say(f"  基线 {self.baseline_s:g}s / 保持 {self.hold_s:g}s ×2 / 尾段 {self.tail_s:g}s")
        result = run_step_capture(
            self.link, self.out_dir, self.stamp, self.sp0, self.sp1, self.sp2,
            self.baseline_s, self.hold_s, self.tail_s, self.say)
        self._announce_hints(result)
        self._record("2 阶跃考卷", {"result": result})
        self.state["segments"]["2"] = {
            "status": result["status"], "rows": result["rows"],
            "csv": result.get("csv", ""), "json": result.get("json", ""),
            "sp_sequence": [self.sp0, self.sp1, self.sp2],
        }
        self._save()
        return result

    # ---- 第 3 段 --------------------------------------------------------- #

    def segment_imc(self) -> dict:
        self.say("\n[3] IMC 参数真机验证（卡68）：第 2 段辨识 → 算 IMC → 下发 → 录制")
        prior = self.state.get("segments", {}).get("2", {})
        csv_path = prior.get("csv") or ""
        if not csv_path or not os.path.exists(csv_path):
            csv_path = os.path.join(self.out_dir, f"card72_step_{self.stamp}.csv")
        if not os.path.exists(csv_path):
            row = _result("3 IMC 验证", "FAIL", "找不到第 2 段阶跃 CSV",
                          "先跑第 2 段；本段不从头重来", "无数据")
            self._record("3 IMC", {"result": row})
            self.state["segments"]["3"] = {"status": "FAIL", "reason": "no_csv"}
            self._save()
            return row

        try:
            analysis = identify_and_advise(csv_path)
        except (IdentDataError, ValueError) as exc:
            row = _result("3 IMC 验证", "FAIL", f"辨识失败：{exc}",
                          "检查第 2 段 CSV 是否完整；用 --only 2 重跑", csv_path)
            self._record("3 IMC", {"result": row})
            self.state["segments"]["3"] = {"status": "FAIL", "reason": str(exc)}
            self._save()
            return row

        advice = analysis["advice"]
        params = advice["params"]
        model = analysis["model"]
        degraded = analysis["degraded"]
        self.say(f"  模型：{model['kind']} K={model['k']:.4g} τ={model['tau']:.4g}s "
                 f"L={model['l']:.4g}s status={model['status']}")
        if degraded:
            self.say(f"  !! 辨识不可用，降级到定性模型：{analysis['degrade_reason']}")
        self.say(f"  IMC/{params['form']}：Kp={params['kp']:.4g} Ki={params['ki']:.4g} "
                 f"Kd={params['kd']:.4g} λ={params['lam']:.4g}s")
        self.say(f"  置信：{advice['confidence']}；usable_for_tuning={advice['usable_for_tuning']}")
        self.say("  " + imc.sensitivity_text(advice["sensitivity"]))
        if not advice["usable_for_tuning"]:
            self.say("  !! 低置信/定性模型：默认不下发；确要试，请明确回答 y。")

        default = "y" if advice["usable_for_tuning"] else "n"
        send = self._choice(f"  下发这组 IMC 参数做一次响应记录？(y/n，默认 {default})",
                            ("y", "n"), default) == "y"
        if not send:
            row = _result("3 IMC 验证", "SKIP",
                          f"模型 status={model['status']}，用户未下发 IMC 参数",
                          "低置信模型默认不下发；需要时重跑 --only 3 并显式 y",
                          json.dumps(analysis, ensure_ascii=False))
            self._record("3 IMC", {"analysis": analysis, "result": row})
            self.state["segments"]["3"] = {"status": "SKIP", "analysis": analysis}
            self._save()
            return row

        base_sp = float(self.baseline_sp if self.baseline_sp is not None else self.sp0)
        self.link.write(encode(PacketType.PID_SET,
                              pack_pid_set(params["kp"], params["ki"], params["kd"], base_sp)))
        ack = self.link.collect(1.0, until=lambda got: any(
            f.type in (PacketType.PID_ACK, PacketType.ERROR) for _, f in got))
        self.say(f"  PID_SET 已下发（SP 保持 {base_sp:.2f}），ACK/ERROR {len(ack)} 帧")

        rows: List[dict] = []
        _pump(self.link, rows, 5.0, time.monotonic(), "imc-baseline", self.say)
        _set_sp_and_check(self.link, base_sp + self.imc_step)
        _pump(self.link, rows, self.imc_hold_s, time.monotonic(), "imc-hold", self.say)
        _set_sp_and_check(self.link, base_sp)
        _pump(self.link, rows, 5.0, time.monotonic(), "imc-restore", self.say)

        metrics = observed_step_metrics(rows, base_sp, self.imc_step)
        measured = (f"模型 {model['kind']} K={model['k']:.3g} τ={model['tau']:.3g}s "
                    f"L={model['l']:.3g}s；IMC Kp={params['kp']:.4g} "
                    f"Ki={params['ki']:.4g} Kd={params['kd']:.4g}；"
                    f"SP {base_sp:.2f}→{base_sp + self.imc_step:.2f}，"
                    f"PV {metrics.get('pv_before', 0):.3f}→{metrics.get('final', 0):.3f}"
                    f"（Δ={metrics.get('delta', 0):+.3f}，峰值 {metrics.get('pv_peak', 0):.3f}）")
        row = _result("3 IMC 验证", "OBSERVED", measured,
                      "卡68 口径只到 OBSERVED：模型仍非验证级，不能写成 PASS",
                      json.dumps(analysis, ensure_ascii=False))
        self._announce_hints(row)
        self._record("3 IMC", {"analysis": analysis, "metrics": metrics,
                               "rows": len(rows), "result": row})
        self.state["segments"]["3"] = {
            "status": "OBSERVED", "analysis": analysis, "metrics": metrics,
            "rows": len(rows), "csv": csv_path,
        }
        self._save()
        return row

    # ---- 第 4 段 --------------------------------------------------------- #

    def segment_pong(self) -> dict:
        self.say("\n[4] PONG.status 三态（B-01）：RESET→IDLE、运行→RUNNING、阶跃→STEPPING")
        trace: List[dict] = []

        def add(name: str, status: Optional[int], raw: str = "") -> None:
            trace.append({"name": name, "status": -1 if status is None else int(status),
                          "raw": raw})

        pongs, _all = self.link.transact(encode(PacketType.RESET, pack_reset()),
                                         (PacketType.PONG,), timeout=1.5)
        if pongs:
            status = int(unpack_pong(pongs[-1].payload)[1])
            add("RESET", status, pongs[-1].payload.hex())
        else:
            add("RESET", None)

        status = self._ping_status(2.0)
        add("PING-after-reset", status)
        # 上电/复位后，首拍可能还没跑；给一拍时间再补一次。补到 RUNNING 就替换上一条，
        # 避免报告里出现 "IDLE,IDLE,RUNNING" 这种看不出先后意义的重复。
        if status == 0:
            time.sleep(0.15)
            retry = self._ping_status(1.5)
            if retry != 0 and trace:
                trace[-1]["name"] = "PING-after-reset（首拍后）"
                trace[-1]["status"] = retry
                status = retry
            else:
                add("PING-after-reset-retry", retry)

        self.link.write(encode(PacketType.STEP_START, pack_step_start(5.0, 2000)))
        events = self.link.collect(1.0, until=lambda got: any(
            f.type == PacketType.STEP_EVENT for _, f in got))
        step_events = [(round(t, 3), unpack_step_event(f.payload)[0])
                       for t, f in events if f.type == PacketType.STEP_EVENT]
        # STEP_EVENT 是阶跃状态机事件，不是 PONG.status；不要拿它冒充三态观测。
        # 真正的三态只认 RESET / PING 的 PONG 应答。
        status = self._ping_status(1.5)
        add("PING-after-step-start", status)

        self.link.write(encode(PacketType.STEP_STOP, pack_step_stop()))
        self.link.collect(0.4, until=lambda got: any(
            f.type == PacketType.STEP_EVENT for _, f in got))
        status = self._ping_status(1.5)
        add("PING-after-step-stop", status)

        verdict = judge_pong_trace(trace, self.real_machine)
        self.say(f"  {verdict['status']}：{verdict['measured']}")
        if verdict["status"] != "PASS":
            self.say(f"  下一步：{verdict['diff']}")
        self._announce_hints(verdict)
        self._record("4 PONG", {"trace": trace, "step_events": step_events,
                                "verdict": verdict})
        self.state["segments"]["4"] = {"status": verdict["status"], "trace": trace,
                                       "step_events": step_events}
        self._save()
        return verdict

    # ---- 报告与收尾 ------------------------------------------------------- #

    def _report_rows(self) -> dict:
        seg1 = self.state.get("segments", {}).get("1", {}).get("rows", [])
        return {"bringup": seg1}

    def _guide_status(self, step: str) -> str:
        """报告用：把本次会话状态映射到预演覆盖表。"""
        if step == "0 前置":
            return "OBSERVED" if self.state.get("current") else "SKIP"
        if step == "2 阶跃考卷":
            return str(self.state.get("segments", {}).get("2", {}).get("status", "SKIP"))
        if step == "3 IMC 验证":
            return str(self.state.get("segments", {}).get("3", {}).get("status", "SKIP"))
        if step == "4 PONG.status 三态":
            return str(self.state.get("segments", {}).get("4", {}).get("status", "SKIP"))
        for row in self.state.get("segments", {}).get("1", {}).get("rows", []):
            if row.get("step") == step:
                return str(row.get("status", "SKIP"))
        return "SKIP"

    def build_report(self) -> str:
        state = self.state
        seg1 = state.get("segments", {}).get("1", {})
        step_rows = seg1.get("rows", [])
        seg2 = state.get("segments", {}).get("2", {})
        seg3 = state.get("segments", {}).get("3", {})
        seg4 = state.get("segments", {}).get("4", {})
        current = state.get("current", {})
        original = state.get("original", {})
        lines: List[str] = []
        lines.append("# 真机会话整合执行包报告（卡72）")
        lines.append("")
        lines.append(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"- 模式：**{self.mode}**")
        lines.append(f"- 链路：`{getattr(self.link, '_name', '') or '未记录'}`")
        if self.carrier:
            lines.append(f"- 载体：{self.carrier}")
            if self.real_machine and ("Pico" in self.carrier or "pico" in self.carrier):
                lines.append("- 波特率：`115200` **名义值**（USB CDC 没有真实波特率，"
                             "上位机设什么都通，不要用它判断链路质量）")
        budget = state.get("budget") or {}
        if budget:
            seg_skips = [k for k, v in state.get("segments", {}).items()
                         if isinstance(v, dict) and v.get("budget_skipped")]
            lines.append(f"- 时间预算：{budget.get('minutes', 0):g} 分钟"
                         f"（{budget.get('started_at', '')} 起）；"
                         f"因预算跳过段：{('、'.join(seg_skips) if seg_skips else '无')}")
        lines.append(f"- 操作人：{self.operator or '无（未填写）'}")
        lines.append(f"- 会话文件：`{self.session_file or '未指定'}`")
        lines.append(f"- 前置：{json.dumps(current, ensure_ascii=False)}")
        if original.get("gains"):
            lines.append(f"- 原 PID：Kp={original['gains'][0]:g} Ki={original['gains'][1]:g} "
                         f"Kd={original['gains'][2]:g}")
        else:
            lines.append("- 原 PID：**未记录**（第 3 段覆盖后无法自动回滚）")
        restored = state.get("restored", {})
        lines.append(f"- 收尾回写：SP={'已恢复' if restored.get('sp') else '未恢复'}；"
                     f"PID={'已恢复' if restored.get('pid') else '未回滚'}")
        lines.append("")
        if not self.real_machine:
            lines.append("> **非真机链路**：以下全部只能判 OBSERVED/SKIP，不能当物理 PASS，"
                         "不能把模拟器数字贴进 §8.3 的 PASS 行。")
            lines.append("")

        if self.rehearsal:
            lines.append("## 预演覆盖表（模拟器能验什么 / 插板还要做什么）")
            lines.append("")
            lines.append("| 项 | 本次预演 | 模拟器能预验 | 真机专属 |")
            lines.append("| --- | --- | --- | --- |")
            for item in STEP_GUIDE:
                lines.append(f"| {item['step']} | {self._guide_status(item['step'])} | "
                             f"{item['sim']} | {item['real']} |")
            lines.append("")
            lines.append("> 本表是卡94 的预演账本：模拟器口径 PASS/OBSERVED 只证明命令序列、"
                         "协议字节和判定逻辑走通，**不等于真机物理 PASS**。")
            lines.append("")

        lines.append("## 五张历史卡验收表（一次回填）")
        lines.append("")
        lines.append("| 历史卡 | 验收项 | 判定 | 实测证据 | 人工确认人 / 时间 |")
        lines.append("| --- | --- | --- | --- | --- |")
        bringup_status = overall_status(step_rows) if step_rows else "SKIP"
        bringup_evidence = "；".join(
            f"{row['step']}={row['status']}" for row in step_rows) or "未执行"
        lines.append(f"| 卡34/48/59 | 八步 1–8（5/6/8 向导、7 阶跃） | {bringup_status} | "
                     f"{bringup_evidence} | {self.operator} / {time.strftime('%Y-%m-%d %H:%M')} |")
        lines.append(f"| 卡66 | 真机阶跃考卷 32→40→32 | {seg2.get('status', 'SKIP')} | "
                     f"{seg2.get('rows', 0)} 行；`{os.path.basename(seg2.get('csv', ''))}` | "
                     f"{self.operator} / {time.strftime('%Y-%m-%d %H:%M')} |")
        lines.append(f"| 卡68 | IMC 参数真机验证（OBSERVED） | {seg3.get('status', 'SKIP')} | "
                     f"{seg3.get('rows', 0)} 行；模型 {seg3.get('analysis', {}).get('model', {}).get('status', '无')} | "
                     f"{self.operator} / {time.strftime('%Y-%m-%d %H:%M')} |")
        lines.append(f"| 卡69 / B-01 | PONG.status 三态 | {seg4.get('status', 'SKIP')} | "
                     f"{' → '.join(IDLE_LABELS.get(row.get('status'), '?') for row in seg4.get('trace', [])) or '未执行'} | "
                     f"{self.operator} / {time.strftime('%Y-%m-%d %H:%M')} |")
        lines.append(f"| aada70a | H750 USART1 修正回烧（可选） | SKIP | 低优先级可选；WCH-Link 不在位，"
                     f"本会话默认不做 | 无（未执行） |")
        lines.append("")

        lines.append("## 第 1 段：八步明细")
        lines.append("")
        lines.append("| 步 | 判定 | 实测证据 | 差异 / 下一步 |")
        lines.append("| --- | --- | --- | --- |")
        if step_rows:
            for row in step_rows:
                diff = str(row.get("diff", ""))
                if row.get("status") == "FAIL" and row.get("hints"):
                    diff = f"{diff}；先查：{' / '.join(row['hints'])}"
                lines.append(f"| {row.get('step', '')} | {row.get('status', '')} | "
                             f"{row.get('measured', '')} | {diff} |")
        else:
            lines.append("| （未执行） | SKIP | 本次未跑第 1 段 | 用 --only 1 重跑 |")
        lines.append("")

        lines.append("## 失败分支预案（脚本内置，每步先查三条）")
        lines.append("")
        lines.append("| 步 | 先查 1 | 先查 2 | 先查 3 |")
        lines.append("| --- | --- | --- | --- |")
        for item in STEP_GUIDE:
            checks = list(item["checks"]) + ["", "", ""]
            lines.append(f"| {item['step']} | {checks[0]} | {checks[1]} | {checks[2]} |")
        lines.append("")

        lines.append("## 第 2/3/4 段明细")
        lines.append("")
        for label, segment in (("2 阶跃考卷", seg2), ("3 IMC", seg3), ("4 PONG", seg4)):
            lines.append(f"### {label}")
            lines.append("")
            lines.append(f"- 判定：{segment.get('status', 'SKIP')}")
            if segment.get("csv"):
                lines.append(f"- 数据：`{segment['csv']}`")
            if segment.get("analysis"):
                analysis = segment["analysis"]
                lines.append(f"- 辨识：`{json.dumps(analysis.get('ident', {}), ensure_ascii=False)}`")
                lines.append(f"- IMC：`{json.dumps(analysis.get('advice', {}).get('params', {}), ensure_ascii=False)}`")
                lines.append(f"- 降级：{analysis.get('degraded')}；{analysis.get('degrade_reason', '')}")
            if segment.get("metrics"):
                lines.append(f"- 实测：`{json.dumps(segment['metrics'], ensure_ascii=False)}`")
            if segment.get("trace"):
                lines.append(f"- 三态序列：`{json.dumps(segment['trace'], ensure_ascii=False)}`")
            if segment.get("step_events"):
                lines.append(f"- 阶跃事件：`{json.dumps(segment['step_events'], ensure_ascii=False)}`")
            lines.append("")

        lines.append("## 收尾")
        lines.append("")
        lines.append(f"- 原始帧：`{os.path.basename(state.get('artifacts', {}).get('frames', ''))}`")
        lines.append(f"- 遥测 CSV：`{os.path.basename(state.get('artifacts', {}).get('telemetry', ''))}`")
        lines.append(f"- 该报告可直接作为 `docs/bringup.md` §8.5 的会话记录；"
                     f"PASS 行才可贴进 §8.3，非真机/OBSERVED 不得贴成 PASS。")
        lines.append("")
        return "\n".join(lines)

    def _write_defects(self, fails: Sequence[dict]) -> str:
        if not fails:
            return ""
        path = os.path.join(self.out_dir, f"real_session_defects_{self.stamp}.md")
        lines = ["# 卡72 会话发现的缺陷草稿", "",
                 "> 本文件由 `tools/real_session.py` 自动生成，**没有修改任何产品代码**。", "",
                 "| 段 | 失败项 | 实测 | 差异 / 先查方向 |", "| --- | --- | --- | --- |"]
        for row in fails:
            diff = str(row.get("diff", ""))
            if row.get("hints"):
                diff = f"{diff}；先查：{' / '.join(row['hints'])}"
            lines.append(f"| {row.get('segment', '')} | {row.get('step', '')} | "
                         f"{row.get('measured', '')} | {diff} |")
        lines.append("")
        lines.append("请人工审核后登记 `docs/BUGS.md`；会话纪律是只验证与记录，不在本卡修代码。")
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write("\n".join(lines))
        return path

    def _finish(self) -> int:
        artifacts = self.state.setdefault("artifacts", {})
        restored = self._restore()
        self.state["restored"] = restored
        frames_path = os.path.join(self.out_dir, f"real_session_frames_{self.stamp}.jsonl")
        telemetry_path = os.path.join(self.out_dir, f"real_session_telemetry_{self.stamp}.csv")
        steps_path = os.path.join(self.out_dir, f"real_session_steps_{self.stamp}.jsonl")
        report_path = os.path.join(self.out_dir, f"real_session_report_{self.stamp}.md")
        base.write_frames(self.link, frames_path)
        base.write_telemetry(self.link, telemetry_path)
        with open(steps_path, "w", encoding="utf-8", newline="") as handle:
            for row in self.steps:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        artifacts.update({"frames": frames_path, "telemetry": telemetry_path,
                          "steps": steps_path, "report": report_path})
        text = self.build_report()
        with open(report_path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        self._save()

        fails = []
        for segment, payload in self.state.get("segments", {}).items():
            rows = payload.get("rows", []) if isinstance(payload, dict) else []
            if not isinstance(rows, list):
                rows = []
            for row in rows:
                if isinstance(row, dict) and row.get("status") == "FAIL":
                    fails.append({"segment": SEGMENTS.get(int(segment), segment), **row})
            if isinstance(payload, dict) and payload.get("status") == "FAIL" and not payload.get("rows"):
                segment_name = SEGMENTS.get(int(segment), segment)
                fails.append({"segment": segment_name,
                              "step": segment_name,
                              "measured": payload.get("measured", "见报告"),
                              "diff": payload.get("diff", "见报告"),
                              "hints": failure_hints(f"{segment} {segment_name}")})
        defects = self._write_defects(fails)
        if defects:
            artifacts["defects"] = defects
            self._save()
            self.say(f"  发现 {len(fails)} 条 FAIL，草稿写到 {defects}（请人工登记 BUGS）")
        self.say(f"  报告：{report_path}")
        self.say(f"  原始帧：{frames_path}")
        self.say(f"  遥测：{telemetry_path}")
        return 1 if fails else 0

    # ---- 主流程 ----------------------------------------------------------- #

    def run(self) -> int:
        os.makedirs(self.out_dir, exist_ok=True)
        if not self.session_file:
            self.session_file = os.path.join(self.out_dir, f"real_session_{self.stamp}.json")
            self.state["session_file"] = self.session_file
        if not self.preflight():
            self._save()
            return 2

        if self.budget_s > 0:
            self.deadline = time.monotonic() + self.budget_s
            self.state["budget"] = {
                "minutes": round(self.budget_s / 60.0, 2),
                "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "note": "硬约束：每段开始前查剩余时间，超时记 SKIP 跳下一段",
            }
            self._save()

        for index in self.only:
            if index == 0:
                continue  # 前置已在上面执行并记录
            if index not in SEGMENTS:
                self.say(f"  !! 忽略未知段 {index}（只认 {sorted(SEGMENTS)}）")
                continue
            left = self._budget_left()
            if left is not None and left <= 0:
                self._skip_for_budget(index)
                continue
            self.say(f"\n===== 第 {index} 段：{SEGMENTS[index]} =====")
            if left is not None:
                self.say(f"  预算剩余 {left / 60:.1f} 分钟")
            try:
                if index == 1:
                    rows = self.segment_bringup()
                    self.state["segments"]["1"] = {"status": overall_status(rows),
                                                    "rows": rows}
                elif index == 2:
                    self.segment_step_capture()
                elif index == 3:
                    result = self.segment_imc()
                    if not isinstance(self.state["segments"].get("3"), dict):
                        self.state["segments"]["3"] = {"status": result["status"], "rows": []}
                elif index == 4:
                    self.segment_pong()
            except Exception as exc:  # noqa: BLE001 - 一段异常不能带走整场会话
                row = _result(f"{index} {SEGMENTS[index]}", "FAIL",
                              f"异常：{type(exc).__name__}: {exc}",
                              "记录后继续下一段；用 --only 重跑该段", "见 traceback 日志")
                self._record(f"{index} {SEGMENTS[index]}", {"result": row})
                self.state.setdefault("segments", {})[str(index)] = {
                    "status": "FAIL", "rows": [row], "exception": repr(exc),
                }
                self.say(f"  !! 第 {index} 段异常：{exc}（已记录，继续下一段）")
            finally:
                self._save()
        return self._finish()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


class _Answers:
    """``--answers`` 文件：每行一个回答，顺序与会话提问一致。"""

    def __init__(self, path: str) -> None:
        with open(path, encoding="utf-8") as handle:
            self._values = [line.rstrip("\n") for line in handle]
        self._index = 0

    def __call__(self, prompt: str) -> str:
        if prompt:
            print(prompt, end="")
        if self._index >= len(self._values):
            print()
            return ""
        value = self._values[self._index]
        self._index += 1
        print(value)
        return value


def rehearsal_answer(prompt: str) -> str:
    """预演回答：按提示语义返回安全默认，不依赖问题顺序。"""
    text = prompt or ""
    if "当前 PID 增益" in text:
        return ""
    if "负载安全" in text:
        return "y"
    if "传感器" in text:
        return "n"
    if "s=跳过" in text:
        return "s"
    if "IMC" in text:
        return "y"
    if "操作人" in text:
        return "离线预演"
    return ""


class _RehearsalAnswers:
    """``--rehearsal`` 的自动回答；每个提示都打印出来，便于留痕。"""

    def __call__(self, prompt: str) -> str:
        value = rehearsal_answer(prompt)
        if prompt:
            print(f"{prompt}{value}")
        return value


def _load_answers(path: str, ask) -> object:
    if not path:
        return ask
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    return _Answers(path)


def parse_only(text: str) -> Tuple[int, ...]:
    values = []
    for item in (text or "").split(","):
        item = item.strip()
        if not item:
            continue
        index = int(item)
        if index not in SEGMENTS:
            raise argparse.ArgumentTypeError(f"段号只能是 {sorted(SEGMENTS)}，收到 {index}")
        values.append(index)
    return tuple(sorted(set(values))) or (0, 1, 2, 3, 4)


def main(argv: Optional[Sequence[str]] = None) -> int:
    today = time.strftime("%Y-%m-%d")
    root = os.path.join(os.path.dirname(__file__), "..")
    default_out = os.path.normpath(os.path.join(root, "docs", "telemetry", today))

    parser = argparse.ArgumentParser(description="卡72 五段真机会话整合执行包")
    parser.add_argument("--port", help="串口，例如 COM5（重插后 COM 号可能变）")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--tcp", help="TCP 模拟器 host:port（无板离线干跑）")
    parser.add_argument("--out", default=default_out, help="归档目录，默认 docs/telemetry/<date>")
    parser.add_argument("--only", default="0,1,2,3,4", help="只跑这些段，例如 2 或 0,4")
    parser.add_argument("--session-file", help="会话 JSON；重跑某段时传上次的文件")
    parser.add_argument("--answers", help="非交互回答文件（每行一个）")
    parser.add_argument("--operator", default="", help="操作人；写了就不再交互询问")
    parser.add_argument("--loopback", action="store_true", help="第 1 步做 TX-RX 短接回环")
    parser.add_argument("--rehearsal", action="store_true",
                        help="卡94 全流程预演：必须配 --tcp，自动回答并固定短时")
    parser.add_argument("--card", metavar="PATH",
                        help="生成插板执行卡 markdown 到 PATH（不连链路）")
    parser.add_argument("--sp0", type=float, default=32.0)
    parser.add_argument("--sp1", type=float, default=40.0)
    parser.add_argument("--sp2", type=float, default=32.0)
    parser.add_argument("--baseline", type=float, default=60.0)
    parser.add_argument("--hold", type=float, default=240.0)
    parser.add_argument("--tail", type=float, default=60.0)
    parser.add_argument("--telemetry", type=float, default=20.0, help="第 4 步采多久")
    parser.add_argument("--imc-step", type=float, default=5.0)
    parser.add_argument("--imc-hold", type=float, default=180.0)
    parser.add_argument("--pico", action="store_true",
                        help="卡97：按 VID:PID=2E8A 自动挑唯一的 Pico USB CDC（不猜多个）")
    parser.add_argument("--budget-min", type=float, default=0.0,
                        help="整场时间预算（分钟）；0=不限。每段前查剩余，超时记 SKIP 跳下一段")
    parser.add_argument("--skip-peripherals", action="store_true",
                        help="第 5/6 步直接标「待外设」不询问（Pico 裸板）")
    parser.add_argument("--profile", choices=["pico30"],
                        help="pico30：30 分钟预算 + SP 32→36 + 缩短保持段的保守口径")
    parser.add_argument("--check-plan", action="store_true",
                        help="只打印计划（载体/端口/预算/段序），不连链路、不发帧")
    args = parser.parse_args(list(argv) if argv is not None else None)

    # --profile 只改"用户没显式传"的那些默认值（用 parser 默认值做哨兵）。
    if args.profile == "pico30":
        for key, value in PICO30_PROFILE.items():
            attr = {"sp0": "sp0", "sp1": "sp1", "sp2": "sp2", "baseline": "baseline",
                    "hold": "hold", "tail": "tail", "telemetry": "telemetry",
                    "imc_step": "imc_step", "imc_hold": "imc_hold",
                    "budget_min": "budget_min"}[key]
            current = getattr(args, attr)
            if current == parser.get_default(attr):
                setattr(args, attr, value)

    if args.card:
        text = build_plug_in_card()
        if args.card == "-":
            print(text)
            return 0
        path = os.path.abspath(args.card)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text + "\n")
        print(f"插板执行卡已写入：{path}")
        return 0

    if args.rehearsal:
        if not args.tcp:
            print("--rehearsal 必须配 --tcp（先运行 tools/fake_mcu.py）")
            return 2
        if args.answers:
            print("--rehearsal 已内置自动回答，不能再传 --answers")
            return 2
        args.operator = args.operator or "离线预演"
        args.baseline, args.hold, args.tail = 2.0, 4.0, 1.0
        args.telemetry, args.imc_hold = 3.0, 3.0

    only = parse_only(args.only)
    if args.rehearsal:
        only = (0, 1, 2, 3, 4)
    real = not bool(args.tcp)
    if not real and not args.port:
        args.port = None

    carrier = ""
    if args.pico:
        if not real:
            # 卡97 干跑：CDC 端口与名义波特率在 TCP 下不参与，只验 Pico 口径与判定，
            # 报告必须写清"CDC 未参与"，不能当成 Pico 真机证据。
            carrier = "Pico（TCP 干跑：CDC 端口/名义波特率未参与，只验口径）"
            print("--pico + --tcp：按 Pico 口径干跑，CDC 端口与波特率不参与。")
        else:
            carrier = "Pico（RP2040 USB CDC，VID:PID=2E8A:xxxx）"
        if not real:
            print(f"波特率 {args.baud} 在干跑里只是占位。")
        elif not args.port:
            chosen, reason = pick_pico_port(pico_ports())
            if not chosen:
                print(f"Pico 端口没定下来：{reason}")
                for row in port_identities():
                    print(f"  {row}")
                print("可用 --port 显式指定，或把多余的 Pico 拔掉后重试。")
                return 2
            args.port = chosen["device"]
            print(f"Pico CDC：{chosen['device']}（2E8A:{chosen['pid']:04X}，{chosen['role']}）")
            if chosen["pid"] == 0x000A:
                print("  !! 当前实现值是 2E8A:0005；0x000A 只是旧卡面口径，"
                      "若这确实是本仓库固件，核对 usb_descriptors.c 的 USB_PID。")
        if real:
            print(f"波特率 {args.baud} 是**名义值**（USB CDC 没有真实波特率，设什么都通）。")

    if args.check_plan:
        print(build_pico_plan(args.port, args.baud, args.budget_min,
                              args.skip_peripherals))
        return 0

    try:
        ask = _RehearsalAnswers() if args.rehearsal else _load_answers(
            args.answers, lambda prompt: input(prompt))
    except FileNotFoundError:
        print(f"--answers 文件不存在：{args.answers}")
        return 2

    if real and not args.port:
        ports = port_identities()
        if not ports:
            print("没有找到任何串口。重插板子后按 VID:PID 找端口（CH340 常见 VID_1A86）。")
            print("如果要先验脚本，用 --tcp 127.0.0.1:<port> 配合 tools/fake_mcu.py。")
            return 2
        print("检测到串口（重插后 COM 号可能变，按 VID:PID 认板子）：")
        for row in ports:
            print(f"  {row}")
        print("请用 --port 指定实际端口。")
        return 2

    link = base.Link(port=args.port, baud=args.baud, tcp=args.tcp)
    try:
        name = link.open()
    except Exception as exc:  # noqa: BLE001 - 端口占用/不存在都是环境问题
        print(f"打开链路失败：{exc}")
        return 2
    print(f"链路已打开：{name}")

    session = Session(
        link=link, ask=ask, say=lambda text: print(text), out_dir=args.out,
        real_machine=real, only=only, operator=args.operator,
        port=args.port, baud=args.baud, tcp=args.tcp,
        session_file=args.session_file, loopback=args.loopback,
        rehearsal=args.rehearsal,
        sp0=args.sp0, sp1=args.sp1, sp2=args.sp2,
        baseline_s=args.baseline, hold_s=args.hold, tail_s=args.tail,
        telemetry_s=args.telemetry, imc_step=args.imc_step,
        imc_hold_s=args.imc_hold,
        carrier=carrier,
        budget_s=args.budget_min * 60.0,
        skip_peripherals=args.skip_peripherals,
    )
    try:
        return session.run()
    finally:
        try:
            link.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    raise SystemExit(main())
