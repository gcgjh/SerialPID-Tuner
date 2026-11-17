# -*- coding: utf-8 -*-
"""命令级等待器（card77）：确认/事件/超时/不重发，以及两处 GUI 提示。"""

from __future__ import annotations

import time

import pytest

from serialpid.comm import ACK_TIMEOUT_DEFAULT_S, clamp_ack_timeout
from serialpid.protocol import (
    PacketType,
    StepPhase,
    encode,
    pack_pid_ack,
    pack_pid_set,
    pack_sp_set,
    pack_step_event,
    pack_telemetry,
)
from serialpid.sim.degradation import DegradedTransport, LinkConfig
from serialpid.sim.transport import SimTransport


def _wait_until(predicate, timeout: float = 1.6) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _open_core(ack_timeout: float = 0.5):
    from serialpid.comm import CommCore

    timeouts = []
    core = CommCore(
        ack_timeout=ack_timeout,
        idle_timeout=0.0,
        heartbeat_interval=0.0,
        on_ack_timeout=lambda command, waited: timeouts.append((command, waited)),
    )
    transport = SimTransport()
    assert core.open("sim", "sim", 0, transport=transport)
    return core, transport, timeouts


def test_pid_set_without_ack_times_out_once_and_never_resends():
    core, transport, timeouts = _open_core(0.5)
    try:
        core.send(PacketType.PID_SET, pack_pid_set(1.0, 2.0, 3.0, 4.0))
        assert _wait_until(lambda: bool(timeouts), timeout=1.5)
        assert len(timeouts) == 1
        assert timeouts[0][0] == PacketType.PID_SET
        assert timeouts[0][1] >= 450
        # 不自动重发：只应有两笔 TX：命令本身 + 无（心跳关闭）
        assert core.stats_snapshot().tx_frames == 1
        assert not core._pending  # noqa: SLF001 - 断言等待表已清空
    finally:
        core.close()


def test_pid_ack_cancels_timeout_and_clears_short_lived_entry():
    core, transport, timeouts = _open_core(0.5)
    try:
        core.send(PacketType.PID_SET, pack_pid_set(1.0, 2.0, 3.0, 4.0))
        transport.emit(encode(PacketType.PID_ACK, pack_pid_ack(1.0, 2.0, 3.0, 4.0, 0)))
        assert _wait_until(lambda: not core._pending, timeout=0.8)
        # 再等超过超时窗口：已确认的命令不能再报一次
        # async-ok: 负向观察窗，确认后必须静默整个超时周期
        time.sleep(0.6)
        assert timeouts == []
    finally:
        core.close()


def test_two_pid_sets_do_not_accumulate_after_ack_and_timeout():
    core, transport, timeouts = _open_core(0.5)
    try:
        core.send(PacketType.PID_SET, pack_pid_set(1.0, 0.0, 0.0, 1.0))
        core.send(PacketType.PID_SET, pack_pid_set(2.0, 0.0, 0.0, 2.0))
        transport.emit(encode(PacketType.PID_ACK, pack_pid_ack(1.0, 0.0, 0.0, 1.0, 0)))
        assert _wait_until(
            lambda: len(core._pending.get(PacketType.PID_SET, ())) == 1
        )
        assert _wait_until(lambda: bool(timeouts), timeout=1.5)
        assert len(timeouts) == 1
        assert not core._pending  # 两笔都已结清：一笔 ACK，一笔超时
    finally:
        core.close()


def test_step_start_waits_for_running_event_not_a_plain_ack():
    core, transport, timeouts = _open_core(0.5)
    try:
        core.send(PacketType.STEP_START)
        # 普通 PID_ACK 不能结清 STEP_START：它等的是事件，不是 ACK
        transport.emit(encode(PacketType.PID_ACK, pack_pid_ack(1.0, 0.0, 0.0, 1.0, 0)))
        # async-ok: 负向观察窗，确认普通 ACK 不会错误撤销阶跃等待
        time.sleep(0.2)
        assert core._pending  # noqa: SLF001
        transport.emit(encode(PacketType.STEP_EVENT, pack_step_event(StepPhase.RUNNING, 10)))
        assert _wait_until(lambda: not core._pending, timeout=0.8)
        # async-ok: 负向观察窗，STEP_EVENT 已到后不得再报超时
        time.sleep(0.6)
        assert timeouts == []
    finally:
        core.close()


