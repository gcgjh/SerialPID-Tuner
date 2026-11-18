# -*- coding: utf-8 -*-
"""卡98 验收：建议比较（B2）——新鲜度、漂移一致性、距离、只读边界。

运行：cd pc && python -m pytest tests/test_suggest_compare.py -q
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from serialpid.suggest_compare import compare, render_text  # noqa: E402
from serialpid.suggest_history import append_record  # noqa: E402

_NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


def _record(at: str, gain: float, tau: float, kp: float, delay: float = 5.0,
            ki: float | None = None) -> dict:
    ki_value = kp / 10.0 if ki is None else ki
    return {
        "recorded_at": at,
        "status": "ok",
        "usable_for_tuning": True,
        "model": {"gain": gain, "tau1_s": tau, "tau2_s": 0.0, "delay_s": delay, "r2": 0.99},
        "suggestions": {
            level: {"kp": kp, "ki": ki_value, "kd": 0.0, "ti": 10.0, "td": 0.0, "lam_s": 20.0}
            for level in ("快", "中", "慢")
        },
        "current": {"kp": 1.2, "ki": 0.05, "kd": 0.0},
    }


def _three() -> list:
    return [
        _record("2026-11-01T10:00:00+0800", 1.0, 20.0, 1.0),
        _record("2026-11-10T10:00:00+0800", 1.5, 30.0, 0.8),
        _record("2026-11-17T10:00:00+0800", 2.0, 40.0, 0.6),
    ]


def _drift(gain0: float, gain1: float, tau0: float = 20.0, tau1: float = 40.0) -> list:
    return [
        {"recorded_at": "2026-11-01T11:00:00+0800", "status": "ok",
         "model": {"gain": gain0, "tau1_s": tau0, "delay_s": 5.0}},
        {"recorded_at": "2026-11-16T11:00:00+0800", "status": "ok",
         "model": {"gain": gain1, "tau1_s": tau1, "delay_s": 5.0}},
    ]


# --------------------------------------------------------------------------- #
# 1. 新鲜度 / 距离 / 空态
# --------------------------------------------------------------------------- #


def test_freshness_weights_and_ranking() -> None:
    report = compare(_three(), _drift(1.0, 2.0), current={"kp": 1.2, "ki": 0.05, "kd": 0.0}, now=_NOW)
    weights = [row["freshness_weight"] for row in report["rows"]]
    assert weights == sorted(weights), "按时间从旧到新，权重必须单调升"
    assert weights[0] < 0.25 and weights[-1] > 0.85
    assert [row["freshness_rank"] for row in report["rows"]] == [3, 2, 1]
    assert report["weights"]["half_life_hours"] == 168.0


def test_distance_is_normalized_across_magnitudes() -> None:
    records = [
        _record("2026-11-01T10:00:00+0800", 1.0, 20.0, 10.0, ki=0.1),
        _record("2026-11-17T10:00:00+0800", 1.0, 20.0, 0.1, ki=0.1),
    ]
    # Kp 量级 10/0.1；Ki 相同；若裸欧氏距离会被 Kp 支配。
    report = compare(records, [], current={"kp": 10.0, "ki": 0.1, "kd": 0.0}, now=_NOW)
    first, second = report["rows"]
    assert first["distance"] == 0.0
    assert second["distance"] is not None and second["distance"] < 0.9
    assert report["nearest"]["index"] == 1
    assert report["latest_distance"] == second["distance"]


def test_empty_and_single_record_are_graceful() -> None:
    empty = compare([], [], current={"kp": 1.0}, now=_NOW)
    assert empty["available"] is False and empty["rows"] == []
    assert empty["recommendation"]["action"] == "no_data"
    assert "还没有建议历史" in empty["message"]
    assert empty["writes_device"] is False and empty["auto_apply"] is False

    one = compare([_three()[0]], _drift(1.0, 2.0), current={"kp": 1.2}, now=_NOW)
    assert one["available"] is True and one["count"] == 1
    assert one["recommendation"]["action"] == "collect_more"
    assert "只有 1 次建议" in one["recommendation"]["text"]


def test_current_falls_back_to_latest_record_snapshot() -> None:
    report = compare(_three(), [], current=None, now=_NOW)
    assert report["current_source"] == "latest_record"
    assert report["current"]["kp"] == 1.2
    assert report["latest_distance"] is not None


def test_latest_with_missing_params_does_not_crash() -> None:
    first = _three()[0]
    latest = _three()[-1]
    latest["suggestions"] = {}
    report = compare([first, latest], [], current={"kp": 1.2, "ki": 0.05, "kd": 0.0}, now=_NOW)
    assert report["nearest"]["index"] == 1
    assert report["latest_distance"] is None
    assert "无法计算" in report["recommendation"]["text"]


# --------------------------------------------------------------------------- #
# 2. 漂移一致性：保守阈值
# --------------------------------------------------------------------------- #


def test_consistent_drift_matches_suggestion() -> None:
    report = compare(_three(), _drift(1.0, 2.0), current={"kp": 1.2, "ki": 0.05, "kd": 0.0}, now=_NOW)
    assert report["consistency"]["status"] == "consistent"
    assert report["consistency"]["detected"] is False
    assert report["consistency"]["drift_pct"] == 100.0
    assert report["rows"][0]["stale_risk"] is False


def test_opposite_drift_is_detected_but_small_drift_is_not() -> None:
    # K 建议 1→2，漂移 1→0.5：方向相反，且两边都超过 10%
    report = compare(_three(), _drift(1.0, 0.5), current={"kp": 1.2, "ki": 0.05, "kd": 0.0}, now=_NOW)
    assert report["consistency"]["status"] == "drift_detected"
    assert report["consistency"]["detected"] is True
    assert report["rows"][0]["stale_risk"] is True
    assert report["rows"][-1]["stale_risk"] is False
    assert "旧建议可能已失配" in report["recommendation"]["text"]

    # 漂移只有 5%：不进入判定，不误报
    stable = compare(_three(), _drift(1.0, 1.05, tau0=20.0, tau1=20.0),
                     current={"kp": 1.2, "ki": 0.05, "kd": 0.0}, now=_NOW)
    assert stable["consistency"]["status"] == "stable"
    assert stable["consistency"]["detected"] is False
    assert stable["consistency"]["mismatches"] == []
    assert stable["rows"][0]["stale_risk"] is False


def test_15_percent_drift_is_still_not_judged() -> None:
    """恰好低于 20% 阈值的漂移不能判失配（保守优先）。"""
    report = compare(_three(), _drift(1.0, 1.15, tau0=20.0, tau1=20.0),
                     current={"kp": 1.2, "ki": 0.05, "kd": 0.0}, now=_NOW)
    assert report["consistency"]["status"] == "stable"
    assert report["consistency"]["mismatches"] == []


def test_no_drift_data_does_not_guess() -> None:
    report = compare(_three(), [], current={"kp": 1.2, "ki": 0.05, "kd": 0.0}, now=_NOW)
    assert report["consistency"]["status"] == "no_drift_data"
    assert report["consistency"]["detected"] is False
    assert "不猜旧建议" in report["consistency"]["note"]
    assert "漂移证据不足" in report["recommendation"]["text"]


# --------------------------------------------------------------------------- #
# 3. 报告文本边界
# --------------------------------------------------------------------------- #


def test_render_text_is_read_only_and_human_readable() -> None:
    report = compare(_three(), _drift(1.0, 2.0), current={"kp": 1.2, "ki": 0.05, "kd": 0.0}, now=_NOW)
    text = render_text(report)
    assert "建议比较报告" in text
    assert "各次建议" in text
    assert "模型演变" in text
    assert "漂移一致性" in text
    assert "建议人工复核" in text
    assert "不自动下发" in text
    assert "应该更新" not in text
    assert "自动采纳" not in text


# --------------------------------------------------------------------------- #
# 4. API / GUI（真实 MainWindow）
# --------------------------------------------------------------------------- #

os.environ.setdefault("SERIALPID_NO_API", "1")


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _request(port, path, timeout=8.0):
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _fixture_window(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("SERIALPID_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("SERIALPID_NO_API", "1")
    monkeypatch.setenv("SERIALPID_MODEL_DRIFT", str(tmp_path / "model_drift.jsonl"))
    monkeypatch.setenv("SERIALPID_SUGGEST_HISTORY", str(tmp_path / "suggest_history.jsonl"))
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
    return win, flush_deferred_deletes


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


def test_api_compare_empty_and_populated(tmp_path, monkeypatch) -> None:
    win, flush = _fixture_window(tmp_path, monkeypatch)
    try:
        port = win._api.start(0)
        status, body = _request(port, "/api/suggest/compare")
        assert status == 200 and body["available"] is False
        assert body["count"] == 0 and body["rows"] == []
        assert body["writes_device"] is False and body["auto_apply"] is False
        assert "生成建议" in body["message"]

        path = os.environ["SERIALPID_SUGGEST_HISTORY"]
        for record in _three():
            append_record(record, path=path)
        status, body = _request(port, "/api/suggest/compare?limit=2")
        assert status == 200, body
        assert body["available"] is True and body["count"] == 2
        assert body["level"] == "中"
        assert body["latest_distance"] is not None
        assert "建议人工复核" in body["recommendation"]["text"]

        status, body = _request(port, "/api/suggest/compare?level=xx")
        assert status == 400 and body["error"] == "invalid_level"
        status, body = _request(port, "/api/suggest/compare?limit=0")
        assert status == 400 and body["error"] == "invalid_limit"
    finally:
        win._api.stop()
        win.close()
        win.deleteLater()
        flush(_app())


def test_api_compare_post_method_and_capability(tmp_path, monkeypatch) -> None:
    import urllib.error
    import urllib.request

    win, flush = _fixture_window(tmp_path, monkeypatch)
    try:
        port = win._api.start(0)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/suggest/compare", data=b"{}", method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                status = resp.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        assert status == 405
    finally:
        win._api.stop()
        win.close()
        win.deleteLater()
        flush(_app())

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
        "GET", "/api/suggest/compare", {}, b""
    )
    assert status == 501 and body["error"] == "not_implemented"


def test_panel_compare_dialog_is_read_only(tmp_path, monkeypatch) -> None:
    win, flush = _fixture_window(tmp_path, monkeypatch)
    try:
        path = os.environ["SERIALPID_SUGGEST_HISTORY"]
        for record in _three():
            append_record(record, path=path)
        panel = win._zn
        assert panel._compare_provider is not None, "主窗口没有注入比较入口"
        caught = []
        panel.applied.connect(lambda kp, ki, kd: caught.append((kp, ki, kd)))

        panel._on_compare()
        assert panel._compare_summary["count"] == 3
        dialog = panel._compare_dialog
        assert dialog is not None
        assert dialog.table.rowCount() == 3, "比较表要列出每次建议（最新在上）"
        assert "建议人工复核" in dialog.conclusion_text
        assert "应该更新" not in dialog.conclusion_text
        counts = dialog.curve_point_counts()
        assert counts["model:k"] == 3
        assert caught == [], "比较视图绝不能下发参数"
        assert win._fake.sent == []
        dialog.close()
    finally:
        win._api.stop()
        win.close()
        win.deleteLater()
        flush(_app())


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
