# -*- coding: utf-8 -*-
"""card38 长稳压测脚本（tools/soak_test.py）的纯逻辑回归。

只测不依赖 Qt 的部分：CSV 记录、斜率拟合、三态判定、报告文本、时长解析。
真正的挂机跑是 ``python tools/soak_test.py --minutes ...``，不在日常回归里跑。

运行：cd pc && python -m pytest tests/test_soak_tool.py -q
"""

from __future__ import annotations

import csv
import importlib.util
import os
import sys
from pathlib import Path

import pytest

_TOOLS = Path(__file__).resolve().parents[2] / "tools"
_spec = importlib.util.spec_from_file_location("soak_test", _TOOLS / "soak_test.py")
soak = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(soak)


def _rows(duration_s: float, *, step_s: float = 60.0, rss_fn=None, handles=300.0,
          threads=20.0, render=5.0, render_fn=None, events=()):
    rows = []
    t = 0.0
    index = 0
    while t <= duration_s + 1e-9:
        row = {
            "t_s": t,
            "event": "",
            "rss_mb": (rss_fn(t) if rss_fn else 100.0),
            "handles": handles,
            "threads": threads,
            "render_ms": (render_fn(t) if render_fn else render),
            "rtt_ms": 10.0,
            "fps": 20.0,
            "rx_frames": 20 * int(t),
            "tx_frames": 0,
            "bad_frames": 0,
            "trace_frames": min(2000, 20 * int(t)),
            "plot_points": min(20000, 20 * int(t)),
            "log_rows": 5,
            "connected": 1,
            "errors": 0,
        }
        if index < len(events):
            row["event"] = events[index]
        rows.append(row)
        t += step_s
        index += 1
    return rows


# ---------------------------------------------------------------- CSV


