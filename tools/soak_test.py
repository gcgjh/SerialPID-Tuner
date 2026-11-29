"""card38 小时级长稳压测：最接近真实使用的挂机负载 + 固定间隔资源采样。

为什么另写一个脚本
    已有的 ``tools/pressure_test.py`` 是"数据量 / 重连次数"的加速压测（几分钟
    跑完等效工作量）。真实使用形态是**按时挂机**：调温控一挂一夜，期间反复
    调参、跑阶跃、偶尔掉线。本脚本用内置模拟器闭环 + 真实事件循环跑真实秒数，
    每 10 s 采一次进程与界面指标，边跑边写 CSV——崩了也留得下数据。

负载（全部走真实界面路径，不是直接调内部函数）
    * 内置模拟器 20 Hz 遥测（``_transport`` 选「内置模拟器」后点连接）
    * 每 ``--param-every`` 秒下发一次参数（PID_SET / SP_SET 交替，模拟调参节奏）
    * 每 ``--step-every`` 秒触发一次阶跃并自动停止
    * 每 ``--reconnect-every`` 秒断开再重连一次
    * 帧日志环形缓冲与曲线队列全程跑满（240 帧 ≈ 12 s / 20000 点 ≈ 17 min 后满载）

指标列（CSV）
    t_s / event / rss_mb / traced_mb / handles / threads / render_ms / rtt_ms /
    fps / rx_frames / tx_frames / bad_frames / trace_frames / plot_points /
    buffer_points / log_rows / connected / errors

用法（仓库根目录、项目 venv 解释器）
    python tools/soak_test.py --minutes 5                    # 冒烟：确认各项机制都触发
    python tools/soak_test.py --preset 30min                 # 卡103：30 分钟日常长稳档（标准档）
    python tools/soak_test.py --hours 4  --out docs/soak/soak-4h.csv
    python tools/soak_test.py --hours 8  --out docs/soak/soak-8h.csv --summary docs/soak/soak-8h.md
    python tools/soak_test.py --minutes 60 --baseline         # 空跑基线：量脚本自身开销
    python tools/soak_test.py --minutes 1 --show              # 真有窗口（默认离屏）

设计约束（对应任务卡第四节）
    * 采样 10 s 一次（``--sample-every``），高频采样本身就是扰动；
    * 采样点写进 ``--errors-log`` 之外一律不抛：任何回调异常都记数并落盘，绝不让
      异常把长跑打断（也绝不吞掉——报告里要能看到）；
    * 配置写到输出目录旁的临时文件，不污染用户 ``%APPDATA%`` 里的真实配置；
    * Windows 默认 ``SetThreadExecutionState`` 阻止睡眠，结束时恢复。
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import platform
import statistics
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "pc"))

CB = 1024.0 * 1024.0

#: CSV 列顺序固定：报告脚本 / Excel 都按列名读，不依赖位置
COLUMNS = (
    "t_s",
    "event",
    "rss_mb",
    "traced_mb",
    "handles",
    "threads",
    "render_ms",
    "rtt_ms",
    "fps",
    "rx_frames",
    "tx_frames",
    "bad_frames",
    "trace_frames",
    "plot_points",
    "buffer_points",
    "log_rows",
    "connected",
    "errors",
    # 卡73：API 轮询与定时辨识的累计计数（由独立线程更新，采样时读快照）
    "api_calls",
    "api_fails",
    "ident_runs",
    "ident_ok",
    # 卡93：分段编号（断点续跑时每段一个号；旧 CSV 没有此列时按单段处理）
    "segment",
)

#: 断点状态文件名后缀（与 CSV 同基名）
CHECKPOINT_SUFFIX = ".soak-state.json"
STATE_VERSION = 1
#: 分段续跑时每段自己的冷启动预热窗口（秒）；段内判定跳过，跨段不混
DEFAULT_SEGMENT_WARMUP_S = 60.0

#: API 事件表（独立文件、独立写者）：一行一次调用
API_EVENT_COLUMNS = ("t_s", "kind", "code", "ms", "ok", "detail")

#: 判稳阈值（报告里逐项写明，避免"看起来平稳"这种含糊结论）
RSS_SLOPE_WARN_MB_PER_HOUR = 5.0
RSS_TOTAL_WARN_MB = 20.0
HANDLE_DRIFT_WARN = 5
THREAD_DRIFT_WARN = 2
RENDER_DRIFT_WARN = 1.2   # 后半段均值 / 前半段均值
MIN_ROWS_FOR_VERDICT = 4
#: 短于这个时长只算"跑通校验"，不判稳定性：绘图队列要 ~17 min 才满载，
#: 前几分钟的 RSS 上涨主要是队列填充，拿来判泄漏必然误报。
MIN_DURATION_FOR_VERDICT_S = 600.0

#: 卡73 新增的两项判据。读接口走回环、只读内存快照，150 ms 已是很宽的线；
#: 写接口要等设备 ACK（固件超时 1 s 量级），单列一条 2500 ms 的线，混在一起
#: 会把"等 ACK 的正常长尾"误判成"API 变慢"。
API_READ_P95_WARN_MS = 150.0
API_WRITE_P95_WARN_MS = 2500.0
IDENT_P95_WARN_MS = 5000.0
IDENT_OK_RATE_WARN = 0.9


# ---------------------------------------------------------------- CSV 记录


class Recorder:
    """边跑边写的 CSV 记录器：每行立即 flush，进程被杀也留得下已有数据。

    ``append=True`` 用于断点续跑：读回已有行，接着原文件追加，不重复表头。
    """

    def __init__(self, path: str, columns: tuple = COLUMNS, append: bool = False) -> None:
        self.path = path
        self.columns = tuple(columns)
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        self.rows: List[Dict[str, Any]] = []
        existing = append and os.path.exists(path) and os.path.getsize(path) > 0
        if existing:
            self.rows = _read_csv_rows(path)
            self._fh = open(path, "a", encoding="utf-8", newline="")
            # 被杀时最后一行可能只写了一半；先补换行，避免续跑首行粘在半行后。
            try:
                with open(path, "rb") as probe:
                    probe.seek(-1, os.SEEK_END) if os.path.getsize(path) else None
                    last = probe.read(1)
                if last and last != b"\n":
                    self._fh.write("\n")
            except OSError:
                pass
            self._writer = csv.DictWriter(
                self._fh, fieldnames=list(self.columns), extrasaction="ignore"
            )
        else:
            self._fh = open(path, "w", encoding="utf-8", newline="")
            self._writer = csv.DictWriter(
                self._fh, fieldnames=list(self.columns), extrasaction="ignore"
            )
            self._writer.writeheader()
        self._fh.flush()

    def write(self, row: Dict[str, Any]) -> None:
        self._writer.writerow({key: _cell(row.get(key)) for key in self.columns})
        self._fh.flush()
        self.rows.append(dict(row))

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:  # pragma: no cover - 关闭失败无处可报
            pass


def _read_csv_rows(path: str) -> List[Dict[str, Any]]:
    """读回已有采样 CSV；丢到最后一行半截时不让它污染续跑。"""
    rows: List[Dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if row.get("t_s") in (None, ""):
                    continue
                rows.append(dict(row))
    except (OSError, csv.Error):
        return []
    return rows


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.3f}"
    return value


# ---------------------------------------------------------------- 断点状态（卡93）

#: 每次采样后写进状态文件的指标（“累计值”只保存最后快照，完整序列仍在 CSV）
STATE_METRIC_KEYS = (
    "rss_mb", "traced_mb", "handles", "threads", "render_ms", "rtt_ms", "fps",
    "rx_frames", "tx_frames", "bad_frames", "trace_frames", "plot_points",
    "buffer_points", "log_rows", "connected", "errors",
    "api_calls", "api_fails", "ident_runs", "ident_ok",
)


def checkpoint_path_for(csv_path: str) -> str:
    """状态文件与 CSV 同基名：改 ``--out`` 就是另一轮，不会误续。"""
    return os.path.splitext(os.path.abspath(csv_path))[0] + CHECKPOINT_SUFFIX


def _now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def new_checkpoint(mode: str, target_s: float) -> Dict[str, Any]:
    now = _now_text()
    return {
        "version": STATE_VERSION,
        "mode": str(mode),
        "target_s": round(float(target_s), 1),
        "created_at": now,
        "updated_at": now,
        "total_s": 0.0,
        "segments": [],
        "last_sample": {},
    }


def save_checkpoint(path: str, state: Dict[str, Any]) -> None:
    """原子写：先写同目录临时文件并 fsync，再 os.replace，断电不留半截。"""
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{time.time_ns()}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2, default=str)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:  # pragma: no cover - 清理失败不盖住原异常
            pass


def load_checkpoint(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(state, dict) or state.get("version") != STATE_VERSION:
        return None
    segments = state.get("segments")
    if not isinstance(segments, list) or not segments:
        return None
    return state


def _segment_elapsed(seg: Dict[str, Any]) -> float:
    value = seg.get("elapsed_s")
    if value not in (None, ""):
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            pass
    try:
        start = float(seg.get("start_t_s") or 0.0)
        last = float(seg.get("last_t_s") or start)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, last - start)


def checkpoint_total_s(state: Optional[Dict[str, Any]]) -> float:
    if not state:
        return 0.0
    return round(sum(_segment_elapsed(seg) for seg in state.get("segments", [])), 1)


def reconcile_last_segment(state: Dict[str, Any], rows: List[Dict[str, Any]]) -> None:
    """CSV 已落盘、状态还没来得及写的一行，续跑时用 CSV 把它补回状态。

    采样顺序是 CSV → 状态；在这两步之间被关机，状态会少最后一行。这里只补
    最后一段的 ``last_t_s / elapsed_s``，不改指标基线，也不跨段。
    """
    segments = state.get("segments") or []
    if not segments or not rows:
        return
    seg = segments[-1]
    index = int(seg.get("index") or 1)
    selected = []
    for row in rows:
        try:
            row_index = int(float(row.get("segment") or 1))
        except (TypeError, ValueError):
            row_index = 1
        if row_index == index or (len(segments) == 1 and "segment" not in row):
            selected.append(row)
    if not selected:
        return
    try:
        last = max(float(row.get("t_s") or 0.0) for row in selected)
    except (TypeError, ValueError):
        return
    start = float(seg.get("start_t_s") or 0.0)
    if last > float(seg.get("last_t_s") or 0.0):
        seg["last_t_s"] = round(last, 1)
        seg["elapsed_s"] = round(max(0.0, last - start), 1)
        state["total_s"] = checkpoint_total_s(state)
        state["updated_at"] = _now_text()


def prepare_resume(
    path: str, mode: str, target_s: float
) -> tuple[Optional[Dict[str, Any]], float]:
    """读状态并收口上一段：退出过程没写 ``end`` 的段一律标 interrupted。

    返回 ``(state, 已完成秒数)``；没有状态返回 ``(None, 0)``。总时长只由各段
    墙钟相加，不把上一段的指标基线带进下一段。
    """
    state = load_checkpoint(path)
    if state is None:
        return None, 0.0
    if str(state.get("mode")) != str(mode):
        raise ValueError(f"断点状态模式不一致：{state.get('mode')!r} != {mode!r}")
    for seg in state.get("segments", []):
        if seg.get("end_reason") == "running":
            seg["end_reason"] = "interrupted"
            seg["ended_at"] = state.get("updated_at") or _now_text()
            seg["elapsed_s"] = round(_segment_elapsed(seg), 1)
            seg["end_note"] = "进程退出/关机，未收到 end"
    state["target_s"] = round(max(float(target_s), float(state.get("target_s") or 0.0)), 1)
    state["total_s"] = checkpoint_total_s(state)
    state["updated_at"] = _now_text()
    save_checkpoint(path, state)
    return state, float(state["total_s"])


def begin_segment(
    state: Dict[str, Any],
    index: int,
    start_t_s: float,
    csv_path: str,
    api_csv: str = "",
) -> Dict[str, Any]:
    """追加一段：``start_t_s`` 是全局累计起点，段内指标仍按段内相对时间算。"""
    now = _now_text()
    seg: Dict[str, Any] = {
        "index": int(index),
        "started_at": now,
        "ended_at": None,
        "start_t_s": round(float(start_t_s), 1),
        "elapsed_s": 0.0,
        "end_reason": "running",
        "samples": 0,
        "last_t_s": round(float(start_t_s), 1),
        "csv": csv_path,
        "api_csv": api_csv or "",
        "metrics": {},
    }
    state.setdefault("segments", []).append(seg)
    state["updated_at"] = now
    state["total_s"] = checkpoint_total_s(state)
    return seg


def update_segment_from_row(state: Dict[str, Any], row: Dict[str, Any]) -> None:
    seg = state["segments"][-1]
    seg["samples"] = int(seg.get("samples") or 0) + 1
    try:
        seg["last_t_s"] = round(float(row.get("t_s")), 1)
        seg["elapsed_s"] = round(max(0.0, float(seg["last_t_s"]) - float(seg.get("start_t_s") or 0.0)), 1)
    except (TypeError, ValueError):
        pass
    seg["metrics"] = {
        key: row.get(key) for key in STATE_METRIC_KEYS if key in row
    }
    state["updated_at"] = _now_text()
    state["total_s"] = checkpoint_total_s(state)
    state["last_sample"] = dict(row)


def finish_segment(state: Dict[str, Any], reason: str, ended_at: Optional[str] = None) -> None:
    seg = state["segments"][-1]
    seg["end_reason"] = str(reason)
    seg["ended_at"] = ended_at or _now_text()
    seg["elapsed_s"] = round(_segment_elapsed(seg), 1)
    state["updated_at"] = _now_text()
    state["total_s"] = checkpoint_total_s(state)


# ---------------------------------------------------------------- 统计分析


def rss_slope_mb_per_hour(rows: List[Dict[str, Any]]) -> float:
    """最小二乘拟合 RSS 对时间的斜率（MB/小时）。

    跳过前两条样本：刚启动时解释器 / Qt / pyqtgraph 的一次性分配不应被算成
    "每小时增长"，否则 4 小时报告会把启动开销误判成泄漏。
    """
    usable = [
        (float(row["t_s"]), float(row["rss_mb"]))
        for row in rows
        if row.get("rss_mb") not in (None, "") and row.get("t_s") not in (None, "")
    ]
    if len(usable) < 3:
        return 0.0
    usable = usable[2:]
    n = len(usable)
    mean_x = sum(point[0] for point in usable) / n
    mean_y = sum(point[1] for point in usable) / n
    sxx = sum((point[0] - mean_x) ** 2 for point in usable)
    if sxx <= 0.0:
        return 0.0
    sxy = sum((point[0] - mean_x) * (point[1] - mean_y) for point in usable)
    return (sxy / sxx) * 3600.0


def _values(rows: List[Dict[str, Any]], key: str) -> List[float]:
    out: List[float] = []
    for row in rows:
        value = row.get(key)
        if value in (None, ""):
            continue
        try:
            out.append(float(value))
        except (TypeError, ValueError):
            continue
    return out


def _quantile(values: List[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[idx]


def summarize(rows: List[Dict[str, Any]], meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """把 CSV 行归纳成结论所需的数字与三态判定（平稳 / 需解释 / 数据不足）。"""
    meta = dict(meta or {})
    all_samples = [row for row in rows if row.get("rss_mb") not in (None, "")]
    # 预热窗口：Qt 线程池、pyqtgraph 字体/位图缓存、socket 池都在头几十秒里建立，
    # 算进判定会把"启动一次性分配"读成漂移/泄漏（实测基线里线程 38→27 即此）。
    warmup_s = float(meta.get("warmup_s") or 0.0)

    def _t_of(row: Dict[str, Any]) -> float:
        try:
            return float(row.get("t_s"))
        except (TypeError, ValueError):
            return 0.0

    samples = [row for row in all_samples if _t_of(row) >= warmup_s]
    duration_h = 0.0
    if samples:
        try:
            duration_h = (_t_of(samples[-1]) - _t_of(samples[0])) / 3600.0
        except (KeyError, TypeError, ValueError):
            duration_h = 0.0

    rss = _values(samples, "rss_mb")
    traced = _values(samples, "traced_mb")
    handles = _values(samples, "handles")
    threads = _values(samples, "threads")
    render = _values(samples, "render_ms")
    rtt = _values(samples, "rtt_ms")

    slope = rss_slope_mb_per_hour(samples)
    duration_s = duration_h * 3600.0
    too_short = duration_s < MIN_DURATION_FOR_VERDICT_S
    result: Dict[str, Any] = {
        "samples": len(samples),
        "duration_h": duration_h,
        "short_run": too_short,
        "rss": {
            "start_mb": rss[0] if rss else None,
            "end_mb": rss[-1] if rss else None,
            "peak_mb": max(rss) if rss else None,
            "delta_mb": (rss[-1] - rss[0]) if rss else None,
            "slope_mb_per_hour": slope,
            "verdict": _memory_verdict(samples, rss, slope, too_short),
        },
        "traced_mb": {
            "start": traced[0] if traced else None,
            "end": traced[-1] if traced else None,
            "peak": max(traced) if traced else None,
        },
        "handles": {
            "start": int(handles[0]) if handles else None,
            "end": int(handles[-1]) if handles else None,
            "min": int(min(handles)) if handles else None,
            "max": int(max(handles)) if handles else None,
            "drift": (int(max(handles) - min(handles)) if handles else None),
            "verdict": _drift_verdict(handles, HANDLE_DRIFT_WARN, "句柄", too_short),
        },
        "threads": {
            "start": int(threads[0]) if threads else None,
            "end": int(threads[-1]) if threads else None,
            "min": int(min(threads)) if threads else None,
            "max": int(max(threads)) if threads else None,
            "drift": (int(max(threads) - min(threads)) if threads else None),
            "verdict": _drift_verdict(threads, THREAD_DRIFT_WARN, "线程", too_short),
        },
        "render_ms": _render_stats(render, too_short),
        "rtt_ms": {
            "avg": statistics.mean(rtt) if rtt else None,
            "p50": _quantile(rtt, 0.5) if rtt else None,
            "p95": _quantile(rtt, 0.95) if rtt else None,
            "max": max(rtt) if rtt else None,
        },
        "counters": {
            "rx_frames": _last(samples, "rx_frames"),
            "tx_frames": _last(samples, "tx_frames"),
            "bad_frames": _last(samples, "bad_frames"),
            "trace_frames": _last(samples, "trace_frames"),
            "plot_points": _last(samples, "plot_points"),
            "log_rows": _last(samples, "log_rows"),
            "errors": _last(samples, "errors"),
        },
        "events": {},
    }
    for row in rows:
        name = row.get("event")
        if name:
            result["events"][str(name)] = result["events"].get(str(name), 0) + 1
    result["meta"] = meta
    result["verdict"] = _overall_verdict(result)
    return result


def _last(rows: List[Dict[str, Any]], key: str) -> Optional[float]:
    values = _values(rows, key)
    return values[-1] if values else None


def _memory_verdict(
    rows: List[Dict[str, Any]], rss: List[float], slope: float, too_short: bool = False
) -> str:
    if len(rss) < MIN_ROWS_FOR_VERDICT:
        return "采样不足，无法判定"
    if too_short:
        return "短跑校验：队列仍在填充，不做稳定性判定"
    delta = rss[-1] - rss[0]
    if abs(slope) <= RSS_SLOPE_WARN_MB_PER_HOUR and abs(delta) <= RSS_TOTAL_WARN_MB:
        return "平稳"
    if slope > RSS_SLOPE_WARN_MB_PER_HOUR:
        return "单调增长（需用 tracemalloc 分代对比确认是真泄漏还是分配器行为）"
    return "有波动但未单调增长（需结合事件时间点解释）"


def _drift_verdict(values: List[float], limit: float, name: str, too_short: bool = False) -> str:
    if len(values) < MIN_ROWS_FOR_VERDICT:
        return "采样不足，无法判定"
    if too_short:
        return "短跑校验：不做稳定性判定"
    drift = max(values) - min(values)
    if drift <= limit:
        return "平稳"
    return f"{name}漂移 {int(drift)}（超过阈值 {int(limit)}，需按重连/线程事件归因）"


def _render_stats(values: List[float], too_short: bool = False) -> Dict[str, Any]:
    if not values:
        return {"count": 0, "p50": None, "p95": None, "max": None, "verdict": "无数据"}
    half = max(1, len(values) // 2)
    first = statistics.mean(values[:half])
    last = statistics.mean(values[-half:])
    ratio = (last / first) if first > 0 else 1.0
    if too_short:
        verdict = f"短跑校验：后半 / 前半 = {ratio:.2f}（不做稳定性判定）"
    elif first <= 0:
        verdict = "前半段无有效采样"
    elif ratio <= RENDER_DRIFT_WARN:
        verdict = f"未爬升（后半 / 前半 = {ratio:.2f}）"
    else:
        verdict = f"爬升 {ratio:.2f} 倍（后半 {last:.2f}ms / 前半 {first:.2f}ms）"
    return {
        "count": len(values),
        "p50": _quantile(values, 0.50),
        "p95": _quantile(values, 0.95),
        "max": max(values),
        "first_half_avg": first,
        "last_half_avg": last,
        "ratio": ratio,
        "verdict": verdict,
    }


def _api_latency(values: List[float]) -> Dict[str, Any]:
    if not values:
        return {"count": 0, "p50": None, "p95": None, "max": None}
    return {
        "count": len(values),
        "p50": _quantile(values, 0.50),
        "p95": _quantile(values, 0.95),
        "max": max(values),
    }


def summarize_api(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把 API 事件行（status / telemetry / pid / identify）归纳成判据数字。

    读、写、辨识分开算：读是回环内存快照（毫秒级），写要等设备 ACK（秒级长尾），
    辨识要跑 numpy 拟合（亚秒到秒级）。混成一个 P95 只会得到一个没意义的数字。
    """
    kinds: Dict[str, Dict[str, Any]] = {}
    for kind in ("status", "telemetry", "pid", "identify"):
        rows = [row for row in events if row.get("kind") == kind]
        fails = [row for row in rows if not row.get("ok")]
        latencies = [float(row["ms"]) for row in rows if row.get("ms") not in (None, "")]
        entry = _api_latency(latencies)
        entry["calls"] = len(rows)
        entry["fails"] = len(fails)
        entry["codes"] = sorted({int(row["code"]) for row in rows if row.get("code") not in (None, "")})
        if kind == "pid":
            entry["not_connected"] = sum(
                1 for row in fails if "not_connected" in str(row.get("detail") or "")
            )
        kinds[kind] = entry

    ident_rows = [row for row in events if row.get("kind") == "identify"]
    statuses: Dict[str, int] = {}
    for row in ident_rows:
        token = str(row.get("detail") or "").split("|")[0].strip() or "未知"
        statuses[token] = statuses.get(token, 0) + 1
    ok_count = sum(1 for row in ident_rows if row.get("ok"))
    ok_rate = (ok_count / len(ident_rows)) if ident_rows else None

    reads = [float(row["ms"]) for row in events
             if row.get("kind") in ("status", "telemetry") and row.get("ms") not in (None, "")]
    writes = [float(row["ms"]) for row in events
              if row.get("kind") == "pid" and row.get("ms") not in (None, "")]

    read_p95 = _quantile(reads, 0.95) if reads else None
    write_p95 = _quantile(writes, 0.95) if writes else None
    ident_p95 = kinds["identify"]["p95"]

    problems: List[str] = []
    for kind, label in (("status", "status"), ("telemetry", "telemetry"),
                        ("pid", "写参数"), ("identify", "辨识")):
        fails = kinds[kind]["fails"]
        if kind == "pid":
            # 断线窗口里的 409 not_connected 是链路状态不是 API 缺陷：单列一栏，
            # 不塞进 problems（否则只要开了断线负载就必然"需要解释"）
            fails -= kinds["pid"].get("not_connected", 0)
        if fails:
            problems.append(f"{label} 失败 {fails} 次")
    if read_p95 is not None and read_p95 > API_READ_P95_WARN_MS:
        problems.append(f"读延迟 P95 {read_p95:.0f} ms（阈值 {API_READ_P95_WARN_MS:.0f}）")
    if write_p95 is not None and write_p95 > API_WRITE_P95_WARN_MS:
        problems.append(f"写延迟 P95 {write_p95:.0f} ms（阈值 {API_WRITE_P95_WARN_MS:.0f}）")
    if ident_p95 is not None and ident_p95 > IDENT_P95_WARN_MS:
        problems.append(f"辨识耗时 P95 {ident_p95:.0f} ms（阈值 {IDENT_P95_WARN_MS:.0f}）")
    if ok_rate is not None and ok_rate < IDENT_OK_RATE_WARN:
        problems.append(f"辨识成功率 {ok_rate:.0%}（阈值 {IDENT_OK_RATE_WARN:.0%}）")

    return {
        "kinds": kinds,
        "read_p95_ms": read_p95,
        "write_p95_ms": write_p95,
        "ident": {
            "runs": len(ident_rows),
            "ok": ok_count,
            "ok_rate": ok_rate,
            "statuses": statuses,
            "p95_ms": ident_p95,
            "max_ms": kinds["identify"]["max"],
        },
        "verdict": ("全部稳定" if not problems else "需要解释：" + " / ".join(problems)),
        "problems": problems,
    }