def test_step_start_without_event_times_out():
    core, transport, timeouts = _open_core(0.5)
    try:
        core.send(PacketType.STEP_START)
        assert _wait_until(lambda: bool(timeouts), timeout=1.5)
        assert [item[0] for item in timeouts] == [PacketType.STEP_START]
        assert core.stats_snapshot().tx_frames == 1
    finally:
        core.close()


def test_sp_set_waits_for_matching_telemetry_echo():
    core, transport, timeouts = _open_core(0.5)
    try:
        core.send(PacketType.SP_SET, pack_sp_set(42.0))
        # 旧 SP 的遥测不能把新命令结清
        transport.emit(encode(PacketType.TELEMETRY, pack_telemetry(1, 41.0, 40.0, 0.0, 1.0)))
        assert _wait_until(lambda: bool(timeouts), timeout=1.5)
        assert len(timeouts) == 1
        assert not core._pending
    finally:
        core.close()


def test_sp_set_matching_echo_cancels_timeout():
    core, transport, timeouts = _open_core(0.5)
    try:
        core.send(PacketType.SP_SET, pack_sp_set(42.0))
        transport.emit(encode(PacketType.TELEMETRY, pack_telemetry(1, 42.0, 40.0, 0.0, 2.0)))
        assert _wait_until(lambda: not core._pending, timeout=0.8)
        # async-ok: 负向观察窗，SP 回显已到后不得再报超时
        time.sleep(0.6)
        assert timeouts == []
    finally:
        core.close()


def test_ack_timeout_is_clamped_and_default_two_seconds():
    assert clamp_ack_timeout(2.0) == pytest.approx(2.0)
    assert ACK_TIMEOUT_DEFAULT_S == pytest.approx(2.0)
    assert clamp_ack_timeout(0.1) == pytest.approx(0.5)
    assert clamp_ack_timeout(99.0) == pytest.approx(10.0)
    assert clamp_ack_timeout(float("nan")) == pytest.approx(2.0)


def test_timeout_message_distinguishes_ack_echo_and_event():
    """“等 ACK”“等遥测回显”“等事件”在文案里必须能分出来，不能一律叫确认。"""
    from serialpid.messages import ack_timeout_message

    pid = ack_timeout_message("PID_SET", 2000)
    sp = ack_timeout_message("SP_SET", 2000)
    step = ack_timeout_message("STEP_START", 2000)
    assert "PID_ACK" in pid.phenomenon
    assert "遥测回显" in sp.phenomenon
    assert "STEP_EVENT" in step.phenomenon
    assert all("程序不会自动重发" in item.next_step for item in (pid, sp, step))


def test_simulator_swallows_ack_without_dropping_telemetry():
    """离线引擎的“吞 ACK”只吞 PID_ACK / STEP_EVENT，遥测照常走。"""
    inner = SimTransport()
    transport = DegradedTransport(
        inner, LinkConfig(enabled=True, drop_ack=1.0, seed=20261117)
    )
    transport.open("sim", 115200)
    try:
        transport.emit(encode(PacketType.PID_ACK, pack_pid_ack(1.0, 0.0, 0.0, 1.0, 0)))
        transport.emit(encode(PacketType.TELEMETRY, pack_telemetry(1, 1.0, 1.0, 0.0, 0.0)))
        frames = inner.read(1024)
        assert frames == encode(
            PacketType.TELEMETRY, pack_telemetry(1, 1.0, 1.0, 0.0, 0.0)
        )
        assert transport.counters.ack_swallowed == 1
        assert transport.counters.frames_down == 2
    finally:
        transport.close()


@pytest.mark.skipif(
    not __import__("importlib").util.find_spec("PySide6"),
    reason="PySide6 不可用",
)
def test_parameter_and_step_panels_show_concrete_timeout_message():
    from PySide6.QtWidgets import QApplication

    from serialpid.gui.param_panel import ParamPanel
    from serialpid.gui.step_panel import StepPanel

    app = QApplication.instance() or QApplication([])
    param = ParamPanel(None)
    step = StepPanel(None)
    param.show_ack_timeout("PID_SET", 2010)
    step.show_ack_timeout("STEP_START", 2010)
    for label in (param._ack_label, step._ack_label):  # noqa: SLF001
        assert "未收到确认" in label.text()
        assert "2.0 秒" in label.text()
        assert "不会自动重发" in label.text()
        assert "现象：" in label.toolTip() and "下一步：" in label.toolTip()
    # 收到 STEP_EVENT 后，旧的超时提示必须收起，不能挂在界面上
    step.show_phase(StepPhase.RUNNING)
    assert step._ack_label.isHidden()  # noqa: SLF001
    app.processEvents()
