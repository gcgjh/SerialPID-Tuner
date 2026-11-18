# -*- coding: utf-8 -*-
"""卡88 验收：``GET /api/suggest`` 只读端点 + ``ApiBridge.suggest`` 只读链。

这一组只验"接口层"的口径：

* GET **没有计算副作用**——只编排最近一次辨识缓存，没缓存就 200 ``available=false``，
  不会偷偷跑一次辨识（``last_identify()`` 在 GET 之后仍然是 ``None``）；
* 辨识过之后 GET 必须给出三档建议 + 与当前参数对比 + 置信等级；
* 任何路径都不下发：假 worker 的 ``sent`` 恒空，``writes_device`` / ``auto_apply`` 恒 false；
* ``refresh=True``（界面按钮那条）才算显式触发一次辨识，并且同样不下发；
* 参数校验走 400（``level`` 拼错不许静默回落到默认档）。

运行：cd pc && python -m pytest tests/test_api_suggest.py -q
"""

from __future__ import annotations

import json
import math
import os
import sys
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

from serialpid.api import IdentifyUnavailable  # noqa: E402
from serialpid.link_stats import LinkSnapshot  # noqa: E402
from serialpid.model import TelemetrySample  # noqa: E402
from qt_lifecycle import flush_deferred_deletes  # noqa: E402

pytestmark = pytest.mark.skipif(not _HAS_QT, reason="PySide6 不可用")

DT_S = 0.2
STEP_T = 100.0


class FakeWorker:
    def __init__(self, trace) -> None:
        self.connected = True
        self.trace = trace
        self.sent = []

    def send(self, pkt_type, payload=b"") -> None:
        self.sent.append((pkt_type, bytes(payload)))

    def stats_snapshot(self) -> LinkSnapshot:
        return LinkSnapshot(quality="ok", quality_reason="测试链路", fps=20.0)

    def close(self) -> None:
        pass


