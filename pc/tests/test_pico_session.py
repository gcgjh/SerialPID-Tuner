"""卡97：Pico（RP2040 USB CDC）会话适配的纯逻辑（不碰真机、不发帧）。

守四条：
* 端口按 VID:PID=2E8A 认，BOOTSEL 与多个候选都不猜；
* 30 分钟口径是 SP 32→36，不是卡72 的 32→40；
* 预算用尽记 SKIP（不是 FAIL、不是 PASS），报告里能看出来；
* `--check-plan` 只打印计划，不打开链路。
"""

from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))

import real_session  # noqa: E402


class _StubLink:
    _name = "stub://pico"

    def collect(self, *args, **kwargs):
        return []

    def write(self, *args, **kwargs):
        return None

    def close(self):
        return None


def _port(device, vid, pid, description="USB 串行设备"):
    return SimpleNamespace(device=device, vid=vid, pid=pid, description=description)


def _dict_port(device, pid, description="USB 串行设备"):
    return {"device": device, "vid": real_session.PICO_VID, "pid": pid,
            "description": description, "role": real_session.PICO_PIDS.get(pid, "")}


def test_pico_pid_vocabulary_matches_firmware_implementation():
    roles = real_session.PICO_PIDS
    assert "BOOTSEL" in roles[0x0003]
    # 卡96 实现值是 0x0005（不是卡面写的 0x000A）；MicroPython 可能复用同一 PID。
    assert "本仓库" in roles[0x0005]
    assert "MicroPython" in roles[0x0005]
    assert "不是本仓库" in roles[0x000A]
    assert real_session.PICO_VID == 0x2E8A


def test_pick_pico_port_accepts_single_cdc():
    chosen, reason = real_session.pick_pico_port([_dict_port("COM9", 0x000A)])
    assert chosen["device"] == "COM9"
    assert reason == ""


def test_pick_pico_port_refuses_when_only_bootsel():
    chosen, reason = real_session.pick_pico_port([_dict_port("COM7", 0x0003)])
    assert chosen is None
    assert "BOOTSEL" in reason


def test_pick_pico_port_refuses_to_guess_between_two_picos():
    ports = [_dict_port("COM9", 0x000A), _dict_port("COM10", 0x0005)]
    chosen, reason = real_session.pick_pico_port(ports)
    assert chosen is None
    assert "多个" in reason
    assert "COM9" in reason and "COM10" in reason


def test_pick_pico_port_reports_no_raspberry_pi_device():
    chosen, reason = real_session.pick_pico_port([])
    assert chosen is None
    assert "2E8A" in reason


def test_pico30_profile_is_conservative_not_card72_amplitude():
    profile = real_session.PICO30_PROFILE
    assert profile["sp0"] == 32.0
    assert profile["sp1"] == 36.0
    assert profile["sp2"] == 32.0
    assert profile["sp1"] != 40.0
    assert profile["budget_min"] == 30.0
    assert profile["hold"] < 240.0


def test_plan_text_states_budget_nominal_baud_and_peripheral_skips():
    text = real_session.build_pico_plan("COM6", 115200, 30.0, True)
    assert "30 分钟" in text
    assert "名义值" in text
    assert "待外设" in text
    assert "2E8A:0005" in text
    assert "0x02" in text
    assert "断电 10 s" in text


def test_check_plan_prints_without_opening_link(capsys):
    rc = real_session.main(["--pico", "--tcp", "127.0.0.1:1", "--check-plan",
                            "--profile", "pico30", "--skip-peripherals"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "30 分钟" in out
    assert "待外设" in out
    assert "CDC 端口与波特率不参与" in out


def test_budget_exhaustion_marks_skip_not_fail(tmp_path):
    session = real_session.Session(
        link=_StubLink(), ask=lambda prompt: "", say=lambda *_: None,
        out_dir=str(tmp_path), real_machine=False, operator="单测",
        carrier="Pico（RP2040 USB CDC）", budget_s=30.0)
    session.stamp = "20260101_000000"
    session.deadline = time.monotonic() - 1.0
    assert session._budget_left() < 0

    row = session._skip_for_budget(2)
    assert row["status"] == "SKIP"
    assert "预算" in row["measured"]
    assert session.state["segments"]["2"]["budget_skipped"] is True
    # SKIP 不能把段状态抬成 FAIL
    assert real_session.overall_status([row]) == "SKIP"

    session.state["budget"] = {"minutes": 0.5, "started_at": "2026-01-01 00:00:00"}
    text = session.build_report()
    assert "因预算跳过段：2" in text
    assert "载体：Pico" in text


def test_without_budget_deadline_is_none(tmp_path):
    session = real_session.Session(
        link=_StubLink(), ask=lambda prompt: "", say=lambda *_: None,
        out_dir=str(tmp_path), real_machine=False)
    assert session.deadline is None
    assert session._budget_left() is None
