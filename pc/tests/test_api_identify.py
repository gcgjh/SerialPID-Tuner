# -*- coding: utf-8 -*-
"""card58：辨识能力集成（API 端点 + 界面呈现 + 不伪结果）。

这一组验的是"**集成**"而不是算法本身（算法在 ``test_ident`` 系用例里）：
遥测缓冲 -> 窗口截取 -> 引擎 -> JSON -> 服务端 -> 对话框，整条链上每一环都
必须守住两条硬约束：

* 展示必须带置信信息（R² / RMSE / 样本数），不给裸数字；
* 判 ``not_identifiable`` 时参数一律为空——**不拿拟合噪声冒充模型**。

另外两条只在这里能验的口径：辨识**不写设备**（假 worker 的 ``sent`` 恒空）、
``GET /api/model`` 只读缓存（多调几次不会触发重复计算）。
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
    """假 CommWorker：连接常真、记录下发、统计良好。"""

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
    # 漂移记录也隔离：别把开发机 %APPDATA% 里的真记录读进用例
    monkeypatch.setenv("SERIALPID_MODEL_DRIFT", str(tmp_path / "model_drift.jsonl"))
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
    """开环阶跃：OUT 20 -> 40 @100 s，一阶惯性 τ=6 s，延迟 1 s，K=0.5，y0=30。"""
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


def _fill_closed_loop(win, t_end: float = 240.0) -> None:
    """闭环数据：SP 恒定 32，PV 抖在设定值附近，OUT 小幅波动——没有阶跃激励。"""
    buffer = win._buffer
    buffer.clear()
    t = 0.0
    while t <= t_end + 1e-9:
        pv = 32.0 + 0.15 * math.sin(t / 3.0) + 0.05 * math.sin(t * 7.0)
        out = 11.0 + 0.2 * math.sin(t / 5.0)
        buffer.append(
            TelemetrySample(t_ms=int(round(t * 1000)), sp=32.0, pv=pv, out=out, err=32.0 - pv)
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


# ---- 桥接层：窗口截取 + 引擎 + 置信信息 ----------------------------------


def test_open_loop_step_yields_parameters_with_confidence(window):
    _fill_open_loop_step(window)
    result = window._api.identify(window_s=240)
    assert result["status"] == "ok", result
    assert result["identifiable"] is True
    params = result["params"]
    assert params is not None
    assert params["gain"] == pytest.approx(0.5, rel=0.05)
    # 置信信息是硬要求：没有 R² / RMSE / 样本数就不是一个可交付的结果
    confidence = result["confidence"]
    assert confidence["r2"] is not None and confidence["r2"] > 0.99
    assert confidence["rmse"] is not None and confidence["rmse"] < 0.1
    assert confidence["n"] >= 100
    assert result["residual"]["points"] > 0
    assert result["window"]["rows"] > 1000
    assert result["window"]["duration_s"] == pytest.approx(240.0, abs=1.0)


def test_closed_loop_data_is_refused_not_faked(window):
    _fill_closed_loop(window)
    result = window._api.identify(window_s=240)
    assert result["status"] == "not_identifiable", result
    assert result["identifiable"] is False
    assert result["params"] is None          # 关键：不伪参数
    assert result["reason"]                  # 有给人看的原因
    assert result["confidence"]["r2"] is not None   # 诊断用 R² 仍保留


def test_empty_buffer_is_unavailable(window):
    window._buffer.clear()
    with pytest.raises(IdentifyUnavailable):
        window._api.identify(window_s=120)


def test_range_without_samples_is_value_error(window):
    _fill_open_loop_step(window)
    with pytest.raises(ValueError) as info:
        window._api.identify(start_ms=600_000, end_ms=900_000)
    message = str(info.value)
    assert "没有遥测样本" in message
    assert "覆盖" in message             # 报出缓冲实际覆盖的时间范围，便于改范围


def test_identify_does_not_write_device(window):
    _fill_open_loop_step(window)
    before = (window._param._kp.value(), window._param._ki.value(),
              window._param._kd.value(), window._param._sp.value())
    window._api.identify(window_s=240)
    assert window._fake.sent == []        # 辨识不下发任何帧
    after = (window._param._kp.value(), window._param._ki.value(),
             window._param._kd.value(), window._param._sp.value())
    assert after == before


def test_identify_caches_and_model_reads_cache(window):
    _fill_open_loop_step(window)
    first = window._api.identify(window_s=240)
    cached = window._api.last_identify()
    assert cached is not None and cached["status"] == first["status"]
    summary = window._api.model(5)
    assert summary["identify"]["source"] == "session"
    assert summary["identify"]["params"]["gain"] == pytest.approx(0.5, rel=0.05)
    # 只读缓存：再读两遍不会变（GET 不该有计算副作用）
    again = window._api.model(5)
    assert again["identify"]["at"] == summary["identify"]["at"]


# ---- 服务端：真实 HTTP + 真实 bridge ------------------------------------


def test_api_identify_end_to_end_refuses_closed_loop(window):
    _fill_closed_loop(window)
    port = window._api.start(0)
    status, body = _request(port, "/api/model/identify", "POST", {"window_s": 240})
    assert status == 200, body
    assert body["status"] == "not_identifiable"
    assert body["params"] is None
    assert body["confidence"]["r2"] is not None
    assert body["writes_device"] is False

    status, summary = _request(port, "/api/model?limit=5")
    assert status == 200
    assert summary["identify"]["status"] == "not_identifiable"
    assert summary["identify"]["params"] is None
    assert summary["identify"]["confidence"]["r2"] == body["confidence"]["r2"]


def test_api_identify_empty_buffer_is_409(window):
    window._buffer.clear()
    port = window._api.start(0)
    status, body = _request(port, "/api/model/identify", "POST", {"window_s": 120})
    assert status == 409, body
    assert body["error"] == "not_connected"
    assert "params" not in body


def test_api_identify_range_out_of_coverage_is_400(window):
    _fill_open_loop_step(window)
    port = window._api.start(0)
    status, body = _request(
        port, "/api/model/identify", "POST", {"start_ms": 600_000, "end_ms": 900_000}
    )
    assert status == 400, body
    assert body["error"] == "invalid_param"
    assert "没有遥测样本" in body["message"]


def test_api_identify_open_loop_returns_parameters_with_r2(window):
    _fill_open_loop_step(window)
    port = window._api.start(0)
    status, body = _request(port, "/api/model/identify", "POST", {"window_s": 240, "model": "fopdt"})
    assert status == 200, body
    assert body["status"] in ("ok", "low_confidence")
    assert body["params"]["gain"] == pytest.approx(0.5, rel=0.08)
    assert body["confidence"]["r2"] > 0.95
    assert body["engine"]["model"] == "fopdt"


# ---- 界面呈现：状态栏入口背后的对话框 ------------------------------------


def test_dialog_starts_with_empty_state(window):
    window._buffer.clear()
    dialog = window.build_model_report_dialog()
    try:
        assert "还没有辨识结果" in dialog.status_text()
        assert dialog.param_texts()["稳态增益 K"] == "—"
        assert dialog.history_rows() == 0
    finally:
        dialog.deleteLater()
        flush_deferred_deletes(_app())


def test_dialog_marks_not_identifiable_without_numbers(window):
    _fill_closed_loop(window)
    dialog = window.build_model_report_dialog()
    try:
        dialog._window.setValue(240)
        dialog.run_identify()
        assert "不可辨识" in dialog.status_text()
        for name, text in dialog.param_texts().items():
            assert text == "—", f"{name} 不该显示 {text!r}"
        # 置信信息仍在（诊断用），并写明"不采用"
        r2 = dialog.quality_texts()["拟合优度 R²"]
        assert r2 != "—" and "不采用" in r2
    finally:
        dialog.deleteLater()
        flush_deferred_deletes(_app())


def test_dialog_shows_parameters_and_confidence_for_usable_model(window):
    _fill_open_loop_step(window)
    dialog = window.build_model_report_dialog()
    try:
        dialog._window.setValue(240)
        dialog.run_identify()
        assert "可用" in dialog.status_text()
        assert dialog.param_texts()["稳态增益 K"] != "—"
        assert dialog.quality_texts()["拟合优度 R²"] != "—"
        assert "s" in dialog.param_texts()["时间常数 τ1"]
    finally:
        dialog.deleteLater()
        flush_deferred_deletes(_app())


def test_dialog_reports_unavailable_instead_of_blank(window):
    window._buffer.clear()
    dialog = window.build_model_report_dialog()
    try:
        dialog.run_identify()
        assert "辨识没有完成" in dialog.status_text()
        assert "没有任何样本" in dialog.reason_text()
        assert dialog.param_texts()["稳态增益 K"] == "—"
    finally:
        dialog.deleteLater()
        flush_deferred_deletes(_app())
