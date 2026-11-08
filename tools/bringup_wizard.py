"""真机确认向导：把 ``docs/bringup.md`` 第 5 / 6 / 8 步变成"跟着提示按回车"。

为什么要它：卡 59 只把"要做什么"写清楚了，用户仍要自己记顺序、自己读数、自己回填表格。
本脚本只做三件事——**提示该做什么、自动采集能采的数据、把结论写成 bringup 主表格式**；
物理意义的判定权留给人（方向对不对、万用表读多少，都由人回答，脚本只做比较）。

交互只用最朴素的 ``input()``，不引入任何 GUI 依赖（现场机器上可能什么都没有）。

用法::

    python tools/bringup_wizard.py --port COM5              # 真机
    python tools/bringup_wizard.py --tcp 127.0.0.1:19011    # 没有板子时自测脚本本身
    python tools/bringup_wizard.py --port COM5 --only 5     # 只重走第 5 步
    python tools/bringup_wizard.py --answers answers.txt    # 非交互自测（每行一个回答）

产物（默认 ``docs/``，与 ``bringup_check.py`` 同名规则）：

* ``bringup_wizard_frames_<时间>.jsonl``：每帧方向 + 原始字节；
* ``bringup_wizard_telemetry_<时间>.csv``：固定六列 ``pc_time_s,t_ms,sp,pv,out,err``；
* ``bringup_wizard_steps_<时间>.jsonl``：每一步的判定 + 输入的回答 + 采集到的统计量；
* ``bringup_wizard_report_<时间>.md``：与 bringup 主表同格式的结论表 + §8.3 可直接粘贴的回填行。

退出码：0 = 走完的步骤里没有 FAIL（OBSERVED / SKIP 不算失败）；1 = 有 FAIL 或中途打断；
2 = 环境问题（无串口 / 连不上 / 板上无遥测 / ``--answers`` 文件不存在）。

第 6 步的现实约束（别改成"必须输出 50%"）：固件只暴露 ``PID_SET`` / ``SP_SET``，**没有"手动定
占空比"命令**，OUT 是闭环算出来的。所以脚本用 SP 把 OUT 往 25/50/75 推，推不到就按**实际档位**
记录；判定只看三条——三档 OUT 跨度 ≥ ``SWEEP_MIN_SPREAD``、单调不降、给了仪表读数的档位
|仪表 − 遥测| ≤ ``METER_TOL``。踩过的坑（SP 被推到 240、PV/OUT 比值定点只到 41.67/58.33）
写在 ``docs/bringup.md`` §8.4，改之前先读。

两条硬约束写在代码里，不要改：

1. **每一步都可以跳过**（负载不安全、没有传感器时按 ``s``），跳过记为 SKIP 并把原因写进报告，
   绝不把"没测"写成 PASS；
2. **仿真固件 / TCP 模拟器下不判物理结论**：报告的模式列会写明"非真机"，第 5/6 步的结论
   只在真机链路下才允许 PASS（模拟器里 PV/OUT 是模型输出，见 bringup.md §8.3 的勘误）。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from typing import Callable, Dict, List, Optional, Tuple

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_TOOLS_DIR, "..", "pc"))
sys.path.insert(0, _TOOLS_DIR)

import bringup_check as base  # noqa: E402 - 复用 Link / 帧留痕 / 遥测 CSV，保证格式一致
from serialpid.protocol import (  # noqa: E402
    PacketType,
    encode,
    pack_sp_set,
    unpack_error,
    unpack_telemetry,
)

DEFAULT_NVM_SP = 50.0  # bringup.md §4.2 的"可辨识值"，与默认 28 区分得开
OUT_TIERS = (25.0, 50.0, 75.0)
OUT_BAND = 5.0  # |OUT - 目标| 落在这个带里算"到位"（只影响"是否问仪表读数"，不是判定门槛）
SWEEP_MIN_SPREAD = 25.0  # 三档 OUT 的最小跨度（百分点）。取 25 而不是 40：固件只有 SP 通道，
# OUT 的可达范围受对象与积分限幅约束（实测比例对象上限约 60%），25 已经足以证明"OUT 随设定单调变化"，
# 要求 0..100 全程扫描等于要求"手动定占空比"命令，那是另一张卡（本卡不改产品代码）
METER_TOL = 2.0  # 万用表读数与遥测 OUT 的允许偏差（百分点）
PV_MIN_DELTA = 0.5  # PV 变化量的下限（% FS），低于它按"没动"处理
SP_ERR_MAX = 40.0  # 逼近时单次 SP-PV 偏差上限（% FS）：防止把 SP 冲到危险目标温度
TIER_TRIES = 3  # 每档最多定点几次（牛顿一步 + 阻尼斜率，通常 2 次内到位）
SP_STEP_MAX = 20.0  # 单次 SP 增量上限：斜率估错时也不会一步跳到危险目标
STABLE_S = 20.0  # 等对象进入稳态的上限（真机慢对象需改大，见文档）


# --------------------------------------------------------------------------- #
# 采集与统计（不改 base 的统计口径，只补"均值"这一列）
# --------------------------------------------------------------------------- #


def sample(frames: List[Tuple[float, object]]) -> Dict[str, object]:
    """把一段帧压成向导要用的统计量；没帧时 count=0。"""
    tele = [(t, *unpack_telemetry(f.payload)) for t, f in frames
            if f.type == PacketType.TELEMETRY]
    errors = [unpack_error(f.payload) for _, f in frames if f.type == PacketType.ERROR]
    if not tele:
        return {"count": 0, "errors": errors}
    pv = [row[3] for row in tele]
    out = [row[4] for row in tele]
    return {
        "count": len(tele),
        "errors": errors,
        "t_first": tele[0][1],
        "sp_first": tele[0][2],
        "sp_last": tele[-1][2],
        "pv_first": pv[0],
        "pv_last": pv[-1],
        "pv_mean": statistics.fmean(pv),
        "pv_min": min(pv),
        "pv_max": max(pv),
        "pv_std": statistics.pstdev(pv) if len(pv) > 1 else 0.0,
        "out_first": out[0],
        "out_last": out[-1],
        "out_mean": statistics.fmean(out),
        "out_min": min(out),
        "out_max": max(out),
    }


# --------------------------------------------------------------------------- #
# 判定：纯函数，好测也好背锅
# --------------------------------------------------------------------------- #


def judge_step5(before: dict, after: dict, confirmed: bool,
                real_machine: bool) -> dict:
    """第 5 步：PV 有没有跟着人手走，方向对不对（方向由人确认）。

    判据用"均值差 vs 均值标准误"（3·σ/√n）而不是 3·σ：基线是在**闭环运行中**采的，
    σ 里既有传感器噪声也有控制纹波，直接拿 3σ 当门槛会把手动小扰动判成"没动"
    （模拟器自测实测：Δ=1.19、σ=0.41、n=80，3σ=1.23 会误判，3SE=0.14 正常通过）。
    """
    if not before.get("count") or not after.get("count"):
        return _verdict("5 反馈 PV", "FAIL", "变化前后有一步没收到遥测",
                        "先查链路：固件是否在跑、第 4 步节拍是否稳")
    delta = after["pv_mean"] - before["pv_mean"]
    sigma = before["pv_std"]
    n = max(1, int(before["count"]))
    threshold = max(PV_MIN_DELTA, 3.0 * sigma / (n ** 0.5))
    moved = abs(delta) >= threshold
    measured = (f"PV 基线 {before['pv_mean']:.3f}（σ={sigma:.3f}，n={n}，"
                f"范围 {before['pv_min']:.3f}..{before['pv_max']:.3f}）→ "
                f"变化后 {after['pv_mean']:.3f}"
                f"（范围 {after['pv_min']:.3f}..{after['pv_max']:.3f}），Δ={delta:+.3f}；"
                f"门槛 max({PV_MIN_DELTA}% FS, 3σ/√n)={threshold:.3f}")
    if not moved:
        return _verdict("5 反馈 PV", "FAIL", measured,
                        f"|Δ|={abs(delta):.3f} 小于判据 {threshold:.3f}；"
                        "先查 ADC 通道/引脚模式/标定倍数（bringup.md 第 5 步失败三条）")
    if not confirmed:
        return _verdict("5 反馈 PV", "FAIL", measured,
                        "操作人判定方向与预期相反：先查传感器极性/接法与 PV 符号")
    if not real_machine:
        return _verdict("5 反馈 PV", "OBSERVED", measured,
                        "非真机链路（数值来自模型/模拟器），方向符合预期但**不能判物理 PASS**")
    return _verdict("5 反馈 PV", "PASS", measured, "无",
                    f"人工确认方向符合预期；Δ={delta:+.3f}，"
                    f"静止噪声 {sigma:.3f}（是否 <1% FS 由操作人按量程看）")


def judge_step6(target: float, stats: dict, reached: bool,
                meter: Optional[float], real_machine: bool) -> dict:
    """第 6 步单档记录（不是最终判定；最终由 ``judge_step6_sweep`` 合起来判）。"""
    step = f"6 输出 OUT {target:.0f}%"
    if not stats.get("count"):
        return _verdict(step, "FAIL", "该档没收到遥测", "链断了：按恢复提示重试")
    out_mean = stats["out_mean"]
    measured = (f"遥测 OUT {stats['out_min']:.2f}..{stats['out_max']:.2f}"
                f"（均值 {out_mean:.2f}）；目标 {target:.0f}%"
                + (f"；万用表读数 {meter:g}%" if meter is not None else "；未测（跳过仪表）"))
    if not reached:
        return _verdict(step, "OBSERVED", measured,
                        f"OTA 未到 {target:.0f}%±{OUT_BAND:.0f}%（按实际档位记录，见三档合并判定）")
    if meter is None:
        return _verdict(step, "OBSERVED", measured, "未输入仪表读数，占空比物理值未确认")
    diff = abs(meter - out_mean)
    if diff > METER_TOL:
        return _verdict(step, "FAIL", measured,
                        f"仪表读数与遥测差 {diff:.2f} 个百分点（>±{METER_TOL:.0f}）："
                        "先查 OUT→占空比换算、驱动低有效取反、表笔接的是 PWM 还是驱动侧")
    if not real_machine:
        return _verdict(step, "OBSERVED", measured,
                        "非真机链路：OUT 是模型输出，没有真实 PWM 波形")
    return _verdict(step, "PASS", measured, "无",
                    f"仪表 {meter:g}% vs 遥测 {out_mean:.2f}%，差 {diff:.2f}")


def judge_step6_sweep(levels: List[dict], real_machine: bool) -> dict:
    """第 6 步最终判定：三档必须**可分**、**仪表与遥测一致**。

    为什么不是"OUT 必须等于 25/50/75"：固件只暴露 PID_SET / SP_SET，没有"手动定占空比"
    命令，OUT 是闭环算出来的。脚本能做的是把 SP 推到三个不同工况、把 OUT 和仪表读数都记下来。
    物理上真正要证的是两条：
    1. OUT 能随设定跨过足够宽的范围（PWM 通道活着、驱动能动作）；
    2. 遥测 OUT 与万用表/示波器读到的占空比一致（软件写的值就是引脚上的值）。
    目标 25/50/75 只作引导，拉不到就按**实际档位**记录，绝不写成"已输出 50%"。
    """
    step = "6 输出 OUT（25/50/75 三档）"
    bad = [level for level in levels if not level.get("count")]
    if bad:
        return _verdict(step, "FAIL", "有档位没收到遥测", "链断了：按恢复提示重试")
    outs = [level["out"] for level in levels]
    targets = [level["target"] for level in levels]
    spread = max(outs) - min(outs)
    mono = all(b >= a - 2.0 for a, b in zip(outs, outs[1:]))
    meter_bad = [level for level in levels
                 if level.get("meter") is not None
                 and abs(level["meter"] - level["out"]) > METER_TOL]
    measured = "；".join(
        f"目标 {level['target']:.0f}% → 实际 OUT {level['out']:.2f}%"
        + (f"（仪表 {level['meter']:g}%）" if level.get("meter") is not None else "（未测仪表）")
        for level in levels)
    measured += f"；三档跨度 {spread:.2f} 个百分点"
    meters_given = [level for level in levels if level.get("meter") is not None]

    if spread < SWEEP_MIN_SPREAD:
        return _verdict(step, "FAIL", measured,
                        f"三档跨度只有 {spread:.1f} 个百分点（<{SWEEP_MIN_SPREAD:.0f}）："
                        "OUT 不随 SP 变化 → 先查 HAL_TIM_PWM_Start 是否漏调、驱动供电、"
                        "低有效取反")
    if not mono:
        return _verdict(step, "FAIL", measured,
                        "三档不是单调升高：OUT 与 SP 反向 → 查 bsp_write_output 是否取反、"
                        "目标 SP 超出对象可维持范围")
    if meter_bad:
        worst = max(abs(level["meter"] - level["out"]) for level in meter_bad)
        return _verdict(step, "FAIL", measured,
                        f"有档位仪表读数与遥测差 {worst:.2f} 个百分点（>±{METER_TOL:.0f}）："
                        "先查 OUT→占空比换算、表笔位置（PWM 引脚 vs 驱动侧）")
    if not meters_given:
        return _verdict(step, "OBSERVED", measured,
                        f"三档跨度 {spread:.1f}%（可用），但没读仪表：占空比物理值与频率未确认，"
                        "示波器/万用表量一次即可判 PASS")
    if not real_machine:
        return _verdict(step, "OBSERVED", measured,
                        "非真机链路：OUT 是模型输出，没有真实 PWM 波形")
    return _verdict(step, "PASS", measured, "无",
                    f"三档跨度 {spread:.1f} 个百分点、单调；"
                    f"{len(meters_given)} 档仪表读数与遥测差 ≤{METER_TOL:.0f}")



def judge_step8(before_sp: float, after_sp: Optional[float], wrote: bool,
                restored: bool) -> dict:
    """第 8 步：掉电重启后 SP 还在不在。"""
    if not wrote:
        return _verdict("8 掉电重启", "FAIL", "下发 SP 阶段就没有遥测",
                        "链断了：先做前置检查")
    if after_sp is None:
        return _verdict("8 掉电重启", "FAIL",
                        "上电后 2s 内没有遥测（端口未重开或板子没启动）",
                        "先确认端口枚举、重新打开链路；板子不启动查 NVM 地址与程序区重叠")
    ok = abs(after_sp - DEFAULT_NVM_SP) <= 1e-3
    measured = (f"断电前下发 SP={DEFAULT_NVM_SP:.2f}（原值 {before_sp:.2f}）→ 上电后"
                f"未下发任何帧，遥测 SP={after_sp:.2f}")
    tail = "；已恢复原 SP" if restored else ""
    if ok:
        return _verdict("8 掉电重启", "PASS", measured, "无",
                        "只读遥测未发帧；nvm_load 生效" + tail)
    return _verdict("8 掉电重启", "FAIL", measured,
                    f"SP={after_sp:.2f}≠{DEFAULT_NVM_SP:.2f}：nvm_load 未挂 / 地址不对 / "
                    "CRC 不过静默回默认（bringup.md 第 8 步失败三条）" + tail)


def _verdict(step: str, status: str, measured: str, diff: str,
             evidence: str = "") -> dict:
    return {"step": step, "status": status, "measured": measured,
            "diff": diff, "evidence": evidence or measured}


# --------------------------------------------------------------------------- #
# 向导主体
# --------------------------------------------------------------------------- #


class Wizard:
    """六段流程的编排器。``ask`` / ``say`` 可注入，便于离线自测。"""

    def __init__(self, link, ask: Callable[[str], str], say: Callable[[str], None],
                 out_dir: str, real_machine: bool, port: Optional[str] = None,
                 baud: int = 115200, tcp: Optional[str] = None,
                 only: Tuple[int, ...] = (5, 6, 8)) -> None:
        self.link = link
        self.ask = ask
        self.say = say
        self.out_dir = out_dir
        self.real_machine = real_machine
        self.port = port
        self.baud = baud
        self.tcp = tcp
        self.only = only
        self.results: List[dict] = []
        self.steps: List[dict] = []  # 落 JSONL 的原始记录
        self.operator = ""
        self.mode = "真机" if real_machine else "非真机（TCP 离线模拟器，仅验证脚本）"

    # ---- 小工具 ---------------------------------------------------------- #

    def _record(self, name: str, payload: dict) -> None:
        row = {"step": name, "t_wall": time.strftime("%Y-%m-%d %H:%M:%S"),
               "t_mono": round(time.monotonic(), 3)}
        row.update(payload)
        self.steps.append(row)

    def _read(self, seconds: float) -> dict:
        return sample(self.link.collect(seconds))

    def _ask_choice(self, prompt: str, allowed: Tuple[str, ...], default: str) -> str:
        while True:
            raw = self.ask(prompt).strip().lower()
            if not raw:
                return default
            if raw in allowed:
                return raw
            self.say(f"  只认 {'/'.join(allowed)}（回车={default}）")

    def _ask_float(self, prompt: str) -> Optional[float]:
        while True:
            raw = self.ask(prompt).strip()
            if not raw:
                return None
            try:
                return float(raw)
            except ValueError:
                self.say("  要一个数字（例如 25.3），或直接回车跳过")

    def _ensure_alive(self, seconds: float = 1.5, hint: str = "") -> bool:
        """收不到帧时给恢复提示并重开链路；返回链路是否可用。"""
        stats = self._read(seconds)
        if stats.get("count"):
            return True
        self.say("  !! 这一步没收到任何遥测帧。")
        if hint:
            self.say(f"  先查：{hint}")
        for attempt in range(1, 4):
            choice = self._ask_choice(
                f"  第 {attempt}/3 次恢复：检查 USB/供电/端口后回车重试，q 退出",
                ("q", ""), "")
            if choice == "q":
                return False
            try:
                self.link.close()
                self._open_link()
            except Exception as exc:  # noqa: BLE001 - 端口占用/不存在都算环境问题
                self.say(f"  重新打开失败：{exc}")
                continue
            stats = self._read(seconds)
            if stats.get("count"):
                self.say("  链路恢复，继续。")
                return True
            self.say("  还是没帧：确认板子是否在跑（第 4 步节拍先过）。")
        return False

    def _open_link(self) -> None:
        self.link = base.Link(port=self.port, baud=self.baud, tcp=self.tcp)
        self.link.open()

    def _set_sp(self, sp: float) -> None:
        self.link.write(encode(PacketType.SP_SET, pack_sp_set(sp)))

    # ---- 第 0 段：前置检查 ----------------------------------------------- #

    def preflight(self) -> bool:
        self.say("=" * 66)
        self.say("真机确认向导（第 5 / 6 / 8 步）—— 跟着提示按回车即可")
        self.say("=" * 66)
        self.say(f"链路：{getattr(self.link, '_name', '') or '(已打开)'}")
        self.say(f"模式：{self.mode}")
        name = self.ask("操作人（写进报告的'人工确认人'，可留空回车）：").strip()
        self.operator = name or "无（未填写）"

        self.say("\n[0] 前置检查：采 3 秒遥测，确认板子活着、参数是什么")
        stats = self._read(3.0)
        self._record("0 前置检查", {"stats": stats})
        if not stats.get("count"):
            self.say("  3 秒内没有收到任何遥测帧——板子没在跑，或端口/波特率不对。")
            self.say("  先查：① 端口选对（设备管理器里 USB-SERIAL CH340）；② 固件已烧录并在跑；")
            self.say("        ③ 第 4 步节拍（20 Hz）先过。")
            return False
        self.say(f"  收到 {stats['count']} 帧 / 3 s；当前 SP={stats['sp_last']:.2f} "
                 f"PV={stats['pv_last']:.3f} OUT={stats['out_last']:.2f}")
        self.say("  这三项都是活数，板子在跑。")
        choice = self._ask_choice("  继续走向导？(回车继续 / q 退出)", ("q", ""), "")
        return choice != "q"

    # ---- 第 5 步 --------------------------------------------------------- #

    def step5(self) -> dict:
        self.say("\n[5] 反馈通路：PV 跟随实际")
        self.say("  操作：接上传感器，用手改变被测量（捏热敏 / 挡光 / 移动位置）。")
        self.say("  先别动，我采 3 秒基线。")
        self.ask("  准备好后回车……")
        if not self._ensure_alive(3.0, "传感器是否接好、ADC 通道是否对"):
            return self._close_step("5 反馈 PV", "FAIL", "链路不可用，未采集")
        before = self._read(3.0)
        self._record("5 基线", {"stats": before})

        self.say(f"  基线：PV {before['pv_mean']:.3f}（σ={before['pv_std']:.3f}，"
                 f"范围 {before['pv_min']:.3f}..{before['pv_max']:.3f}）")
        self.say("  现在去改变被测量（捏热敏 / 挡住光路 / 移动传感器），改完停手。")
        self.ask("  改完回车，我采 4 秒……")
        after = self._read(4.0)
        self._record("5 变化后", {"stats": after})
        if not after.get("count"):
            return self._close_step("5 反馈 PV", "FAIL", "变化后没收到遥测",
                                    "采集中断：确认链路后再重走 --only 5")

        delta = after["pv_mean"] - before["pv_mean"]
        direction = "升高" if delta > 0 else ("降低" if delta < 0 else "没动")
        self.say(f"  PV {before['pv_mean']:.3f} → {after['pv_mean']:.3f}"
                 f"（Δ={delta:+.3f}，方向：{direction}）")
        if direction == "没动":
            self.say("  PV 基本没动——先别急着判，看下面失败三条。")
        confirmed = self._ask_choice(
            f"  这个方向（{direction}）是你预期的吗？(y/n)", ("y", "n"), "n") == "y"
        verdict = judge_step5(before, after, confirmed, self.real_machine)
        self._record("5 判定", {"verdict": verdict,
                                "answers": {"confirmed_direction": confirmed}})
        self.say(f"  结论：{verdict['status']}　{verdict['measured']}")
        if verdict["status"] != "PASS":
            self.say(f"  下一步：{verdict['diff']}")
        return verdict

    # ---- 第 6 步 --------------------------------------------------------- #

    def step6(self) -> List[dict]:
        self.say("\n[6] 输出通路：OUT 真的驱动了执行器")
        self.say("  !! 物理风险提示：接下来会驱动执行器到约 25% / 50% / 75%。")
        self.say("     请确认负载安全（人手远离、加热/转动部件周围无杂物、驱动供电正常）。")
        choice = self._ask_choice("     回车=继续 / s=跳过这一步（不驱动执行器）",
                                  ("s", ""), "")
        if choice == "s":
            row = _verdict("6 输出 OUT", "SKIP", "用户按 s 跳过（负载安全原因未驱动执行器）",
                          "需要时用 --only 6 单独重走")
            self._record("6 跳过", {"verdict": row})
            return [row]

        self.say("  固件没有“手动定占空比”命令，我用 SP 定点把 OUT 推向目标档，再采 3 秒。")
        self.say("  推不到 25/50/75 不判成“输出失败”：按**实际档位**记录，"
                 "关键是三档可分 + 仪表与遥测一致。")
        levels: List[dict] = []
        baseline_sp = self._read(1.0).get("sp_last")
        self._slope = 1.0  # dOUT/dSP 的初值；每次定点后用实测更新（阻尼）
        try:
            for target in OUT_TIERS:
                levels.append(self._one_level(target))
        finally:
            if baseline_sp is not None:
                self._set_sp(float(baseline_sp))
                self.say(f"  已把 SP 恢复到 {baseline_sp:.2f}（离开前不留异常工况）")
        verdict = judge_step6_sweep(levels, self.real_machine)
        self._record("6 三档合并判定", {"verdict": verdict, "levels": levels})
        self.say(f"  结论：{verdict['status']}　{verdict['measured']}")
        if verdict["status"] != "PASS":
            self.say(f"  下一步：{verdict['diff']}")
        return [verdict]

    def _one_level(self, target: float) -> dict:
        self.say(f"\n  -- 目标 OUT ≈ {target:.0f}% --")
        stats = self._read(2.0)
        for attempt in range(TIER_TRIES):
            if not stats.get("count"):
                break
            out, pv = stats["out_mean"], stats["pv_mean"]
            if abs(out - target) <= OUT_BAND:
                break
            # 牛顿一步：SP 增量 = 偏差 / 实测斜率。斜率必须来自"两次稳态点"，
            # 不能拿瞬态比值——首版就是这么把 SP 冲到 240 的（见 bringup.md §8.4 的教训）。
            slope = max(abs(self._slope), 0.05)
            dsp = (target - out) / slope
            dsp = max(-SP_STEP_MAX, min(SP_STEP_MAX, dsp))
            sp = pv + dsp
            sp = pv + max(-SP_ERR_MAX, min(SP_ERR_MAX, sp - pv))
            self.say(f"     第 {attempt + 1} 次定点：OUT={out:.1f}% PV={pv:.2f} "
                     f"→ 下发 SP={sp:.2f}（斜率≈{self._slope:.2f}，单步≤{SP_STEP_MAX:.0f}）")
            self._set_sp(sp)
            nxt = self._settle_stable()
            if nxt.get("count"):
                d_out = nxt["out_mean"] - out
                d_sp = sp - pv
                if abs(d_sp) > 0.5 and abs(d_out) > 0.5:
                    self._slope = 0.7 * (d_out / d_sp) + 0.3 * self._slope
                stats = nxt

        self.say("     保持 3 秒采集中……")
        hold = self._read(3.0)
        if hold.get("count"):
            stats = hold
        out = stats.get("out_mean") if stats.get("count") else None
        reached = out is not None and abs(out - target) <= OUT_BAND
        self._record(f"6 档位 {target:.0f}%", {"stats": stats, "reached": reached,
                                               "slope": self._slope})
        if out is None:
            self.say("     这一档没收到遥测（按 FAIL 记录）。")
            return {"target": target, "out": float("nan"), "meter": None, "count": False,
                    "reached": False}
        self.say(f"     保持段 OUT 均值 {out:.2f}%"
                 f"（{'到达目标带' if reached else '未到目标带，按实际档位记录'}）")
        self.say("     请读万用表/示波器占空比（%），与遥测 OUT 对照")
        meter = self._ask_float("     实测占空比（直接回车=没有仪表跳过）：")
        if meter is not None and (meter < 0 or meter > 100):
            self.say("     读数超出 0..100，按跳过处理（可能是电压值，换算后再来）")
            meter = None
        return {"target": target, "out": out, "meter": meter, "count": True,
                "reached": reached}

    def _settle_stable(self, max_seconds: float = STABLE_S) -> dict:
        """每秒采一次，等到"连续两次读数几乎不动"或超时；返回最后一次统计。"""
        prev: Optional[dict] = None
        stats: dict = {"count": 0}
        deadline = time.monotonic() + max_seconds
        while time.monotonic() < deadline:
            time.sleep(1.0)
            stats = self._read(1.0)
            if not stats.get("count"):
                break
            if prev is not None and prev.get("count"):
                d_pv = abs(stats["pv_mean"] - prev["pv_mean"])
                d_out = abs(stats["out_mean"] - prev["out_mean"])
                if d_pv <= max(0.02, 0.001 * abs(stats["pv_mean"])) and d_out <= 0.5:
                    break
            prev = stats
        return stats

    # ---- 第 8 步 --------------------------------------------------------- #

    def step8(self) -> dict:
        self.say("\n[8] 掉电重启：参数还在")
        if not self.real_machine:
            row = _verdict("8 掉电重启", "SKIP",
                          "TCP 离线模拟器不能断电，第 8 步不适用（模拟器状态在进程内存里，"
                          "重启验证没有意义）",
                          "接真机时用 --port COMx 重走")
            self._record("8 跳过", {"verdict": row})
            self.say("  非真机链路，这一步不适用（不会拿内存状态冒充 Flash 持久化）。")
            return row

        before = self._read(2.0)
        if not before.get("count"):
            return self._close_step("8 掉电重启", "FAIL", "下发前没收到遥测", "先过第 4 步节拍")
        self._record("8 断电前", {"stats": before})
        self.say(f"  当前 SP={before['sp_last']:.2f}。按 bringup §4.2 下发可辨识值 "
                 f"SP={DEFAULT_NVM_SP:.2f}，然后等 5 秒防抖。")
        choice = self._ask_choice("  回车=下发并等待 / s=跳过", ("s", ""), "")
        if choice == "s":
            row = _verdict("8 掉电重启", "SKIP", "用户跳过", "需要时 --only 8")
            self._record("8 跳过", {"verdict": row})
            return row

        self._set_sp(DEFAULT_NVM_SP)
        wrote = True
        frames = self.link.collect(6.0)
        stats = sample(frames)
        self._record("8 写入后", {"stats": stats})
        errors = [unpack_error(f.payload) for _, f in frames if f.type == PacketType.ERROR]
        if stats.get("count") and abs(stats["sp_last"] - DEFAULT_NVM_SP) > 1e-3:
            self.say(f"  注意：遥测 SP={stats['sp_last']:.2f}，期望 {DEFAULT_NVM_SP:.2f}"
                     "（板子是否限制了 SP 量程？）")
        if errors:
            self.say(f"  收 ERROR 帧 {errors}——擦写失败，第 8 步基本已经不通过。")

        self.say("\n  现在**断电**：拔 USB / 断 3.3 V，等 10 秒，再重新上电。")
        self.say("  重新上电后端口可能重新枚举（COM 号可能变），插好再回车。")
        self.ask("  上电并且板子稳定运行后回车……")
        after_sp = self._reconnect_and_read()
        verdict = judge_step8(before["sp_last"], after_sp, wrote, restored=False)
        if verdict["status"] == "PASS":
            choice = self._ask_choice(
                f"  是否把 SP 恢复成断电前的 {before['sp_last']:.2f}？"
                "（会再写一次 NVM）(y/n)", ("y", "n"), "n")
            if choice == "y":
                if not self._ensure_alive(1.5, "恢复写之前先确认链路"):
                    verdict = _verdict(verdict["step"], "PASS",
                                       verdict["measured"], verdict["diff"],
                                       verdict["evidence"] + "；恢复原 SP 失败（链路不可用）")
                    return verdict
                self._set_sp(float(before["sp_last"]))
                self.link.collect(5.5)
                verdict = judge_step8(before["sp_last"], after_sp, wrote, restored=True)
                self.say(f"  已恢复 SP={before['sp_last']:.2f}（等过 5 秒防抖）")
        self._record("8 判定", {"verdict": verdict, "after_sp": after_sp})
        self.say(f"  结论：{verdict['status']}　{verdict['measured']}")
        if verdict["status"] != "PASS":
            self.say(f"  下一步：{verdict['diff']}")
        return verdict

    def _reconnect_and_read(self) -> Optional[float]:
        """断电重启后重开链路，只读遥测（不发任何帧）。"""
        deadline = time.monotonic() + 40.0
        while time.monotonic() < deadline:
            try:
                self.link.close()
                self._open_link()
            except Exception as exc:  # noqa: BLE001
                self.say(f"  端口还没回来（{exc}），10 秒内会自动再试，"
                         "也可以现在插好线后回车立即重试。")
                self.ask("  回车立即重试 / 等待自动重试（直接回车即可）……")
                continue
            stats = self._read(2.0)
            if stats.get("count"):
                self._record("8 上电后", {"stats": stats})
                self.say(f"  上电后首帧 SP={stats['sp_last']:.2f} "
                         f"PV={stats['pv_last']:.3f}（未下发任何帧）")
                return stats["sp_last"]
            self.say("  端口回来了但没遥测：确认板子真的启动了（不启动查 NVM 地址与程序区重叠）。")
        return None

    # ---- 收口 ------------------------------------------------------------ #

    def _close_step(self, step: str, status: str, measured: str, diff: str) -> dict:
        row = _verdict(step, status, measured, diff)
        self._record(step, {"verdict": row})
        return row

    def run(self) -> int:
        start = time.strftime("%Y%m%d_%H%M%S")
        os.makedirs(self.out_dir, exist_ok=True)
        frames_path = os.path.join(self.out_dir, f"bringup_wizard_frames_{start}.jsonl")
        tele_path = os.path.join(self.out_dir, f"bringup_wizard_telemetry_{start}.csv")
        steps_path = os.path.join(self.out_dir, f"bringup_wizard_steps_{start}.jsonl")
        report_path = os.path.join(self.out_dir, f"bringup_wizard_report_{start}.md")

        code = 2
        try:
            if not self.preflight():
                self.say("\n前置检查没过，向导不往下走（不发任何参数、不驱动执行器）。")
                return 2
            rows: List[dict] = []
            if 5 in self.only:
                rows.append(self.step5())
            if 6 in self.only:
                rows.extend(self.step6())
            if 8 in self.only:
                rows.append(self.step8())
            self.results = rows
            code = 1 if any(r["status"] == "FAIL" for r in rows) else 0
        except KeyboardInterrupt:
            self.say("\n已中断（Ctrl+C）：已采集的数据照样落盘。")
            code = 1
        except Exception as exc:  # noqa: BLE001 - 现场工具不炸栈，给恢复提示
            self.say(f"\n向导中断：{exc!r}")
            self.say("数据已落盘；修好后用 --only <步号> 从断点重走。")
            code = 1
        finally:
            try:
                base.write_frames(self.link, frames_path)
            except Exception:  # noqa: BLE001
                pass
            try:
                rows_n = base.write_telemetry(self.link, tele_path)
            except Exception:  # noqa: BLE001
                rows_n = 0
            with open(steps_path, "w", encoding="utf-8") as handle:
                for row in self.steps:
                    handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            self._write_report(report_path, steps_path, frames_path, tele_path, rows_n)
            try:
                self.link.close()
            except Exception:  # noqa: BLE001
                pass
            self.say(f"\n帧留痕：{os.path.abspath(frames_path)}")
            self.say(f"遥测 CSV：{os.path.abspath(tele_path)}（{rows_n} 行）")
            self.say(f"每步记录：{os.path.abspath(steps_path)}")
            self.say(f"报告：{os.path.abspath(report_path)}")
        return code

    def _write_report(self, path: str, steps_path: str, frames_path: str,
                      tele_path: str, tele_rows: int) -> None:
        lines = [
            "# 真机确认向导报告（第 5 / 6 / 8 步）",
            "",
            f"- 链路：{getattr(self.link, '_name', '') or '(未知)'}",
            f"- 模式：{self.mode}",
            f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 操作人：{self.operator}",
            f"- 原始数据：`{os.path.basename(frames_path)}`、"
            f"`{os.path.basename(tele_path)}`（{tele_rows} 行）、"
            f"`{os.path.basename(steps_path)}`",
            "",
            "| 步骤 | 结论 | 实测值 | 与预期差异 / 下一步 | 证据 |",
            "| --- | --- | --- | --- | --- |",
        ]
        for row in self.results:
            lines.append(f"| {row['step']} | {row['status']} | {row['measured']} | "
                         f"{row['diff']} | 见 `{os.path.basename(tele_path)}` 与 "
                         f"`{os.path.basename(steps_path)}` 中该步 stats |")
        if not self.results:
            lines.append("| （未执行） | FAIL | 前置检查未通过 | 见上方终端输出 | 无 |")

        lines += ["", "## §8.3 关账表回填（可直接粘进 `docs/bringup.md` §8.3）", "",
                  "| 步 | 判定 | 实测证据 | 人工确认人 / 时间 |",
                  "| --- | --- | --- | --- |"]
        for row in self.results:
            lines.append(f"| {row['step']} | {row['status']} | {row['measured']}；"
                         f"原始帧/遥测/每步记录见同目录三件套 | {self.operator} / "
                         f"{time.strftime('%Y-%m-%d %H:%M')} |")
        lines += ["",
                  "> 口径：OBSERVED = 数值已记录、判定需人工/仪器确认；SKIP = 明确的未执行（原因在差异列）；",
                  "> PASS 只在真机链路且人工确认过时给出；非真机（TCP 模拟器）一律降级为 OBSERVED/SKIP。"]
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- #
# 命令行
# --------------------------------------------------------------------------- #


class _Answers:
    """非交互自测：从文件逐行取回答；用完之后回车。"""

    def __init__(self, path: Optional[str]) -> None:
        self._lines: List[str] = []
        if path:
            with open(path, encoding="utf-8") as handle:
                self._lines = [line.rstrip("\n") for line in handle]
        self._i = 0

    def __call__(self, prompt: str) -> str:
        print(f"{prompt}", end="", flush=True)
        if self._i < len(self._lines):
            value = self._lines[self._i]
            self._i += 1
            print(value)
            return value
        print("")
        return ""


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="真机确认向导（第 5/6/8 步）")
    parser.add_argument("--port", help="串口，如 COM5；省略时自动找第一个")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--tcp", help="改用 TCP（host:port），仅用于无板子时自测脚本")
    parser.add_argument("--only", default="5,6,8", help="只走这几步，如 5 或 6,8")
    parser.add_argument("--out", default=os.path.join(_TOOLS_DIR, "..", "docs"))
    parser.add_argument("--answers", help="从文件逐行读回答（非交互自测用）")
    args = parser.parse_args(argv)

    port = args.port
    if not args.tcp and not port:
        ports = base._find_ports()
        if not ports:
            print("未发现任何串口设备：板子/CH340 未枚举，或驱动未安装。")
            print("插入后先看设备管理器有没有 USB-SERIAL CH340，再：")
            print("  python tools/bringup_wizard.py --port COMx")
            print("没有板子时想跑通脚本本身：python tools/fake_mcu.py --port 19011 "
                  "然后 --tcp 127.0.0.1:19011")
            return 2
        port = ports[0]
        print(f"未指定 --port，自动选择 {port}（可用：{ports}）")

    only = tuple(int(x) for x in str(args.only).replace(" ", "").split(",") if x)

    link = base.Link(port=port, baud=args.baud, tcp=args.tcp)
    try:
        link.open()
    except Exception as exc:  # noqa: BLE001
        print(f"打开链路失败：{exc}")
        if not args.tcp:
            print("先确认端口与占用（上位机若已连接同一端口，会 PermissionError）："
                  "关掉上位机，或换一个端口。")
        return 2

    ask = input
    if args.answers:
        if not os.path.exists(args.answers):
            print(f"回答文件不存在：{args.answers}（--answers 只用于非交互自测）")
            return 2
        ask = _Answers(args.answers)
    wizard = Wizard(link=link, ask=ask, say=print, out_dir=os.path.abspath(args.out),
                    real_machine=not bool(args.tcp), port=port, baud=args.baud,
                    tcp=args.tcp, only=only)
    return wizard.run()


if __name__ == "__main__":
    raise SystemExit(main())
