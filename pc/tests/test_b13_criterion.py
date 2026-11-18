"""B-13 四段判据与饱和探针的回归用例。

钉住三件事：四段均值不因分段实现漂移；正常收敛不误报；执行器饱和/积分限幅
能被抓到。探针走 SimEngine 同一套 PID/对象逻辑，不另造仿真。
"""

from __future__ import annotations

import csv
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))

import b13_analyze  # noqa: E402
import b13_saturation_probe  # noqa: E402


def _rows(errs, outs, integral=None):
    rows = []
    if integral is not None and not isinstance(integral, (list, tuple)):
        integral = [integral] * len(errs)
    for index, (err, out) in enumerate(zip(errs, outs)):
        row = {"t_s": float(index), "sp": 25.0, "pv": 25.0 - err, "out": out,
               "err": err}
        if integral is not None:
            row["integral"] = integral[index]
        rows.append(row)
    return rows


def test_segment_stats_four_equal_parts():
    rows = _rows([1.0] * 10 + [0.5] * 10 + [0.2] * 10 + [0.1] * 10,
                 [10.0] * 10 + [20.0] * 10 + [30.0] * 10 + [40.0] * 10)
    segs = b13_analyze.segment_stats(rows)
    assert len(segs) == 4
    assert [s["n"] for s in segs] == [10, 10, 10, 10]
    assert [s["mean_abs_err"] for s in segs] == [1.0, 0.5, 0.2, 0.1]
    assert [s["out_first"] for s in segs] == [10.0, 20.0, 30.0, 40.0]
    assert [s["out_last"] for s in segs] == [10.0, 20.0, 30.0, 40.0]


def test_normal_convergence_is_clear():
    segs = b13_analyze.segment_stats(_rows(
        [1.0, 0.5, 0.2, 0.1], [10.0, 20.0, 30.0, 40.0]))
    verdict = b13_analyze.evaluate(segs)
    assert verdict["verdict"] == "clear"
    assert verdict["actuator_saturation"] is False
    assert verdict["integral_clamp"] is False


def test_literal_out_at_top_fires():
    segs = b13_analyze.segment_stats(_rows(
        [50.0] * 4, [100.0] * 4))
    verdict = b13_analyze.evaluate(segs)
    assert verdict["verdict"] == "actuator_saturation"
    assert verdict["last_half_top_fraction"] == 1.0


def test_integral_clamp_below_top_fires():
    segs = b13_analyze.segment_stats(_rows(
        [36.0] * 4, [98.0] * 4, integral=[50.0] * 4))
    verdict = b13_analyze.evaluate(segs)
    assert verdict["verdict"] == "integral_clamp"
    assert verdict["integral_clamp"] is True
    assert verdict["actuator_saturation"] is False


def test_reader_skips_disconnected_rows(tmp_path):
    path = tmp_path / "sidecar.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["t_s", "connected", "sp", "pv", "out", "err", "integral"])
        writer.writerow([0.0, 1, 25, 20, 10, 5, 12])
        writer.writerow([10.0, 0, 25, 20, 10, 5, 12])
        writer.writerow([20.0, 1, 25, 24, 8, 1, 20])
    rows, counts = b13_analyze.read_samples(str(path))
    assert counts == {"total": 3, "used": 2, "skipped": 0, "disconnected": 1}
    assert rows[-1]["err"] == 1.0


def test_saturation_probe_reaches_top_without_private_model():
    rows = b13_saturation_probe.run_scenario(5000, ticks=200, ki=0.5)
    assert len(rows) == 200
    assert rows[-1]["out"] == 100.0
    assert rows[-1]["err"] > 1000
