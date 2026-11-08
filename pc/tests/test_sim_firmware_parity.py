"""卡 57：固件与内置模拟器的应答帧逐字节一致性。

一份命令序列，两个执行器：

* 固件执行器：``mcu/test/app_frame_host.c`` 编译出的主机侧程序，内部就是
  ``pid_app.c`` 的真实命令分发；
* 模拟器执行器：``serialpid.sim.engine.SimEngine``（内置模拟器与 TCP 薄壳共用）。

同一序列分别喂两边，断言每个命令的应答字节完全相同。序列覆盖正常、越界、
畸形长度与「下行类型误发」四类；新增用例只改 ``CASES``，不改执行器。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pc"))

from serialpid.protocol import (  # noqa: E402
    AckResult,
    PacketType,
    PidErrorCode,
    StepPhase,
    encode,
    pack_error,
    pack_pid_ack,
    pack_pid_set,
    pack_pong,
    pack_sp_set,
    pack_step_event,
    pack_step_start,
    pack_telemetry,
    parse_frame,
    unpack_error,
    unpack_pid_ack,
    unpack_step_event,
)
from serialpid.sim.engine import SimEngine  # noqa: E402
from serialpid.sim.transport import SimTransport  # noqa: E402

#: 一份序列，两个执行器共用。键名只用于 pytest 参数标识。
CASES = {
    "normal": [
        encode(PacketType.PING, b""),
        encode(PacketType.PID_SET, pack_pid_set(2.0, 0.5, 0.1, 30.0)),
        encode(PacketType.SP_SET, pack_sp_set(35.0)),
        encode(PacketType.STEP_START, pack_step_start(5.0, 1000)),
        encode(PacketType.STEP_STOP, b""),
        encode(PacketType.RESET, b""),
    ],
    "out_of_range": [
        encode(PacketType.PID_SET, pack_pid_set(2.0, 0.5, 0.1, 30.0)),
        encode(PacketType.PID_SET, pack_pid_set(1e9, 0.5, 0.1, 30.0)),
        encode(PacketType.PID_SET, pack_pid_set(2.0, 0.5, 0.1, 1e11)),
        encode(PacketType.SP_SET, pack_sp_set(1e9)),
        encode(PacketType.STEP_START, pack_step_start(1e9, 1000)),
        encode(PacketType.STEP_START, pack_step_start(5.0, 0)),
        encode(PacketType.STEP_START, pack_step_start(5.0, 60001)),
    ],
    "malformed": [
        encode(PacketType.PID_SET, b"\x00" * 15),
        encode(PacketType.SP_SET, b"\x00" * 3),
        encode(PacketType.STEP_START, b"\x00" * 7),
        encode(0x66, b""),  # 固件不认识的包类型
    ],
    "downlink_noise": [
        encode(PacketType.PONG, pack_pong(2, 1)),
        encode(PacketType.PID_ACK, pack_pid_ack(2.0, 0.5, 0.1, 25.0, 0)),
        encode(PacketType.TELEMETRY, pack_telemetry(100, 25.0, 20.0, 10.0, 5.0)),
        encode(PacketType.STEP_EVENT, pack_step_event(StepPhase.IDLE, 0)),
        encode(PacketType.ERROR, pack_error(PidErrorCode.NONE, "note")),
    ],
}


@pytest.fixture(scope="module")
def firmware_host() -> Path:
    """编译固件帧级执行器；没有 gcc 时跳过固件侧比较（模拟器侧用例仍跑）。"""
    gcc = shutil.which("gcc")
    if not gcc:
        pytest.skip("未找到 gcc，跳过固件帧级执行器")
    exe = Path(tempfile.gettempdir()) / f"serialpid_app_frame_host_{os.getpid()}.exe"
    src = ROOT / "mcu" / "test" / "app_frame_host.c"
    cmd = [
        gcc, "-std=c11", "-Wall", "-Wextra",
        "-I", str(ROOT / "mcu" / "Inc"), "-I", str(ROOT / "mcu" / "test"),
        str(src),
        str(ROOT / "mcu" / "Src" / "pid_comm.c"),
        str(ROOT / "mcu" / "Src" / "pid_calc.c"),
        str(ROOT / "mcu" / "Src" / "pid_app.c"),
        "-o", str(exe),
    ]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    assert proc.returncode == 0, f"编译失败：{proc.stderr}"
    return exe


def _sim_replies(frames: list[bytes]) -> list[bytes]:
    engine = SimEngine(transport=SimTransport(), manual=True)
    return [b"".join(engine.feed(frame)) for frame in frames]


def _firmware_replies(exe: Path, frames: list[bytes]) -> list[bytes]:
    lines = "".join(frame.hex().upper() + "\n" for frame in frames)
    proc = subprocess.run(
        [str(exe)], input=lines, capture_output=True, text=True, timeout=10
    )
    assert proc.returncode == 0, proc.stderr
    out = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    assert len(out) == len(frames), f"执行器输出行数不符：{out}"
    return [b"" if line == "-" else bytes.fromhex(line) for line in out]


@pytest.mark.parametrize("case", CASES)
def test_firmware_and_simulator_reply_byte_identical(case: str, firmware_host: Path) -> None:
    frames = CASES[case]
    sim = _sim_replies(frames)
    fw = _firmware_replies(firmware_host, frames)
    assert [f for f in sim] == [f for f in fw], (
        f"{case} 序列帧不一致\n模拟器={[x.hex() for x in sim]}\n固件={[x.hex() for x in fw]}"
    )


def test_sim_rejects_kp_1e9_with_old_values() -> None:
    """bringup 步骤 3 的回归点：Kp=1e9 必须回 BAD_PARAM 且旧四值不变。"""
    engine = SimEngine(transport=SimTransport(), manual=True)
    engine.feed(encode(PacketType.PID_SET, pack_pid_set(2.0, 0.5, 0.1, 30.0)))
    from serialpid.protocol import parse_frame

    replies = engine.feed(encode(PacketType.PID_SET, pack_pid_set(1e9, 0.5, 0.1, 30.0)))
    assert len(replies) == 1
    frame = parse_frame(replies[0])
    assert frame.type == PacketType.PID_ACK
    assert unpack_pid_ack(frame.payload) == pytest.approx((2.0, 0.5, 0.1, 30.0, AckResult.REJECTED))
    assert engine.snapshot()["kp"] == pytest.approx(2.0)


def test_sim_step_hold_zero_and_oversize_rejected() -> None:
    engine = SimEngine(transport=SimTransport(), manual=True)
    for hold in (0, 60001):
        replies = engine.feed(encode(PacketType.STEP_START, pack_step_start(5.0, hold)))
        assert len(replies) == 1
        from serialpid.protocol import parse_frame

        frame = parse_frame(replies[0])
        assert frame.type == PacketType.ERROR
        assert unpack_error(frame.payload)[0] == PidErrorCode.STEP


def test_sim_step_stop_without_active_step_is_silent() -> None:
    engine = SimEngine(transport=SimTransport(), manual=True)
    assert engine.feed(encode(PacketType.STEP_STOP, b"")) == []


def test_sim_step_restart_emits_idle_then_running() -> None:
    engine = SimEngine(transport=SimTransport(), manual=True)
    engine.feed(encode(PacketType.STEP_START, pack_step_start(5.0, 1000)))
    replies = engine.feed(encode(PacketType.STEP_START, pack_step_start(6.0, 2000)))
    phases = [unpack_step_event(parse_frame(raw).payload)[0] for raw in replies]
    assert phases == [StepPhase.IDLE, StepPhase.RUNNING]
