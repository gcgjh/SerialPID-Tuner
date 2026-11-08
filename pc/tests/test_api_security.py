# -*- coding: utf-8 -*-
"""卡53：本地 HTTP API 的安全验收（攻击套件，常驻回归）。

七个面各成一组，组名即卡片里的验收项：

1. ``量程注入`` —— 越界 / NaN / Inf / 超大数 / 字符串 / bool / 结构体；
2. ``格式攻击`` —— 坏 JSON、空体、错 Content-Type、超大 body、chunked、深嵌套；
3. ``Token 边界`` —— 缺失 / 错误 / 长度差 / query 传参 / 写端点；
4. ``并发写入`` —— 50 路并发、读写混合、两个客户端不串账；
5. ``ACK 超时语义`` —— 409 / 504 / 设备拒绝 / 晚到 ACK / 人工与 API 同时写；
6. ``绑定边界`` —— 只绑回环、配置里没有 host 旋钮、非回环地址连不上；
7. ``信息泄露`` —— 500/400/404 响应体不含异常类名、绝对路径、栈；响应头不含解释器版本。

约定（与 ``test_api_server.py`` / ``test_api_bridge.py`` 对齐）：
* 服务端组用假 ``ApiRuntime`` 直接打真实 HTTP 请求，不碰 Qt、不碰串口；
* 写入组用 ``MainWindow`` + 假 ``CommWorker``，POST 一律在后台线程发起、
  主线程 ``processEvents``，与真实界面同一条路径；
* **任何用例都不触发真机动作**：没有真实串口，TCP 只用本进程内的假对象。

每个"被拒绝"的断言都要同时验 ``runtime.writes == []``——只看状态码会漏掉
"回 400 但其实已经下发"这类最难查的缺陷。
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: E402

    _HAS_QT = True
except ImportError:  # pragma: no cover
    _HAS_QT = False

import pytest  # noqa: E402

from serialpid.api import ApiServer, WriteOutcome  # noqa: E402
from serialpid.api.server import (  # noqa: E402
    DEFAULT_IDENTIFY_WINDOW_S,
    IDENTIFY_MODELS,
    INTERNAL_ERROR_BODY,
    JSON_MAX_NESTING,
    JSON_TOO_DEEP_ERROR,
    MAX_BODY_BYTES,
    MAX_IDENTIFY_WINDOW_S,
    IdentifyUnavailable,
)
from serialpid.protocol import (  # noqa: E402
    PacketType,
    pack_pid_ack,
    pack_pid_set,
    unpack_pid_set,
)
from qt_lifecycle import flush_deferred_deletes  # noqa: E402

_SERVER_PATH = Path(__file__).resolve().parents[1] / "serialpid" / "api" / "server.py"

LIMITS = {
    "kp": {"min": 0.0, "max": 100.0},
    "ki": {"min": 0.0, "max": 100.0},
    "kd": {"min": 0.0, "max": 100.0},
    "sp": {"min": -1000.0, "max": 1000.0},
}
#: 故意放宽的量程：用来验证"即使配置错了，protocol 层的 float32 防线仍然拦得住"
WIDE_LIMITS = {
    "kp": {"min": -1e40, "max": 1e40},
    "ki": {"min": -1e40, "max": 1e40},
    "kd": {"min": -1e40, "max": 1e40},
    "sp": {"min": -1e40, "max": 1e40},
}


class FakeRuntime:
    """可记录、可注入失败的假运行时（服务端组专用）。"""

    param_limits = LIMITS

    def __init__(self, limits=None, delay: float = 0.0) -> None:
        self.param_limits = limits or LIMITS
        self.delay = delay
        self.writes = []
        self.fail_status = None
        self.nan_status = False

    def status(self):
        if self.fail_status is not None:
            raise self.fail_status
        if self.nan_status:
            # 模拟运行时混进 NaN：服务端必须 500 且响应体可读，不能无声断连
            return {"ok": True, "params": {"kp": float("nan")}}
        return {"ok": True, "connected": False}

    def telemetry(self, limit):
        return [{"t_ms": 0, "sp": 1.0, "pv": 1.0, "out": 1.0, "err": 0.0}][-limit:]

    def telemetry_csv(self):
        return b"\xef\xbb\xbft_ms,SP,PV,OUT,err\r\n"

    def frames(self, limit):
        return []

    def write_pid(self, kp, ki, kd, sp):
        if self.delay:
            time.sleep(self.delay)
        self.writes.append(("pid", kp, ki, kd, sp))
        return WriteOutcome(
            200,
            {"ok": True, "accepted": True, "kp": kp, "ki": ki, "kd": kd, "sp": sp, "result": 0},
        )

    def write_sp(self, sp):
        if self.delay:
            time.sleep(self.delay)
        self.writes.append(("sp", sp))
        return WriteOutcome(200, {"ok": True, "accepted": True, "sp": sp, "confirmed_by": "telemetry"})


def _raw_request(port, method, path, body=None, headers=None, timeout=6.0):
    """发一个原始请求，返回 (状态码, 响应头 dict, 响应体 bytes)。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        if isinstance(body, str):
            data = body.encode("utf-8")
        elif isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        elif body is None:
            data = None
        else:
            data = json.dumps(body).encode("utf-8")
        conn.request(method, path, body=data, headers=dict(headers or {}))
        response = conn.getresponse()
        payload = response.read()
        return response.status, dict(response.getheaders()), payload
    finally:
        conn.close()


def _json(payload):
    return json.loads(payload.decode("utf-8"))


def _post_json(port, path, body, **kwargs):
    return _raw_request(
        port, "POST", path, body, {"Content-Type": "application/json"}, **kwargs
    )


@pytest.fixture
def runtime():
    return FakeRuntime()


@pytest.fixture
def server(runtime):
    srv = ApiServer(runtime, port=0)
    srv.start()
    yield srv
    srv.stop()


@pytest.fixture
def token_server():
    srv = ApiServer(FakeRuntime(), port=0, token="t0k3n-abc")
    srv.start()
    yield srv
    srv.stop()


# ===========================================================================
# 面 1：量程注入（把界面输入框挡住的数从 API 塞进来）
# ===========================================================================