def _app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("SERIALPID_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("SERIALPID_NO_API", "1")
    monkeypatch.setenv("SERIALPID_MODEL_DRIFT", str(tmp_path / "model_drift.jsonl"))
    # 卡92：刷新生成会追加建议历史，测试必须写进 tmp，别落到用户目录
    monkeypatch.setenv("SERIALPID_SUGGEST_HISTORY", str(tmp_path / "suggest_history.jsonl"))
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
    win.deleteLater()
    flush_deferred_deletes(app)


def _fill_open_loop_step(win, t_end: float = 240.0) -> None:
    """开环阶跃：OUT 20 -> 40 @100 s，一阶惯性 τ=6 s，延迟 1 s，K=0.5。"""
    buffer = win._buffer
    buffer.clear()
    t = 0.0
    while t <= t_end + 1e-9:
        out = 20.0 if t < STEP_T else 40.0
        target = 30.0 + 0.5 * (out - 20.0)
        if t < STEP_T + 1.0:
            pv = 30.0
        else:
            pv = target + (30.0 - target) * math.exp(-(t - STEP_T - 1.0) / 6.0)
        buffer.append(
            TelemetrySample(t_ms=int(round(t * 1000)), sp=40.0, pv=pv, out=out, err=40.0 - pv)
        )
        t += DT_S


def _request(port, path, method="GET", body=None, headers=None, timeout=8.0):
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


# --------------------------------------------------------------------------- #
# GET：只读缓存，无计算副作用
# --------------------------------------------------------------------------- #


def test_get_without_identify_is_empty_but_200_and_read_only(window):
    _fill_open_loop_step(window)
    port = window._api.start(0)

    status, body = _request(port, "/api/suggest")
    assert status == 200, body
    assert body["available"] is False
    assert body["reason_code"] == "no_identify"
    assert body["suggestions"] == {}
    assert body["writes_device"] is False
    assert body["auto_apply"] is False
    # 关键：GET 没有偷偷跑一次辨识
    assert window._api.last_identify() is None
    assert window._fake.sent == []


def test_get_after_identify_returns_three_levels_and_comparison(window):
    _fill_open_loop_step(window)
    port = window._api.start(0)
    status, ident = _request(port, "/api/model/identify", "POST", {"window_s": 240})
    assert status == 200 and ident["status"] == "ok", ident

    status, body = _request(port, "/api/suggest")
    assert status == 200, body
    assert body["available"] is True
    assert body["confidence"]["label"] == "可用"
    assert body["model"]["k"] == pytest.approx(0.5, rel=0.05)
    for name in ("快", "中", "慢"):
        assert name in body["suggestions"]
        assert body["suggestions"][name]["params"]["kp"] > 0
    assert body["comparison"]["available"] is True
    assert body["comparison"]["default_level"] == "中"
    assert body["writes_device"] is False
    assert body["auto_apply"] is False
    assert window._fake.sent == [], "只读链一发都不能下发"

    # 第二次 GET 用同一份缓存（不重算）
    at_before = window._api.last_identify()["at"]
    status2, body2 = _request(port, "/api/suggest")
    assert status2 == 200
    assert body2["available"] is True
    assert window._api.last_identify()["at"] == at_before  # 辨识缓存没被重跑


def test_get_with_not_identifiable_identify_gives_no_numbers(window):
    _fill_open_loop_step(window)
    window._api.identify(window_s=240, start_ms=0, end_ms=int(STEP_T * 1000))
    port = window._api.start(0)
    status, body = _request(port, "/api/suggest")
    if body["available"]:
        pytest.skip("该窗口恰好可辨识，另一条用例覆盖 not_identifiable 报告")
    assert status == 200
    assert body["suggestions"] == {}
    assert body["comparison"] is None


# --------------------------------------------------------------------------- #
# 显式触发（界面按钮那条）与错误路径
# --------------------------------------------------------------------------- #


def test_suggest_refresh_identifies_but_never_writes(window):
    _fill_open_loop_step(window)
    report = window._api.suggest(refresh=True, window_s=240)
    assert report["available"] is True
    assert report["writes_device"] is False
    assert report["auto_apply"] is False
    assert window._fake.sent == []
    assert window._api.last_identify() is not None
    # 面板上的 Kp/Ki/Kd 输入框没被改动（建议不是下发）
    before = (window._param._kp.value(), window._param._ki.value(), window._param._kd.value())
    window._api.suggest(refresh=False)
    after = (window._param._kp.value(), window._param._ki.value(), window._param._kd.value())
    assert after == before


def test_suggest_refresh_without_samples_is_unavailable(window):
    window._buffer.clear()
    with pytest.raises(IdentifyUnavailable):
        window._api.suggest(refresh=True, window_s=120)


def test_post_suggest_is_method_not_allowed(window):
    port = window._api.start(0)
    status, body = _request(port, "/api/suggest", "POST", {})
    assert status == 405
    assert body["error"] == "method_not_allowed"
    assert "GET" in body["message"]


def test_invalid_level_is_400_not_silently_defaulted(window):
    _fill_open_loop_step(window)
    window._api.identify(window_s=240)
    port = window._api.start(0)
    status, body = _request(port, "/api/suggest?level=fast")
    assert status == 400
    assert body["ok"] is False
    assert "快" in body["message"]


def test_window_button_runs_the_whole_chain_without_writing(window):
    """真实入口：主窗口把 provider 注入 Z-N 面板，点「生成建议」跑完整条链。"""
    _fill_open_loop_step(window)
    assert window._zn._suggest_provider is not None, "主窗口没有注入建议链"
    window._zn._on_suggest()
    report = window._zn._suggest_report
    assert report is not None and report["available"] is True
    assert window._zn._suggest_text.toPlainText().count("IMC 三档建议") == 1
    assert report["auto_apply"] is False
    assert window._fake.sent == []


def test_server_without_suggest_capability_is_501():
    """运行时不实现 suggest 时明确 501，不假装返回空建议。"""
    from serialpid.api.server import ApiServer
    from serialpid.api import WriteOutcome

    class MinimalRuntime:
        param_limits = {"kp": {"min": 0.0, "max": 100.0}}

        def status(self):
            return {"ok": True}

        def telemetry(self, limit):
            return []

        def telemetry_csv(self):
            return b""

        def frames(self, limit):
            return []

        def write_pid(self, kp, ki, kd, sp):
            return WriteOutcome(200, {"ok": True})

        def write_sp(self, sp):
            return WriteOutcome(200, {"ok": True})

    server = ApiServer(MinimalRuntime(), port=0)
    status, body = server.dispatch("GET", "/api/suggest", {}, b"")
    assert status == 501
    assert body["error"] == "not_implemented"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
