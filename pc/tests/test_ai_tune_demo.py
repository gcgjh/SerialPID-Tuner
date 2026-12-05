# -*- coding: utf-8 -*-
"""card47 用例：AI 调参演示脚本的指标 / 决策 / 安全约束 / 闭环（含回滚与急停）。

闭环用例用标准库 ``http.server`` 起一个按 `docs/AI_API.md` 契约应答的桩服务：
演示脚本必须能对它完整跑通一轮（读 → 判 → 写 → 验 → 报告），并在指标变差时
真的把参数回滚、在恶化超限时真的恢复 SP——不是只在文档里写"会回滚"。

运行：cd pc && python -m pytest tests/test_ai_tune_demo.py -q
"""

from __future__ import annotations

import importlib.util
import json
import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

# 被 exec 的 tools/ai_tune_demo.py 顶层 import requests，缺依赖时 raise SystemExit(3)。
# 收集阶段收到 SystemExit 会让 pytest INTERNALERROR（整个全量测试一条都跑不了），
# 所以这里先显式跳过：依赖缺失应表现为 skip，而不是把无关用例一起拖红。
pytest.importorskip("requests")

from async_wait import describe_threads, poll_until

DEMO_PATH = Path(__file__).resolve().parents[2] / "tools" / "ai_tune_demo.py"