@pytest.mark.parametrize(
    "raw_body",
    [
        b'{"kp": 1e9, "ki": 0.1, "kd": 0.1, "sp": 1}',                    # 10 倍越界
        b'{"kp": -5, "ki": 0.1, "kd": 0.1, "sp": 1}',                     # 负增益
        b'{"kp": NaN, "ki": 0.1, "kd": 0.1, "sp": 1}',                    # 字面 NaN
        b'{"kp": Infinity, "ki": 0.1, "kd": 0.1, "sp": 1}',               # 字面 Inf
        b'{"kp": -Infinity, "ki": 0.1, "kd": 0.1, "sp": 1}',
        b'{"kp": 1e400, "ki": 0.1, "kd": 0.1, "sp": 1}',                  # 解析成 inf
        b'{"kp": ' + b"9" * 400 + b', "ki": 0.1, "kd": 0.1, "sp": 1}',    # 400 位大整数
        b'{"kp": "1e9", "ki": 0.1, "kd": 0.1, "sp": 1}',                  # 字符串不收
        b'{"kp": "100.5", "ki": 0.1, "kd": 0.1, "sp": 1}',
        b'{"kp": "' + b"9" * 300 + b'", "ki": 0.1, "kd": 0.1, "sp": 1}',
        b'{"kp": "NaN", "ki": 0.1, "kd": 0.1, "sp": 1}',
        b'{"kp": true, "ki": 0.1, "kd": 0.1, "sp": 1}',                   # bool 不当 1
        b'{"kp": false, "ki": 0.1, "kd": 0.1, "sp": 1}',
        b'{"kp": null, "ki": 0.1, "kd": 0.1, "sp": 1}',
        b'{"kp": [1], "ki": 0.1, "kd": 0.1, "sp": 1}',                    # 数组当值
        b'{"kp": {"v": 1}, "ki": 0.1, "kd": 0.1, "sp": 1}',               # 对象当值
        b'{"ki": 0.1, "kd": 0.1, "sp": 1}',                               # 缺 kp
    ],
    ids=[
        "1e9", "negative", "nan", "inf", "-inf", "1e400", "400digit-int",
        "str-1e9", "str-float", "str-300digit", "str-nan", "bool-true",
        "bool-false", "null", "list", "dict", "missing-field",
    ],
)
def test_range_injection_rejected(server, runtime, raw_body):
    status, _headers, payload = _post_json(server.port, "/api/pid", raw_body)
    assert status == 400, payload
    assert _json(payload)["error"] == "invalid_param"
    assert runtime.writes == []          # 关键：被拒 ≠ 已下发


@pytest.mark.parametrize("sp", [5000, 2000, -5000, 1e6])
def test_sp_range_injection_rejected(server, runtime, sp):
    status, _headers, payload = _post_json(server.port, "/api/sp", {"sp": sp})
    assert status == 400
    assert runtime.writes == []


def test_float32_overflow_still_guarded_when_limits_are_wrong():
    """量程配置被放宽（1e40）时，protocol 层的 float32 检查仍必须拦住。"""
    runtime = FakeRuntime(limits=WIDE_LIMITS)
    srv = ApiServer(runtime, port=0)
    srv.start()
    try:
        for value in (1e39, -1e39, 3.5e38):
            status, _headers, payload = _post_json(
                srv.port, "/api/pid", {"kp": value, "ki": 1.0, "kd": 1.0, "sp": 1.0}
            )
            assert status == 400, payload
            assert _json(payload)["error"] == "invalid_param"
        assert runtime.writes == []
    finally:
        srv.stop()


@pytest.mark.parametrize(
    "values",
    [
        {"kp": 0.0, "ki": 0.0, "kd": 0.0, "sp": 0.0},        # 下限
        {"kp": 100.0, "ki": 100.0, "kd": 100.0, "sp": 1000.0},  # 上限
        {"kp": 2.5, "ki": 0.5, "kd": 0.1, "sp": -1000.0},    # 正常值 + 负 SP
    ],
)
def test_range_boundaries_still_accepted(server, runtime, values):
    """量程检查不能把合法值一起拦住（拒绝要精确，不是"宁可全拒"）。"""
    status, _headers, payload = _post_json(server.port, "/api/pid", values)
    assert status == 200, payload
    assert _json(payload)["accepted"] is True
    assert runtime.writes == [("pid", values["kp"], values["ki"], values["kd"], values["sp"])]


# ===========================================================================
# 面 2：格式攻击（畸形请求体积/编码/类型）
# ===========================================================================


def test_bad_json_returns_400(server, runtime):
    for body in (b"{oops", b'{"kp": }', b"\x00\x01\x02"):
        status, _headers, payload = _post_json(server.port, "/api/pid", body)
        assert status == 400
        assert _json(payload)["error"] == "invalid_param"
    assert runtime.writes == []


def test_empty_body_returns_400(server, runtime):
    status, _headers, payload = _raw_request(
        server.port, "POST", "/api/pid", b"", {"Content-Type": "application/json"}
    )
    assert status == 400
    assert _json(payload)["error"] == "invalid_param"
    assert runtime.writes == []


def test_wrong_encoding_returns_400(server, runtime):
    """UTF-16 编码的 JSON：合法内容但不是 UTF-8 线格式。"""
    body = b'{"kp": 1, "ki": 1, "kd": 1, "sp": 1}'
    status, _headers, payload = _post_json(server.port, "/api/pid", body.decode("utf-8").encode("utf-16"))
    assert status == 400
    assert runtime.writes == []


def test_non_json_content_type_is_rejected(server, runtime):
    """text/plain 体 + 合法 JSON 必须 400。

    这是本机浏览器"简单请求"（无预检）打进来的入口：不校验 Content-Type，
    任意网页都能跨站 POST 到写端点。
    """
    status, _headers, payload = _raw_request(
        server.port, "POST", "/api/pid",
        b'{"kp": 1, "ki": 1, "kd": 1, "sp": 1}',
        {"Content-Type": "text/plain"},
    )
    assert status == 400, payload
    assert _json(payload)["error"] == "unsupported_media_type"
    assert runtime.writes == []


def test_content_type_with_charset_is_accepted(server, runtime):
    status, _headers, payload = _raw_request(
        server.port, "POST", "/api/pid",
        {"kp": 1.5, "ki": 0.5, "kd": 0.1, "sp": 10.0},
        {"Content-Type": "application/json; charset=utf-8"},
    )
    assert status == 200, payload
    assert len(runtime.writes) == 1


def test_missing_content_type_is_tolerated(server, runtime):
    """没带头的老客户端仍放行（收紧的是"带头但头不对"，不是"必须带头"）。"""
    status, _headers, payload = _raw_request(
        server.port, "POST", "/api/pid", b'{"kp": 1, "ki": 1, "kd": 1, "sp": 1}'
    )
    assert status == 200, payload
    assert len(runtime.writes) == 1


def test_ten_megabyte_body_returns_readable_413(server, runtime):
    """真发 10 MB：客户端必须能读到 413，而不是连接重置（WinError 10053）。"""
    big = b"x" * (10 * 1024 * 1024)
    status, _headers, payload = _post_json(server.port, "/api/pid", big, timeout=25.0)
    assert status == 413, payload
    assert _json(payload)["error"] == "body_too_large"
    assert runtime.writes == []


