"""卡63：真机确认向导的判定与报告（不碰串口、不驱动执行器）。

这一组守三条硬约束：

* **没测的东西不能判 PASS**：非真机链路（TCP 模拟器）下第 5/6 步最高只到 OBSERVED，
  第 8 步直接 SKIP（模拟器状态在进程内存里，断电验证没有意义）；
* **物理意义的判定权在人**：方向对不对由人回答，脚本只把"人说的 y/n"和"Δ 是否超过门槛"
  两个条件合起来判；
* **数据必须落盘可回溯**：报告要带操作人、模式、原始数据文件名，并给出可直接粘进
  `docs/bringup.md` §8.3 的回填行。
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))

import bringup_wizard  # noqa: E402
from serialpid.protocol import (  # noqa: E402
    Frame,
    PacketType,
    encode,
    pack_error,
    pack_telemetry,
)


def _frames(count: int, sp: float, pv: float, out: float, jitter: float = 0.0):
    """构造 ``count`` 帧遥测；``jitter`` 让 PV 上下摆动，用来造出非零 σ。"""
    rows = []
    for index in range(count):
        pv_i = pv + (jitter if index % 2 else -jitter)
        rows.append((index * 0.05,
                     Frame(PacketType.TELEMETRY,
                           pack_telemetry(index * 50, sp, pv_i, out, 0.0))))
    return rows


def test_sample_reports_mean_range_and_last_sp():
    stats = bringup_wizard.sample(_frames(4, sp=30.0, pv=25.0, out=40.0, jitter=0.5))

    assert stats["count"] == 4
    assert stats["sp_last"] == 30.0
    assert stats["pv_mean"] == 25.0
    assert stats["pv_min"] == 24.5 and stats["pv_max"] == 25.5
    assert stats["pv_std"] == 0.5
    assert stats["out_mean"] == 40.0


def test_sample_without_telemetry_keeps_error_frames():
    errors_only = [(0.0, Frame(PacketType.ERROR, pack_error(0x04, "flash erase failed")))]
    stats = bringup_wizard.sample(errors_only)

    assert stats["count"] == 0
    assert stats["errors"] and stats["errors"][0][0] == 0x04


def test_step5_passes_on_moved_and_confirmed_real_machine():
    before = bringup_wizard.sample(_frames(80, 30.0, 22.5, 25.0, jitter=0.4))
    after = bringup_wizard.sample(_frames(40, 30.0, 23.7, 25.0, jitter=0.3))

    verdict = bringup_wizard.judge_step5(before, after, confirmed=True, real_machine=True)

    assert verdict["status"] == "PASS"
    assert "PASS" not in verdict["diff"]  # 无差异时写"无"
    assert verdict["diff"] == "无"
    assert "Δ=+1.200" in verdict["measured"]


def test_step5_threshold_uses_standard_error_not_raw_sigma():
    """闭环运行中的纹波不是噪声：Δ 只比 3σ 大一点点时不该判"没动"。"""
    before = bringup_wizard.sample(_frames(80, 30.0, 22.5, 25.0, jitter=0.4))  # σ=0.40
    after = bringup_wizard.sample(_frames(40, 30.0, 23.7, 25.0, jitter=0.3))  # Δ=1.20

    verdict = bringup_wizard.judge_step5(before, after, confirmed=True, real_machine=True)

    assert verdict["status"] == "PASS"
    assert "3σ/√n" in verdict["measured"]


def test_step5_fails_when_operator_says_direction_is_wrong():
    before = bringup_wizard.sample(_frames(80, 30.0, 22.5, 25.0, jitter=0.4))
    after = bringup_wizard.sample(_frames(40, 30.0, 23.7, 25.0, jitter=0.3))

    verdict = bringup_wizard.judge_step5(before, after, confirmed=False, real_machine=True)

    assert verdict["status"] == "FAIL"
    assert "方向与预期相反" in verdict["diff"]


def test_step5_fails_when_pv_did_not_move():
    before = bringup_wizard.sample(_frames(80, 30.0, 22.5, 25.0, jitter=0.1))
    after = bringup_wizard.sample(_frames(40, 30.0, 22.52, 25.0, jitter=0.1))

    verdict = bringup_wizard.judge_step5(before, after, confirmed=True, real_machine=True)

    assert verdict["status"] == "FAIL"
    assert "ADC 通道" in verdict["diff"]


def test_step5_caps_at_observed_on_simulator():
    before = bringup_wizard.sample(_frames(80, 30.0, 22.5, 25.0, jitter=0.4))
    after = bringup_wizard.sample(_frames(40, 30.0, 23.7, 25.0, jitter=0.3))

    verdict = bringup_wizard.judge_step5(before, after, confirmed=True, real_machine=False)

    assert verdict["status"] == "OBSERVED"
    assert "不能判物理 PASS" in verdict["diff"]


def test_step6_tier_flags_meter_disagreement():
    stats = bringup_wizard.sample(_frames(60, 30.0, 30.0, 50.4))
    verdict = bringup_wizard.judge_step6(50.0, stats, reached=True, meter=62.0,
                                         real_machine=True)

    assert verdict["status"] == "FAIL"
    assert "差 11.60 个百分点" in verdict["diff"]


def test_step6_tier_without_meter_is_observed_never_pass():
    stats = bringup_wizard.sample(_frames(60, 30.0, 30.0, 50.4))
    verdict = bringup_wizard.judge_step6(50.0, stats, reached=True, meter=None,
                                         real_machine=True)

    assert verdict["status"] == "OBSERVED"
    assert "未确认" in verdict["diff"]


def test_step6_tier_missing_the_band_is_recorded_not_failed():
    """推不到 25/50/75 只是"按实际档位记录"，不能直接判输出失败。"""
    stats = bringup_wizard.sample(_frames(60, 30.0, 30.0, 41.0))
    verdict = bringup_wizard.judge_step6(75.0, stats, reached=False, meter=None,
                                         real_machine=True)

    assert verdict["status"] == "OBSERVED"
    assert "按实际档位记录" in verdict["diff"]


def _levels(outs, meters=None):
    meters = meters or [None] * len(outs)
    return [{"target": target, "out": out, "meter": meter, "count": True,
             "reached": abs(out - target) <= bringup_wizard.OUT_BAND}
            for target, out, meter in zip(bringup_wizard.OUT_TIERS, outs, meters)]


def test_step6_sweep_passes_on_wide_monotonic_and_matching_meters():
    verdict = bringup_wizard.judge_step6_sweep(
        _levels([35.0, 55.0, 78.0], [35.4, None, 77.6]), real_machine=True)

    assert verdict["status"] == "PASS"
    assert "三档跨度 43.0" in verdict["measured"]


def test_step6_sweep_fails_when_output_barely_moves():
    verdict = bringup_wizard.judge_step6_sweep(
        _levels([20.0, 22.0, 24.0]), real_machine=True)

    assert verdict["status"] == "FAIL"
    assert "HAL_TIM_PWM_Start" in verdict["diff"]


def test_step6_sweep_accepts_a_thirty_point_span():
    """闭环下 OUT 到不了 0..100 全程，30 个百分点已经证明确实被驱动。"""
    verdict = bringup_wizard.judge_step6_sweep(
        _levels([24.0, 44.0, 56.0], [24.5, None, None]), real_machine=True)

    assert verdict["status"] == "PASS"
    assert "三档跨度 32.0" in verdict["measured"]


def test_step6_sweep_fails_when_tiers_are_not_monotonic():
    verdict = bringup_wizard.judge_step6_sweep(
        _levels([70.0, 80.0, 30.0]), real_machine=True)

    assert verdict["status"] == "FAIL"
    assert "单调" in verdict["diff"]


def test_step6_sweep_fails_on_any_meter_mismatch():
    verdict = bringup_wizard.judge_step6_sweep(
        _levels([35.0, 55.0, 78.0], [60.0, None, None]), real_machine=True)

    assert verdict["status"] == "FAIL"
    assert "25.00 个百分点" in verdict["diff"]


def test_step6_sweep_without_any_meter_stays_observed():
    verdict = bringup_wizard.judge_step6_sweep(_levels([35.0, 55.0, 78.0]),
                                               real_machine=True)

    assert verdict["status"] == "OBSERVED"
    assert "没读仪表" in verdict["diff"]


def test_step6_sweep_caps_at_observed_on_simulator():
    verdict = bringup_wizard.judge_step6_sweep(
        _levels([35.0, 55.0, 78.0], [35.0, None, 78.0]), real_machine=False)

    assert verdict["status"] == "OBSERVED"
    assert "没有真实 PWM 波形" in verdict["diff"]


def test_step8_passes_on_restored_value_and_mentions_restore():
    verdict = bringup_wizard.judge_step8(before_sp=28.0, after_sp=50.0, wrote=True,
                                         restored=True)

    assert verdict["status"] == "PASS"
    assert "已恢复原 SP" in verdict["evidence"]


def test_step8_fails_when_value_did_not_survive_power_cycle():
    verdict = bringup_wizard.judge_step8(before_sp=28.0, after_sp=28.0, wrote=True,
                                         restored=False)

    assert verdict["status"] == "FAIL"
    assert "nvm_load 未挂" in verdict["diff"]


def test_step8_fails_when_no_telemetry_after_power_up():
    verdict = bringup_wizard.judge_step8(before_sp=28.0, after_sp=None, wrote=True,
                                         restored=False)

    assert verdict["status"] == "FAIL"
    assert "端口" in verdict["diff"]


class _StubLink:
    """按脚本顺序返回 collect 结果；记录下发的帧。"""

    def __init__(self, batches, name="stub://link"):
        self._batches = list(batches)
        self._name = name
        self.sent = []
        self.closed = 0
        self.records = []

    def collect(self, seconds, until=None):
        return self._batches.pop(0) if self._batches else []

    def write(self, raw):
        self.sent.append(bytes(raw))

    def close(self):
        self.closed += 1


def _answers(values):
    queue = list(values)

    def ask(prompt):
        print(prompt, end="")
        return queue.pop(0) if queue else ""

    return ask


def test_wizard_reports_environment_exit_code_when_no_telemetry(tmp_path):
    link = _StubLink([[], [], []])
    wizard = bringup_wizard.Wizard(
        link=link, ask=_answers(["操作人A", "", "", "", ""]), say=lambda *_: None,
        out_dir=str(tmp_path), real_machine=True, port="COM9")

    assert wizard.run() == 2
    report = list(tmp_path.glob("bringup_wizard_report_*.md"))
    assert report and "（未执行）" in report[0].read_text(encoding="utf-8")


def test_wizard_step5_records_answer_and_caps_on_simulator(tmp_path):
    frames_before = _frames(80, 30.0, 22.5, 25.0, jitter=0.4)
    frames_after = _frames(40, 30.0, 23.7, 25.0, jitter=0.3)
    link = _StubLink([frames_before,        # preflight / 继续确认
                      frames_before,        # _ensure_alive
                      frames_before,        # 基线
                      frames_after])        # 变化后
    wizard = bringup_wizard.Wizard(
        link=link, ask=_answers(["操作人B", "", "", "", "y"]), say=lambda *_: None,
        out_dir=str(tmp_path), real_machine=False, tcp="127.0.0.1:19011", only=(5,))

    code = wizard.run()

    assert code == 0  # OBSERVED 不算 FAIL
    assert wizard.results[0]["status"] == "OBSERVED"
    steps = list(tmp_path.glob("bringup_wizard_steps_*.jsonl"))
    assert steps
    rows = [json.loads(line) for line in steps[0].read_text(encoding="utf-8").splitlines()]
    assert any(row["step"] == "5 判定" and row["answers"]["confirmed_direction"] is True
               for row in rows)


def test_wizard_step6_skip_never_drives_actuator_and_writes_skip_row(tmp_path):
    link = _StubLink([_frames(60, 25.0, 25.0, 25.0), _frames(1, 25.0, 25.0, 25.0)])
    wizard = bringup_wizard.Wizard(
        link=link, ask=_answers(["操作人C", "", "s"]), say=lambda *_: None,
        out_dir=str(tmp_path), real_machine=True, port="COM9", only=(6,))

    code = wizard.run()

    assert code == 0
    assert wizard.results[0]["status"] == "SKIP"
    assert link.sent == []  # 跳过时一帧都不发


def test_wizard_step8_is_skipped_on_simulator_without_touching_sp(tmp_path):
    link = _StubLink([_frames(60, 30.0, 25.0, 40.0)])
    wizard = bringup_wizard.Wizard(
        link=link, ask=_answers(["操作人D", ""]), say=lambda *_: None,
        out_dir=str(tmp_path), real_machine=False, tcp="127.0.0.1:19011", only=(8,))

    code = wizard.run()

    assert code == 0
    assert wizard.results[0]["status"] == "SKIP"
    assert "不能断电" in wizard.results[0]["measured"]
    assert link.sent == []


def test_report_contains_bringup_8_3_backfill_block(tmp_path):
    link = _StubLink([_frames(60, 30.0, 25.0, 40.0)])
    wizard = bringup_wizard.Wizard(
        link=link, ask=_answers(["张三", ""]), say=lambda *_: None,
        out_dir=str(tmp_path), real_machine=False, tcp="127.0.0.1:19011", only=(8,))
    wizard.run()

    report = list(tmp_path.glob("bringup_wizard_report_*.md"))[0]
    text = report.read_text(encoding="utf-8")

    assert "| 步 | 判定 | 实测证据 | 人工确认人 / 时间 |" in text
    assert "张三 / " in text
    assert "非真机" in text
    assert "bringup_wizard_steps_" in text


def test_set_sp_frame_is_a_real_sp_set_packet():
    link = _StubLink([])
    wizard = bringup_wizard.Wizard(
        link=link, ask=_answers([]), say=lambda *_: None, out_dir=".",
        real_machine=True, port="COM9")

    wizard._set_sp(50.0)

    assert link.sent[0][3] == PacketType.SP_SET
    assert link.sent[0] == encode(PacketType.SP_SET,
                                  link.sent[0][4:-6])
