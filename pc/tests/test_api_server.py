# -*- coding: utf-8 -*-
"""card46：内嵌 HTTP API 的服务端行为（路由 / 鉴权 / 校验 / 状态码）。

这里不碰 Qt、不碰串口：用一个假的 ``ApiRuntime`` 直接打真实 HTTP 请求，
把"外部 AI 能看到什么、会被怎么拒绝"钉死在用例里。
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from serialpid.api import (
    DEFAULT_PORT,
    MAX_TELEMETRY_LIMIT,
    ApiBindError,
    ApiServer,
    WriteOutcome,
)
from serialpid.csv_export import export_telemetry, render_telemetry_csv
from serialpid.model import TelemetrySample

LIMITS = {
    "kp": {"min": 0.0, "max": 100.0},
    "ki": {"min": 0.0, "max": 100.0},
    "kd": {"min": 0.0, "max": 100.0},
    "sp": {"min": -1000.0, "max": 1000.0},
}

SAMPLES = [
    TelemetrySample(t_ms=i * 50, sp=20.0 + i, pv=19.5, out=30.0, err=0.5 + i)
    for i in range(12)
]


class FakeRuntime:
    """最简运行时：读端点返回固定数据，写端点记录调用并回固定结果。"""

    param_limits = LIMITS

    def __init__(self) -> None:
        self.samples = list(SAMPLES)
        self.frame_rows = [
            {
                "t_ms": 10,
                "dir": "tx",
                "direction": "tx",
                "dir_label": "发送",
                "type": 16,
                "name": "PID_SET",
                "len": 16,
                "payload": "00" * 16,
                "summary": "PID_SET",
            }
        ]
        self.writes = []
        self.pid_outcome = WriteOutcome(
            200,
            {"ok": True, "accepted": True, "kp": 3.2, "ki": 0.15, "kd": 0.4,
             "sp": 32.0, "result": 0},
        )
        self.sp_outcome = WriteOutcome(
            200, {"ok": True, "accepted": True, "sp": 20.0, "confirmed_by": "telemetry"}
        )

    def status(self):
        return {
            "ok": True,
            "connected": False,
            "params": {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0, "source": "ack"},
        }

    def telemetry(self, limit):
        rows = [
            {"t_ms": s.t_ms, "sp": s.sp, "pv": s.pv, "out": s.out, "err": s.err}
            for s in self.samples
        ]
        return rows[-limit:]

    def telemetry_csv(self):
        return render_telemetry_csv(self.samples)

    def frames(self, limit):
        return self.frame_rows[-limit:]

    def model(self, limit):
        rows = [
            {
                "recorded_at": "2026-11-08T01:00:00+0800",
                "status": "ok",
                "family": "FOPDT",
                "gain": 2.0,
                "tau1_s": 10.0,
                "tau2_s": None,
                "delay_s": 1.0,
                "r2": 0.98,
                "rmse": 0.2,
            },
            {
                "recorded_at": "2026-11-08T01:10:00+0800",
                "status": "ok",
                "family": "FOPDT",
                "gain": 2.2,
                "tau1_s": 10.5,
                "tau2_s": None,
                "delay_s": 1.1,
                "r2": 0.97,
                "rmse": 0.25,
            },
        ]
        tail = rows[-limit:]
        return {
            "available": bool(tail),
            "count": len(tail),
            "latest": tail[-1] if tail else None,
            "history": tail,
        }

    def write_pid(self, kp, ki, kd, sp):
        self.writes.append(("pid", kp, ki, kd, sp))
        return self.pid_outcome

    def write_sp(self, sp):
        self.writes.append(("sp", sp))
        return self.sp_outcome


def _request(port, method, path, body=None, headers=None, timeout=3.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        data = None
        hdrs = dict(headers or {})
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                data = bytes(body)          # 故意发坏 JSON / NaN 的场景
            else:
                data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        response = conn.getresponse()
        payload = response.read()
        return response.status, dict(response.getheaders()), payload
    finally:
        conn.close()


def _json_body(payload):
    return json.loads(payload.decode("utf-8"))


@pytest.fixture
def runtime():
    return FakeRuntime()


@pytest.fixture
def server(runtime):
    srv = ApiServer(runtime, port=0)
    srv.start()
    yield srv
    srv.stop()


# ---- 绑定与生命周期 -------------------------------------------------------


def test_host_must_be_loopback(runtime):
    with pytest.raises(ValueError):
        ApiServer(runtime, host="0.0.0.0", port=0)


def test_start_stop_is_repeatable(runtime):
    srv = ApiServer(runtime, port=0)
    port = srv.start()
    assert port > 0
    assert srv.start() == port          # 重复 start 不重新绑定
    srv.stop()
    srv.stop()                          # 重复 stop 不报错
    assert not srv.running
    # 停掉之后端口不可用
    with pytest.raises(OSError):
        _request(port, "GET", "/api/status")


def test_occupied_port_falls_back_to_next(runtime):
    """8321 被占时应顺延到下一个端口，并留下可读的 port_note。"""
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    held = holder.getsockname()[1]
    try:
        srv = ApiServer(runtime, port=held, fallback_attempts=3)
        actual = srv.start()
        try:
            assert actual != held
            assert actual in (held + 1, held + 2)
            assert "顺延" in srv.port_note
            status, _headers, body = _request(actual, "GET", "/api/status")
            assert status == 200
            assert _json_body(body)["api"]["port"] == actual
        finally:
            srv.stop()
    finally:
        holder.close()


def test_all_ports_occupied_raises_bind_error(runtime):
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    held = holder.getsockname()[1]
    try:
        srv = ApiServer(runtime, port=held, fallback_attempts=1)
        with pytest.raises(ApiBindError):
            srv.start()
    finally:
        holder.close()


# ---- 读取端点 -------------------------------------------------------------


def test_status_includes_api_block(server):
    status, headers, body = _request(server.port, "GET", "/api/status")
    assert status == 200
    payload = _json_body(body)
    assert payload["ok"] is True
    assert payload["api"]["host"] == "127.0.0.1"
    assert payload["api"]["port"] == server.port
    assert payload["api"]["token_required"] is False
    assert headers["Content-Type"].startswith("application/json")


def test_telemetry_limit_and_ascending(server):
    status, _headers, body = _request(server.port, "GET", "/api/telemetry?limit=3")
    assert status == 200
    payload = _json_body(body)
    assert payload["limit"] == 3
    assert payload["count"] == 3
    stamps = [row["t_ms"] for row in payload["samples"]]
    assert stamps == sorted(stamps)
    assert set(payload["samples"][0]) == {"t_ms", "sp", "pv", "out", "err"}


def test_telemetry_limit_capped_and_validated(server):
    _status, _headers, body = _request(server.port, "GET", "/api/telemetry?limit=99999")
    payload = _json_body(body)
    assert payload["limit"] == MAX_TELEMETRY_LIMIT

    for bad in ("0", "-2", "abc"):
        status, _headers, raw = _request(server.port, "GET", f"/api/telemetry?limit={bad}")
        assert status == 400
        assert _json_body(raw)["error"] == "invalid_limit"


def test_frames_endpoint(server):
    status, _headers, body = _request(server.port, "GET", "/api/frames?limit=1")
    assert status == 200
    payload = _json_body(body)
    assert payload["count"] == 1
    row = payload["frames"][0]
    assert set(row) == {"t_ms", "dir", "direction", "dir_label", "type", "name",
                        "len", "payload", "summary"}


def test_model_endpoint_returns_latest_and_bounded_history(server):
    status, _headers, body = _request(server.port, "GET", "/api/model")
    assert status == 200
    payload = _json_body(body)
    assert payload["ok"] is True
    assert payload["available"] is True
    assert payload["count"] == 2
    assert payload["latest"]["gain"] == 2.2
    assert len(payload["history"]) == 2

    status, _headers, body = _request(server.port, "GET", "/api/model?limit=1")
    assert status == 200
    payload = _json_body(body)
    assert payload["count"] == 1
    assert payload["history"][0]["gain"] == 2.2

    for bad in ("0", "-1", "abc"):
        status, _headers, body = _request(server.port, "GET", f"/api/model?limit={bad}")
        assert status == 400
        assert _json_body(body)["error"] == "invalid_limit"

    status, _headers, body = _request(server.port, "GET", "/api/model?limit=1000")
    assert status == 200
    assert _json_body(body)["limit"] == 100
    assert len(_json_body(body)["history"]) == 2

    status, _headers, body = _request(server.port, "POST", "/api/model", {})
    assert status == 405
    assert _json_body(body)["error"] == "method_not_allowed"


def test_model_endpoint_without_runtime_support(server):
    """运行时没有 model() 时也不能 500：返回空摘要。"""
    original = server.runtime.model
    server.runtime.model = None
    try:
        status, _headers, body = _request(server.port, "GET", "/api/model")
    finally:
        server.runtime.model = original
    assert status == 200
    payload = _json_body(body)
    assert payload["available"] is False
    assert payload["count"] == 0
    assert payload["history"] == []


def test_csv_is_byte_identical_to_export(server, tmp_path):
    target = tmp_path / "telemetry.csv"
    rows = export_telemetry(SAMPLES, target)
    assert rows == len(SAMPLES)
    status, headers, body = _request(server.port, "GET", "/api/telemetry/csv")
    assert status == 200
    assert headers["Content-Type"].startswith("text/csv")
    assert body == target.read_bytes()
    # 确定性：BOM + 表头 + CRLF
    assert body.startswith(b"\xef\xbb\xbft_ms,SP,PV,OUT,err\r\n")


# ---- 写入端点 -------------------------------------------------------------


def test_post_pid_forwards_exact_numbers(server, runtime):
    status, _headers, body = _request(
        server.port, "POST", "/api/pid", {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0}
    )
    assert status == 200
    assert _json_body(body)["accepted"] is True
    assert runtime.writes == [("pid", 3.2, 0.15, 0.4, 32.0)]


def test_post_pid_rejects_out_of_range(server, runtime):
    status, _headers, body = _request(
        server.port, "POST", "/api/pid", {"kp": 1e9, "ki": 0.15, "kd": 0.4, "sp": 32.0}
    )
    assert status == 400
    payload = _json_body(body)
    assert payload["error"] == "invalid_param"
    assert "kp" in payload["message"]
    assert runtime.writes == []


@pytest.mark.parametrize(
    "body",
    [
        {"kp": "1e9", "ki": 0.15, "kd": 0.4, "sp": 32.0},   # 字符串不收
        {"kp": True, "ki": 0.15, "kd": 0.4, "sp": 32.0},    # bool 不当 1/0
        {"kp": None, "ki": 0.15, "kd": 0.4, "sp": 32.0},
        {"ki": 0.15, "kd": 0.4, "sp": 32.0},                # 缺字段
        [1, 2, 3],                                          # 不是对象
    ],
)
def test_post_pid_rejects_non_numbers(server, runtime, body):
    status, _headers, raw = _request(server.port, "POST", "/api/pid", body)
    assert status == 400
    assert _json_body(raw)["error"] == "invalid_param"
    assert runtime.writes == []


def test_post_pid_rejects_nan(server, runtime):
    # json.loads 默认接受字面 NaN；服务端必须自己有有限性防线
    status, _headers, raw = _request(
        server.port, "POST", "/api/pid",
        b'{"kp": NaN, "ki": 0.15, "kd": 0.4, "sp": 32.0}',
    )
    assert status == 400
    assert runtime.writes == []


def test_post_sp_and_validation(server, runtime):
    status, _headers, body = _request(server.port, "POST", "/api/sp", {"sp": 20.0})
    assert status == 200
    assert _json_body(body)["confirmed_by"] == "telemetry"
    assert runtime.writes == [("sp", 20.0)]

    status, _headers, _body = _request(server.port, "POST", "/api/sp", {"sp": 5000})
    assert status == 400


def test_step_is_501(server):
    status, _headers, body = _request(server.port, "POST", "/api/step", {})
    assert status == 501
    assert _json_body(body)["error"] == "not_implemented"


def test_bad_json_and_empty_body(server):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3.0)
    try:
        conn.request("POST", "/api/pid", body=b"{not json",
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status == 400
        response.read()

        conn.request("POST", "/api/pid", body=b"",
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status == 400
        assert _json_body(response.read())["error"] == "invalid_param"
    finally:
        conn.close()


# ---- 路由 / 方法 / 请求体上限 --------------------------------------------


def test_unknown_path_and_method(server):
    status, _headers, _body = _request(server.port, "GET", "/api/nope")
    assert status == 404
    status, _headers, _body = _request(server.port, "POST", "/api/status", {})
    assert status == 405
    status, _headers, _body = _request(server.port, "GET", "/api/pid")
    assert status == 405
    status, _headers, _body = _request(server.port, "PUT", "/api/status")
    assert status == 405


def test_oversized_body_rejected(server):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3.0)
    try:
        conn.request("POST", "/api/pid", body=b"{}",
                     headers={"Content-Type": "application/json", "Content-Length": "100000"})
        response = conn.getresponse()
        assert response.status == 413
        assert _json_body(response.read())["error"] == "body_too_large"
    finally:
        conn.close()


# ---- 鉴权 ----------------------------------------------------------------


def test_token_required_when_configured(runtime):
    srv = ApiServer(runtime, port=0, token="s3cret")
    srv.start()
    try:
        status, _headers, _body = _request(srv.port, "GET", "/api/status")
        assert status == 401
        status, _headers, _body = _request(
            srv.port, "GET", "/api/status", headers={"X-Token": "wrong"}
        )
        assert status == 401
        status, _headers, body = _request(
            srv.port, "GET", "/api/status", headers={"X-Token": "s3cret"}
        )
        assert status == 200
        assert _json_body(body)["api"]["token_required"] is True
        # 写端点同样要 token
        status, _headers, _body = _request(
            srv.port, "POST", "/api/pid", {"kp": 1, "ki": 1, "kd": 1, "sp": 1}
        )
        assert status == 401
    finally:
        srv.stop()


def test_default_port_constant_matches_config_default():
    from serialpid.config import DEFAULT_CONFIG, DEFAULT_HTTP_API

    assert DEFAULT_PORT == DEFAULT_HTTP_API["port"] == 8321
    assert DEFAULT_CONFIG["http_api"]["enabled"] is True


def test_config_http_api_is_validated(tmp_path):
    """http_api 段逐项校验：非法端口/算子回默认并给告警，不静默生效。"""
    import json

    from serialpid.config import load_config

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({
            "schema": "serialpid-tuner/1",
            "version": 1,
            "http_api": {"enabled": "yes", "port": 70000, "token": "k" * 200},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    cfg, warning = load_config(str(path))
    assert cfg["http_api"]["enabled"] is True      # 非布尔 -> 默认开
    assert cfg["http_api"]["port"] == 8321         # 越界 -> 默认
    assert cfg["http_api"]["token"] == ""          # 过长 -> 置空（不校验）
    assert warning and "http_api" in warning

    path.write_text(
        json.dumps({
            "schema": "serialpid.config",
            "version": 1,
            "http_api": {"enabled": False, "port": 9000, "token": "abc"},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    cfg, warning = load_config(str(path))
    assert cfg["http_api"] == {"enabled": False, "port": 9000, "token": "abc"}
    assert warning is None