def _overall_verdict(result: Dict[str, Any]) -> str:
    if result["samples"] < MIN_ROWS_FOR_VERDICT:
        return "采样不足，无法判定"
    if result.get("short_run"):
        return "短跑校验：脚本与各负载机制均跑通，不做稳定性判定"
    bad = []
    if "平稳" not in result["rss"]["verdict"] and "波动" not in result["rss"]["verdict"]:
        bad.append("内存")
    if "平稳" not in result["handles"]["verdict"]:
        bad.append("句柄")
    if "平稳" not in result["threads"]["verdict"]:
        bad.append("线程")
    if "未爬升" not in result["render_ms"]["verdict"]:
        bad.append("渲染耗时")
    if (result["counters"]["errors"] or 0) > 0:
        bad.append("异常")
    api = result.get("api") or {}
    if api.get("problems"):
        bad.append("API / 辨识")
    if not bad:
        return "全部指标平稳"
    return "需要解释：" + " / ".join(bad)


def _read_api_rows(path: str) -> List[Dict[str, Any]]:
    rows = _read_csv_rows(path)
    for row in rows:
        for key, cast in (("code", int), ("ms", float), ("ok", int)):
            try:
                row[key] = cast(float(row[key]))
            except (KeyError, TypeError, ValueError):
                row[key] = None
    return rows