def test_declared_oversize_header_is_rejected(server, runtime):
    """长度头声称超限、实体只有 {}：不读体就先拒（防止拿 Content-Length 撑内存）。"""
    status, _headers, payload = _raw_request(
        server.port, "POST", "/api/pid", b"{}",
        {"Content-Type": "application/json", "Content-Length": str(MAX_BODY_BYTES + 1)},
    )
    assert status == 413
    assert _json(payload)["error"] == "body_too_large"
    assert runtime.writes == []


@pytest.mark.parametrize("bad_len", ["-5", "abc", "1e5"])
def test_malformed_content_length_is_400(server, runtime, bad_len):
    """坏的长度头是"请求格式错"，不能混报成 413（413 只留给真正超大）。"""
    status, _headers, payload = _raw_request(
        server.port, "POST", "/api/pid", b"{}",
        {"Content-Type": "application/json", "Content-Length": bad_len},
    )
    assert status == 400, payload
    assert _json(payload)["error"] == "bad_request"
    assert runtime.writes == []


def test_chunked_body_is_rejected_not_hung(server, runtime):
    """chunked 没有 Content-Length：明确 400，不能把连接挂住。"""
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5.0)
    try:
        conn.putrequest("POST", "/api/pid")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        conn.send(b'5\r\n{"kp"\r\n0\r\n\r\n')
        response = conn.getresponse()
        payload = response.read()
        assert response.status == 400, payload
        assert _json(payload)["error"] == "invalid_param"
    finally:
        conn.close()
    assert runtime.writes == []


def _nested_arrays(depth: int, leaf: bytes = b"0") -> bytes:
    """构造 ``depth`` 层数组嵌套：``[[[0]]]``。"""
    return b"[" * depth + leaf + b"]" * depth


def _pid_body_with_extra(extra: bytes) -> bytes:
    """合法四参 + 一个不参与校验的 ``extra`` 字段（用来承载嵌套结构）。"""
    return (
        b'{"kp": 1, "ki": 1, "kd": 1, "sp": 1, "extra": ' + extra + b"}"
    )


def test_deeply_nested_body_is_400_not_500(server, runtime):
    """几千层嵌套能塞进 64 KiB，递归解析会打穿栈：必须归到调用方错误。"""
    depth = 5000
    body = b'{"kp": ' + _nested_arrays(depth, b"1") + b', "ki": 1, "kd": 1, "sp": 1}'
    status, _headers, payload = _post_json(server.port, "/api/pid", body)
    assert status == 400, payload
    assert _json(payload)["error"] == JSON_TOO_DEEP_ERROR
    assert runtime.writes == []
    # 拒绝之后服务仍健康：不是"回完 400 就死"
    status, _headers, payload = _raw_request(server.port, "GET", "/api/status")
    assert status == 200
    assert _json(payload)["ok"] is True


def test_deeply_nested_body_on_sp_endpoint_is_400(server, runtime):
    """所有写端点都走同一入口，/api/sp 不能被绕过。"""
    body = b'{"sp": ' + _nested_arrays(5000, b"1") + b"}"
    status, _headers, payload = _post_json(server.port, "/api/sp", body)
    assert status == 400, payload
    assert _json(payload)["error"] == JSON_TOO_DEEP_ERROR
    assert runtime.writes == []


def test_nesting_exactly_limit_is_accepted(server, runtime):
    """最外层对象算 1 层，再加 63 层数组正好 64 层：必须放行。"""
    body = _pid_body_with_extra(_nested_arrays(JSON_MAX_NESTING - 1))
    status, _headers, payload = _post_json(server.port, "/api/pid", body)
    assert status == 200, payload
    assert _json(payload)["accepted"] is True
    assert runtime.writes == [("pid", 1.0, 1.0, 1.0, 1.0)]


def test_nesting_one_over_limit_is_rejected(server, runtime):
    """对象 1 层 + 64 层数组 = 65 层：必须 400，不能进解析器。"""
    body = _pid_body_with_extra(_nested_arrays(JSON_MAX_NESTING))
    status, _headers, payload = _post_json(server.port, "/api/pid", body)
    assert status == 400, payload
    assert _json(payload)["error"] == JSON_TOO_DEEP_ERROR
    assert runtime.writes == []


def test_nesting_inside_top_level_array_is_rejected(server, runtime):
    """顶层就是数组时，数组本身也计入深度，不能只防对象里的嵌套。"""
    body = _nested_arrays(JSON_MAX_NESTING + 1)
    status, _headers, payload = _post_json(server.port, "/api/pid", body)
    assert status == 400, payload
    assert _json(payload)["error"] == JSON_TOO_DEEP_ERROR
    assert runtime.writes == []


def test_braces_inside_json_strings_do_not_count_as_nesting(server, runtime):
    """字符串值里的 ``[[{{`` 是文本，不是结构；扫描器不能把合法请求误拒。"""
    note = "[" * 500 + "{" * 500 + "]" * 500 + "}" * 500
    body = json.dumps(
        {"kp": 1, "ki": 1, "kd": 1, "sp": 1, "note": note}
    ).encode("utf-8")
    status, _headers, payload = _post_json(server.port, "/api/pid", body)
    assert status == 200, payload
    assert runtime.writes == [("pid", 1.0, 1.0, 1.0, 1.0)]


def test_escaped_quote_does_not_end_string_scanning(server, runtime):
    """``\\"`` 是转义引号，后面的花括号仍在字符串里，不能算深度。"""
    note = 'a\\"' + "[" * 500 + "]" * 500
    body = json.dumps(
        {"kp": 1, "ki": 1, "kd": 1, "sp": 1, "note": note}
    ).encode("utf-8")
    status, _headers, payload = _post_json(server.port, "/api/pid", body)
    assert status == 200, payload
    assert runtime.writes == [("pid", 1.0, 1.0, 1.0, 1.0)]


def test_no_direct_json_loads_of_http_body_outside_safe_entry():
    """静态守住：HTTP body 只能经 ``safe_json_loads``，不许散落直调 ``json.loads(body)``。"""
    source = _SERVER_PATH.read_text(encoding="utf-8")
    assert "json.loads(body" not in source
    assert not re.search(r"json\.loads\(\s*raw\b", source)
    # 解析器调用只允许出现在 safe_json_loads 内部
    assert source.count("json.loads(") == 1


def test_duplicate_keys_use_last_value(server, runtime):
    """JSON 重复键：Python 取后者，所以最后那个越界值必须生效判定——被拒。"""
    status, _headers, payload = _post_json(
        server.port, "/api/pid", b'{"kp": 1, "kp": 1e9, "ki": 1, "kd": 1, "sp": 1}'
    )
    assert status == 400
    assert runtime.writes == []


