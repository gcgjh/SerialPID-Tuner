"""卡72：五段整合会话的纯逻辑（不碰串口/不驱动执行器）。

守三条：
* 非真机链路不能出 PASS（第 1 段的 2/3/4/7 步在会话层统一降级）；
* PONG 三态缺 IDLE 必须 FAIL，不能"看到 RUNNING/STEPPING 就算三态齐"；
* 第 3 段辨识不可用时降级到定性模型，且默认不下发。
"""

from __future__ import annotations

import csv
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))

import real_session  # noqa: E402


class _StubLink:
    def __init__(self, batches=None, name="stub://link"):
        self._batches = list(batches or [])
        self._name = name
        self.sent = []
        self.records = []
        self.closed = 0

    def collect(self, seconds, until=None):
        return self._batches.pop(0) if self._batches else []

    def write(self, raw):
        self.sent.append(bytes(raw))

    def close(self):
        self.closed += 1

    def transact(self, raw, expect, timeout=1.5):
        self.write(raw)
        frames = self.collect(timeout)
        return [frame for _, frame in frames if frame.type in expect], frames


def _answers(values):
    queue = list(values)

    def ask(prompt):
        print(prompt, end="")
        return queue.pop(0) if queue else ""

    return ask


def test_overall_status_treats_pass_plus_skip_as_observed():
    rows = [{"status": "PASS"}, {"status": "PASS"}, {"status": "SKIP"}]
    assert real_session.overall_status(rows) == "OBSERVED"


def test_overall_status_keeps_fail_at_top():
    assert real_session.overall_status([{"status": "PASS"}, {"status": "FAIL"}]) == "FAIL"


def test_judge_pong_pass_on_real_three_states():
    trace = [{"name": "RESET", "status": 0, "raw": "0200"},
             {"name": "PING", "status": 1},
             {"name": "STEP", "status": 2},
             {"name": "STOP", "status": 1}]
    verdict = real_session.judge_pong_trace(trace, real_machine=True)

    assert verdict["status"] == "PASS"
    assert "IDLE,RUNNING,STEPPING,RUNNING" in verdict["measured"]
    assert "显式停机" in verdict["diff"]


def test_judge_pong_never_pass_on_simulator():
    trace = [{"name": "RESET", "status": 0}, {"name": "PING", "status": 1},
             {"name": "STEP", "status": 2}]
    verdict = real_session.judge_pong_trace(trace, real_machine=False)

    assert verdict["status"] == "OBSERVED"
    assert "不能当物理 PASS" in verdict["diff"]


def test_judge_pong_fails_when_idle_is_never_observed():
    trace = [{"name": "RESET", "status": 1}, {"name": "PING", "status": 1},
             {"name": "STEP", "status": 2}]
    verdict = real_session.judge_pong_trace(trace, real_machine=True)

    assert verdict["status"] == "FAIL"
    assert "B-01" in verdict["diff"]


def test_judge_pong_records_partial_three_state_as_observed():
    trace = [{"name": "RESET", "status": 0}, {"name": "PING", "status": 1}]
    verdict = real_session.judge_pong_trace(trace, real_machine=True)

    assert verdict["status"] == "OBSERVED"
    assert "三态未齐" in verdict["diff"]


def _write_flat_csv(path, rows=40):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["pc_time_s", "t_ms", "SP", "PV", "OUT", "err"])
        writer.writeheader()
        for index in range(rows):
            writer.writerow({"pc_time_s": index * 0.05, "t_ms": index * 50,
                             "SP": 30.0, "PV": 25.0, "OUT": 30.0, "err": 5.0})


def test_identify_and_advise_degrades_to_qualitative(tmp_path):
    path = tmp_path / "flat.csv"
    _write_flat_csv(str(path), rows=40)

    analysis = real_session.identify_and_advise(str(path))

    assert analysis["degraded"] is True
    assert analysis["model"]["status"] == "low_confidence"
    assert analysis["advice"]["usable_for_tuning"] is False
    assert "仅供参考" in analysis["advice"]["confidence"]


def test_observed_metrics_reports_delta_and_peak():
    rows = [{"SP": 30.0, "PV": 25.0}, {"SP": 30.0, "PV": 25.1},
            {"SP": 35.0, "PV": 27.0}, {"SP": 35.0, "PV": 28.0}]
    metrics = real_session.observed_step_metrics(rows, base_sp=30.0, step=5.0)

    assert metrics["pv_before"] == 25.05
    assert metrics["pv_after"] == 27.5
    assert metrics["pv_peak"] == 28.0
    assert metrics["delta"] == 2.45


def test_build_report_lists_five_historical_cards(tmp_path):
    link = _StubLink(name="tcp://127.0.0.1:19024")
    session = real_session.Session(
        link=link, ask=_answers([]), say=lambda *_: None, out_dir=str(tmp_path),
        real_machine=False,
        session_file=str(tmp_path / "session.json"))
    session.state["segments"] = {
        "1": {"status": "OBSERVED", "rows": [
            {"step": "1 UART 回环", "status": "SKIP", "measured": "未短接", "diff": "无"},
            {"step": "2 心跳 PONG", "status": "OBSERVED", "measured": "fw_ver=0x02", "diff": "非真机"},
        ]},
        "2": {"status": "OBSERVED", "rows": 220, "csv": "card72_step.csv"},
        "3": {"status": "OBSERVED", "rows": 260,
              "analysis": {"model": {"status": "low_confidence"}}},
        "4": {"status": "OBSERVED", "trace": [{"status": 0}, {"status": 1}, {"status": 2}]},
    }
    text = session.build_report()

    assert "卡34/48/59" in text
    assert "卡66" in text
    assert "卡68" in text
    assert "卡69 / B-01" in text
    assert "aada70a" in text
    assert "非真机链路" in text
    assert "不能当物理 PASS" in text


def test_parse_gains_accepts_three_numbers_and_rejects_junk():
    assert real_session._parse_gains("2 0.5 0.1") == (2.0, 0.5, 0.1)
    assert real_session._parse_gains("2,0.5,0.1") == (2.0, 0.5, 0.1)
    assert real_session._parse_gains("2 0.5") is None
    assert real_session._parse_gains("a b c") is None


def test_session_state_roundtrip(tmp_path):
    path = tmp_path / "session.json"
    link = _StubLink()
    session = real_session.Session(
        link=link, ask=_answers([]), say=lambda *_: None, out_dir=str(tmp_path),
        real_machine=False, session_file=str(path))
    session.state["segments"]["2"] = {"status": "PASS", "csv": "x.csv"}
    session._save()

    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["segments"]["2"]["status"] == "PASS"