def _segment_verdict(entries: List[Dict[str, Any]], target_met: bool,
                     total_h: float, target_h: float) -> str:
    if not target_met:
        return f"分段累计未达标（{total_h:.2f}/{target_h:.2f} h），可再次启动同一命令续跑"
    def is_short(entry):
        text = str(entry["summary"].get("verdict", ""))
        return text.startswith("短跑") or "采样不足" in text or "数据不足" in text

    bad = [f"段{e['index']}" for e in entries
           if not is_short(e) and str(e["summary"].get("verdict", "")).startswith("需要解释")]
    short = [f"段{e['index']}" for e in entries if is_short(e)]
    if bad:
        return "分段累计达标，但需要解释：" + " / ".join(bad)
    if len(short) == len(entries):
        return "分段累计达标，但各段均未达判定窗口，不能判稳定"
    if short:
        return "分段累计达标，但部分段未达判定窗口：" + " / ".join(short)
    return "分段累计达标：各段指标平稳"


def summarize_segmented(
    rows: List[Dict[str, Any]],
    meta: Optional[Dict[str, Any]],
    state: Optional[Dict[str, Any]],
    segment_warmup_s: float = DEFAULT_SEGMENT_WARMUP_S,
) -> Dict[str, Any]:
    """按段各自判定；总时长只相加，不把段间 RSS / 句柄 / 渲染基线拼在一起。"""
    meta = dict(meta or {})
    by_index: Dict[int, List[Dict[str, Any]]] = {}
    for row in rows:
        try:
            index = int(float(row.get("segment") or 1))
        except (TypeError, ValueError):
            index = 1
        by_index.setdefault(index, []).append(row)

    raw_segments = list((state or {}).get("segments") or [])
    if not raw_segments:
        # 没有状态文件时按 CSV 的 segment 列/时间顺序兜底；只用于复算旧数据。
        for index in sorted(by_index):
            seg_rows = by_index[index]
            times = [float(r.get("t_s") or 0.0) for r in seg_rows]
            raw_segments.append({
                "index": index,
                "started_at": "（未记录）",
                "ended_at": "（未记录）",
                "start_t_s": min(times) if times else 0.0,
                "elapsed_s": (max(times) - min(times)) if times else 0.0,
                "end_reason": "unknown",
                "csv": meta.get("csv", ""),
                "api_csv": "",
            })

    entries: List[Dict[str, Any]] = []
    for seg in raw_segments:
        index = int(seg.get("index") or 0)
        seg_rows = by_index.get(index, [])
        start_t = float(seg.get("start_t_s") or 0.0)
        relative = []
        for row in seg_rows:
            item = dict(row)
            try:
                item["t_s"] = round(float(item.get("t_s") or 0.0) - start_t, 1)
            except (TypeError, ValueError):
                item["t_s"] = 0.0
            relative.append(item)
        seg_meta = dict(meta)
        seg_meta["warmup_s"] = max(0.0, float(segment_warmup_s))
        seg_meta["started_at"] = seg.get("started_at") or meta.get("started_at")
        seg_meta["csv"] = seg.get("csv") or meta.get("csv")
        seg_summary = summarize(relative, seg_meta)

        api_path = str(seg.get("api_csv") or "")
        if api_path:
            if not os.path.isabs(api_path):
                api_path = os.path.join(_HERE, "..", api_path)
            if os.path.exists(api_path):
                seg_summary["api"] = summarize_api(_read_api_rows(api_path))
                seg_summary["verdict"] = _overall_verdict(seg_summary)

        entries.append({
            "index": index,
            "started_at": seg.get("started_at") or "—",
            "ended_at": seg.get("ended_at") or "—",
            "start_t_s": round(start_t, 1),
            "wall_s": round(_segment_elapsed(seg), 1),
            "end_reason": str(seg.get("end_reason") or "unknown"),
            "samples": len(seg_rows),
            "csv": seg.get("csv") or meta.get("csv", ""),
            "summary": seg_summary,
        })

    total_s = round(sum(e["wall_s"] for e in entries), 1)
    target_s = float((state or {}).get("target_s") or meta.get("target_s") or total_s)
    total_h = total_s / 3600.0
    target_h = target_s / 3600.0
    # 目标只允许 1 s 的定时器抖动，不拿一个采样周期当“差不多达标”
    target_met = total_s >= (target_s - 1.0)
    result: Dict[str, Any] = {
        "segmented": True,
        "target_s": round(target_s, 1),
        "target_met": target_met,
        "total_s": total_s,
        "duration_h": round(total_h, 2),
        "samples": sum(e["samples"] for e in entries),
        "segments": entries,
        "verdict": _segment_verdict(entries, target_met, total_h, target_h),
    }
    return result