def test_server_survives_format_attack_batch(server):
    """一轮格式攻击之后服务仍健康：监听线程/连接处理没被弄坏。"""
    for body in (b"{oops", b"", b"[1,2]", b"\xff\xfe", b'{"kp": NaN}'):
        _post_json(server.port, "/api/pid", body)
    status, headers, payload = _raw_request(server.port, "GET", "/api/status")
    assert status == 200
    assert _json(payload)["ok"] is True
    assert headers["Content-Type"].startswith("application/json")


# ===========================================================================
# 面 3：Token 边界
# ===========================================================================


def test_token_missing_and_wrong(token_server):
    # 注意：HTTP 头本身会剥掉首尾空白，所以 " t0k3n-abc" 到服务端时就是正确值，
    # 不属于"错 token"；这里只列真正不同的值。
    for headers in ({}, {"X-Token": ""}, {"X-Token": "wrong"},
                    {"X-Token": "t0k3n-abcx"}, {"X-Token": "T0K3N-ABC"},
                    {"X-Token": "t0k3n-ab"}):
        status, _headers, payload = _raw_request(
            token_server.port, "GET", "/api/status", headers=headers
        )
        assert status == 401, headers
        assert _json(payload)["error"] == "unauthorized"


def test_token_correct_grants_access(token_server):
    status, _headers, payload = _raw_request(
        token_server.port, "GET", "/api/status", headers={"X-Token": "t0k3n-abc"}
    )
    assert status == 200
    assert _json(payload)["api"]["token_required"] is True


def test_token_not_accepted_from_query_string(token_server):
    """token 只认 X-Token 头：放 query 里会进日志/历史，且容易被误认为支持。"""
    status, _headers, _payload = _raw_request(
        token_server.port, "GET", "/api/status?token=t0k3n-abc"
    )
    assert status == 401


def test_write_endpoints_require_token(token_server):
    for path, body in (("/api/pid", {"kp": 1, "ki": 1, "kd": 1, "sp": 1}),
                       ("/api/sp", {"sp": 1.0})):
        status, _headers, _payload = _post_json(token_server.port, path, body)
        assert status == 401
    assert token_server.runtime.writes == []


def test_unauthorized_body_does_not_echo_the_secret(token_server):
    for headers in ({}, {"X-Token": "guess"}, {"X-Token": "t0k3n-abc"}):
        status, hdrs, payload = _raw_request(
            token_server.port, "GET", "/api/status", headers=headers
        )
        text = payload.decode("utf-8")
        assert "t0k3n-abc" not in text
        assert "guess" not in text
        assert "t0k3n-abc" not in json.dumps(hdrs)


def test_token_compare_is_constant_time():
    """钉住实现：比较必须走 hmac.compare_digest，不能退回 ``==``（时序侧信道）。"""
    source = _SERVER_PATH.read_text(encoding="utf-8")
    assert "hmac.compare_digest" in source
    assert "self.token ==" not in source


def test_empty_token_means_no_auth_but_is_reported(server):
    """"token 为空 = 全放行"是已定义语义：状态里必须能看出来。"""
    status, _headers, payload = _raw_request(server.port, "GET", "/api/status")
    assert status == 200
    assert _json(payload)["api"]["token_required"] is False


# ===========================================================================
# 面 4：并发写入
# ===========================================================================


def test_fifty_concurrent_writes_all_get_definitive_answers():
    """50 路并发 POST：每个都有明确响应、全部落盘、服务活着。"""
    runtime = FakeRuntime(delay=0.02)
    srv = ApiServer(runtime, port=0)
    srv.start()
    total = 50
    results = []
    lock = threading.Lock()

    def worker():
        response = _post_json(
            srv.port, "/api/pid", {"kp": 2.0, "ki": 0.5, "kd": 0.1, "sp": 20.0}, timeout=20.0
        )
        with lock:
            results.append(response[0])

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(total)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=25)
        assert len(results) == total, "有请求没拿到响应（悬挂）"
        assert results == [200] * total
        assert len(runtime.writes) == total
        status, _headers, payload = _raw_request(srv.port, "GET", "/api/status", timeout=10.0)
        assert status == 200
    finally:
        srv.stop()


