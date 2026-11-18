# -*- coding: utf-8 -*-
"""卡92 验收：建议历史（B1）——记录、回读、叠加视图、图标入口。

覆盖四层：

1. **记录层**（``serialpid.suggest_history``）：字段与 ``model_drift`` 对齐、
   append/read 往返、坏行容忍、只记 ``available=True``；
2. **叠加数据**：同一对象两次不同模型（K=1/τ=20 与 K=2/τ=40）→ 归一化倍数
   分别 1.0/2.0 与建议 Kp 约 0.5（IMC 的 K 与 Kp 近似反比），空基准不补 1.0；
3. **接口层**：``ApiBridge.suggest(refresh=True)`` 追加一条、``refresh=False``
   不追加；``GET /api/suggest/history`` 空/有记录/limit 校验，全程只读；
4. **界面层**：建议页签的历史表格 + 「漂移 + 建议叠加视图」对话框（曲线点数与
   归一化值），并且表格/视图都不会下发。

运行：cd pc && python -m pytest tests/test_suggest_history.py -q
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: E402

    _HAS_QT = True
except ImportError:  # pragma: no cover
    _HAS_QT = False

import pytest  # noqa: E402

from serialpid import suggest_history as sh  # noqa: E402
from serialpid.auto_tune_suggest import build_suggestion  # noqa: E402

_IDENT_ONE = {
    "status": "ok", "kind": "FOPDT", "source": "session",
    "params": {"gain": 1.0, "tau1_s": 20.0, "tau2_s": 0.0, "delay_s": 5.0},
    "confidence": {"r2": 0.99, "rmse": 0.3, "n": 900, "dt_s": 0.2},
    "window": {"start_ms": 0, "end_ms": 180000, "source": "session"},
}
_IDENT_TWO = {
    "status": "ok", "kind": "FOPDT", "source": "session",
    "params": {"gain": 2.0, "tau1_s": 40.0, "tau2_s": 0.0, "delay_s": 5.0},
    "confidence": {"r2": 0.98, "rmse": 0.4, "n": 900, "dt_s": 0.2},
    "window": {"start_ms": 0, "end_ms": 180000, "source": "session"},
}
_CURRENT = {"kp": 1.2, "ki": 0.05, "kd": 0.0, "sp": 500.0, "source": "ui"}


# --------------------------------------------------------------------------- #
# 1. 记录层
# --------------------------------------------------------------------------- #


def test_record_fields_align_with_model_drift() -> None:
    report = build_suggestion(_IDENT_ONE, _CURRENT)
    record = sh.record_from_report(report)

    assert set(sh.MODEL_FIELDS) == {"gain", "tau1_s", "tau2_s", "delay_s"}
    assert set(sh.MODEL_FIELDS) <= set(record["model"])
    assert record["model"]["gain"] == pytest.approx(1.0)
    assert record["model"]["tau1_s"] == pytest.approx(20.0)
    assert record["model"]["tau2_s"] == 0.0  # FOPDT 降档后二级恒 0
    assert record["model"]["delay_s"] == pytest.approx(5.0)
    # 时间戳与状态：与漂移记录同名字段
    assert isinstance(record["recorded_at"], str) and "T" in record["recorded_at"]
    assert record["status"] == "ok"
    assert record["usable_for_tuning"] is True
    # 建议三档都带参数，且不声明任何下发
    for name in ("快", "中", "慢"):
        block = record["suggestions"][name]
        assert set(block) == set(sh.SUGGEST_FIELDS)
        assert block["kp"] > 0
    assert record["auto_apply"] is False
    assert record["writes_device"] is False
    assert record["window"]["end_ms"] == 180000


def test_append_and_read_roundtrip(tmp_path) -> None:
    path = tmp_path / "hist.jsonl"
    sh.append_report(build_suggestion(_IDENT_ONE, _CURRENT), path=str(path))
    sh.append_report(build_suggestion(_IDENT_TWO, _CURRENT), path=str(path))

    records = sh.read_records(str(path))
    assert [r["model"]["gain"] for r in records] == pytest.approx([1.0, 2.0])
    assert len(sh.read_records(str(path), limit=1)) == 1
    assert sh.read_records(str(tmp_path / "missing.jsonl")) == []


def test_unavailable_report_is_not_recorded(tmp_path) -> None:
    path = tmp_path / "hist.jsonl"
    report = build_suggestion(None, _CURRENT)
    assert report["available"] is False
    assert sh.append_report(report, path=str(path)) == ""
    assert not path.exists(), "不可辨识的尝试不该写历史"


def test_read_tolerates_bad_lines(tmp_path) -> None:
    path = tmp_path / "hist.jsonl"
    sh.append_report(build_suggestion(_IDENT_ONE, _CURRENT), path=str(path))
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("{半条记录\n\n")
    sh.append_report(build_suggestion(_IDENT_TWO, _CURRENT), path=str(path))

    records = sh.read_records(str(path))
    assert len(records) == 2, "坏行跳过，好行照读"
    assert records[-1]["model"]["gain"] == pytest.approx(2.0)


# --------------------------------------------------------------------------- #
# 2. 叠加数据：两次不同模型 → 归一化倍数
# --------------------------------------------------------------------------- #


def _two_records(tmp_path) -> list:
    path = tmp_path / "hist.jsonl"
    sh.append_report(build_suggestion(_IDENT_ONE, _CURRENT), path=str(path))
    sh.append_report(build_suggestion(_IDENT_TWO, _CURRENT), path=str(path))
    return sh.read_records(str(path))


def test_overlay_shows_two_different_models(tmp_path) -> None:
    records = _two_records(tmp_path)
    summary = sh.summarize(records)
    assert summary["available"] is True and summary["count"] == 2
    assert summary["history"][0]["gain"] == pytest.approx(1.0)

    overlay = sh.overlay(records)
    assert overlay["count"] == 2
    assert [p["k"] for p in overlay["points"]] == pytest.approx([1.0, 2.0])
    norm = overlay["normalized"]
    assert norm["k"] == pytest.approx([1.0, 2.0])
    assert norm["tau"] == pytest.approx([1.0, 2.0])
    # IMC：K 翻倍 → 中档建议 Kp 约减半
    mid = norm["kp"]["中"]
    assert mid[0] == pytest.approx(1.0)
    assert 0.35 <= mid[1] <= 0.65, mid
    for level in ("快", "慢"):
        assert norm["kp"][level][0] == pytest.approx(1.0)


def test_overlay_with_single_record_has_no_trend(tmp_path) -> None:
    path = tmp_path / "hist.jsonl"
    sh.append_report(build_suggestion(_IDENT_ONE, _CURRENT), path=str(path))
    overlay = sh.overlay(sh.read_records(str(path)))
    assert overlay["count"] == 1
    assert overlay["normalized"]["k"] == pytest.approx([1.0])


def test_overlay_zero_baseline_is_null_not_one() -> None:
    overlay = sh.overlay([
        {"model": {"gain": 0.0, "tau1_s": 20.0, "delay_s": 5.0}, "suggestions": {}},
        {"model": {"gain": 1.0, "tau1_s": 20.0, "delay_s": 5.0}, "suggestions": {}},
    ])
    assert overlay["normalized"]["k"][0] is None, "基线为 0 时不能补 1.0 假装没变"
    assert overlay["normalized"]["tau"] == pytest.approx([1.0, 1.0])


# --------------------------------------------------------------------------- #
# 3. 接口层（真实 MainWindow / ApiBridge / ApiServer）
# --------------------------------------------------------------------------- #

DT_S = 0.2
STEP_T = 100.0


class FakeWorker:
    def __init__(self) -> None:
        self.connected = True
        self.sent = []

    def send(self, pkt_type, payload=b"") -> None:
        self.sent.append((pkt_type, bytes(payload)))

    def stats_snapshot(self):
        from serialpid.link_stats import LinkSnapshot

        return LinkSnapshot(quality="ok", quality_reason="测试链路", fps=20.0)

    def close(self) -> None:
        pass


def _app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(tmp_path, monkeypatch):
    if not _HAS_QT:  # pragma: no cover
        pytest.skip("PySide6 不可用")
    monkeypatch.setenv("SERIALPID_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("SERIALPID_NO_API", "1")
    monkeypatch.setenv("SERIALPID_MODEL_DRIFT", str(tmp_path / "model_drift.jsonl"))
    monkeypatch.setenv("SERIALPID_SUGGEST_HISTORY", str(tmp_path / "suggest_history.jsonl"))
    app = _app()
    from serialpid.gui.main_window import MainWindow
    from qt_lifecycle import flush_deferred_deletes

    win = MainWindow()
    fake = FakeWorker()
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


def _fill_open_loop_step(win, t_end: float = 240.0, gain: float = 0.5, tau: float = 6.0) -> None:
    """开环阶跃：OUT 20 -> 40 @100 s，K/τ 可变，延迟 1 s。"""
    from serialpid.model import TelemetrySample

    buffer = win._buffer
    buffer.clear()
    t = 0.0
    while t <= t_end + 1e-9:
        out = 20.0 if t < STEP_T else 40.0
        target = 30.0 + gain * (out - 20.0)
        if t < STEP_T + 1.0:
            pv = 30.0
        else:
            pv = target + (30.0 - target) * pow(2.718281828, -(t - STEP_T - 1.0) / tau)
        buffer.append(
            TelemetrySample(t_ms=int(round(t * 1000)), sp=40.0, pv=pv, out=out, err=40.0 - pv)
        )
        t += DT_S


def _history_file(tmp_path) -> str:
    return str(tmp_path / "suggest_history.jsonl")


def test_refresh_appends_once_and_read_endpoints_do_not_write(window, tmp_path) -> None:
    _fill_open_loop_step(window)
    report = window._api.suggest(refresh=True, window_s=240)
    assert report["available"] is True
    assert report.get("history_path") == _history_file(tmp_path)

    window._api.suggest(refresh=True, window_s=240)
    lines = open(_history_file(tmp_path), encoding="utf-8").read().strip().splitlines()
    assert len(lines) == 2, "两次显式生成 → 两条历史"

    # 只读路径（GET 缓存 / 读历史）都不追加
    window._api.suggest(refresh=False)
    summary = window._api.suggest_history()
    summary["overlay"]["points"]
    lines_after = open(_history_file(tmp_path), encoding="utf-8").read().strip().splitlines()
    assert len(lines_after) == 2, "读接口有副作用就等于轮询会改历史"
    assert summary["count"] == 2
    assert summary["overlay"]["normalized"]["k"][1] == pytest.approx(1.0, abs=0.05)
    assert window._fake.sent == [], "建议与历史都不下发"


def _request(port, path, timeout=8.0):
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_api_history_empty_is_200(window) -> None:
    port = window._api.start(0)
    status, body = _request(port, "/api/suggest/history")
    assert status == 200, body
    assert body["available"] is False
    assert body["count"] == 0
    assert body["history"] == []
    assert "生成建议" in body["message"]
    assert body["writes_device"] is False


def test_api_history_after_generate_and_limit_validation(window) -> None:
    _fill_open_loop_step(window)
    window._api.suggest(refresh=True, window_s=240)
    port = window._api.start(0)

    status, body = _request(port, "/api/suggest/history")
    assert status == 200, body
    assert body["available"] is True and body["count"] == 1
    assert body["history"][0]["gain"] == pytest.approx(0.5, rel=0.1)
    assert body["overlay"]["count"] == 1

    status, body = _request(port, "/api/suggest/history?limit=0")
    assert status == 400 and body["error"] == "invalid_limit"
    status, body = _request(port, "/api/suggest/history?limit=abc")
    assert status == 400 and body["error"] == "invalid_limit"

    # 读接口不改历史文件
    from serialpid.config import suggest_history_path

    lines = open(suggest_history_path(), encoding="utf-8").read().strip().splitlines()
    assert len(lines) == 1


def test_api_history_method_and_capability_errors(window) -> None:
    import urllib.error
    import urllib.request

    port = window._api.start(0)
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/suggest/history", data=b"{}", method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            status = resp.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    assert status == 405

    from serialpid.api import WriteOutcome
    from serialpid.api.server import ApiServer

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

    status, body = ApiServer(MinimalRuntime(), port=0).dispatch(
        "GET", "/api/suggest/history", {}, b""
    )
    assert status == 501 and body["error"] == "not_implemented"


# --------------------------------------------------------------------------- #
# 4. 界面层：表格 + 叠加视图
# --------------------------------------------------------------------------- #


def test_panel_history_table_and_drift_dialog(window) -> None:
    _fill_open_loop_step(window)
    window._api.suggest(refresh=True, window_s=240)
    # 第二次用不同对象（K 变成 1.0、τ 变成 12 s），历史里就有两个不同模型
    _fill_open_loop_step(window, gain=1.0, tau=12.0)
    window._api.suggest(refresh=True, window_s=240)

    panel = window._zn
    assert panel._history_provider is not None, "主窗口没有注入历史入口"
    panel._on_history()
    assert panel._history_summary["count"] == 2
    assert "共 2 条建议历史" in panel._suggest_hint.text()

    panel._on_drift_view()
    dialog = panel._drift_dialog
    assert dialog is not None
    table = dialog.table
    assert table.rowCount() == 2, "叠加视图里要有表格（最新在上）"
    assert table.item(0, 0).text().count("-") >= 2  # 时间列
    counts = dialog.curve_point_counts()
    assert counts["model:k"] == 2
    assert counts["kp:中"] == 2
    ys = dialog.curve_y("k")
    assert ys[0] == pytest.approx(1.0)
    assert ys[1] > 1.2, ys  # K 从 0.5 变到 1.0 → 倍数约 2
    assert window._fake.sent == []
    dialog.close()


def test_panel_history_without_records_says_so(window) -> None:
    panel = window._zn
    panel._on_history()
    assert "还没有建议历史" in panel._suggest_hint.text()
    panel._on_drift_view()
    assert panel._drift_dialog is None, "没数据不许开空图"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