def format_segmented_summary_md(meta: Dict[str, Any], summary: Dict[str, Any]) -> str:
    """分段累计报告：明确写“不是连续 2h”，每段各自判定，不拼接基线。"""
    def fmt(value: Any, unit: str = "", digits: int = 1) -> str:
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:.{digits}f}{unit}"
        return f"{value}{unit}"

    reason_text = {
        "target": "达到目标",
        "interrupted": "中断/关机（未收到 end）",
        "ended_early": "提前退出",
        "unknown": "未记录",
    }
    total_h = summary["duration_h"]
    target_h = summary["target_s"] / 3600.0
    warmup = meta.get("segment_warmup_s")
    if warmup is None:
        warmup = DEFAULT_SEGMENT_WARMUP_S
    lines = [
        f"# 长稳压测报告 · 分段累计（{meta.get('mode', 'soak')}）",
        "",
        f"- 目标：{target_h:.2f} h",
        f"- 累计：**{total_h:.2f} h**（{len(summary['segments'])} 段，"
        f"{'已达标' if summary['target_met'] else '未达标'}）",
        "- **口径：分段累计，不是连续 2 h。** 总时长 = 各段墙钟之和；"
        "内存斜率 / 句柄 / 线程 / 渲染比只在各段内计算，段间不拼基线。",
        f"- 段间冷启动：每段前 {float(warmup):g} s "
        "不计入该段判定窗口；原始数据仍在 CSV。",
        f"- 状态文件：`{meta.get('checkpoint', '—')}`",
        "",
        "## 结论",
        "",
        f"**{summary['verdict']}**",
        "",
        "## 分段总表",
        "",
        "| 段 | 起止 | 墙钟 | 判定窗口 | 采样 | 结束原因 | 判定 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for seg in summary["segments"]:
        seg_sum = seg["summary"]
        lines.append(
            f"| {seg['index']} | {seg['started_at']} → {seg['ended_at']} | "
            f"{seg['wall_s'] / 3600.0:.2f} h | {seg_sum['duration_h']:.2f} h | "
            f"{seg['samples']} | {reason_text.get(seg['end_reason'], seg['end_reason'])} | "
            f"{seg_sum['verdict']} |"
        )
    lines += ["", "## 各段指标（不跨段合并）", ""]
    for seg in summary["segments"]:
        s = seg["summary"]
        rss = s["rss"]
        handles = s["handles"]
        threads = s["threads"]
        render = s["render_ms"]
        lines += [
            f"### 段 {seg['index']}（墙钟 {seg['wall_s'] / 3600.0:.2f} h，"
            f"判定窗口 {s['duration_h']:.2f} h）",
            "",
            f"- 内存：{fmt(rss['start_mb'])} → {fmt(rss['end_mb'])} MB"
            f"（峰值 {fmt(rss['peak_mb'])}，斜率 {fmt(rss['slope_mb_per_hour'])} MB/h）"
            f"；{rss['verdict']}",
            f"- 句柄：{fmt(handles['start'])} → {fmt(handles['end'])}"
            f"（漂移 {fmt(handles['drift'])}）；{handles['verdict']}",
            f"- 线程：{fmt(threads['start'])} → {fmt(threads['end'])}"
            f"（漂移 {fmt(threads['drift'])}）；{threads['verdict']}",
            f"- 渲染：前半 {fmt(render.get('first_half_avg'), ' ms', 2)} / "
            f"后半 {fmt(render.get('last_half_avg'), ' ms', 2)}；{render['verdict']}",
        ]
        api = s.get("api")
        if api:
            ident = api["ident"]
            lines.append(
                f"- API：读 P95 {fmt(api['read_p95_ms'], ' ms')} / 写 P95 "
                f"{fmt(api['write_p95_ms'], ' ms')} / 辨识 {ident['runs']} 次"
                f"（成功 {ident['ok']}）；{api['verdict']}"
            )
        lines.append("")

    lines += [
        "## 口径与限制",
        "",
        "- **总时长只用于“是否达标”**：2 h 由 1.54 h + 0.46 h 拼成时，"
        "不能据此声称“连续运行 2 h 通过”。",
        "- **分段指标各自判定**：每段从自己的首采样重新对齐内存基线；"
        "跨段做 RSS 斜率 / 句柄漂移会把冷启动和不同基线算成假漂移。",
        "- 段间冷启动（Qt 线程池、字体缓存、socket 池）走每段独立的预热窗口，"
        "不进入该段判定；完整原始数据仍在 CSV。",
        "- 要回答“连续第 2 小时是否退化”，仍必须跑一次不中断的连续 2 h；"
        "分段累计只能回答“每段各自是否平稳、总墙钟是否攒够”。",
    ]
    return "\n".join(lines) + "\n"


def format_summary_md(meta: Dict[str, Any], summary: Dict[str, Any]) -> str:
    """把结论写成一份可直接归档的报告片段（docs/soak/ 下）。"""
    rss = summary["rss"]
    handles = summary["handles"]
    threads = summary["threads"]
    render = summary["render_ms"]
    rtt = summary["rtt_ms"]
    counters = summary["counters"]

    def fmt(value: Any, unit: str = "", digits: int = 1) -> str:
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:.{digits}f}{unit}"
        return f"{value}{unit}"

    lines = [
        f"# 长稳压测报告 · {meta.get('mode', 'soak')}",
        "",
        f"- 开始：{meta.get('started_at', '—')}",
        f"- 时长：{summary['duration_h']:.2f} h（{summary['samples']} 个采样点，"
        f"每 {meta.get('sample_every', '—')} s 一次；判定窗口跳过前 "
        f"{meta.get('warmup_s', 0):g} s 启动预热）",
        f"- 负载：{meta.get('load', '—')}",
        f"- 环境：{meta.get('platform', '—')} · Python {meta.get('python', '—')} · "
        f"Qt {meta.get('qt', '—')}",
        f"- CSV：`{meta.get('csv', '—')}`",
        "",
        "## 结论",
        "",
        f"**{summary['verdict']}**",
        "",
        "| 指标 | 起始 | 结束 | 峰值 / 最大 | 判定 |",
        "| --- | --- | --- | --- | --- |",
        f"| 工作集内存 | {fmt(rss['start_mb'])} MB | {fmt(rss['end_mb'])} MB | "
        f"{fmt(rss['peak_mb'])} MB | {rss['verdict']}（斜率 {fmt(rss['slope_mb_per_hour'])} MB/h） |",
        f"| 句柄 | {fmt(handles['start'])} | {fmt(handles['end'])} | {fmt(handles['max'])} | {handles['verdict']} |",
        f"| 线程 | {fmt(threads['start'])} | {fmt(threads['end'])} | {fmt(threads['max'])} | {threads['verdict']} |",
        f"| 单帧渲染 | {fmt(render.get('first_half_avg'), ' ms', 2)}（前半） | "
        f"{fmt(render.get('last_half_avg'), ' ms', 2)}（后半） | {fmt(render.get('max'), ' ms', 2)} | "
        f"{render['verdict']} |",
        f"| 心跳 RTT | {fmt(rtt['p50'], ' ms')}（P50） | {fmt(rtt['p95'], ' ms')}（P95） | "
        f"{fmt(rtt['max'], ' ms')} | — |",
        "",
        "## 计数",
        "",
        f"- 收帧 {fmt(counters['rx_frames'])} / 发帧 {fmt(counters['tx_frames'])} / "
        f"坏帧 {fmt(counters['bad_frames'])}",
        f"- 帧日志 {fmt(counters['trace_frames'])} 帧 · 曲线 {fmt(counters['plot_points'])} 点 · "
        f"日志 {fmt(counters['log_rows'])} 行",
        f"- 脚本内捕获异常 {fmt(counters['errors'])} 次"
        + (f"（详见 `{meta.get('errors_log')}`）" if (counters['errors'] or 0) else ""),
        f"- 事件：{_format_events(summary['events'])}",
        "",
    ]
    if summary["traced_mb"]["peak"] is not None:
        lines += [
            "## tracemalloc 对照",
            "",
            f"Python 已跟踪内存：起始 {fmt(summary['traced_mb']['start'])} MB → "
            f"结束 {fmt(summary['traced_mb']['end'])} MB（峰值 {fmt(summary['traced_mb']['peak'])} MB）。"
            "与工作集对比可区分「分配器行为」与「真泄漏」。",
            "",
        ]
    api = summary.get("api")
    if api:
        kinds = api["kinds"]
        read_calls = kinds["status"]["calls"] + kinds["telemetry"]["calls"]
        read_fails = kinds["status"]["fails"] + kinds["telemetry"]["fails"]
        ident = api["ident"]
        status_text = "、".join(f"{name} {count}" for name, count in sorted(ident["statuses"].items())) or "—"
        lines += [
            "## API 与定时辨识（卡73）",
            "",
            "| 项 | 值 |",
            "| --- | --- |",
            f"| GET status / telemetry | {read_calls} 次，失败 {read_fails} 次 |",
            f"| 读延迟 P50 / P95 / 最大 | {fmt(kinds['status']['p50'], ' ms')} / "
            f"{fmt(api['read_p95_ms'], ' ms')} / "
            f"{fmt(max(kinds['status']['max'] or 0, kinds['telemetry']['max'] or 0), ' ms')} |",
            f"| POST /api/pid（等 ACK） | {kinds['pid']['calls']} 次，失败 {kinds['pid']['fails']} 次"
            f"（其中断线窗口 409 not_connected {kinds['pid']['not_connected']} 次） |",
            f"| 写延迟 P50 / P95 / 最大 | {fmt(kinds['pid']['p50'], ' ms')} / "
            f"{fmt(api['write_p95_ms'], ' ms')} / {fmt(kinds['pid']['max'], ' ms')} |",
            f"| 定时辨识（model_tracker） | {ident['runs']} 次，成功 {ident['ok']} 次"
            f"（成功率 {fmt(ident['ok_rate'] * 100 if ident['ok_rate'] is not None else None, '%', 1)}） |",
            f"| 辨识结论分布 | {status_text} |",
            f"| 辨识耗时 P95 / 最大 | {fmt(ident['p95_ms'], ' ms')} / {fmt(ident['max_ms'], ' ms')} |",
            f"| 判定 | {api['verdict']} |",
            "",
        ]
    lines += [
        "## 口径与限制",
        "",
        "- 工作集（RSS）包含 Python 分配器缓存、Qt / pyqtgraph 的位图与字体缓存；",
        "  RSS 上涨不等于 Python 对象泄漏，必须与 tracemalloc 一列对照。",
        "- 句柄 / 线程用 psutil 取进程级数字，含脚本自身的 socket、采样临时对象。",
        "- 启动前 60 s 是 Qt 线程池 / 字体位图缓存的建立期，判定窗口已跳过；原始数据仍在 CSV 里。",
        "- 收帧 / 发帧 / 坏帧计数器自最近一次连接起算（断线重连会清零）；跨会话总量按事件行累加。",
        "- 本机若同时跑测试或其他构建任务，渲染耗时会被抢占干扰，报告需注明。",
    ]
    return "\n".join(lines) + "\n"