def test_concurrent_reads_and_writes_both_definitive(server, runtime):
    """读写混跑：GET 不能被写请求拖死，写请求也不能被读请求搅乱。"""
    results = {}
    lock = threading.Lock()

    def getter():
        for _ in range(5):
            result = _raw_request(server.port, "GET", "/api/status", timeout=10.0)[0]
            with lock:
                results.setdefault("get", []).append(result)

    def poster(index):
        result = _post_json(
            server.port, "/api/pid",
            {"kp": 1.0 + index, "ki": 1.0, "kd": 1.0, "sp": 1.0}, timeout=10.0,
        )[0]
        with lock:
            results.setdefault("post", []).append(result)

    threads = [threading.Thread(target=getter, daemon=True) for _ in range(4)]
    threads += [threading.Thread(target=poster, args=(i,), daemon=True) for i in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert results["get"] == [200] * 20
    assert results["post"] == [200] * 10
    assert len(runtime.writes) == 10


def test_two_clients_do_not_cross_talk(server, runtime):
    """两个客户端各发各的：每个 200 回显的必须是它自己那组值。"""
    outcomes = {}
    lock = threading.Lock()

    def client(label, kp):
        status, _headers, payload = _post_json(
            server.port, "/api/pid", {"kp": kp, "ki": 1.0, "kd": 1.0, "sp": 1.0}, timeout=10.0
        )
        with lock:
            outcomes[label] = (status, _json(payload))

    threads = [
        threading.Thread(target=client, args=("a", 3.0), daemon=True),
        threading.Thread(target=client, args=("b", 7.0), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert outcomes["a"][0] == outcomes["b"][0] == 200
    assert outcomes["a"][1]["kp"] == pytest.approx(3.0)
    assert outcomes["b"][1]["kp"] == pytest.approx(7.0)


# ===========================================================================
# 面 5：ACK 超时语义（GUI 适配层，真的主线程投递 + 等 ACK）
# ===========================================================================


class FakeWorker:
    """可控假 CommWorker：记录下发，连接状态可切。"""

    def __init__(self, trace):
        self.connected = True
        self.trace = trace
        self.sent = []
        self.closed = False

    def send(self, pkt_type, payload=b"") -> None:
        self.sent.append((pkt_type, bytes(payload)))

    def stats_snapshot(self):
        from serialpid.link_stats import LinkSnapshot

        return LinkSnapshot(quality="ok", quality_reason="测试链路", fps=20.0)

    def close(self) -> None:
        self.closed = True


def _app():
    return QApplication.instance() or QApplication([])


def _pump(app, predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _get(port, path, headers=None, timeout=4.0):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _post_async(port, path, body, headers=None):
    holder = {}

    def run():
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", **(headers or {})},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                holder["response"] = (response.status, json.loads(response.read()))
        except urllib.error.HTTPError as exc:
            holder["response"] = (exc.code, json.loads(exc.read()))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, holder


@pytest.fixture
def window(tmp_path, monkeypatch):
    if not _HAS_QT:  # pragma: no cover
        pytest.skip("PySide6 不可用")
    monkeypatch.setenv("SERIALPID_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("SERIALPID_NO_API", "1")
    app = _app()
    from serialpid.gui.main_window import MainWindow

    win = MainWindow()
    fake = FakeWorker(win._worker.trace)
    win._worker = fake
    win._param._worker = fake
    win._param_limits = dict(LIMITS)
    win._fake = fake
    yield win
    win._api.stop()
    win.close()
    # 与 test_api_bridge 的 fixture 同口径：显式销毁，不等 GC 在后续用例
    # 或解释器退出时收 QObject（全量跑到并发用例时会被强拆成进程 Aborted）。
    win.deleteLater()
    flush_deferred_deletes(app)


@pytest.mark.skipif(not _HAS_QT, reason="PySide6 不可用")
def test_ack_disconnected_is_409_and_sends_nothing(window):
    app = _app()
    window._fake.connected = False
    port = window._api.start(0)
    thread, holder = _post_async(port, "/api/pid", {"kp": 1, "ki": 1, "kd": 1, "sp": 1})
    assert _pump(app, lambda: thread.is_alive() is False)
    thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 409
    assert body["error"] == "not_connected"
    assert window._fake.sent == []       # 409 之前不能有任何帧出去


@pytest.mark.skipif(not _HAS_QT, reason="PySide6 不可用")
def test_ack_timeout_is_504_and_unknown(window):
    app = _app()
    port = window._api.start(0, write_timeout=0.25)
    thread, holder = _post_async(port, "/api/pid", {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0})
    assert _pump(app, lambda: bool(window._fake.sent))
    assert _pump(app, lambda: thread.is_alive() is False, timeout=3.0)
    thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 504
    assert body["error"] == "ack_timeout"
    assert "结果未知" in body["hint"]     # 语义：不是失败，是"不知道"
    assert len(window._fake.sent) == 1   # 且不能自动重发


@pytest.mark.skipif(not _HAS_QT, reason="PySide6 不可用")
def test_ack_device_reject_is_400(window):
    app = _app()
    port = window._api.start(0)
    thread, holder = _post_async(port, "/api/pid", {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0})
    assert _pump(app, lambda: bool(window._fake.sent))
    _pkt, sent = window._fake.sent[-1]
    kp, ki, kd, sp = unpack_pid_set(sent)
    window._on_frame(PacketType.PID_ACK, pack_pid_ack(kp, ki, kd, sp, 1))
    assert _pump(app, lambda: thread.is_alive() is False)
    thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 400
    assert body["error"] == "device_rejected"


@pytest.mark.skipif(not _HAS_QT, reason="PySide6 不可用")
def test_late_ack_after_504_still_visible_in_status(window):
    """504 之后晚到的 ACK 必须进 /api/status：调用方靠它判断"到底生效没有"。"""
    app = _app()
    port = window._api.start(0, write_timeout=0.25)
    thread, holder = _post_async(port, "/api/pid", {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0})
    assert _pump(app, lambda: bool(window._fake.sent))
    assert _pump(app, lambda: thread.is_alive() is False, timeout=3.0)
    thread.join(timeout=2)
    assert holder["response"][0] == 504
    _pkt, sent = window._fake.sent[-1]
    kp, ki, kd, sp = unpack_pid_set(sent)
    window._on_frame(PacketType.PID_ACK, pack_pid_ack(kp, ki, kd, sp, 0))
    status, body = _get(port, "/api/status")
    assert status == 200
    assert body["params"]["source"] == "ack"
    assert body["params"]["kp"] == pytest.approx(3.2)


@pytest.mark.skipif(not _HAS_QT, reason="PySide6 不可用")
def test_ui_ack_does_not_settle_api_request(window):
    """人工点一次「下发 PID 参数」的 ACK 不能被当成 API 那笔请求的成功。

    否则 API 会拿到别人的回显当自己的结果——"200 但值不是我要的"。
    """
    app = _app()
    port = window._api.start(0, write_timeout=0.6)
    api_kp = 2.5
    ui_kp = 6.0
    thread, holder = _post_async(port, "/api/pid", {"kp": api_kp, "ki": 0.3, "kd": 0.2, "sp": 20.0})
    assert _pump(app, lambda: bool(window._fake.sent))
    # 人工下发另一组值（与界面按钮走同一条 send_pid）
    window._param.send_pid(ui_kp, 0.3, 0.2, 20.0)
    assert _pump(app, lambda: len(window._fake.sent) >= 2)
    # 设备先回了人工那笔
    window._on_frame(PacketType.PID_ACK, pack_pid_ack(ui_kp, 0.3, 0.2, 20.0, 0))
    assert _pump(app, lambda: True)
    assert thread.is_alive(), "人工的 ACK 被误当成 API 请求的结果"
    # 再回 API 真正那笔
    _pkt, sent = window._fake.sent[0]
    kp, ki, kd, sp = unpack_pid_set(sent)
    window._on_frame(PacketType.PID_ACK, pack_pid_ack(kp, ki, kd, sp, 0))
    assert _pump(app, lambda: thread.is_alive() is False)
    thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 200
    assert body["kp"] == pytest.approx(api_kp)   # 回显必须是它自己发的那组


@pytest.mark.skipif(not _HAS_QT, reason="PySide6 不可用")
def test_ui_write_after_api_write_is_the_effective_one(window):
    """后写生效：两笔都下发、都记账，/api/status 显示最后一条 ACK。"""
    app = _app()
    port = window._api.start(0, write_timeout=0.6)
    api_kp = 2.5
    ui_kp = 6.0
    thread, holder = _post_async(port, "/api/pid", {"kp": api_kp, "ki": 0.3, "kd": 0.2, "sp": 20.0})
    assert _pump(app, lambda: bool(window._fake.sent))
    window._param.send_pid(ui_kp, 0.3, 0.2, 20.0)
    assert _pump(app, lambda: len(window._fake.sent) >= 2)

    _pkt, sent = window._fake.sent[0]
    kp, ki, kd, sp = unpack_pid_set(sent)
    window._on_frame(PacketType.PID_ACK, pack_pid_ack(kp, ki, kd, sp, 0))
    window._on_frame(PacketType.PID_ACK, pack_pid_ack(ui_kp, 0.3, 0.2, 20.0, 0))
    assert _pump(app, lambda: thread.is_alive() is False)
    thread.join(timeout=2)
    status, body = holder["response"]
    assert status == 200
    assert body["kp"] == pytest.approx(api_kp)

    status, status_body = _get(port, "/api/status")
    assert status == 200
    assert status_body["params"]["kp"] == pytest.approx(ui_kp)   # 最后生效的是人工那笔
    assert len(window._fake.sent) == 2                           # 没有偷偷重发


# ===========================================================================
# 面 6：绑定边界
# ===========================================================================


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "localhost", "::1", ""])
def test_only_loopback_host_is_allowed(host):
    """构造函数红线：任何非 127.0.0.1 的 host 都直接 ValueError。"""
    with pytest.raises(ValueError):
        ApiServer(FakeRuntime(), host=host, port=0)


def test_no_host_knob_in_config():
    """配置面没有 host 旋钮：不给人"顺手改成 0.0.0.0"的机会。"""
    from serialpid.config import DEFAULT_HTTP_API

    assert set(DEFAULT_HTTP_API) == {"enabled", "port", "token"}


def test_server_binds_loopback_only(server):
    assert server._server.server_address[0] == "127.0.0.1"


def test_non_loopback_address_is_unreachable(server):
    """从本机另一张网卡的 IP 连过来必须连不上（服务只在回环监听）。"""
    ip = None
    try:
        import psutil

        for _name, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith(("127.", "169.254")):
                    ip = addr.address
                    break
            if ip:
                break
    except Exception:  # noqa: BLE001 - 没 psutil 就退化成 gethostbyname
        try:
            ip = socket.gethostbyname(socket.gethostname())
        except OSError:
            ip = None
    if not ip or ip.startswith("127."):
        pytest.skip("本机没有可用的非回环 IPv4 地址")

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(1.0)
    try:
        assert probe.connect_ex((ip, server.port)) != 0, f"{ip}:{server.port} 竟然可连"
    finally:
        probe.close()


def test_server_source_has_no_wildcard_bind():
    """源码钉住：不允许出现 0.0.0.0 / 空 host 的绑定路径。"""
    source = _SERVER_PATH.read_text(encoding="utf-8")
    assert "0.0.0.0" not in source
    assert 'host != "127.0.0.1"' in source


# ===========================================================================
# 面 7：信息泄露（500 / 400 / 404 / 响应头）
# ===========================================================================

_LEAK_MARKERS = ("Traceback", "File \"", "line ", ".py", ".json", "C:\\", "D:\\")


class _PathLeakRuntime(FakeRuntime):
    def status(self):
        raise FileNotFoundError(r"C:\Users\shehu\.serialpid\config.json")


def test_500_body_does_not_leak_internals(caplog):
    """500 只能给"发生了内部错误"，异常类名/路径/栈都留在服务端日志。"""
    srv = ApiServer(_PathLeakRuntime(), port=0)
    srv.start()
    try:
        with caplog.at_level(logging.ERROR, logger="serialpid.api"):
            status, _headers, payload = _raw_request(srv.port, "GET", "/api/status")
        assert status == 500
        text = payload.decode("utf-8")
        body = _json(payload)
        assert body["error"] == "internal"
        assert body["message"] == INTERNAL_ERROR_BODY["message"]
        for marker in _LEAK_MARKERS + ("FileNotFoundError",):
            assert marker not in text, f"500 响应体泄露了 {marker!r}"
        # 排障信息仍在服务端：日志里必须有那条异常
        assert any("FileNotFoundError" in record.getMessage() or record.exc_info
                   for record in caplog.records)
    finally:
        srv.stop()


def test_500_body_is_identical_across_different_failures():
    """不同异常给同一段文案：不靠错误文本区分，避免被拿来探实现。"""
    bodies = []
    for exc in (FileNotFoundError(r"C:\secret\x.json"), RuntimeError("boom"), ValueError("x=1")):
        runtime = FakeRuntime()
        runtime.fail_status = exc
        srv = ApiServer(runtime, port=0)
        srv.start()
        try:
            bodies.append(_raw_request(srv.port, "GET", "/api/status")[2])
        finally:
            srv.stop()
    assert bodies[0] == bodies[1] == bodies[2]


def test_nan_in_runtime_status_is_readable_500(server, runtime):
    """运行时混进 NaN：响应必须是可读的 500，不能靠连接断开来"报错"。"""
    runtime.nan_status = True
    status, _headers, payload = _raw_request(server.port, "GET", "/api/status")
    assert status == 500
    assert _json(payload)["error"] == "internal"


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [("GET", "/api/status", 200), ("GET", "/api/nope", 404), ("GET", "/api/pid", 405),
     ("POST", "/api/status", 405)],
)
def test_error_bodies_carry_no_paths_or_stack(server, method, path, expected):
    if method == "POST":
        status, _headers, payload = _post_json(server.port, path, {})
    else:
        status, _headers, payload = _raw_request(server.port, method, path)
    assert status == expected
    text = payload.decode("utf-8")
    for marker in _LEAK_MARKERS:
        assert marker not in text, f"{marker!r} 出现在 {method} {path} 的响应体里"


def test_response_headers_hide_interpreter_version(server):
    status, headers, payload = _raw_request(server.port, "GET", "/api/status")
    assert status == 200
    server_header = headers.get("Server", "")
    assert "Python" not in server_header
    assert "CPython" not in server_header
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert headers.get("Cache-Control") == "no-store"
    _json(payload)


def test_error_response_never_contains_request_token(runtime):
    srv = ApiServer(runtime, port=0, token="s3cr3t-value")
    srv.start()
    try:
        for headers in ({"X-Token": "s3cr3t-valu"}, {"X-Token": "wrong"}):
            status, hdr, payload = _raw_request(srv.port, "GET", "/api/nope", headers=headers)
            assert status == 401
            text = payload.decode("utf-8") + json.dumps(hdr)
            assert "s3cr3t" not in text
    finally:
        srv.stop()


# ===========================================================================
# 面 8：辨识端点（card58）——鉴权 / 参数边界 / 前置条件 / 不写设备
# ===========================================================================
#
# 这一组只回答四个问题：
# * 没 token 能不能调（不能）；
# * 参数写错落在 400 还是 500（必须 400，且错误码稳定）；
# * 没有数据时是什么码（409，而不是 200 + 空结果或 500）；
# * 每次被拒之后，运行时的 ``writes`` 与 ``identify_calls`` 是不是空的
#   （"被拒 ≠ 已执行"——辨识虽然不下发参数，也不该在参数不合法时白跑一遍）。


class IdentifyRuntime(FakeRuntime):
    """带辨识能力的假运行时：记录调用参数，可注入失败，**永不写设备**。"""

    def __init__(self, limits=None, mode: str = "ok") -> None:
        super().__init__(limits=limits)
        self.mode = mode
        self.identify_calls = []
        self.last_result = None

    def model(self, limit):
        return {
            "available": bool(self.last_result),
            "count": 0,
            "latest": None,
            "history": [],
            "identify": self.last_result,
        }

    def last_identify(self):
        return self.last_result

    def identify(self, *, window_s=None, start_ms=None, end_ms=None, model="auto", smooth=5):
        self.identify_calls.append(
            {"window_s": window_s, "start_ms": start_ms, "end_ms": end_ms,
             "model": model, "smooth": smooth}
        )
        if self.mode == "unavailable":
            raise IdentifyUnavailable("遥测缓冲里没有任何样本，无法辨识")
        if self.mode == "bad_data":
            raise ValueError("窗口内只有 1 个样本，至少要 2 个才能辨识")
        self.last_result = {
            "available": True,
            "source": "session",
            "status": "not_identifiable",
            "identifiable": False,
            "params": None,
            "confidence": {"r2": 0.162, "rmse": 0.31, "n": 480, "dt_s": 0.25, "smooth": smooth},
            "reason": "闭环数据没有阶跃激励，PV 被 PID 压在设定值附近",
            "writes_device": False,
        }
        return dict(self.last_result)


@pytest.fixture(scope="module")
def identify_runtime():
    return IdentifyRuntime()


@pytest.fixture(scope="module")
def identify_server(identify_runtime):
    # module 级：辨识边界用例有 30 多个参数化分支，每个都起停一次真实 HTTP 服务
    # 会在并行跑全量时放大 socket 生命周期竞争（Windows 上是原生崩溃，不是断言失败）。
    # 状态由下面的 autouse 夹具按用例清零，所以"被拒 ≠ 已运行"的断言强度不变。
    srv = ApiServer(identify_runtime, port=0)
    srv.start()
    yield srv
    srv.stop()


@pytest.fixture(autouse=True)
def _reset_identify_state(request):
    """每组用例开始前把假运行时的记账清零（只影响本模块的 IdentifyRuntime）。"""
    if "identify_runtime" not in request.fixturenames:
        yield
        return
    runtime = request.getfixturevalue("identify_runtime")
    runtime.identify_calls.clear()
    runtime.writes.clear()
    runtime.last_result = None
    yield


BAD_IDENTIFY_BODIES = [
    ("window_s-zero", {"window_s": 0}),
    ("window_s-negative", {"window_s": -1}),
    ("window_s-too-big", {"window_s": MAX_IDENTIFY_WINDOW_S + 1}),
    ("window_s-string", {"window_s": "120"}),
    ("window_s-bool", {"window_s": True}),
    ("window_s-null", {"window_s": None}),
    ("window_s-list", {"window_s": [120]}),
    ("window-and-range", {"window_s": 120, "start_ms": 0, "end_ms": 60000}),
    ("range-half-start", {"start_ms": 0}),
    ("range-half-end", {"end_ms": 60000}),
    ("range-reversed", {"start_ms": 60000, "end_ms": 0}),
    ("range-equal", {"start_ms": 60000, "end_ms": 60000}),
    ("range-too-long", {"start_ms": 0, "end_ms": int(MAX_IDENTIFY_WINDOW_S * 1000) + 1000}),
    ("range-too-short", {"start_ms": 0, "end_ms": 500}),
    ("range-negative", {"start_ms": -1000, "end_ms": 0}),
    ("range-fractional", {"start_ms": 0.5, "end_ms": 60000}),
    ("range-string", {"start_ms": "0", "end_ms": "60000"}),
    ("model-unknown", {"model": "pid"}),
    ("model-number", {"model": 3}),
    ("smooth-too-big", {"smooth": 500}),
    ("smooth-negative", {"smooth": -1}),
    ("smooth-fractional", {"smooth": 5.5}),
    ("smooth-bool", {"smooth": True}),
    ("unknown-key", {"window_s": 120, "limit": 5}),
    ("typo-key", {"windw_s": 120}),
    ("body-list", [1, 2, 3]),
    ("body-string", "120"),
    ("empty-object-plus-junk", {"window_s": 120, "start_ms": None}),
]


@pytest.mark.parametrize("body", [case[1] for case in BAD_IDENTIFY_BODIES],
                         ids=[case[0] for case in BAD_IDENTIFY_BODIES])
def test_identify_param_errors_are_400_and_do_not_run(identify_server, identify_runtime, body):
    status, _headers, payload = _post_json(identify_server.port, "/api/model/identify", body)
    assert status == 400, payload
    assert _json(payload)["error"] == "invalid_param"
    assert identify_runtime.identify_calls == []      # 参数不合法就不该白跑一次辨识
    assert identify_runtime.writes == []             # 更不能碰设备


@pytest.mark.parametrize(
    "raw_body",
    [b'{"window_s": NaN}', b'{"window_s": Infinity}', b'{"window_s": -Infinity}',
     b'{"window_s": 1e400}', b'{"start_ms": ' + b"9" * 400 + b', "end_ms": 60000}'],
    ids=["nan", "inf", "-inf", "1e400", "400digit-int"],
)
def test_identify_non_finite_window_is_400(identify_server, identify_runtime, raw_body):
    status, _headers, payload = _post_json(identify_server.port, "/api/model/identify", raw_body)
    assert status == 400, payload
    assert _json(payload)["error"] == "invalid_param"
    assert identify_runtime.identify_calls == []


def test_identify_accepts_defaults_and_echoes_options(identify_server, identify_runtime):
    """空 body 用默认窗口/模型/平滑；回包必须原样透出三态结论（含 R²，不伪参数）。"""
    status, _headers, payload = _raw_request(
        identify_server.port, "POST", "/api/model/identify", b"",
        {"Content-Type": "application/json"},
    )
    assert status == 200, payload
    body = _json(payload)
    assert body["status"] == "not_identifiable"
    assert body["params"] is None
    assert body["confidence"]["r2"] == pytest.approx(0.162)
    assert body["writes_device"] is False
    assert body["ok"] is True
    call = identify_runtime.identify_calls[-1]
    assert call["window_s"] == DEFAULT_IDENTIFY_WINDOW_S
    assert call["model"] in IDENTIFY_MODELS
    assert call["smooth"] == 5


@pytest.mark.parametrize(
    "body,expected",
    [
        ({"model": "SOPDT"}, {"model": "sopdt"}),
        ({"model": " Auto "}, {"model": "auto"}),
        ({"smooth": 0}, {"smooth": 0}),
        ({"smooth": 121}, {"smooth": 121}),
        ({"window_s": 1}, {"window_s": 1.0}),
        ({"window_s": MAX_IDENTIFY_WINDOW_S}, {"window_s": MAX_IDENTIFY_WINDOW_S}),
    ],
)
def test_identify_boundary_values_still_accepted(identify_server, identify_runtime, body, expected):
    status, _headers, payload = _post_json(identify_server.port, "/api/model/identify", body)
    assert status == 200, payload
    call = identify_runtime.identify_calls[-1]
    for key, want in expected.items():
        assert call[key] == want


def test_identify_range_options_pass_through(identify_server, identify_runtime):
    status, _headers, payload = _post_json(
        identify_server.port, "/api/model/identify", {"start_ms": 1000, "end_ms": 61000}
    )
    assert status == 200, payload
    call = identify_runtime.identify_calls[-1]
    assert call["start_ms"] == 1000 and call["end_ms"] == 61000
    assert call["window_s"] is None


@pytest.mark.parametrize("path", ["/api/model", "/api/model/identify"])
def test_identify_endpoints_require_token(path):
    runtime = IdentifyRuntime()
    srv = ApiServer(runtime, port=0, token="t0k3n-abc")
    srv.start()
    try:
        status, _headers, payload = _post_json(srv.port, path, {"window_s": 120})
        assert status == 401, payload
        assert "t0k3n" not in payload.decode("utf-8")
        assert runtime.identify_calls == []
        assert runtime.writes == []
        good = _raw_request(srv.port, "GET", path, headers={"X-Token": "t0k3n-abc"})
        if path == "/api/model":
            assert good[0] == 200
        else:
            assert good[0] == 405                        # 读路径上不存在，写路径才对
    finally:
        srv.stop()


def test_identify_post_with_token_is_200():
    runtime = IdentifyRuntime()
    srv = ApiServer(runtime, port=0, token="t0k3n-abc")
    srv.start()
    try:
        status, _headers, payload = _raw_request(
            srv.port, "POST", "/api/model/identify", {"window_s": 120},
            {"Content-Type": "application/json", "X-Token": "t0k3n-abc"},
        )
        assert status == 200, payload
        assert _json(payload)["status"] == "not_identifiable"
    finally:
        srv.stop()


@pytest.mark.parametrize(
    "method,path,allowed",
    [("GET", "/api/model/identify", "POST"), ("POST", "/api/model", "GET"),
     ("PUT", "/api/model/identify", "POST"), ("DELETE", "/api/model", "GET")],
)
def test_identify_method_boundaries(identify_server, method, path, allowed):
    status, _headers, payload = _raw_request(identify_server.port, method, path)
    assert status == 405, payload
    assert allowed in _json(payload)["message"]


def test_identify_without_data_is_409_not_fake_result():
    runtime = IdentifyRuntime(mode="unavailable")
    srv = ApiServer(runtime, port=0)
    srv.start()
    try:
        status, _headers, payload = _post_json(srv.port, "/api/model/identify", {"window_s": 120})
        assert status == 409, payload
        body = _json(payload)
        assert body["error"] == "not_connected"
        assert "params" not in body or body.get("params") is None
        assert runtime.writes == []
    finally:
        srv.stop()


def test_identify_bad_range_from_runtime_is_400():
    runtime = IdentifyRuntime(mode="bad_data")
    srv = ApiServer(runtime, port=0)
    srv.start()
    try:
        status, _headers, payload = _post_json(srv.port, "/api/model/identify", {"window_s": 120})
        assert status == 400, payload
        assert _json(payload)["error"] == "invalid_param"
    finally:
        srv.stop()


def test_identify_endpoint_absent_is_501():
    srv = ApiServer(FakeRuntime(), port=0)
    srv.start()
    try:
        status, _headers, payload = _post_json(srv.port, "/api/model/identify", {"window_s": 120})
        assert status == 501, payload
        assert _json(payload)["error"] == "not_implemented"
    finally:
        srv.stop()


def test_identify_body_too_large_is_413(identify_server, identify_runtime):
    payload = b'{"window_s": 120, "pad": "' + b"a" * (MAX_BODY_BYTES + 1) + b'"}'
    status, _headers, body = _post_json(identify_server.port, "/api/model/identify", payload)
    assert status == 413, body
    assert identify_runtime.identify_calls == []


def test_identify_body_deeply_nested_is_400(identify_server, identify_runtime):
    depth = JSON_MAX_NESTING + 2
    payload = b"[" * depth + b"0" + b"]" * depth
    status, _headers, body = _post_json(identify_server.port, "/api/model/identify", payload)
    assert status == 400, body
    assert _json(body)["error"] == JSON_TOO_DEEP_ERROR
    assert identify_runtime.identify_calls == []


@pytest.mark.parametrize("limit", ["0", "-1", "abc", "5.5", "1e9", "0x10"])
def test_model_get_limit_boundaries(identify_server, limit):
    status, _headers, payload = _raw_request(identify_server.port, "GET", f"/api/model?limit={limit}")
    assert status == 400, payload
    assert _json(payload)["error"] == "invalid_limit"


@pytest.mark.parametrize("limit", [str(10 ** 6), "1000"])
def test_model_get_limit_is_clamped_not_rejected(identify_server, limit):
    """超过上限的整数只夹到上限（与 /api/telemetry 同口径），不是 400。"""
    status, _headers, payload = _raw_request(identify_server.port, "GET", f"/api/model?limit={limit}")
    assert status == 200, payload
    assert _json(payload)["limit"] == 100


def test_model_get_carries_identify_and_keeps_history(identify_runtime):
    runtime = identify_runtime
    srv = ApiServer(runtime, port=0)
    srv.start()
    try:
        _post_json(srv.port, "/api/model/identify", {"window_s": 120})
        status, _headers, payload = _raw_request(srv.port, "GET", "/api/model?limit=3")
        assert status == 200, payload
        body = _json(payload)
        assert body["limit"] == 3
        assert body["identify"]["source"] == "session"
        assert body["identify"]["params"] is None
        assert body["identify"]["confidence"]["r2"] == pytest.approx(0.162)
        for key in ("available", "count", "latest", "history"):
            assert key in body
    finally:
        srv.stop()


def test_model_get_on_plain_runtime_has_identify_null(server):
    """没有辨识能力的运行时：``identify`` 字段为 None，旧字段一个不少。"""
    status, _headers, payload = _raw_request(server.port, "GET", "/api/model")
    assert status == 200, payload
    body = _json(payload)
    assert body["identify"] is None
    assert body["available"] is False
    assert body["history"] == []


def test_identify_handler_source_never_writes_device():
    """源码钉住：辨识处理器里不允许出现任何下发/打包函数的名字。"""
    source = _SERVER_PATH.read_text(encoding="utf-8")
    start = source.index("def _post_identify")
    end = source.index("def _not_found", start)
    handler = source[start:end]
    for marker in ("write_pid", "write_sp", "pack_pid_set", "pack_sp_set", "send_pid", "send_sp"):
        assert marker not in handler, f"{marker} 出现在 _post_identify 里"


def test_model_unknown_path_lists_new_endpoints(server):
    status, _headers, payload = _raw_request(server.port, "GET", "/api/model/identify/nope")
    assert status == 404, payload
    text = payload.decode("utf-8")
    assert "/api/model" in text and "/api/model/identify" in text
    for marker in _LEAK_MARKERS:
        assert marker not in text