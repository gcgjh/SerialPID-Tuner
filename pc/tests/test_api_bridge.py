# -*- coding: utf-8 -*-
"""card46：GUI 适配层（ApiBridge）的读写闭环。

关键口径：
* 写端点必须在**主线程**里调 ``ParamPanel.send_pid``（与界面下发同一条路径），
  HTTP 线程只等 ACK —— 所以这里的 POST 一律在后台线程发起，主线程 ``processEvents``
  模拟真实界面；
* 504 的语义是"结果未知"，晚到的 ACK 必须仍被记进 ``/api/status``。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: E402

    _HAS_QT = True
except ImportError:  # pragma: no cover
    _HAS_QT = False

import pytest  # noqa: E402

from serialpid.link_stats import LinkSnapshot  # noqa: E402
from serialpid.protocol import (  # noqa: E402
    PacketType,
    pack_pid_ack,
    pack_pid_set,
    pack_pong,
    pack_telemetry,
    unpack_pid_set,
)
from qt_lifecycle import flush_deferred_deletes  # noqa: E402

pytestmark = pytest.mark.skipif(not _HAS_QT, reason="PySide6 不可用")


class FakeWorker:
    """可控的假 CommWorker：记录下发，连接状态可切，统计恒为良好。"""

    def __init__(self, trace):
        self.connected = True
        self.trace = trace
        self.sent = []
        self.closed = False

    def send(self, pkt_type, payload=b"") -> None:
        self.sent.append((pkt_type, bytes(payload)))

    def stats_snapshot(self) -> LinkSnapshot:
        return LinkSnapshot(quality="ok", quality_reason="测试链路", fps=20.0)

    def close(self) -> None:
        self.closed = True


def _app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("SERIALPID_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("SERIALPID_NO_API", "1")
    app = _app()
    from serialpid.gui.main_window import MainWindow

    win = MainWindow()
    fake = FakeWorker(win._worker.trace)
    win._worker = fake
    win._param._worker = fake
    win._param_limits = {
        "kp": {"min": 0.0, "max": 100.0},
        "ki": {"min": 0.0, "max": 100.0},
        "kd": {"min": 0.0, "max": 100.0},
        "sp": {"min": -1000.0, "max": 1000.0},
    }
    win._fake = fake
    yield win
    win._api.stop()
    win.close()
    # 显式销毁，而不是等 GC 在后续用例/解释器退出时收 QObject：
    # 全量跑到并发用例时，旧窗口的 QTimer/QObject 若还挂在 GC 里，
    # 会以 "Fatal Python error: Aborted" 的形式把整个进程带走。
    win.deleteLater()
    flush_deferred_deletes(app)


def _pump(app, predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _request(port, path, method="GET", body=None, headers=None, timeout=5.0):
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _request_raw(port, path, timeout=5.0):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.status, response.read()


def _post_async(port, path, body):
    """在后台线程发 POST，返回 (thread, result_holder)。"""
    holder = {}

    def run():
        holder["response"] = _request(port, path, "POST", body)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, holder


# ---- 读端点 ---------------------------------------------------------------


def test_status_telemetry_and_frames(window):
    app = _app()
    port = window._api.start(0)
    assert port > 0

    for i in range(6):
        window._on_frame(
            PacketType.TELEMETRY, pack_telemetry(i * 50, 20.0, 19.5, 30.0, 0.5)
        )
    window._fake.trace.append("rx", int(PacketType.PONG), pack_pong(2, 1), t_ms=10)

    status, payload = _request(port, "/api/status")
    assert status == 200
    assert payload["connected"] is True
    assert payload["samples"] == 6
    assert payload["rate_hz"] == pytest.approx(20.0, abs=0.1)
    assert payload["last_sample"]["sp"] == pytest.approx(20.0)
    assert payload["params"]["source"] == "ui"
    assert payload["params"]["kp"] == pytest.approx(window._param._kp.value())
    assert payload["api"]["port"] == port

    status, payload = _request(port, "/api/telemetry?limit=2")
    assert status == 200
    assert payload["count"] == 2
    assert payload["samples"][-1]["t_ms"] == 250

    status, payload = _request(port, "/api/frames?limit=5")
    assert status == 200
    assert payload["count"] == 1
    assert payload["frames"][0]["name"] == "PONG"
    assert payload["frames"][0]["dir_label"] == "接收"

    status, payload = _request_raw(port, "/api/telemetry/csv")
    assert status == 200
    assert payload.startswith(b"\xef\xbb\xbf")

    _pump(app, lambda: True)


def test_params_switch_to_ack_after_pid_ack(window):
    port = window._api.start(0)
    window._on_frame(PacketType.PID_ACK, pack_pid_ack(3.2, 0.15, 0.4, 32.0, 0))
    status, payload = _request(port, "/api/status")
    assert status == 200
    assert payload["params"]["source"] == "ack"
    assert payload["params"]["kp"] == pytest.approx(3.2)
    assert payload["params"]["result"] == 0


# ---- 写端点：PID ----------------------------------------------------------


def test_post_pid_accepted_via_shared_path(window):
    app = _app()
    port = window._api.start(0, write_timeout=2.0)
    thread, holder = _post_async(port, "/api/pid", {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0})
    try:
        assert _pump(app, lambda: bool(window._fake.sent))
        pkt_type, payload = window._fake.sent[-1]
        assert pkt_type == PacketType.PID_SET
        assert payload == pack_pid_set(3.2, 0.15, 0.4, 32.0)
        kp, ki, kd, sp = unpack_pid_set(payload)
        window._on_frame(PacketType.PID_ACK, pack_pid_ack(kp, ki, kd, sp, 0))
        assert _pump(app, lambda: thread.is_alive() is False)
    finally:
        thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 200
    assert body["accepted"] is True
    assert body["kp"] == pytest.approx(3.2, rel=1e-6)
    assert body["result"] == 0


def test_post_pid_device_reject_maps_400(window):
    app = _app()
    port = window._api.start(0)
    thread, holder = _post_async(port, "/api/pid", {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0})
    try:
        assert _pump(app, lambda: bool(window._fake.sent))
        pkt_type, payload = window._fake.sent[-1]
        kp, ki, kd, sp = unpack_pid_set(payload)
        window._on_frame(PacketType.PID_ACK, pack_pid_ack(kp, ki, kd, sp, 1))
        assert _pump(app, lambda: thread.is_alive() is False)
    finally:
        thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 400
    assert body["error"] == "device_rejected"
    assert body["result"] == 1


def test_post_pid_not_connected_maps_409(window):
    app = _app()
    window._fake.connected = False
    port = window._api.start(0)
    thread, holder = _post_async(port, "/api/pid", {"kp": 1, "ki": 1, "kd": 1, "sp": 1})
    try:
        assert _pump(app, lambda: thread.is_alive() is False)
    finally:
        thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 409
    assert body["error"] == "not_connected"
    assert window._fake.sent == []


def test_post_pid_timeout_then_late_ack_still_recorded(window):
    app = _app()
    port = window._api.start(0, write_timeout=0.25)
    thread, holder = _post_async(port, "/api/pid", {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0})
    try:
        assert _pump(app, lambda: bool(window._fake.sent))
        assert _pump(app, lambda: thread.is_alive() is False, timeout=2.0)
    finally:
        thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 504
    assert body["error"] == "ack_timeout"
    assert "结果未知" in body["hint"]
    # 帧晚到：ACK 仍应落到 /api/status，供调用方复核而不是盲目重发
    pkt_type, payload = window._fake.sent[-1]
    kp, ki, kd, sp = unpack_pid_set(payload)
    window._on_frame(PacketType.PID_ACK, pack_pid_ack(kp, ki, kd, sp, 0))
    _status, payload_json = _request(port, "/api/status")
    assert payload_json["params"]["source"] == "ack"
    assert payload_json["params"]["kp"] == pytest.approx(3.2)


# ---- 写端点：SP -----------------------------------------------------------


def test_post_sp_confirmed_by_telemetry(window):
    app = _app()
    port = window._api.start(0, write_timeout=0.6)
    thread, holder = _post_async(port, "/api/sp", {"sp": 25.0})
    try:
        assert _pump(app, lambda: bool(window._fake.sent))
        assert window._fake.sent[-1][0] == PacketType.SP_SET
        window._on_frame(PacketType.TELEMETRY, pack_telemetry(0, 25.0, 24.0, 40.0, 1.0))
        assert _pump(app, lambda: thread.is_alive() is False)
    finally:
        thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 200
    assert body["confirmed_by"] == "telemetry"
    assert body["sp"] == pytest.approx(25.0)


def test_post_sp_without_echo_maps_504(window):
    app = _app()
    port = window._api.start(0, write_timeout=0.25)
    thread, holder = _post_async(port, "/api/sp", {"sp": 25.0})
    try:
        assert _pump(app, lambda: bool(window._fake.sent))
        assert _pump(app, lambda: thread.is_alive() is False, timeout=2.0)
    finally:
        thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 504
    assert body["error"] == "ack_timeout"


# ---- 鉴权 / 端口 / 并发 ---------------------------------------------------


def test_token_enforced_in_gui_server(window):
    port = window._api.start(0, token="abc")
    status, body = _request(port, "/api/status")
    assert status == 401
    status, body = _request(port, "/api/status", headers={"X-Token": "abc"})
    assert status == 200
    assert body["api"]["token_required"] is True


def test_port_fallback_from_occupied(window):
    import socket

    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    held = holder.getsockname()[1]
    try:
        actual = window._api.start(held)
        assert actual != held
        assert "顺延" in window._api.port_note
    finally:
        window._api.stop()
        holder.close()


def test_toggle_api_updates_indicator_and_config(window):
    app = _app()
    port = window._api.start(0)
    window._api_label.setText(f"API :{port}")
    window._api_action.setText("关闭本地 API")

    window._toggle_api()
    app.processEvents()
    assert not window._api.running
    assert window._api_label.isHidden()
    assert window._api_action.text() == "开启本地 API"

    window._toggle_api()
    app.processEvents()
    assert window._api.running
    assert window._api_label.text().startswith("API :")
    assert window._api_action.text() == "关闭本地 API"

    cfg_path = os.environ["SERIALPID_CONFIG"]
    with open(cfg_path, "r", encoding="utf-8") as handle:
        cfg = json.load(handle)
    assert cfg["http_api"]["enabled"] is True


def test_concurrent_writes_do_not_break_server(window):
    app = _app()
    port = window._api.start(0, write_timeout=1.0)
    total = 50
    results = []
    lock = threading.Lock()

    def worker():
        response = _request(port, "/api/pid",
                            "POST", {"kp": 2.0, "ki": 0.5, "kd": 0.1, "sp": 20.0},
                            timeout=15.0)
        with lock:
            results.append(response)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(total)]
    for thread in threads:
        thread.start()

    acked = 0
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        app.processEvents()
        while acked < len(window._fake.sent):
            pkt_type, payload = window._fake.sent[acked]
            assert pkt_type == PacketType.PID_SET
            kp, ki, kd, sp = unpack_pid_set(payload)
            window._on_frame(PacketType.PID_ACK, pack_pid_ack(kp, ki, kd, sp, 0))
            acked += 1
        if len(results) >= total:
            break
        time.sleep(0.002)
    for thread in threads:
        thread.join(timeout=10)   # 必须收干净，避免守护线程在解释器退出期被强拆

    assert len(results) == total
    assert all(status == 200 for status, _body in results)
    assert len(window._fake.sent) == total
    # 服务本身仍然健康：并发没有把监听线程或队列弄坏
    status, body = _request(port, "/api/status")
    assert status == 200
    assert body["ok"] is True


def test_model_endpoint_reads_tracker_drift_file(window, tmp_path, monkeypatch):
    """GUI 的 /api/model 与 tools/model_tracker.py 读同一份 JSONL。"""
    from serialpid.model_drift import append_record

    drift = tmp_path / "model_drift.jsonl"
    monkeypatch.setenv("SERIALPID_MODEL_DRIFT", str(drift))
    for gain in (2.0, 2.3):
        append_record(
            {
                "recorded_at": "2026-11-08T01:00:00+0800",
                "status": "ok",
                "model": {"family": "FOPDT", "gain": gain, "tau1_s": 10.0},
            },
            str(drift),
        )
    port = window._api.start(0)
    status, body = _request(port, "/api/model?limit=1")
    assert status == 200
    assert body["available"] is True
    assert body["count"] == 1
    assert body["latest"]["model"]["gain"] == 2.3

    status, body = _request(port, "/api/model")
    assert status == 200
    assert body["count"] == 2
    assert [row["gain"] for row in body["history"]] == [2.0, 2.3]


def test_model_endpoint_empty_when_no_drift_file(window, tmp_path, monkeypatch):
    monkeypatch.setenv("SERIALPID_MODEL_DRIFT", str(tmp_path / "missing.jsonl"))
    port = window._api.start(0)
    status, body = _request(port, "/api/model")
    assert status == 200
    assert body["available"] is False
    assert body["count"] == 0
    assert "model_tracker" in body["message"]


def test_api_end_to_end_over_tcp_fake_mcu(tmp_path, monkeypatch):
    """真 CommCore + TCP 模拟器 + HTTP API：读到的帧真的进了 trace，写的 PID 真的收到 ACK。"""
    import socket
    import subprocess

    monkeypatch.setenv("SERIALPID_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("SERIALPID_NO_API", "1")
    app = _app()
    root = os.path.join(os.path.dirname(__file__), "..", "..")
    mcu_port = 19021
    proc = subprocess.Popen(
        [sys.executable, os.path.join(root, "tools", "fake_mcu.py"), "--port", str(mcu_port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=root,
    )
    from serialpid.gui.main_window import CHANNEL_TCP, MainWindow

    win = None
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", mcu_port), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.skip("TCP 模拟器没起来")

        win = MainWindow()
        win._transport.setCurrentText(CHANNEL_TCP)
        win._target.setEditText(f"127.0.0.1:{mcu_port}")
        win._toggle_connection()
        assert _pump(app, lambda: win._worker.connected, 5.0), "TCP 没连上"

        port = win._api.start(0, write_timeout=2.0)
        assert _pump(app, lambda: len(win._buffer) >= 8, 10.0), "没收到遥测"

        status, body = _request(port, "/api/status")
        assert status == 200
        assert body["connected"] is True
        assert body["samples"] >= 8
        assert body["channel"]["kind"] == "tcp"

        status, body = _request(port, "/api/frames?limit=10")
        assert status == 200
        assert body["count"] > 0            # 真实 CommCore 会把帧写进 trace

        thread, holder = _post_async(
            port, "/api/pid", {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0}
        )
        assert _pump(app, lambda: thread.is_alive() is False, 5.0)
        thread.join(timeout=3)
        status, body = holder["response"]
        assert status == 200, body
        assert body["result"] == 0

        thread, holder = _post_async(port, "/api/sp", {"sp": 26.0})
        assert _pump(app, lambda: thread.is_alive() is False, 3.0)
        thread.join(timeout=3)
        status, body = holder["response"]
        assert status == 200, body
        assert body["confirmed_by"] == "telemetry"

        _status, body = _request(port, "/api/status")
        assert body["params"]["source"] == "ack"
        assert body["params"]["sp"] == pytest.approx(32.0)
    finally:
        if win is not None:
            win._api.stop()
            win.close()
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:  # pragma: no cover
            proc.kill()