def _format_events(events: Dict[str, Any]) -> str:
    if not events:
        return "无"
    return "；".join(f"{name} {count} 次" for name, count in sorted(events.items()))


# ---------------------------------------------------------------- API 轮询（卡73）


_MODEL_TRACKER = None


def _load_model_tracker():
    """按文件路径加载 ``tools/model_tracker.py``（不把它塞进 sys.path 全局）。"""
    global _MODEL_TRACKER
    if _MODEL_TRACKER is None:
        path = os.path.join(_HERE, "model_tracker.py")
        spec = importlib.util.spec_from_file_location("soak_model_tracker", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"加载不了 {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MODEL_TRACKER = module
    return _MODEL_TRACKER


def write_api_config(path: str, port: int, token: str) -> None:
    """把 ``http_api`` 段写进本次长跑的隔离配置（不碰用户真实配置）。

    长跑要验证"外部 AI 持续读写"，就必须真的把 API 打开并带 token ——
    没有 token 的 API 等于少验证一道鉴权路径。
    """
    payload: Dict[str, Any] = {}
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                payload = loaded
    except Exception:
        payload = {}
    payload["http_api"] = {"enabled": True, "port": int(port), "token": str(token)}
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)


class ApiPoller(threading.Thread):
    """独立线程轮询本地 HTTP API：GET 只读 + 定期写参数 + 定时辨识。

    为什么单独一条线程（卡73 第四节）：写参数要等设备 ACK（最长 2 s），
    压在 Qt 主循环里会把采样与渲染指标算成"自己制造的退化"。这里线程内
    **不碰任何 Qt 对象、不写主 CSV**（Recorder 是单写者），只写自己的
    事件表并在锁内更新计数器，主线程采样时读计数快照。
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        events_path: str,
        *,
        poll_every: float = 5.0,
        write_every: float = 60.0,
        ident_every: float = 600.0,
        ident_window_min: float = 5.0,
        drift_path: str = "",
        report_dir: str = "",
        tracker_config: Optional[Dict[str, Any]] = None,
        started_at: float | None = None,
        deadline_s: Optional[float] = None,
    ) -> None:
        super().__init__(name="soak-api-poller", daemon=True)
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.poll_every = max(0.0, float(poll_every))
        self.write_every = max(0.0, float(write_every))
        self.ident_every = max(0.0, float(ident_every))
        self.ident_window_min = float(ident_window_min)
        self.drift_path = drift_path
        self.report_dir = report_dir
        self.tracker_config = tracker_config
        self.started_at = time.monotonic() if started_at is None else started_at
        self.deadline_s = deadline_s
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self.rows: List[Dict[str, Any]] = []
        self.calls = 0
        self.fails = 0
        self.ident_runs = 0
        self.ident_ok = 0
        self._phase = 0
        directory = os.path.dirname(os.path.abspath(events_path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._fh = open(events_path, "w", encoding="utf-8", newline="")
        self._writer = csv.DictWriter(self._fh, fieldnames=list(API_EVENT_COLUMNS))
        self._writer.writeheader()
        self._fh.flush()

    # ---- 基础设施 ----

    def counters(self) -> Dict[str, int]:
        with self._lock:
            return {
                "api_calls": self.calls,
                "api_fails": self.fails,
                "ident_runs": self.ident_runs,
                "ident_ok": self.ident_ok,
            }

    def stop(self) -> None:
        self._stop_event.set()

    def past_deadline(self, elapsed_s: float) -> bool:
        """收尾保护区：距离本轮结束不足 60 s 时不再起新动作。

        最后一轮辨识如果在 `app.quit` 之后才连 API，窗口已经在拆、连接必然被拒，
        会留下一条假的"辨识失败"（卡73 首跑的 t=7202.9 s 就是这么来的）。
        """
        return self.deadline_s is not None and elapsed_s > (self.deadline_s - 60.0)

    def _record(self, kind: str, code: int, ms: float, ok: bool, detail: str = "") -> None:
        row = {
            "t_s": round(time.monotonic() - self.started_at, 1),
            "kind": kind,
            "code": int(code),
            "ms": round(float(ms), 2),
            "ok": int(bool(ok)),
            "detail": detail,
        }
        with self._lock:
            self.rows.append(row)
            self._writer.writerow({key: row[key] for key in API_EVENT_COLUMNS})
            self._fh.flush()
            if kind == "identify":
                self.ident_runs += 1
                self.ident_ok += int(bool(ok))
            else:
                self.calls += 1
                self.fails += int(not ok)

    def _request(self, kind: str, method: str, path: str,
                 payload: Optional[Dict[str, Any]] = None,
                 timeout: float = 10.0) -> tuple:
        """发一次 HTTP 请求并记时；成功返回 (ok, 解析后的 JSON)。

        任何异常都落成事件行而不是抛出：长跑里一次超时不该带走整轮数据。
        """
        url = self.base_url + path
        headers: Dict[str, str] = {}
        data: Optional[bytes] = None
        if self.token:
            headers["X-Token"] = self.token
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        started = time.perf_counter()
        body = b""
        code = 0
        ok = False
        detail = ""
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                code = int(response.getcode() or 0)
                body = response.read()
                ok = code == 200
                if not ok:
                    detail = body[:120].decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            try:
                body = exc.read() or b""
                detail = body[:120].decode("utf-8", "replace")
            except Exception:  # pragma: no cover - 读不到响应体也算已知失败
                detail = f"HTTP {code}"
        except Exception as exc:  # noqa: BLE001 - 超时/连接重置都记下来
            detail = f"{type(exc).__name__}: {exc}"
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        parsed: Any = None
        if body:
            try:
                parsed = json.loads(body.decode("utf-8"))
            except Exception:
                parsed = None
        self._record(kind, code, elapsed_ms, ok, detail)
        return ok, parsed

    # ---- 负载动作 ----

    def _write_params(self) -> None:
        """写一次参数（走 /api/pid：要等设备 ACK，是真实的长尾来源）。"""
        self._phase = (self._phase + 1) % 4
        payload = {
            "kp": (1.0, 1.2, 1.5, 1.2)[self._phase],
            "ki": 0.05,
            "kd": 0.02,
            "sp": (25.0, 26.0, 27.0, 26.0)[self._phase],
        }
        self._request("pid", "POST", "/api/pid", payload, timeout=5.0)

    def _identify(self) -> None:
        """跑一次卡52 的定时辨识（model_tracker.run_once，只读采样、不下发）。"""
        started = time.perf_counter()
        ok = False
        detail = "unavailable"
        try:
            tracker = _load_model_tracker()
            config = self.tracker_config or tracker.load_config(None)
            result = tracker.run_once(
                config,
                overrides={
                    "base_url": self.base_url,
                    "token": self.token,
                    "drift": self.drift_path,
                    "report_dir": self.report_dir,
                    "no_llm": True,
                    "window_min": self.ident_window_min,
                },
            )
            record = result.get("record") or {}
            status = str(record.get("status") or "?")
            ok = bool(result.get("ok"))
            detail = f"{status}|llm={result.get('llm_reason', '')}"
        except Exception as exc:  # noqa: BLE001 - 一次辨识失败不该中断长跑
            detail = f"{type(exc).__name__}|{exc}"
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self._record("identify", 200 if ok else 0, elapsed_ms, ok, detail)

    # ---- 主循环 ----

    def run(self) -> None:  # noqa: D401 - 线程入口
        next_poll = time.monotonic()
        next_write = next_poll + self.write_every if self.write_every else None
        next_ident = next_poll + self.ident_every if self.ident_every else None
        try:
            while not self._stop_event.is_set():
                now = time.monotonic()
                elapsed = now - self.started_at
                if self.past_deadline(elapsed):
                    break
                if self.poll_every and now >= next_poll:
                    self._request("status", "GET", "/api/status", timeout=5.0)
                    self._request("telemetry", "GET", "/api/telemetry?limit=100", timeout=5.0)
                    next_poll = now + self.poll_every
                if next_write is not None and now >= next_write:
                    self._write_params()
                    next_write = now + self.write_every
                if next_ident is not None and now >= next_ident:
                    self._identify()
                    next_ident = now + self.ident_every
                due = [value for value in (next_poll, next_write, next_ident) if value is not None]
                wait = min(1.0, max(0.05, (min(due) - time.monotonic()))) if due else 1.0
                self._stop_event.wait(wait)
        finally:
            try:
                self._fh.flush()
                self._fh.close()
            except Exception:  # pragma: no cover - 收尾失败无处可报
                pass


# ---------------------------------------------------------------- 系统能力


def keep_awake() -> bool:
    """Windows 上阻止系统睡眠；其它平台返回 False（不假装支持）。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        return True
    except Exception:  # pragma: no cover - 权限/老系统
        return False


def allow_sleep() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover
        pass


def _process():
    import psutil  # noqa: PLC0415

    return psutil.Process()