def test_recorder_writes_fixed_header_and_formats(tmp_path):
    path = tmp_path / "soak.csv"
    rec = soak.Recorder(str(path))
    rec.write({"t_s": 10.0, "rss_mb": 101.2345, "handles": 300, "event": "start"})
    rec.write({"t_s": 20.0, "rss_mb": 102.0, "handles": None})
    rec.close()

    with open(path, encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        assert tuple(reader.fieldnames) == soak.COLUMNS
        rows = list(reader)
    assert len(rows) == 2
    assert rows[0]["event"] == "start"
    assert rows[0]["rss_mb"] == "101.234"      # 三位小数，便于画曲线
    assert rows[0]["handles"] == "300"
    assert rows[1]["handles"] == ""            # 缺列留空，不写 "None"


def test_recorder_creates_parent_directory(tmp_path):
    path = tmp_path / "nested" / "dir" / "soak.csv"
    rec = soak.Recorder(str(path))
    rec.close()
    assert path.exists()


# ---------------------------------------------------------------- 斜率


def test_slope_is_zero_for_flat_memory():
    rows = _rows(4 * 3600)
    assert abs(soak.rss_slope_mb_per_hour(rows)) < 0.5


def test_slope_reports_linear_growth_per_hour():
    rows = _rows(4 * 3600, rss_fn=lambda t: 100.0 + 8.0 * (t / 3600.0))  # +8 MB/h
    slope = soak.rss_slope_mb_per_hour(rows)
    assert slope == pytest.approx(8.0, abs=0.5)


def test_slope_skips_startup_samples():
    """前两条样本是解释器 / Qt 的一次性分配，不能算成每小时增长。"""
    rows = _rows(3600, rss_fn=lambda t: 100.0)
    rows[0]["rss_mb"] = 60.0
    rows[1]["rss_mb"] = 80.0
    assert abs(soak.rss_slope_mb_per_hour(rows)) < 0.5


# ---------------------------------------------------------------- 判定


def test_flat_four_hour_run_is_all_stable():
    summary = soak.summarize(_rows(4 * 3600), {"mode": "soak"})
    assert summary["rss"]["verdict"] == "平稳"
    assert summary["handles"]["verdict"] == "平稳"
    assert summary["threads"]["verdict"] == "平稳"
    assert "未爬升" in summary["render_ms"]["verdict"]
    assert summary["verdict"].startswith("全部指标平稳")


def test_growing_memory_is_flagged_with_python_pool_caveat():
    rows = _rows(4 * 3600, rss_fn=lambda t: 100.0 + 12.0 * (t / 3600.0))
    summary = soak.summarize(rows, {"mode": "soak"})
    assert "单调增长" in summary["rss"]["verdict"]
    assert "tracemalloc" in summary["rss"]["verdict"]   # 先别下结论，要给对照方法
    assert "内存" in summary["verdict"]


def test_render_time_climb_is_flagged():
    rows = _rows(4 * 3600, render_fn=lambda t: 5.0 if t < 2 * 3600 else 12.0)
    summary = soak.summarize(rows, {})
    assert "爬升" in summary["render_ms"]["verdict"]
    assert "渲染耗时" in summary["verdict"]


def test_handle_and_thread_drift_are_reported():
    rows = _rows(4 * 3600)
    for index, row in enumerate(rows):
        if index > len(rows) // 2:
            row["handles"] = 308
            row["threads"] = 24
    summary = soak.summarize(rows, {})
    assert "句柄" in summary["handles"]["verdict"]
    assert "线程" in summary["threads"]["verdict"]
    assert "句柄" in summary["verdict"] and "线程" in summary["verdict"]


def test_short_run_is_validation_only():
    """前 10 分钟队列还在填充，判泄漏必然误报——短跑一律不给稳定性结论。"""
    summary = soak.summarize(_rows(120, step_s=10), {})
    assert summary["short_run"] is True
    assert summary["verdict"].startswith("短跑校验")
    assert "不做稳定性判定" in summary["rss"]["verdict"]


def test_warmup_window_is_excluded_from_verdict():
    """启动头 60 s 线程池 / 缓存建立期不能算进判定（实测基线线程 38→27 就在这段）。"""
    rows = _rows(4 * 3600)
    for row in rows[:6]:                     # 前 6 条（0…300 s）制造"启动漂移"
        row["threads"] = 38
        row["handles"] = 330
    summary = soak.summarize(rows, {"warmup_s": 360})
    assert summary["threads"]["start"] == 20  # 判定窗口从 360 s 起算
    assert summary["handles"]["verdict"] == "平稳"


def test_error_counter_shows_up_in_verdict():
    rows = _rows(4 * 3600)
    rows[-1]["errors"] = 2
    summary = soak.summarize(rows, {})
    assert "异常" in summary["verdict"]


def test_event_counts_are_summarized():
    events = ["start", "param", "param", "step-start", "param", "end"]
    summary = soak.summarize(_rows(300, step_s=60, events=events), {})
    assert summary["events"]["param"] == 3
    assert summary["events"]["step-start"] == 1


# ---------------------------------------------------------------- 报告


def test_summary_markdown_contains_numbers_and_limits():
    rows = _rows(4 * 3600)
    meta = {
        "mode": "soak",
        "started_at": "2026-11-07 20:00:00",
        "duration_s": 4 * 3600,
        "sample_every": 10,
        "csv": "docs/soak/soak-4h.csv",
        "load": "内置模拟器",
        "platform": "Windows-11",
        "python": "3.13.3",
        "qt": "6.x",
    }
    text = soak.format_summary_md(meta, soak.summarize(rows, meta))
    assert "长稳压测报告" in text
    assert "工作集内存" in text
    assert "口径与限制" in text
    assert "tracemalloc" in text
    assert "docs/soak/soak-4h.csv" in text


# ---------------------------------------------------------------- CLI


def test_duration_parsing_prefers_hours_then_minutes(monkeypatch=None):
    parser = soak._build_parser()
    assert soak._duration_s(parser.parse_args(["--hours", "8"])) == pytest.approx(28800)
    assert soak._duration_s(parser.parse_args(["--minutes", "240"])) == pytest.approx(14400)
    assert soak._duration_s(parser.parse_args(["--seconds", "70"])) == pytest.approx(70)
    assert soak._duration_s(parser.parse_args([])) == pytest.approx(3600)  # 默认 1 h


def test_hours_and_minutes_are_mutually_exclusive():
    parser = soak._build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--hours", "4", "--minutes", "30"])


def test_preset_30min_fills_card103_profile():
    parser = soak._build_parser()
    args = parser.parse_args(["--preset", "30min"])
    assert soak._apply_preset(args, ["--preset", "30min"]) == "30min"
    assert soak._duration_s(args) == pytest.approx(1800.0)
    assert args.param_every == pytest.approx(10.0)
    assert args.step_every == pytest.approx(20.0)
    assert args.reconnect_every == pytest.approx(25.0)
    assert args.api is True
    assert args.api_poll_every == pytest.approx(5.0)
    assert args.api_write_every == pytest.approx(60.0)
    assert args.ident_every == pytest.approx(600.0)
    assert args.sample_every == pytest.approx(10.0)
    assert soak._mode(args) == "soak-30min"


def test_preset_30min_explicit_flags_still_win():
    parser = soak._build_parser()
    args = parser.parse_args(["--preset", "30min", "--minutes", "6", "--param-every", "99"])
    soak._apply_preset(args, ["--preset", "30min", "--minutes", "6", "--param-every", "99"])
    assert soak._duration_s(args) == pytest.approx(360.0), "显式 --minutes 覆盖档位时长"
    assert args.param_every == pytest.approx(99.0)
    assert args.step_every == pytest.approx(20.0), "没显式传的才用档位默认"


def test_preset_30min_hours_wins_over_preset_minutes():
    parser = soak._build_parser()
    args = parser.parse_args(["--preset", "30min", "--hours", "2"])
    soak._apply_preset(args, ["--preset", "30min", "--hours", "2"])
    assert soak._duration_s(args) == pytest.approx(7200.0)


def test_without_preset_legacy_defaults_unchanged():
    parser = soak._build_parser()
    args = parser.parse_args([])
    assert soak._apply_preset(args, []) == ""
    assert soak._duration_s(args) == pytest.approx(3600.0)  # 默认 1 h 保持
    assert args.param_every == pytest.approx(60.0)
    assert args.step_every == pytest.approx(900.0)
    assert args.reconnect_every == pytest.approx(3600.0)
    assert args.api is False
    assert soak._mode(args) == "soak"


def test_preset_invalid_value_is_rejected():
    parser = soak._build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--preset", "2h"])


def test_default_paths_live_under_docs_soak():
    parser = soak._build_parser()
    args = parser.parse_args(["--minutes", "5"])
    csv_path, summary, errors = soak._default_paths(args, "soak")
    assert csv_path.endswith(".csv")
    assert os.sep + "docs" + os.sep + "soak" in csv_path
    assert summary.endswith(".md")
    assert errors.endswith(".errors.log")


def test_awake_flags_are_noop_off_windows(monkeypatch):
    monkeypatch.setattr(soak.sys, "platform", "linux")
    assert soak.keep_awake() is False
    soak.allow_sleep()  # 不抛异常即可


# ---------------------------------------------------------------- API / 辨识（卡73）


def _api_events(*rows):
    return [
        {"t_s": index * 5.0, "kind": kind, "code": code, "ms": ms, "ok": ok, "detail": detail}
        for index, (kind, code, ms, ok, detail) in enumerate(rows)
    ]


def test_api_latency_and_failures_are_summarized():
    rows = _api_events(
        ("status", 200, 3.0, True, ""),
        ("status", 200, 4.0, True, ""),
        ("telemetry", 200, 9.0, True, ""),
        ("telemetry", 200, 250.0, True, ""),
        ("pid", 200, 120.0, True, ""),
        ("pid", 504, 2100.0, False, "等 ACK 超时"),
    )
    summary = soak.summarize_api(rows)
    assert summary["kinds"]["status"]["calls"] == 2
    assert summary["kinds"]["pid"]["fails"] == 1
    assert summary["kinds"]["pid"]["codes"] == [200, 504]
    assert summary["read_p95_ms"] == pytest.approx(250.0, abs=1e-6)   # 读的 P95 只看读接口
    # 失败的调用同样是延迟样本（超时就是最慢的那次），P50 才是"正常有多快"
    assert summary["kinds"]["pid"]["p50"] == pytest.approx(120.0, abs=1e-6)
    assert summary["write_p95_ms"] == pytest.approx(2100.0, abs=1e-6)   # 写单列一条线
    assert "写参数" in summary["verdict"]


def test_identify_status_mix_and_success_rate():
    rows = _api_events(
        ("identify", 200, 900.0, True, "ok|llm=禁用"),
        ("identify", 200, 1100.0, True, "low_confidence|llm=禁用"),
        ("identify", 200, 1500.0, True, "ok|llm=禁用"),
    )
    summary = soak.summarize_api(rows)
    ident = summary["ident"]
    assert ident["runs"] == 3 and ident["ok"] == 3
    assert ident["statuses"] == {"low_confidence": 1, "ok": 2}
    assert ident["p95_ms"] == pytest.approx(1500.0, abs=1e-6)
    assert summary["verdict"] == "全部稳定"


def test_low_identify_success_rate_is_flagged():
    rows = _api_events(
        ("identify", 200, 500.0, True, "ok"),
        ("identify", 0, 900.0, False, "CollectorError|遥测为空"),
    )
    summary = soak.summarize_api(rows)
    assert summary["ident"]["ok_rate"] == pytest.approx(0.5)
    assert "辨识成功率" in summary["verdict"]


def test_api_problems_show_up_in_overall_verdict():
    summary = soak.summarize(_rows(4 * 3600), {})
    summary["api"] = soak.summarize_api(
        _api_events(("status", 200, 400.0, True, ""))
    )
    assert "API / 辨识" in soak._overall_verdict(summary)


def test_not_connected_writes_are_not_counted_as_api_defects():
    body = '{"ok": false, "error": "not_connected", "message": "上位机未连接设备"}'
    rows = _api_events(
        ("pid", 200, 50.0, True, ""),
        ("pid", 409, 8.0, False, body),
    )
    summary = soak.summarize_api(rows)
    assert summary["kinds"]["pid"]["fails"] == 1
    assert summary["kinds"]["pid"]["not_connected"] == 1
    assert summary["verdict"] == "全部稳定"   # 链路状态不算 API 缺陷


def test_poller_skips_actions_in_teardown_window(tmp_path):
    # 卡73 首跑在 t=7202.9 s 留下一条假"辨识失败"：最后一轮辨识在 app.quit 之后
    # 才连 API，窗口已在拆。修法是最后 60 s 不再起新动作。
    poller = soak.ApiPoller("http://127.0.0.1:8399", "", str(tmp_path / "e.api.csv"),
                            poll_every=5.0, ident_every=600.0, deadline_s=7200.0)
    try:
        assert poller.past_deadline(7130.0) is False   # 还早：正常跑
        assert poller.past_deadline(7200.5) is True    # 过点：不再起动作
        assert poller.counters()["api_calls"] == 0
    finally:
        poller.stop()
        poller._fh.close()


def test_poller_without_deadline_never_blocks(tmp_path):
    poller = soak.ApiPoller("http://127.0.0.1:8399", "", str(tmp_path / "e.api.csv"))
    try:
        assert poller.past_deadline(10_000.0) is False
    finally:
        poller.stop()
        poller._fh.close()



    path = tmp_path / "soak-config.json"
    path.write_text('{"param_limits": {"kp": {"max": 500}}, "ui": {"window_width": 900}}',
                    encoding="utf-8")
    soak.write_api_config(str(path), 8399, "soak-token")
    import json
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["http_api"] == {"enabled": True, "port": 8399, "token": "soak-token"}
    assert payload["param_limits"]["kp"]["max"] == 500   # 别人的配置不能被清掉
    assert payload["ui"]["window_width"] == 900


def test_api_flags_default_off_and_have_intervals():
    parser = soak._build_parser()
    args = parser.parse_args(["--minutes", "5"])
    assert args.api is False
    assert args.api_poll_every == pytest.approx(5.0)
    assert args.api_write_every == pytest.approx(60.0)
    assert args.ident_every == pytest.approx(600.0)
    assert args.api_token                       # 非空：默认就走 X-Token 路径


# ---------------------------------------------------------------- 断点续跑（卡93）


def _segment_rows(start_s: float, end_s: float, segment: int, rss_mb: float,
                  step_s: float = 60.0):
    rows = _rows(end_s - start_s, step_s=step_s, rss_fn=lambda _t: rss_mb)
    if rows and rows[-1]["t_s"] < end_s - start_s - 1e-9:
        tail = dict(rows[-1])
        tail["t_s"] = round(end_s - start_s, 1)
        rows.append(tail)
    for row in rows:
        row["t_s"] = round(start_s + row["t_s"], 1)
        row["segment"] = segment
    return rows


def test_checkpoint_atomic_write_leaves_no_temp_file(tmp_path):
    path = tmp_path / "run.soak-state.json"
    state = soak.new_checkpoint("soak", 7200.0)
    soak.begin_segment(state, 1, 0.0, "docs/soak/run.csv")
    soak.update_segment_from_row(state, {"t_s": 10.0, "rss_mb": 100.0, "errors": 0})
    soak.save_checkpoint(str(path), state)
    loaded = soak.load_checkpoint(str(path))
    assert loaded["total_s"] == pytest.approx(10.0)
    assert loaded["segments"][0]["end_reason"] == "running"
    assert not list(tmp_path.glob("*.tmp.*"))


def test_recorder_append_keeps_previous_rows_and_header(tmp_path):
    path = tmp_path / "run.csv"
    rec = soak.Recorder(str(path))
    rec.write({"t_s": 0.0, "segment": 1, "rss_mb": 100.0})
    rec.write({"t_s": 10.0, "segment": 1, "rss_mb": 100.1})
    rec.close()

    rec2 = soak.Recorder(str(path), append=True)
    assert len(rec2.rows) == 2
    rec2.write({"t_s": 20.0, "segment": 2, "rss_mb": 500.0})
    rec2.close()
    with open(path, encoding="utf-8", newline="") as fh:
        data = list(csv.DictReader(fh))
    assert len(data) == 3
    assert data[-1]["segment"] == "2"
    assert tuple(data[0].keys()) == soak.COLUMNS


def test_resume_marks_unfinished_segment_interrupted_and_never_shortens_target(tmp_path):
    path = tmp_path / "run.soak-state.json"
    state = soak.new_checkpoint("soak", 7200.0)
    soak.begin_segment(state, 1, 0.0, "docs/soak/run.csv")
    soak.update_segment_from_row(state, {"t_s": 5544.0, "rss_mb": 100.0})
    soak.save_checkpoint(str(path), state)

    resumed, total = soak.prepare_resume(str(path), "soak", 3600.0)
    assert total == pytest.approx(5544.0)
    assert resumed["target_s"] == pytest.approx(7200.0)    # 不允许被默认 1h 缩短
    assert resumed["segments"][0]["end_reason"] == "interrupted"
    assert "未收到 end" in resumed["segments"][0]["end_note"]


def test_resume_reconciles_last_csv_row_when_state_write_was_cut(tmp_path):
    state = soak.new_checkpoint("soak", 7200.0)
    soak.begin_segment(state, 1, 0.0, "docs/soak/run.csv")
    soak.update_segment_from_row(state, {"t_s": 10.0, "rss_mb": 100.0})
    soak.reconcile_last_segment(state, [{"t_s": 10.0, "segment": 1},
                                        {"t_s": 20.0, "segment": 1}])
    assert state["total_s"] == pytest.approx(20.0)
    assert state["segments"][0]["last_t_s"] == pytest.approx(20.0)


def test_two_restarts_accumulate_to_two_hours_and_judge_each_segment(tmp_path):
    state_path = tmp_path / "run.soak-state.json"
    state = soak.new_checkpoint("soak", 7200.0)
    rows = []
    splits = [(0.0, 5544.0), (5544.0, 6444.0), (6444.0, 7200.0)]
    for index, (start, end) in enumerate(splits, start=1):
        soak.begin_segment(state, index, start, "docs/soak/run.csv")
        for row in _segment_rows(start, end, index, 100.0 + index * 200.0):
            rows.append(row)
            soak.update_segment_from_row(state, row)   # 每次采样即落盘
        soak.save_checkpoint(str(state_path), state)
        if index < len(splits):
            # 模拟被关机：不写 end，下次启动 prepare_resume 收口
            state, total = soak.prepare_resume(str(state_path), "soak", 7200.0)
            assert total == pytest.approx(end)
        else:
            soak.finish_segment(state, "target")
            soak.save_checkpoint(str(state_path), state)

    loaded = soak.load_checkpoint(str(state_path))
    assert loaded["total_s"] == pytest.approx(7200.0)
    assert [s["end_reason"] for s in loaded["segments"]] == [
        "interrupted", "interrupted", "target"
    ]
    summary = soak.summarize_segmented(
        rows, {"mode": "soak", "sample_every": 60.0, "target_s": 7200.0},
        loaded, segment_warmup_s=60.0,
    )
    assert summary["target_met"] is True
    assert summary["total_s"] == pytest.approx(7200.0)
    # 三段基线分别 300/500/700 MB；若跨段混算，斜率会爆掉。每段独立必须都平稳。
    assert [s["summary"]["rss"]["verdict"] for s in summary["segments"]] == [
        "平稳", "平稳", "平稳"
    ]
    assert summary["segments"][0]["summary"]["rss"]["slope_mb_per_hour"] == pytest.approx(0.0)
    assert summary["verdict"].startswith("分段累计达标")


def test_segmented_report_explicitly_says_not_continuous_two_hours(tmp_path):
    state = soak.new_checkpoint("soak", 7200.0)
    rows = _segment_rows(0.0, 7200.0, 1, 100.0)
    soak.begin_segment(state, 1, 0.0, "docs/soak/run.csv")
    for row in rows:
        soak.update_segment_from_row(state, row)
    soak.finish_segment(state, "target")
    summary = soak.summarize_segmented(rows, {"mode": "soak"}, state, segment_warmup_s=0.0)
    text = soak.format_segmented_summary_md(
        {"mode": "soak", "checkpoint": "docs/soak/run.soak-state.json",
         "segment_warmup_s": 0.0}, summary
    )
    assert "分段累计" in text
    assert "不是连续 2 h" in text
    assert "段 1" in text
    assert "连续第 2 小时" in text


def test_segment_warmup_cli_defaults_to_sixty_seconds():
    parser = soak._build_parser()
    args = parser.parse_args(["--minutes", "5"])
    assert args.segment_warmup_s == pytest.approx(60.0)


def test_segmented_analyze_reads_state_and_reports_not_continuous(tmp_path):
    _spec2 = importlib.util.spec_from_file_location("soak_analyze", _TOOLS / "soak_analyze.py")
    analyze = importlib.util.module_from_spec(_spec2)
    _spec2.loader.exec_module(analyze)

    csv_path = tmp_path / "run.csv"
    state_path = tmp_path / "run.soak-state.json"
    rec = soak.Recorder(str(csv_path))
    state = soak.new_checkpoint("soak", 7200.0)
    for index, (start, end) in enumerate([(0.0, 3600.0), (3600.0, 7200.0)], start=1):
        soak.begin_segment(state, index, start, str(csv_path))
        for row in _segment_rows(start, end, index, 100.0 + index * 100.0):
            rec.write(row)
            soak.update_segment_from_row(state, row)
        soak.finish_segment(state, "target")
    soak.save_checkpoint(str(state_path), state)
    rec.close()

    out = tmp_path / "recheck.md"
    assert analyze.main(["--csv", str(csv_path), "--state", str(state_path),
                         "--out", str(out), "--mode", "soak"]) == 0
    text = out.read_text(encoding="utf-8")
    assert "分段累计" in text
    assert "不是连续 2 h" in text
    assert "段 2" in text
