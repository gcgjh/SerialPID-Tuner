"""轻量性能基线哨兵（卡64）。

只测四个会在日常合入里悄悄退化的点：

1. 曲线 ``render_now``：内置模拟器满载 20000 点的一次重绘；
2. 通信帧处理：``SimEngine.feed`` 注入 1000 帧的每帧耗时；
3. 系统辨识：标准仿真数据集的辨识耗时与精度；
4. HTTP API：``/api/status`` 连续 100 次请求的 P95。

设计口径见 ``docs/BENCH.md``：本地用 ``--compare`` 对基线报警，CI 只记录趋势。
内存不在这里测——那是 ``tools/soak_test.py`` 的职责。

用法::

    python tools/bench.py                    # 输出当前 JSON
    python tools/bench.py --save-baseline    # 更新 tools/bench-baseline.json
    python tools/bench.py --compare          # 超阈值退出码 1（可挂 CI）
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.request import urlopen

# Qt 必须在 import PySide6 之前指定平台；离屏插件不依赖真实窗口。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
PC_DIR = ROOT / "pc"
sys.path.insert(0, str(PC_DIR))

import numpy as np  # noqa: E402

from serialpid.protocol import PacketType, encode, pack_pid_set  # noqa: E402
from serialpid.sim.engine import SimEngine  # noqa: E402
from serialpid.sim.plant import Plant, PlantParams  # noqa: E402
from serialpid.ident import identify, series_from_arrays  # noqa: E402
from serialpid.api.server import ApiServer  # noqa: E402
from serialpid.model import TelemetrySample  # noqa: E402

SCHEMA = "serialpid-bench/1"
BASELINE_SCHEMA = "serialpid-bench-baseline/1"
DEFAULT_BASELINE = Path(__file__).resolve().parent / "bench-baseline.json"

#: 四个核心指标。名称是稳定的机器契约，文档与基线文件都按它引用。
METRIC_NAMES = (
    "render_frame_ms",
    "comm_frame_us",
    "ident_ms",
    "api_p95_ms",
)

#: 跨机器只看比例；render 另有原设计预算 3 ms 的绝对上限。
DEFAULT_LIMITS: Dict[str, Dict[str, float]] = {
    "render_frame_ms": {"rel": 3.0, "abs": 3.0},
    "comm_frame_us": {"rel": 1.5},
    "ident_ms": {"rel": 1.5},
    "api_p95_ms": {"rel": 1.5},
}

#: 辨识精度不是"越快越好"的指标，必须单独判；这两个是设计下限/上限。
IDENT_GAIN_ERROR_MAX_PCT = 2.0
IDENT_R2_MIN = 0.98
RENDER_POINTS = 20000
COMM_FRAMES = 1000
API_REQUESTS = 100
API_WARMUP = 5


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _median(values: Sequence[float]) -> float:
    return float(statistics.median(values))


def _env() -> Dict[str, Any]:
    """基线必须带环境标注；跨机器只比比例，不拿绝对值互相定罪。"""
    return {
        "platform": platform.platform(),
        "machine": platform.node(),
        "python": platform.python_version(),
        "processor": platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", ""),
        "cpu_count": os.cpu_count(),
        "qt_platform": os.environ.get("QT_QPA_PLATFORM", ""),
    }


def _timed_call(fn: Any, repeat: int) -> List[float]:
    samples: List[float] = []
    for _ in range(repeat):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000.0)
    return samples


# ---------------------------------------------------------------------------
# 1. 曲线重绘
# ---------------------------------------------------------------------------


def _measure_render(repeat: int = 15) -> Dict[str, Any]:
    from PySide6.QtWidgets import QApplication

    from serialpid.gui.plot_panel import PlotPanel

    app = QApplication.instance() or QApplication([])
    panel = PlotPanel(window_seconds=None, max_points=RENDER_POINTS)
    panel.resize(1280, 720)

    for i in range(RENDER_POINTS):
        t_ms = i * 50
        panel.append(
            TelemetrySample(
                t_ms=t_ms,
                sp=30.0,
                pv=30.0 + 2.0 * np.sin(i / 40.0),
                out=50.0 + 5.0 * np.cos(i / 70.0),
                err=0.0,
            )
        )

    # 首帧会走 "空图 → 有数据" 的状态切换，不计入稳态渲染。
    panel.render_now()
    panel.render_now()
    samples = _timed_call(panel.render_now, repeat)
    points = panel.point_count

    panel.deleteLater()
    app.processEvents()
    return {
        "unit": "ms",
        "value": round(_median(samples), 4),
        "samples": [round(v, 4) for v in samples],
        "points": points,
    }


# ---------------------------------------------------------------------------
# 2. 通信帧处理
# ---------------------------------------------------------------------------


def _measure_comm(frames: int = COMM_FRAMES, repeat: int = 5) -> Dict[str, Any]:
    frame = encode(PacketType.PID_SET, pack_pid_set(2.0, 0.5, 0.1, 30.0))
    per_frame_us: List[float] = []
    for _ in range(repeat):
        engine = SimEngine(manual=True)
        engine.start()
        start = time.perf_counter()
        for _ in range(frames):
            engine.feed(frame)
        elapsed = time.perf_counter() - start
        engine.stop()
        per_frame_us.append(elapsed / frames * 1_000_000.0)
    return {
        "unit": "us/frame",
        "value": round(_median(per_frame_us), 3),
        "samples": [round(v, 3) for v in per_frame_us],
        "frames": frames,
    }


# ---------------------------------------------------------------------------
# 3. 系统辨识（耗时 + 精度）
# ---------------------------------------------------------------------------


def _ident_dataset() -> Any:
    """与卡51 自验证同源的确定性数据集：快速小惯性、无噪声、OUT 阶跃。"""
    dt = 0.05
    params = PlantParams(
        gain=1.0,
        tau1_s=0.3,
        tau2_s=0.8,
        delay_steps=0,
        noise_std=0.0,
        quantum=0.0,
    )
    plant = Plant(params, dt_s=dt)
    settle_s = 6.0 * (params.tau1_s + params.tau2_s) + 2.0
    post_s = 10.0 * (params.tau1_s + params.tau2_s) + 5.0
    n = int((settle_s + post_s) / dt)
    ts: List[float] = []
    us: List[float] = []
    pvs: List[float] = []
    sps: List[float] = []
    for k in range(n):
        t = k * dt
        u = 50.0 if t >= settle_s else 20.0
        pv = plant.step(u)
        ts.append(t)
        us.append(u)
        pvs.append(pv)
        sps.append(30.0)
    return series_from_arrays(np.asarray(ts), np.asarray(us),
                              np.asarray(pvs), np.asarray(sps))


def _measure_ident(repeat: int = 3) -> Dict[str, Any]:
    series = _ident_dataset()
    times: List[float] = []
    result = None
    for _ in range(repeat):
        start = time.perf_counter()
        result = identify(series, smooth=5, model="auto")
        times.append((time.perf_counter() - start) * 1000.0)

    assert result is not None
    gain_error = None
    if result.params is not None:
        gain_error = abs(float(result.params["gain"]) - 1.0) / 1.0 * 100.0
    return {
        "unit": "ms",
        "value": round(_median(times), 4),
        "samples": [round(v, 4) for v in times],
        "status": result.status,
        "r2": None if result.r2 is None else round(float(result.r2), 6),
        "gain_error_pct": None if gain_error is None else round(gain_error, 4),
        "points": len(series.t_s),
    }


# ---------------------------------------------------------------------------
# 4. HTTP API
# ---------------------------------------------------------------------------


class _BenchRuntime:
    """只实现 ``/api/status`` 需要的最小运行时，不碰串口 / Qt。"""

    param_limits: Dict[str, Dict[str, float]] = {}

    def status(self) -> Dict[str, Any]:
        return {"ok": True, "connected": False, "source": "bench"}

    def telemetry(self, limit: int) -> List[Dict[str, Any]]:
        return []

    def telemetry_csv(self) -> bytes:
        return b""

    def frames(self, limit: int) -> List[Dict[str, Any]]:
        return []


def _measure_api(requests: int = API_REQUESTS, repeat: int = 3) -> Dict[str, Any]:
    server = ApiServer(_BenchRuntime(), port=0)
    port = server.start()
    url = f"http://127.0.0.1:{port}/api/status"
    try:
        for _ in range(API_WARMUP):
            with urlopen(url, timeout=2.0) as resp:
                resp.read()
        p95s: List[float] = []
        all_times: List[float] = []
        for _ in range(repeat):
            times: List[float] = []
            for _ in range(requests):
                start = time.perf_counter()
                with urlopen(url, timeout=2.0) as resp:
                    resp.read()
                times.append((time.perf_counter() - start) * 1000.0)
            all_times.extend(times)
            p95s.append(float(np.percentile(times, 95)))
    finally:
        server.stop()
    return {
        "unit": "ms",
        "value": round(_median(p95s), 4),
        "samples": [round(v, 4) for v in p95s],
        "p95_ms": round(_median(p95s), 4),
        "requests": requests,
    }


# ---------------------------------------------------------------------------
# 汇总 / 基线 / 比较
# ---------------------------------------------------------------------------


def collect() -> Dict[str, Any]:
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": _env(),
        "iteration": {
            "render": 15,
            "comm": 5,
            "ident": 3,
            "api": 3,
        },
        "metrics": {
            "render_frame_ms": _measure_render(),
            "comm_frame_us": _measure_comm(),
            "ident_ms": _measure_ident(),
            "api_p95_ms": _measure_api(),
        },
    }


def build_baseline(result: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "schema": BASELINE_SCHEMA,
        "generated_at": result["generated_at"],
        "environment": result["environment"],
        "limits": DEFAULT_LIMITS,
        "metrics": {
            name: {
                "unit": result["metrics"][name]["unit"],
                "value": result["metrics"][name]["value"],
            }
            for name in METRIC_NAMES
        },
        "checks": {
            "ident_status": result["metrics"]["ident_ms"]["status"],
            "ident_gain_error_pct": result["metrics"]["ident_ms"]["gain_error_pct"],
            "ident_r2": result["metrics"]["ident_ms"]["r2"],
        },
    }


def compare(result: Dict[str, Any], baseline: Dict[str, Any]) -> Dict[str, Any]:
    """把当前测量与基线逐项比较，返回可直接 JSON 化的结论。

    规则：
    * 四个耗时指标按 ``limits[key].rel`` 的比例判；render 另有 ``abs`` 3 ms
      原设计预算，二者取较宽的那个作为允许上限（基线 1 ms 时不会因为
      1.5 倍就报，真正退化到 3 ms 才报）。
    * 辨识精度与速度分开：status 必须是 ``ok``，增益误差 ≤2%，R² ≥0.98。
    """
    comparisons: List[Dict[str, Any]] = []
    failures: List[str] = []
    limits = baseline.get("limits") or DEFAULT_LIMITS
    base_metrics = baseline.get("metrics") or {}

    for name in METRIC_NAMES:
        current = result["metrics"].get(name)
        base = base_metrics.get(name)
        if current is None or base is None:
            failures.append(f"{name}: 基线或当前测量缺失")
            continue
        cur = float(current["value"])
        base_value = float(base["value"])
        rule = limits.get(name, {})
        rel = float(rule.get("rel", 1.5))
        abs_limit = rule.get("abs")
        allowed = base_value * rel
        if abs_limit is not None:
            allowed = max(allowed, float(abs_limit))
        ratio = cur / base_value if base_value > 0 else float("inf")
        passed = cur <= allowed
        comparisons.append({
            "metric": name,
            "unit": current["unit"],
            "current": cur,
            "baseline": base_value,
            "ratio": round(ratio, 3),
            "allowed": round(allowed, 4),
            "passed": passed,
        })
        if not passed:
            failures.append(
                f"{name}: {cur:.4g}{current['unit']} > 允许 {allowed:.4g}"
                f"（基线 {base_value:.4g}，{ratio:.2f}x）"
            )

    ident = result["metrics"].get("ident_ms") or {}
    if ident.get("status") != "ok":
        failures.append(f"ident: status={ident.get('status')}，应为 ok")
    gain = ident.get("gain_error_pct")
    if gain is not None and float(gain) > IDENT_GAIN_ERROR_MAX_PCT:
        failures.append(
            f"ident: 增益误差 {gain:.2f}% > {IDENT_GAIN_ERROR_MAX_PCT:.1f}%"
        )
    r2 = ident.get("r2")
    if r2 is not None and float(r2) < IDENT_R2_MIN:
        failures.append(f"ident: R²={r2:.4f} < {IDENT_R2_MIN:.2f}")

    return {
        "ok": not failures,
        "baseline": baseline.get("generated_at"),
        "comparisons": comparisons,
        "failures": failures,
    }


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")


def _load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _print_summary(result: Dict[str, Any]) -> None:
    metrics = result["metrics"]
    print("性能基线哨兵：", file=sys.stderr)
    print(f"  render_frame_ms  {metrics['render_frame_ms']['value']:.3f} ms"
          f"（{RENDER_POINTS} 点）", file=sys.stderr)
    print(f"  comm_frame_us    {metrics['comm_frame_us']['value']:.2f} us/帧"
          f"（{COMM_FRAMES} 帧）", file=sys.stderr)
    print(f"  ident_ms         {metrics['ident_ms']['value']:.2f} ms"
          f"（{metrics['ident_ms']['points']} 点，R²={metrics['ident_ms']['r2']}）",
          file=sys.stderr)
    print(f"  api_p95_ms       {metrics['api_p95_ms']['value']:.3f} ms"
          f"（{API_REQUESTS} 次/轮）", file=sys.stderr)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="SerialPID 轻量性能基线哨兵")
    parser.add_argument("--save-baseline", action="store_true",
                        help="把本次结果写入基线文件（更新基线必须单独提交）")
    parser.add_argument("--compare", action="store_true",
                        help="与基线比较；超阈值退出码 1")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE,
                        help="基线文件路径（默认 tools/bench-baseline.json）")
    parser.add_argument("--out", type=Path, default=None,
                        help="把本次 JSON 另存到指定路径")
    args = parser.parse_args(argv)

    # 先读基线：缺失时立即失败，不白跑 20k 点渲染与 100 次 HTTP。
    baseline = None
    if args.compare:
        if not args.baseline.exists():
            print(f"[ERR] 找不到基线文件：{args.baseline}", file=sys.stderr)
            return 2
        try:
            baseline = _load_json(args.baseline)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[ERR] 基线文件不可读：{exc}", file=sys.stderr)
            return 2

    result = collect()
    _print_summary(result)

    payload = result
    if args.compare and baseline is not None:
        verdict = compare(result, baseline)
        payload = dict(result)
        payload["comparison"] = verdict
        print(f"[{'PASS' if verdict['ok'] else 'FAIL'}] 基线比较", file=sys.stderr)
        for item in verdict["failures"]:
            print(f"  - {item}", file=sys.stderr)

    print(json.dumps(payload, ensure_ascii=False, indent=2))

    if args.out is not None:
        _write_json(args.out, payload)
        print(f"[OK] 已写出 {args.out}", file=sys.stderr)

    if args.save_baseline:
        baseline = build_baseline(result)
        _write_json(args.baseline, baseline)
        print(f"[OK] 基线已更新：{args.baseline}", file=sys.stderr)

    if args.compare and baseline is not None and not payload.get("comparison", {}).get("ok", True):
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