# ---------------------------------------------------------------- 主流程


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="card38 小时级长稳压测（内置模拟器闭环 + 真实事件循环）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--preset", choices=("30min",), default=None,
                        help="卡103 命名档位：30min=30 分钟日常长稳（负载见 _apply_preset；"
                             "显式传的 CLI 参数仍优先）")
    duration = parser.add_mutually_exclusive_group()
    duration.add_argument("--hours", type=float, default=0.0, help="时长（小时）")
    duration.add_argument("--minutes", type=float, default=0.0, help="时长（分钟）")
    parser.add_argument("--seconds", type=float, default=0.0, help="时长（秒），优先级最低")
    parser.add_argument("--sample-every", type=float, default=10.0, help="采样间隔（秒）")
    parser.add_argument("--warmup-s", type=float, default=60.0,
                        help="判定窗口跳过前 N 秒（Qt 线程池 / 缓存建立期，算进去必然误报）")
    parser.add_argument("--segment-warmup-s", type=float, default=DEFAULT_SEGMENT_WARMUP_S,
                        help="断点续跑时每段自己的冷启动预热秒数（段内跳过，跨段不混）")
    parser.add_argument("--param-every", type=float, default=60.0, help="参数下发间隔（秒），0=不调参")
    parser.add_argument("--step-every", type=float, default=900.0, help="阶跃间隔（秒），0=不跑阶跃")
    parser.add_argument("--reconnect-every", type=float, default=3600.0, help="断线重连间隔（秒），0=不断")
    parser.add_argument("--step-hold-s", type=float, default=20.0, help="每次阶跃持续多少秒后停")
    parser.add_argument("--baseline", action="store_true", help="空跑基线：不连模拟器、不下发，只量脚本自身开销")
    parser.add_argument("--show", action="store_true", help="显示真实窗口（默认离屏，避免挂机夜里被人点掉）")
    parser.add_argument("--tracemalloc", action="store_true", help="同时记录 Python 已跟踪内存（区分分配器行为 / 真泄漏）")
    parser.add_argument("--tracemalloc-snapshots", default="",
                        help="分代快照时刻（秒，逗号分隔，如 60,1500）；需同时开 --tracemalloc，"
                             "结束时把首末快照按分配点对比写 <csv>.tracemalloc.txt")
    parser.add_argument("--out", default="", help="CSV 输出路径；默认 docs/soak/<mode>-<时间>.csv")
    parser.add_argument("--summary", default="", help="Markdown 报告输出路径；默认与 CSV 同名 .md")
    parser.add_argument("--errors-log", default="", help="异常记录路径；默认与 CSV 同名 .errors.log")
    parser.add_argument("--json", default="", help="结构化结果（供其它脚本引用）")
    parser.add_argument("--no-keep-awake", action="store_true", help="不调用 SetThreadExecutionState")
    # 卡73：2 h 标准档的两条新增负载 —— AI 通道轮询与定时辨识
    parser.add_argument("--api", action="store_true",
                        help="打开本地 HTTP API 并由独立线程持续读写（卡73 的 AI 通道长跑）")
    parser.add_argument("--api-port", type=int, default=8399,
                        help="API 端口；被占用会自动顺延，实际端口写进报告")
    parser.add_argument("--api-token", default="soak-token",
                        help="API token（非空即走 X-Token 校验路径）")
    parser.add_argument("--api-poll-every", type=float, default=5.0,
                        help="GET /api/status + /api/telemetry 的间隔（秒），0=不轮询")
    parser.add_argument("--api-write-every", type=float, default=60.0,
                        help="POST /api/pid 的间隔（秒），0=不写")
    parser.add_argument("--ident-every", type=float, default=600.0,
                        help="定时辨识（model_tracker）间隔（秒），0=不辨识")
    parser.add_argument("--ident-window-min", type=float, default=5.0,
                        help="每次辨识取多少分钟的遥测窗口")
    return parser


def _duration_s(args) -> float:
    if args.hours:
        return float(args.hours) * 3600.0
    if args.minutes:
        return float(args.minutes) * 60.0
    if args.seconds:
        return float(args.seconds)
    return 3600.0


def _default_paths(args, mode: str) -> tuple:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = os.path.join(_HERE, "..", "docs", "soak")
    base = args.out or os.path.join(out_dir, f"{mode}-{stamp}.csv")
    summary = args.summary or os.path.splitext(base)[0] + ".md"
    errors = args.errors_log or os.path.splitext(base)[0] + ".errors.log"
    return base, summary, errors


#: 卡103：30 分钟日常长稳档的负载画像（替代 2 h 标准档）。
#: 采样 10 s（默认），30 分钟 180 点；辨识每 10 min 跑到 3 次。
_PRESETS = {
    "30min": {
        "minutes": 30.0,
        "param_every": 10.0,
        "step_every": 20.0,
        "reconnect_every": 25.0,
        "api": True,
        "api_poll_every": 5.0,
        "api_write_every": 60.0,
        "ident_every": 600.0,
    },
}


def _apply_preset(args, argv: Optional[List[str]] = None) -> str:
    """把命名档位的默认值填进 args；显式传过的 CLI 参数保持优先。

    返回生效的档位名（没有 ``--preset`` 时返回空串）。只改 args 属性，
    不解析、不启动任何东西——方便测试直接断言。
    """
    preset = getattr(args, "preset", None)
    if not preset:
        return ""
    tokens = [
        token.lstrip("-").split("=")[0]
        for token in (argv if argv is not None else sys.argv[1:])
        if token.startswith("--")
    ]
    for key, value in _PRESETS[preset].items():
        flag = key.replace("_", "-")
        if flag in tokens:
            continue
        setattr(args, key, value)
    return preset


def _mode(args) -> str:
    """输出文件前缀：baseline / soak-30min / soak。"""
    if args.baseline:
        return "baseline"
    if getattr(args, "preset", None):
        return f"soak-{args.preset}"
    return "soak"


