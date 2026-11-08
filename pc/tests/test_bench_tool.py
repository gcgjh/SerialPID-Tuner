"""卡64：轻量性能基线哨兵的单元测试。

不跑完整 20k 点渲染 / 100 次 HTTP 的重活——那由 ``tools/bench.py`` 自己跑。
这里只钉住三件事：

* 四个指标名和 JSON/基线 schema 不能悄悄改；
* ``--compare`` 的比例、绝对上限与辨识精度三条报警路径；
* 入口参数与"基线缺失立即失败"的退出码。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BENCH_PATH = ROOT / "tools" / "bench.py"


def _load_bench():
    spec = importlib.util.spec_from_file_location("serialpid_bench_tool", BENCH_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


bench = _load_bench()


def _result(render: float = 0.66, comm: float = 7.2, ident: float = 73.3,
            api: float = 1.0, *, status: str = "ok", gain: float = 0.17,
            r2: float | None = 0.9999) -> dict:
    return {
        "schema": bench.SCHEMA,
        "generated_at": "2026-11-08T00:00:00+00:00",
        "environment": {"platform": "test", "python": "3.13"},
        "metrics": {
            "render_frame_ms": {"unit": "ms", "value": render, "points": 20000},
            "comm_frame_us": {"unit": "us/frame", "value": comm, "frames": 1000},
            "ident_ms": {
                "unit": "ms", "value": ident, "points": 492,
                "status": status, "gain_error_pct": gain, "r2": r2,
            },
            "api_p95_ms": {"unit": "ms", "value": api, "requests": 100},
        },
    }


def _baseline() -> dict:
    return bench.build_baseline(_result())


def test_four_core_metric_names_are_frozen():
    assert bench.METRIC_NAMES == (
        "render_frame_ms",
        "comm_frame_us",
        "ident_ms",
        "api_p95_ms",
    )
    assert set(bench.DEFAULT_LIMITS) == set(bench.METRIC_NAMES)


def test_baseline_schema_and_environment_are_recorded():
    baseline = _baseline()
    assert baseline["schema"] == bench.BASELINE_SCHEMA
    assert baseline["environment"]["python"]
    assert baseline["environment"]["platform"]
    assert set(baseline["metrics"]) == set(bench.METRIC_NAMES)
    assert baseline["checks"]["ident_status"] == "ok"


def test_compare_passes_on_small_variance():
    verdict = bench.compare(_result(render=0.70, comm=8.0, ident=80.0, api=1.1), _baseline())
    assert verdict["ok"] is True
    assert verdict["failures"] == []


def test_compare_flags_render_above_original_3ms_budget():
    """render 的比例阈值是 3x，但原设计预算是 3ms；超过 3ms 必须报。"""
    verdict = bench.compare(_result(render=3.2), _baseline())
    assert verdict["ok"] is False
    assert any("render_frame_ms" in item for item in verdict["failures"])


def test_compare_flags_relative_regression_for_comm():
    verdict = bench.compare(_result(comm=7.2 * 1.6), _baseline())
    assert verdict["ok"] is False
    assert any("comm_frame_us" in item for item in verdict["failures"])


def test_injected_render_slowdown_trips_alarm(monkeypatch):
    """人为给每帧加 10 ms 开销：哨兵必须越过 3 ms 原设计预算并报红。

    直接"关掉抽稀"在本机不一定变慢——pyqtgraph 的 ``setData`` 由 C++ 承担，
    20k 点全量喂进去反而比 Python 抽稀更快。所以这里用确定性的注入慢化
    验证报警链路，而不是把机器相关的抽稀开销当成判据。
    """
    import time

    from serialpid.gui.plot_panel import PlotPanel

    original = PlotPanel.render_now

    def slow_render(self):
        original(self)
        time.sleep(0.010)

    monkeypatch.setattr(PlotPanel, "render_now", slow_render)
    measured = bench._measure_render(repeat=5)
    assert measured["points"] == 20000
    assert measured["value"] > bench.DEFAULT_LIMITS["render_frame_ms"]["abs"], measured
    verdict = bench.compare(_result(render=float(measured["value"])), _baseline())
    assert verdict["ok"] is False
    assert any("render_frame_ms" in item for item in verdict["failures"])


def test_compare_flags_ident_accuracy_degradation():
    verdict = bench.compare(_result(gain=3.0, r2=0.95), _baseline())
    assert verdict["ok"] is False
    assert any("增益误差" in item for item in verdict["failures"])
    assert any("R²" in item for item in verdict["failures"])


def test_compare_flags_ident_not_ok():
    verdict = bench.compare(_result(status="low_confidence"), _baseline())
    assert verdict["ok"] is False
    assert any("status=low_confidence" in item for item in verdict["failures"])


def test_compare_reports_missing_metric_as_failure():
    current = _result()
    del current["metrics"]["api_p95_ms"]
    verdict = bench.compare(current, _baseline())
    assert verdict["ok"] is False
    assert any("api_p95_ms" in item for item in verdict["failures"])


def test_missing_baseline_fails_fast_without_measuring(tmp_path):
    missing = tmp_path / "no-such-baseline.json"
    proc = subprocess.run(
        [sys.executable, str(BENCH_PATH), "--compare", "--baseline", str(missing)],
        cwd=ROOT, capture_output=True, text=True, timeout=10,
    )
    assert proc.returncode == 2
    assert "找不到基线文件" in proc.stderr
    assert proc.stdout == ""


def test_help_lists_the_three_entry_modes():
    proc = subprocess.run(
        [sys.executable, str(BENCH_PATH), "--help"],
        cwd=ROOT, capture_output=True, text=True, timeout=10,
    )
    assert proc.returncode == 0
    assert "--save-baseline" in proc.stdout
    assert "--compare" in proc.stdout
    assert "--out" in proc.stdout


def test_baseline_file_is_valid_json():
    path = ROOT / "tools" / "bench-baseline.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema"] == bench.BASELINE_SCHEMA
    assert set(data["metrics"]) == set(bench.METRIC_NAMES)
    for name in bench.METRIC_NAMES:
        assert data["metrics"][name]["value"] > 0
