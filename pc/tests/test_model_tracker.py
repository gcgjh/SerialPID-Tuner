# -*- coding: utf-8 -*-
"""card52：定时模型辨识器与漂移报告的契约测试。

测试用假引擎（不依赖 card51 是否已落地）验证：
- 窗口截取、激励判定、字段改名不改数值；
- JSONL 追加与容错读取、报告降级/LLM 成功两条分支；
- 图表四面板与 CSV 导出；
- 全程只读（只 GET，没有下发函数）。
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

TOOLS_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "tools")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import model_tracker as mt  # noqa: E402


def _samples(n=240, sp0=20.0, sp1=30.0, gain=2.0, dt_ms=50):
    rows = []
    for i in range(n):
        sp = sp0 if i < n // 3 else sp1
        pv = sp0 + (sp1 - sp0) * min(1.0, i / (n / 2))
        out = 50.0 + (i % 7) * 0.1
        rows.append(
            {
                "t_ms": i * dt_ms,
                "sp": sp,
                "pv": pv,
                "out": out,
                "err": sp - pv,
            }
        )
    return rows


def fake_engine(t, out, pv, sample_period_s=None, model="auto"):
    assert len(t) == len(out) == len(pv)
    return {
        "family": "FOPDT",
        "gain": 2.0,
        "tau1_s": 12.5,
        "delay_s": 1.2,
        "r2": 0.987,
        "rmse": 0.31,
        "identifiable": True,
        "reason": "",
    }


class FakeCollector:
    def __init__(self, samples, rate_hz=20.0, pid=None, truncated=False):
        self._samples = samples
        self.rate_hz = rate_hz
        self.pid = pid or {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 30.0, "source": "ack"}
        self.truncated = truncated

    def status(self):
        return {"connected": True, "rate_hz": self.rate_hz, "params": self.pid}

    def samples(self, limit):
        return self._samples[-limit:]


@pytest.fixture
def temp_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SERIALPID_MODEL_DRIFT", str(tmp_path / "drift.jsonl"))
    return tmp_path


# ---- 纯函数 ----------------------------------------------------------------


def test_select_window_uses_tail_and_rate():
    rows = _samples(300, dt_ms=50)
    window = mt.select_window(rows, window_min=1.0, rate_hz=20.0)
    assert len(window) == len(rows)   # 1 分钟需要 1200 点，只有 300 就全用
    assert window[-1] == rows[-1]
    window = mt.select_window(rows, window_min=0.1, rate_hz=20.0)
    assert len(window) == 120


def test_stimulus_constant_sp_is_flagged():
    rows = _samples(120)
    for row in rows:
        row["sp"] = 25.0
    verdict = mt.assess_stimulus(rows, min_samples=60)
    assert verdict["ok"] is False
    assert verdict["sp_span"] == 0.0
    stepped = mt.assess_stimulus(_samples(120), min_samples=60)
    assert stepped["ok"] is True


def test_normalize_result_only_renames_aliases():
    raw = {"K": 3.25, "tau": 8.0, "L": 0.7, "R2": 0.95, "model_type": "FOPDT"}
    normalized = mt.normalize_result(raw)
    assert normalized["model"]["gain"] == 3.25
    assert normalized["model"]["tau1_s"] == 8.0
    assert normalized["model"]["delay_s"] == 0.7
    assert normalized["model"]["r2"] == 0.95
    assert normalized["status"] == "ok"


def test_normalize_result_not_identifiable():
    normalized = mt.normalize_result(
        {"family": "none", "identifiable": False, "reason": "激励不足"}
    )
    assert normalized["status"] == "not_identifiable"
    assert normalized["reason"] == "激励不足"


def test_identify_rejects_non_finite_values():
    rows = _samples(10)
    rows[0]["pv"] = float("nan")
    with pytest.raises(mt.EngineError):
        mt.identify(fake_engine, rows)


# ---- 记录与报告 ------------------------------------------------------------


def test_identify_window_keeps_engine_numbers_and_flags_stimulus():
    rows = _samples(240)
    record = mt.identify_window(
        rows,
        engine=fake_engine,
        engine_name="fake:engine",
        window_min=3.0,
        rate_hz=20.0,
        min_samples=60,
        model_kind="auto",
        pid={"kp": 3.2},
        source_meta={"source": "api", "truncated": False},
    )
    assert record["model"]["gain"] == 2.0
    assert record["model"]["tau1_s"] == 12.5
    assert record["model"]["r2"] == 0.987
    assert record["status"] == "ok"
    assert record["data"]["stimulus_ok"] is True


def test_read_records_skips_bad_lines_and_keeps_tail_order(temp_env):
    path = temp_env / "drift.jsonl"
    path.write_text(
        '{"recorded_at": "t1"}\n'
        "not json\n"
        '{"recorded_at": "t2"}\n'
        '{"recorded_at": "t3"',   # 写了一半的末行
        encoding="utf-8",
    )
    records = mt.read_records(str(path), limit=1)
    assert [item["recorded_at"] for item in records] == ["t2"]
    assert len(mt.read_records(str(path))) == 2


def test_run_once_writes_record_and_numeric_report(temp_env):
    config = mt.load_config(None)
    config["llm"]["enabled"] = False
    result = mt.run_once(
        config,
        engine=fake_engine,
        engine_name="fake:engine",
        collector=FakeCollector(_samples(240)),
        overrides={"report_dir": str(temp_env / "reports"), "window_min": 3.0},
    )
    records = mt.read_records(str(temp_env / "drift.jsonl"))
    assert len(records) == 1
    assert records[0]["model"]["gain"] == 2.0
    assert os.path.isfile(result["report_path"])
    text = open(result["report_path"], encoding="utf-8").read()
    assert "纯数值报告" in text
    assert "全程只读" in text
    assert "AI 生成" not in text  # 降级时不冒充 AI 报告
    assert result["chart_paths"] and os.path.isfile(result["chart_paths"][1])


def test_run_once_llm_success_marks_ai_generated(temp_env):
    config = mt.load_config(None)
    result = mt.run_once(
        config,
        engine=fake_engine,
        engine_name="fake:engine",
        collector=FakeCollector(_samples(240)),
        overrides={"report_dir": str(temp_env / "reports"), "window_min": 3.0},
        llm=lambda _cfg, _prompt: ("漂移约 0%，建议维持。", ""),
    )
    text = open(result["report_path"], encoding="utf-8").read()
    assert "AI 生成，仅供参考" in text
    assert "漂移约 0%" in text
    assert result["llm_used"] is True


def test_run_once_two_records_show_deltas(temp_env):
    config = mt.load_config(None)
    config["llm"]["enabled"] = False
    for gain in (2.0, 2.4):
        def engine(t, out, pv, sample_period_s=None, model="auto", gain=gain):
            return {"family": "FOPDT", "gain": gain, "tau1_s": 10.0, "delay_s": 1.0}

        mt.run_once(
            config,
            engine=engine,
            engine_name="fake:engine",
            collector=FakeCollector(_samples(240)),
            overrides={"report_dir": str(temp_env / "reports"), "window_min": 3.0},
        )
    records = mt.read_records(str(temp_env / "drift.jsonl"))
    assert len(records) == 2
    deltas = mt.drift_deltas(records)
    assert deltas["gain"]["relative"] == pytest.approx(0.2)


def test_export_csv_contains_engine_values(temp_env):
    config = mt.load_config(None)
    config["llm"]["enabled"] = False
    mt.run_once(
        config,
        engine=fake_engine,
        engine_name="fake:engine",
        collector=FakeCollector(_samples(240)),
        overrides={"report_dir": str(temp_env / "reports")},
    )
    path = temp_env / "drift.csv"
    assert mt._export_csv(mt.read_records(str(temp_env / "drift.jsonl")), str(path)) == 0
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][:2] == ["recorded_at", "status"]
    assert float(rows[1][3]) == 2.0


# ---- 图表 ------------------------------------------------------------------


def test_chart_has_four_panels_and_handles_missing_tau2(temp_env):
    records = [
        {"recorded_at": "2026-11-08T01:00:00+0800", "status": "ok",
         "model": {"family": "FOPDT", "gain": 2.0, "tau1_s": 10.0, "delay_s": 1.0}},
        {"recorded_at": "2026-11-08T01:10:00+0800", "status": "ok",
         "model": {"family": "FOPDT", "gain": 2.2, "tau1_s": 11.0, "delay_s": 1.2}},
    ]
    svg = mt.render_drift_svg(records)
    for label in ("对象增益 K", "时间常数 τ1", "时间常数 τ2", "纯延迟 L"):
        assert label in svg
    assert "polyline" in svg
    assert "<svg" in svg and "</svg>" in svg
    html_text = mt.render_drift_html(records, svg)
    assert "对象模型漂移" in html_text
    assert "2.2" in html_text


# ---- LLM 接入 --------------------------------------------------------------


class _LLMHandler(BaseHTTPRequestHandler):
    reply = {"choices": [{"message": {"content": "测试报告正文"}}]}
    seen: dict = {}

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        _LLMHandler.seen["path"] = self.path
        _LLMHandler.seen["auth"] = self.headers.get("Authorization")
        _LLMHandler.seen["body"] = self.rfile.read(length)
        data = json.dumps(_LLMHandler.reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def test_call_llm_openai_compatible():
    server = HTTPServer(("127.0.0.1", 0), _LLMHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        config = mt.load_config(None)
        config["llm"].update(
            {
                "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                "model": "local-model",
                "api_key": "secret-key",
            }
        )
        text, reason = mt.call_llm(config, "请分析")
        assert text == "测试报告正文"
        assert reason == ""
        assert _LLMHandler.seen["path"] == "/v1/chat/completions"
        assert _LLMHandler.seen["auth"] == "Bearer secret-key"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_call_llm_unreachable_returns_reason():
    config = mt.load_config(None)
    config["llm"].update({"base_url": "http://127.0.0.1:1/v1", "model": "m"})
    text, reason = mt.call_llm(config, "x")
    assert text is None
    assert "LLM 调用失败" in reason


# ---- CLI 接线 --------------------------------------------------------------


def test_cli_once_uses_engine_and_writes_outputs(temp_env, monkeypatch, capsys):
    monkeypatch.setattr(mt, "load_engine", lambda spec: fake_engine)
    config_path = temp_env / "tracker.json"
    config_path.write_text(
        json.dumps(
            {
                "tracker": {
                    "window_min": 3,
                    "report_dir": str(temp_env / "reports"),
                    "drift_path": str(temp_env / "drift.jsonl"),
                    "chart": False,
                },
                "llm": {"enabled": False},
            }
        ),
        encoding="utf-8",
    )
    collector = FakeCollector(_samples(240))
    monkeypatch.setattr(mt, "ApiCollector", lambda *a, **k: collector)
    code = mt.main(["--once", "--config", str(config_path), "--no-llm"])
    assert code == 0
    out = capsys.readouterr().out
    assert "已记录" in out and "报告" in out
    assert os.path.isfile(temp_env / "drift.jsonl")
    report = list((temp_env / "reports").glob("model-report-*.md"))[0]
    assert "纯数值报告" in report.read_text(encoding="utf-8")


def test_real_ident_engine_roundtrip_keeps_engine_numbers():
    """卡51 落地后：把同一窗口喂给真引擎，记录里的数值必须就是引擎输出。"""
    ident = pytest.importorskip("serialpid.ident")
    rows = []
    for i in range(1201):
        t = i * 0.05
        out = 0.0 if t < 5.0 else 1.0
        pv = 0.0 if t < 6.0 else 2.0 * (1.0 - math.exp(-(t - 6.0) / 8.0))
        rows.append({"t_ms": i * 50, "sp": 30.0, "pv": pv, "out": out, "err": 30.0 - pv})
    result = mt.identify(ident.identify, rows, model_kind="fopdt")
    assert result["status"] == "ok"
    engine_raw = ident.identify(
        ident.series_from_arrays([r["t_ms"] / 1000.0 for r in rows],
                                 [r["out"] for r in rows],
                                 [r["pv"] for r in rows],
                                 [r["sp"] for r in rows])
    )
    assert result["model"]["gain"] == pytest.approx(engine_raw.params["gain"], abs=1e-9)
    assert result["model"]["tau1_s"] == pytest.approx(engine_raw.params["tau1_s"], abs=1e-9)
    assert result["model"]["delay_s"] == pytest.approx(engine_raw.params["delay_s"], abs=1e-9)
    assert result["model"]["gain"] == pytest.approx(2.0, abs=0.1)
    assert result["model"]["tau1_s"] == pytest.approx(8.0, abs=0.5)


# ---- 只读边界 --------------------------------------------------------------


def test_tracker_module_has_no_write_calls():
    source = open(os.path.join(TOOLS_DIR, "model_tracker.py"), encoding="utf-8").read()
    for forbidden in ('method="POST"', "pack_pid_set", "pack_sp_set", "/api/pid", "/api/sp"):
        # 只允许 LLM 的 POST；API 写端点与协议打包函数一个都不许出现
        assert forbidden not in source.replace('request = urllib.request.Request(url, data=body, method="POST")', "")
    assert "read_only" in source