class SoakRun:
    """把负载挂在一张真实主窗口上，用 Qt 定时器采样（不阻塞事件循环）。"""

    def __init__(self, args, duration_s: float, mode: str) -> None:
        self.args = args
        self.duration_s = duration_s
        self.mode = mode
        self.csv_path, self.summary_path, self.errors_path = _default_paths(args, mode)
        self.state_path = checkpoint_path_for(self.csv_path)
        state, completed_s = prepare_resume(self.state_path, mode, duration_s)
        if state is not None and completed_s >= float(state.get("target_s") or 0.0):
            # 已达标且报告在：不重复追加（否则每次启动都往同一 CSV 塞 1 个采样）
            if os.path.exists(self.summary_path):
                raise SystemExit(
                    f"断点状态已达标（{completed_s / 3600.0:.2f} h），不重复追加："
                    f"{self.state_path}；换 --out 可开新的一轮"
                )
        self.resumed = state is not None
        self.offset_s = completed_s
        self.target_s = float((state or {}).get("target_s") or duration_s)
        self.target_s = max(self.target_s, float(duration_s))
        self.run_duration_s = max(0.1, self.target_s - self.offset_s)
        self.checkpoint = state or new_checkpoint(mode, self.target_s)
        self.checkpoint["target_s"] = round(self.target_s, 1)
        self.segment_index = len(self.checkpoint.get("segments", [])) + 1
        self.recorder = Recorder(self.csv_path, append=bool(state))
        if state is not None:
            reconcile_last_segment(self.checkpoint, self.recorder.rows)
            save_checkpoint(self.state_path, self.checkpoint)
            self.offset_s = checkpoint_total_s(self.checkpoint)
            self.run_duration_s = max(0.1, self.target_s - self.offset_s)
        self.started = time.monotonic()
        self.errors = 0
        self.kept_awake = False
        self.app = None
        self.win = None
        self.proc = _process()
        self._param_phase = 0
        self._param_sent = 0
        self._steps = 0
        self._reconnects = 0
        self._timers = []
        self._tracemalloc = None
        self._tm_snapshots: List[tuple] = []
        self._tm_diff_path = ""
        self._api_poller: Optional[ApiPoller] = None
        self._api_rows: List[Dict[str, Any]] = []
        self._api_events_path = ""
        self._api_base = ""
        self._api_port = 0
        rel_csv = os.path.relpath(os.path.abspath(self.csv_path), os.path.join(_HERE, ".."))
        self.current_segment = begin_segment(
            self.checkpoint, self.segment_index, self.offset_s, rel_csv
        )
        save_checkpoint(self.state_path, self.checkpoint)

    # ---- 基础设施 ----

    def _note_error(self, where: str, exc: BaseException) -> None:
        self.errors += 1
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.errors_path)), exist_ok=True)
            with open(self.errors_path, "a", encoding="utf-8") as fh:
                fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {where}\n")
                fh.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
                fh.write("\n")
        except Exception:  # pragma: no cover - 记不下来也要继续跑
            pass

    def _safe(self, where: str, fn: Callable[[], Any], event: str = "") -> Any:
        started = time.perf_counter()
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - 长跑绝不能因一次回调异常而中断
            self._note_error(where, exc)
            self.sample(event or f"error:{where}", extra_ms=(time.perf_counter() - started) * 1000.0)
            return None

    def _snapshot(self) -> Dict[str, Any]:
        rss_mb = self.proc.memory_info().rss / CB
        try:
            handles = self.proc.num_handles()
        except (AttributeError, NotImplementedError, TypeError):
            handles = None
        elapsed = self.offset_s + (time.monotonic() - self.started)
        row: Dict[str, Any] = {
            "t_s": round(elapsed, 1),
            "segment": self.segment_index,
            "rss_mb": round(rss_mb, 2),
            "handles": handles,
            "threads": self.proc.num_threads(),
            "errors": self.errors,
        }
        if self._api_poller is not None:
            row.update(self._api_poller.counters())
        if self._tracemalloc is not None:
            row["traced_mb"] = round(self._tracemalloc.get_traced_memory()[0] / CB, 2)
        # 界面侧指标全部容错读取：控件改名不该让长跑脚本崩
        win = self.win
        if win is not None:
            try:
                snapshot = win._worker.stats_snapshot()
                row["fps"] = round(float(snapshot.fps), 2)
                row["rx_frames"] = int(snapshot.rx_frames)
                row["tx_frames"] = int(snapshot.tx_frames)
                row["bad_frames"] = int(snapshot.bad_frames)
                rtt = snapshot.rtt_recent_avg_ms
                if rtt is None:
                    rtt = snapshot.rtt_avg_ms
                row["rtt_ms"] = round(float(rtt), 2) if rtt is not None else None
                row["connected"] = int(bool(win._worker.connected))
            except Exception as exc:  # noqa: BLE001
                self._note_error("snapshot.worker", exc)
            for key, getter in (
                ("trace_frames", lambda: len(win._worker.trace)),
                ("plot_points", lambda: int(win._plot.point_count)),
                ("buffer_points", lambda: len(win._buffer)),
                ("log_rows", lambda: int(win._log._view.blockCount())),
            ):
                try:
                    row[key] = getter()
                except Exception as exc:  # noqa: BLE001
                    self._note_error(f"snapshot.{key}", exc)
        return row

    def sample(self, event: str = "", extra_ms: Optional[float] = None) -> Dict[str, Any]:
        row = self._snapshot()
        row["event"] = event
        if extra_ms is not None:
            row["render_ms"] = round(extra_ms, 2)
        else:
            row["render_ms"] = self._measure_render()
        self.recorder.write(row)
        try:
            update_segment_from_row(self.checkpoint, row)
            save_checkpoint(self.state_path, self.checkpoint)
        except Exception as exc:  # noqa: BLE001 - 状态写失败不能中断采样
            self._note_error("checkpoint.write", exc)
        return row

    def _finish_segment(self, reason: str) -> None:
        try:
            finish_segment(self.checkpoint, reason)
            save_checkpoint(self.state_path, self.checkpoint)
        except Exception as exc:  # noqa: BLE001
            self._note_error("checkpoint.finish", exc)

    def _measure_render(self) -> Optional[float]:
        """显式重绘一次并计时（与 pressure_test 同口径，10 s 一次不扰动节拍）。"""
        if self.win is None:
            return None
        try:
            started = time.perf_counter()
            self.win._plot.render_now()
            return round((time.perf_counter() - started) * 1000.0, 2)
        except Exception as exc:  # noqa: BLE001
            self._note_error("render", exc)
            return None

    # ---- tracemalloc 分代对比 ----

    def _take_tm_snapshot(self, at_s: float) -> None:
        """按计划取一份 tracemalloc 快照（不阻塞事件循环，单次几十 ms）。"""
        if self._tracemalloc is None:
            return
        try:
            snap = self._tracemalloc.take_snapshot()
            current, peak = self._tracemalloc.get_traced_memory()
            self._tm_snapshots.append((float(at_s), snap, current / CB, peak / CB))
            self.sample(f"tracemalloc@{at_s:g}")
        except Exception as exc:  # noqa: BLE001
            self._note_error("tracemalloc.snapshot", exc)

    def _write_tm_diff(self) -> None:
        """把首末快照按分配点对比，Top 20 写盘；分配器噪声会散，真泄漏会指到行。"""
        if not self._tm_snapshots:
            return
        self._tm_diff_path = os.path.splitext(self.csv_path)[0] + (
            f"-seg{self.segment_index:02d}" if self.segment_index > 1 else ""
        ) + ".tracemalloc.txt"
        path = self._tm_diff_path
        lines = [
            "# tracemalloc 分代对比",
            f"# 进程 {os.getpid()} · 快照 {len(self._tm_snapshots)} 份",
        ]
        for at_s, _snap, current_mb, peak_mb in self._tm_snapshots:
            lines.append(f"# t=+{at_s:g}s 已跟踪 {current_mb:.2f} MB（峰值 {peak_mb:.2f} MB）")
        if len(self._tm_snapshots) >= 2:
            first = self._tm_snapshots[0]
            last = self._tm_snapshots[-1]
            gained = last[2] - first[2]
            span_s = max(last[0] - first[0], 1e-9)
            lines += [
                "",
                f"## 首末对比：+{first[0]:g}s → +{last[0]:g}s（{span_s / 60.0:.1f} min）",
                f"已跟踪内存 {first[2]:.2f} → {last[2]:.2f} MB（{gained:+.2f} MB，"
                f"{gained * 3600.0 / span_s:+.1f} MB/h）",
                "",
                "Top 20 分配点（按净增长字节）：",
            ]
            try:
                stats = last[1].compare_to(first[1], "lineno")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"对比失败：{type(exc).__name__}: {exc}")
                stats = []
            shown = 0
            for stat in stats:
                if stat.size_diff <= 0:
                    continue
                shown += 1
                if shown > 20:
                    break
                site = stat.traceback.format()[-1].strip() if stat.traceback else "(unknown)"
                lines.append(
                    f"{shown:>2}. {stat.size_diff / 1024.0:+9.1f} KiB "
                    f"({stat.count_diff:+d} 块) {site}"
                )
            if shown == 0:
                lines.append("（没有净增长的分配点）")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    # ---- 负载动作 ----

    def _tick_param(self) -> None:
        if self.mode == "baseline" or self.win is None:
            return
        # 两档交替：PID_SET 与 SP_SET 走同一条 send 路径，但参数不同
        self._param_phase = (self._param_phase + 1) % 4
        values = (1.0, 1.5, 2.0, 1.5)[self._param_phase]
        try:
            self.win._param._kp.setValue(values)
            self.win._param._ki.setValue(0.02 + 0.01 * self._param_phase)
            if self._param_phase % 2 == 0:
                self.win._param._send_pid()
            else:
                self.win._param._sp.setValue(25.0 + float(self._param_phase))
                self.win._param._send_sp()
            self._param_sent += 1
            self.sample("param")
        except Exception as exc:  # noqa: BLE001
            self._note_error("param", exc)

    def _tick_step_start(self) -> None:
        if self.mode == "baseline" or self.win is None:
            return
        try:
            self.win._step._start_step()
            self._steps += 1
            self.sample("step-start")
            # 按设定时长自动停止：阶跃命令本身带保持时长，这里再显式 STOP，
            # 让"停止"也走一遍真实下发路径（同时给曲线留一段完整响应）。
            self._timers.append(
                _single_shot(self._tick_step_stop, int(self.args.step_hold_s * 1000))
            )
        except Exception as exc:  # noqa: BLE001
            self._note_error("step-start", exc)

    def _tick_step_stop(self) -> None:
        if self.mode == "baseline" or self.win is None:
            return
        try:
            self.win._step._stop_step()
            self.sample("step-stop")
        except Exception as exc:  # noqa: BLE001
            self._note_error("step-stop", exc)

    def _tick_reconnect(self) -> None:
        if self.mode == "baseline" or self.win is None:
            return
        try:
            self.win._connect_btn.click()          # 断开
            self.sample("disconnect")
            self._timers.append(
                _single_shot(lambda: self._reconnect_back(), 3000)
            )
        except Exception as exc:  # noqa: BLE001
            self._note_error("disconnect", exc)

    def _reconnect_back(self) -> None:
        try:
            self.win._connect_btn.click()          # 重连
            self._reconnects += 1
            self.sample("reconnect")
        except Exception as exc:  # noqa: BLE001
            self._note_error("reconnect", exc)

    # ---- API 轮询线程（卡73）----

    def _start_api_poller(self) -> None:
        """主窗口的 API 起来之后，才把轮询线程挂上（端口以实际绑定为准）。"""
        if not self.args.api:
            return
        port = int(getattr(self.win, "_api_port", 0) or 0) if self.win is not None else 0
        if port <= 0:
            self._note_error(
                "api.start",
                RuntimeError("本地 API 未启动（端口 0）：本轮无法验证 API 长跑"),
            )
            return
        self._api_port = port
        self._api_base = f"http://127.0.0.1:{port}"
        stem = os.path.splitext(os.path.abspath(self.csv_path))[0]
        if self.segment_index > 1:
            stem += f"-seg{self.segment_index:02d}"
        self._api_events_path = stem + ".api.csv"
        drift = stem + ".drift.jsonl"
        report_dir = stem + "-model_drift"
        rel_api = os.path.relpath(os.path.abspath(self._api_events_path), os.path.join(_HERE, ".."))
        self.current_segment["api_csv"] = rel_api
        save_checkpoint(self.state_path, self.checkpoint)
        self._api_poller = ApiPoller(
            self._api_base,
            str(self.args.api_token),
            self._api_events_path,
            poll_every=self.args.api_poll_every,
            write_every=self.args.api_write_every,
            ident_every=self.args.ident_every,
            ident_window_min=self.args.ident_window_min,
            drift_path=drift,
            report_dir=report_dir,
            started_at=self.started,
            deadline_s=self.run_duration_s,
        )
        self._api_poller.start()

    def _stop_api_poller(self) -> None:
        poller = self._api_poller
        if poller is None:
            return
        try:
            poller.stop()
            poller.join(timeout=3.0)
        except Exception as exc:  # noqa: BLE001
            self._note_error("api.stop", exc)
        # 线程已收口：把事件行拷出来留着做归纳（poller 自己不再被引用）
        try:
            self._api_rows = list(poller.rows)
        except Exception:  # noqa: BLE001
            self._api_rows = []
        self._api_poller = None

    # ---- 启动 / 收尾 ----

    def _shutdown(self) -> None:
        """按顺序拆掉负载，别让后台线程往已删除的 QObject 上 emit。

        踩过的坑：直接 ``app.quit()`` 后在解释器退出阶段由 Qt 析构窗口，
        通信线程还在读帧，``frameReceived.emit`` 抛 "Signal source has been
        deleted"——控制台里一条吓人的 Traceback，数据其实没问题。这里显式
        先停下层、再停界面、最后 deleteLater + 抽事件循环，把顺序钉死。
        """
        for timer in self._timers:
            try:
                timer.stop()
            except Exception:  # pragma: no cover
                pass
        self._stop_api_poller()
        win = self.win
        if win is None:
            return
        self._safe("stop_sim", win._stop_sim_engine)
        self._safe("worker_close", win._worker.close)
        self._safe("window_close", win.close)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                if not getattr(win._worker, "connected", False):
                    break
            except Exception:  # noqa: BLE001
                break
            self.app.processEvents()
            time.sleep(0.05)
        try:
            win.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        self.app.processEvents()
        time.sleep(0.2)
        self.win = None

    def run(self) -> Dict[str, Any]:
        from PySide6.QtCore import QTimer  # noqa: PLC0415
        from PySide6.QtWidgets import QApplication  # noqa: PLC0415

        if not self.args.show:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

        if self.args.tracemalloc:
            import tracemalloc  # noqa: PLC0415

            tracemalloc.start(10)
            self._tracemalloc = tracemalloc

        # 配置隔离：长跑会写 ui 状态 / 预设，绝不能碰用户真实配置
        cfg_dir = os.path.dirname(os.path.abspath(self.csv_path))
        os.makedirs(cfg_dir, exist_ok=True)
        config_path = os.path.join(cfg_dir, "soak-config.json")
        os.environ["SERIALPID_CONFIG"] = config_path
        if self.args.api:
            # API 必须在主窗口构造之前就写进隔离配置里（配置只在启动时读一次）
            try:
                write_api_config(config_path, self.args.api_port, self.args.api_token)
            except Exception as exc:  # noqa: BLE001 - 配置写不进去也要让长跑继续
                self._note_error("api.config", exc)

        if not self.args.no_keep_awake:
            self.kept_awake = keep_awake()

        self.app = QApplication.instance() or QApplication([])
        from serialpid.gui.main_window import CHANNEL_SIM, MainWindow  # noqa: PLC0415

        self.win = MainWindow(show_onboarding=False)
        self.win.show()
        self.app.processEvents()

        # 连接模拟器：baseline 是空跑，不连；其余档位（soak / soak-30min）都连。
        # 不要拿 mode == "soak" 做判断——命名档位（--preset）的 mode 带后缀，会漏连。
        if not self.args.baseline:
            self.win._transport.setCurrentText(CHANNEL_SIM)
            self.app.processEvents()
            self._safe("connect", self.win._connect_btn.click)
            self._safe("heartbeat", lambda: self.win._worker.set_heartbeat(1.0, 3))
            self._start_api_poller()

        self.sample("start")
        if self._api_poller is not None:
            self.sample("api-start")

        if self._tracemalloc is not None and self.args.tracemalloc_snapshots:
            for token in str(self.args.tracemalloc_snapshots).split(","):
                token = token.strip()
                if not token:
                    continue
                try:
                    at_s = float(token)
                except ValueError:
                    self._note_error(
                        "tracemalloc.parse",
                        ValueError(f"分代快照时刻不是数字：{token!r}"),
                    )
                    continue
                if not (0.0 < at_s <= self.run_duration_s):
                    continue
                QTimer.singleShot(
                    int(at_s * 1000),
                    lambda at=at_s: self._safe(
                        "tracemalloc.snapshot", lambda: self._take_tm_snapshot(at)
                    ),
                )

        if self.args.warmup_s and self.args.warmup_s > 0:
            QTimer.singleShot(
                int(self.args.warmup_s * 1000),
                lambda: self._safe("warmup_end", lambda: self.sample("warmup-end")),
            )

        for interval, slot in (
            (self.args.sample_every, self.sample),
            (self.args.param_every, self._tick_param),
            (self.args.step_every, self._tick_step_start),
            (self.args.reconnect_every, self._tick_reconnect),
        ):
            if interval and interval > 0:
                timer = QTimer()
                timer.setInterval(max(1, int(interval * 1000)))
                timer.timeout.connect(lambda fn=slot: self._safe(fn.__name__, fn))
                timer.start()
                self._timers.append(timer)

        QTimer.singleShot(int(self.run_duration_s * 1000), self.app.quit)
        self.app.exec()

        self.sample("end")
        total_s = checkpoint_total_s(self.checkpoint)
        self._finish_segment("target" if total_s >= self.target_s - 1.0 else "ended_early")
        self._shutdown()
        self.recorder.close()

        meta: Dict[str, Any] = {
            "mode": self.mode,
            "started_at": time.strftime(
                "%Y-%m-%d %H:%M:%S",
                time.localtime(time.time() - self.run_duration_s),
            ),
            "duration_s": round(self.target_s, 1),
            "wall_s": round(self.run_duration_s, 1),
            "segment": self.segment_index,
            "segments": len(self.checkpoint.get("segments", [])),
            "segmented": len(self.checkpoint.get("segments", [])) > 1,
            "target_s": round(self.target_s, 1),
            "checkpoint": os.path.relpath(
                os.path.abspath(self.state_path), os.path.join(_HERE, "..")
            ),
            "segment_warmup_s": self.args.segment_warmup_s,
            "sample_every": self.args.sample_every,
            "warmup_s": self.args.warmup_s,
            "csv": os.path.relpath(os.path.abspath(self.csv_path), os.path.join(_HERE, "..")),
            "errors_log": os.path.relpath(os.path.abspath(self.errors_path), os.path.join(_HERE, "..")),
            "platform": platform.platform(),
            "python": platform.python_version(),
            "qt": _qt_version(),
            "params_sent": self._param_sent,
            "steps": self._steps,
            "reconnects": self._reconnects,
            "kept_awake": self.kept_awake,
            "tracemalloc": bool(self.args.tracemalloc),
            "load": (
                "空跑基线（无链路、无下发）"
                if self.mode == "baseline"
                else f"内置模拟器 20Hz 遥测；每 {self.args.param_every:g}s 调参、"
                f"每 {self.args.step_every:g}s 阶跃、每 {self.args.reconnect_every:g}s 断线重连"
                + (
                    f"；本地 API 每 {self.args.api_poll_every:g}s GET status+telemetry、"
                    f"每 {self.args.api_write_every:g}s 写参数、每 {self.args.ident_every:g}s 定时辨识"
                    if self.args.api
                    else ""
                )
            ),
            "api": (
                {
                    "base": self._api_base,
                    "port": self._api_port,
                    "token_required": bool(self.args.api_token),
                    "poll_every": self.args.api_poll_every,
                    "write_every": self.args.api_write_every,
                    "ident_every": self.args.ident_every,
                    "ident_window_min": self.args.ident_window_min,
                    "events_csv": (
                        os.path.relpath(os.path.abspath(self._api_events_path),
                                        os.path.join(_HERE, ".."))
                        if self._api_events_path else ""
                    ),
                }
                if self.args.api
                else {"enabled": False}
            ),
        }
        segmented = len(self.checkpoint.get("segments", [])) > 1
        if segmented:
            summary = summarize_segmented(
                self.recorder.rows, meta, self.checkpoint, self.args.segment_warmup_s
            )
            report_text = format_segmented_summary_md(meta, summary)
        else:
            summary = summarize(self.recorder.rows, meta)
            if self.args.api:
                summary["api"] = summarize_api(self._api_rows)
                summary["verdict"] = _overall_verdict(summary)
            report_text = format_summary_md(meta, summary)
        with open(self.summary_path, "w", encoding="utf-8") as fh:
            fh.write(report_text)
        self._write_tm_diff()
        if self._tm_diff_path:
            meta["tracemalloc_diff"] = os.path.relpath(
                os.path.abspath(self._tm_diff_path), os.path.join(_HERE, "..")
            )
        if self.args.json:
            with open(self.args.json, "w", encoding="utf-8") as fh:
                json.dump(summary, fh, ensure_ascii=False, indent=2)

        allow_sleep()
        print()
        print("=== 结果 ===")
        if segmented:
            print(
                f"模式 {self.mode} | 目标 {summary['target_s'] / 3600:.2f} h，"
                f"累计 {summary['duration_h']:.2f} h（{len(summary['segments'])} 段）"
                f" | {summary['verdict']}"
            )
            for seg in summary["segments"]:
                s = seg["summary"]
                print(
                    f"段 {seg['index']}：墙钟 {seg['wall_s'] / 3600:.2f} h / 判定 "
                    f"{s['duration_h']:.2f} h，RSS {s['rss']['start_mb']:.1f} → "
                    f"{s['rss']['end_mb']:.1f} MB（{s['rss']['slope_mb_per_hour']:.2f} MB/h）"
                    f" | 句柄 {s['handles']['verdict']} | 线程 {s['threads']['verdict']}"
                    f" | {s['verdict']}"
                )
        else:
            print(f"模式 {self.mode} | 墙钟 {self.run_duration_s / 3600:.2f} h，"
                  f"判定窗口 {summary['duration_h']:.2f} h | {summary['verdict']}")
            rss = summary["rss"]
            print(
                f"内存 {rss['start_mb']:.1f} → {rss['end_mb']:.1f} MB（峰值 {rss['peak_mb']:.1f}，"
                f"斜率 {rss['slope_mb_per_hour']:.2f} MB/h）| {rss['verdict']}"
            )
            print(
                f"句柄 {summary['handles']['start']} → {summary['handles']['end']}"
                f"（{summary['handles']['verdict']}）| 线程 {summary['threads']['start']} → "
                f"{summary['threads']['end']}（{summary['threads']['verdict']}）"
            )
            print(f"渲染：{summary['render_ms']['verdict']}")
            api = summary.get("api")
            if api:
                ident = api["ident"]
                print(
                    f"API：读 P95 {api['read_p95_ms']:.1f} ms、写 P95 {api['write_p95_ms']:.1f} ms"
                    f"（失败 status {api['kinds']['status']['fails']}+telemetry "
                    f"{api['kinds']['telemetry']['fails']} / 写 {api['kinds']['pid']['fails']}）"
                    if api["read_p95_ms"] is not None else "API：无有效调用"
                )
                print(f"辨识：{ident['runs']} 次，成功 {ident['ok']} 次（{api['verdict']}）")
        print(f"CSV {self.csv_path}")
        print(f"状态 {self.state_path}")
        print(f"报告 {self.summary_path}")
        return summary


def _single_shot(fn: Callable[[], None], delay_ms: int):
    from PySide6.QtCore import QTimer  # noqa: PLC0415

    timer = QTimer()
    timer.setSingleShot(True)
    timer.setInterval(int(delay_ms))
    timer.timeout.connect(fn)
    timer.start()
    return timer


def _qt_version() -> str:
    try:
        import PySide6  # noqa: PLC0415

        return str(PySide6.__version__)
    except Exception:  # pragma: no cover
        return "—"


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    _apply_preset(args, argv)
    duration_s = _duration_s(args)
    if duration_s <= 0:
        raise SystemExit("时长必须大于 0（--hours / --minutes / --seconds）")
    mode = _mode(args)
    run = SoakRun(args, duration_s, mode)
    run.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