def _load_demo():
    spec = importlib.util.spec_from_file_location("ai_tune_demo", DEMO_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo = _load_demo()


# ---------------------------------------------------------------- 桩服务


class _StubState:
    def __init__(self, mode: str, token: str = "", connected: bool = True) -> None:
        self.mode = mode
        self.token = token
        self.connected = connected
        self.params = {"kp": 2.0, "ki": 0.4, "kd": 0.05, "sp": 100.0}
        self.baseline = dict(self.params)   # 回滚目标：第一组（调参前）参数
        self.offset = 2.0          # err = offset + 小噪声，同号偏差 → 判定"积分追不上"
        self.writes: list[dict] = []
        self.sp_calls: list[float] = []
        self.rollback_done = threading.Event()  # 第二次写回 baseline 时置位
        self.server_thread: threading.Thread | None = None
        self.t0 = time.time()


def _make_handler(state: _StubState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # 静音
            pass

        def _json(self, code: int, payload) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            if not state.token:
                return True
            return self.headers.get("X-Token") == state.token

        def do_GET(self):  # noqa: N802
            if not self._authorized():
                self._json(401, {"ok": False, "error": "unauthorized", "message": "token 无效"})
                return
            path, _, query = self.path.partition("?")
            if path == "/api/status":
                self._json(200, {
                    "ok": True,
                    "connected": state.connected,
                    "channel": {"kind": "sim", "target": "内置模拟器", "baud": None},
                    "params": dict(state.params),
                    "link": {"quality": "good", "quality_reason": "", "rtt_ms": 9.8,
                             "bad_frames": 0, "lost_frames": 0, "fps": 20.0},
                    "samples": 200,
                    "rate_hz": 20.0,
                    "uptime_s": round(time.time() - state.t0, 1),
                    "api": {"host": "127.0.0.1", "port": 8321, "token_required": bool(state.token)},
                })
                return
            if path == "/api/telemetry":
                limit = 100
                for part in query.split("&"):
                    if part.startswith("limit="):
                        limit = max(1, min(5000, int(part.split("=")[1])))
                now = int((time.time() - state.t0) * 1000)
                rows = []
                for i in range(limit):
                    phase = i * 0.05
                    err = state.offset + 0.05 * math.sin(phase)
                    rows.append({
                        "t_ms": now - (limit - i) * 50,
                        "sp": state.params["sp"],
                        "pv": state.params["sp"] - err,
                        "out": 40.0 + err,
                        "err": err,
                    })
                self._json(200, {"ok": True, "limit": limit, "count": len(rows), "samples": rows})
                return
            self._json(404, {"ok": False, "error": "not_found", "message": "未知端点"})

        def do_POST(self):  # noqa: N802
            if not self._authorized():
                self._json(401, {"ok": False, "error": "unauthorized", "message": "token 无效"})
                return
            if not state.connected:
                self._json(409, {"ok": False, "error": "not_connected",
                                 "message": "未连接：先在界面上连接真机或内置模拟器"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._json(400, {"ok": False, "error": "bad_json", "message": "JSON 解析失败"})
                return
            if self.path == "/api/pid":
                for key in ("kp", "ki", "kd", "sp"):
                    if key not in payload:
                        self._json(400, {"ok": False, "error": "invalid_param",
                                         "message": f"缺少 {key}"})
                        return
                    value = payload[key]
                    if not isinstance(value, (int, float)) or not math.isfinite(value):
                        self._json(400, {"ok": False, "error": "invalid_param",
                                         "message": f"{key} 不是有限数"})
                        return
                before = dict(state.params)
                state.params.update({k: float(payload[k]) for k in ("kp", "ki", "kd", "sp")})
                state.writes.append({"before": before, "after": dict(state.params)})
                if state.params == state.baseline:
                    # 第二笔就是回滚：回写第一组参数。用事件而不是"sleep 后看计数"，
                    # 让用例能等到真正的收敛信号，而不是赌 handler 线程已跑完。
                    state.rollback_done.set()
                if state.mode == "improve":
                    state.offset *= 0.4
                elif state.mode == "worsen":
                    state.offset *= 1.6
                elif state.mode == "panic":
                    state.offset *= 4.0
                self._json(200, {"ok": True, "accepted": True, "result": 0,
                                 **dict(state.params)})
                return
            if self.path == "/api/sp":
                state.params["sp"] = float(payload.get("sp", state.params["sp"]))
                state.sp_calls.append(state.params["sp"])
                self._json(200, {"ok": True, "accepted": True, "sp": state.params["sp"],
                                 "confirmed_by": "telemetry"})
                return
            self._json(404, {"ok": False, "error": "not_found", "message": "未知端点"})

    return Handler


@pytest.fixture()
def stub():
    servers: list[tuple[ThreadingHTTPServer, _StubState]] = []

    def _start(mode: str, token: str = "", connected: bool = True) -> tuple[str, _StubState]:
        state = _StubState(mode=mode, token=token, connected=connected)
        server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
        ready = threading.Event()

        def _serve() -> None:
            ready.set()            # 线程已经真正被调度，再进入 accept 循环
            server.serve_forever()

        thread = threading.Thread(target=_serve, name=f"stub-{mode}", daemon=True)
        thread.start()
        state.server_thread = thread
        # 不能只看 thread.is_alive()：start() 返回时线程可能还没拿到 GIL。
        # 等它自己报到，避免全量负载下第一个请求撞上"端口在听但没人 accept"。
        assert ready.wait(3.0), "桩服务线程 3 s 内未启动"
        servers.append((server, state))
        return f"http://127.0.0.1:{server.server_address[1]}", state

    yield _start
    for server, _state in servers:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- 纯逻辑


def test_metrics_sign_and_zero_crossings():
    rows = [
        {"t_ms": i, "sp": 10.0, "pv": 10.0 - e, "out": 0.0, "err": e}
        for i, e in enumerate([1.0, 0.5, -0.4, -0.9, 0.8, 1.0])
    ]
    m = demo.metrics(rows)
    assert m["n"] == 6
    assert m["abs_mean"] == pytest.approx((1.0 + 0.5 + 0.4 + 0.9 + 0.8 + 1.0) / 6)
    assert m["signed_mean"] == pytest.approx((1.0 + 0.5 - 0.4 - 0.9 + 0.8 + 1.0) / 6)
    # 1% SP = 0.1 死区：1.0→0.5 同号不记，0.5→-0.4 记一次，-0.9→0.8 记一次
    assert m["zero_cross"] == 2


def test_decide_raises_ki_on_persistent_offset():
    m = {"n": 50.0, "abs_mean": 2.0, "std": 0.05, "signed_mean": 2.0,
         "zero_cross": 0.0, "sp_mean": 100.0}
    proposal, reason = demo.decide(m, {"kp": 2.0, "ki": 0.4, "kd": 0.05, "sp": 100.0})
    assert proposal is not None and proposal["ki"] == pytest.approx(0.5)
    assert "积分" in reason or "Ki" in reason


def test_decide_holds_when_error_tiny():
    m = {"n": 50.0, "abs_mean": 0.5, "std": 0.1, "signed_mean": 0.0,
         "zero_cross": 20.0, "sp_mean": 100.0}
    proposal, reason = demo.decide(m, {"kp": 2.0, "ki": 0.4, "kd": 0.05, "sp": 100.0})
    assert proposal is None and "不建议调整" in reason


def test_safety_check_rejects_big_step_and_cooldown():
    current = {"kp": 2.0, "ki": 0.4, "kd": 0.05, "sp": 100.0}
    big = {**current, "ki": 0.8}          # +100% > ±50%
    ok, why = demo.safety_check(big, current, None, time.time(), 30.0, 0.5)
    assert not ok and "超过" in why
    ok2, why2 = demo.safety_check({**current, "ki": 0.5}, current,
                                  time.time() - 5.0, time.time(), 30.0, 0.5)
    assert not ok2 and "冷却" in why2
    ok3, _ = demo.safety_check({**current, "ki": 0.5}, current,
                               time.time() - 60.0, time.time(), 30.0, 0.5)
    assert ok3


# ---------------------------------------------------------------- 闭环


def _run(stub, mode, tmp_path, extra=None):
    base_url, state = stub(mode)
    report = tmp_path / f"{mode}.md"
    argv = [
        "--base-url", base_url,
        "--observe", "10", "--interval", "1",
        "--report", str(report),
        "--state", str(tmp_path / f"{mode}.state.json"),
    ] + (extra or [])
    code = demo.main(argv)
    return code, state, report


def test_dry_run_writes_nothing(stub, tmp_path):
    """文档承诺 `--dry-run` 只读只判；断言它真的一次都没写。"""
    code, state, report = _run(stub, "improve", tmp_path, ["--dry-run"])
    assert code == 0
    assert state.writes == [], "dry-run 不许下发参数"
    assert "未下发" in report.read_text(encoding="utf-8")


def test_closed_loop_improves_and_keeps_params(stub, tmp_path):
    code, state, report = _run(stub, "improve", tmp_path)
    assert code == 0
    assert len(state.writes) == 1, "应只下发一次（一次调整 + 观察）"
    text = report.read_text(encoding="utf-8")
    assert "指标改善" in text
    assert "调参前" in text and "调参后" in text
    assert "|err| 均值" in text


def test_closed_loop_rolls_back_when_worse(stub, tmp_path):
    code, state, report = _run(stub, "worsen", tmp_path)
    assert code == 0, (
        f"demo 退出码 {code}（期望 0）；writes={state.writes} offset={state.offset}"
    )
    # 回滚是异步链路（demo 发第二笔 POST → 桩 handler 写回旧参数）。判据落在
    # 桩的 rollback_done 事件上，有界轮询 3 s：主线程同步返回也不能假定 handler
    # 线程已经把状态落完；全量负载下固定窗口 + 即时看计数正是第三例偶发的形态。
    rolled_back = poll_until(
        lambda: state.rollback_done.is_set() and len(state.writes) >= 2,
        timeout_s=3.0,
    )
    assert rolled_back, (
        f"3 s 内未观察到回滚写入（writes={state.writes} params={state.params} "
        f"offset={state.offset}）\n桩服务线程：\n"
        + describe_threads([t for t in [state.server_thread] if t is not None])
    )
    assert len(state.writes) == 2, "变差后必须有一次回滚写入"
    assert state.writes[-1]["after"] == state.writes[0]["before"], "回滚应写回调参前的那组参数"
    assert state.params == state.baseline, "回滚后桩侧生效值应为调参前那组"
    text = report.read_text(encoding="utf-8")
    assert "已自动回滚" in text
    # 只盯参数表里的 Ki 列，别用裸子串 "625"：指标表的过零次数也可能是 625，
    # 那是合法观测值，不是硬编码。这里防的是报告把 Ki 写成 0.625。
    ki_row = next(line for line in text.splitlines() if line.startswith("| ki |"))
    assert "0.625" not in ki_row


def test_closed_loop_flat_is_not_reported_as_improvement(stub, tmp_path):
    """前后差异落在 ±10% 噪声带时，不许写"改善"——这是真机跑出来的坑。"""
    code, state, report = _run(stub, "flat", tmp_path)
    assert code == 0
    assert len(state.writes) == 1
    text = report.read_text(encoding="utf-8")
    assert "未超出" in text and "指标改善" not in text


def test_closed_loop_panic_restores_safe_sp(stub, tmp_path):
    code, state, report = _run(stub, "panic", tmp_path, ["--safe-sp", "90"])
    assert code == 0
    assert state.sp_calls and state.sp_calls[-1] == 90.0, "恶化超限必须走紧急停止恢复 SP"
    text = report.read_text(encoding="utf-8")
    assert "恶化超限" in text and "人工介入" in text


def test_not_connected_returns_2(stub, tmp_path):
    base_url, _state = stub("improve", connected=False)
    report = tmp_path / "nc.md"
    code = demo.main(["--base-url", base_url, "--observe", "10", "--interval", "1",
                      "--report", str(report), "--state", str(tmp_path / "s.json")])
    assert code == 2
    assert not report.exists()


def test_token_required(stub, tmp_path):
    base_url, _state = stub("improve", token="secret")
    code = demo.main(["--base-url", base_url, "--observe", "10", "--interval", "1",
                      "--report", str(tmp_path / "t.md"), "--state", str(tmp_path / "s.json")])
    assert code == 3, "缺 token 应报 API 异常而不是崩溃"


def test_short_observation_is_refused(tmp_path):
    code = demo.main(["--observe", "3", "--interval", "1",
                      "--report", str(tmp_path / "x.md"), "--state", str(tmp_path / "s.json")])
    assert code == 4
