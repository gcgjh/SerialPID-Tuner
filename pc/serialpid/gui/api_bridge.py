# -*- coding: utf-8 -*-
"""HTTP API 的 Qt 适配层（card46）。

三件事在这里收口：

1. **读**：把通信核心的线程安全快照（``LinkStats`` / ``FrameTrace`` /
   ``TelemetryBuffer``）翻成 JSON 友好的字典，HTTP 线程直接调用；
2. **写**：把"下发"动作通过队列投递回 **Qt 主线程** 执行（HTTP 线程绝不
   碰界面对象），再回到 HTTP 线程等设备 ACK；
3. **ACK 归账**：``main_window._dispatch_frame`` 收到 ``PID_ACK`` 时调
   :meth:`note_pid_ack`，把等待中的写请求唤醒——与界面「下发 PID 参数」
   走的是同一条 ``ParamPanel.send_pid`` → ``CommCore.send`` → ACK 显示路径。

超时口径（卡片风险项）：等 ACK 默认 2 s；超时返回 504 而不是失败——
帧可能还在路上，结果未知时让调用方去查 ``/api/status``，不要让它重发。
"""

from __future__ import annotations

import math
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, QTimer

from ..api.server import ApiServer, IdentifyUnavailable, WriteOutcome
from ..config import DEFAULT_PARAM_LIMITS
from ..csv_export import render_telemetry_csv
from ..frame_trace import DIR_LABELS
from ..model_drift import now_iso, read_records, summarize
from ..protocol import ProtocolError, pack_pid_set, pack_sp_set

#: 等 ACK 的默认超时（秒）：卡片指定 2 s
DEFAULT_WRITE_TIMEOUT_S = 2.0
#: 主线程投递作业的等待上限：主线程卡住时不要拖死 HTTP 线程
MAIN_THREAD_DISPATCH_TIMEOUT_S = 3.0
#: 下发动作投递到主线程的轮询间隔（毫秒）
_JOB_POLL_MS = 10
#: SP 生效的判定容差：设备回显是 f32，留一点数值余量
_SP_TOLERANCE = 0.01


class DisconnectedError(RuntimeError):
    """写请求到达时链路未连接（映射 409）。"""


def _finite_json(value: Any) -> Any:
    """把 NaN / Inf 换成 ``None``，其余结构原样返回。

    辨识段里 ``delta_u`` / ``delta_y`` 在"窗口从第一拍就开始变化、没有阶跃前
    基线"时会是 NaN；服务端用 ``allow_nan=False`` 序列化，NaN 会让整个
    ``/api/model/identify`` 变成 500。这里只清理**辨识结果**，不改变其他端点
    "NaN 状态就是 500" 的口径。
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite_json(item) for item in value]
    return value


def _same_pid_params(
    requested: Tuple[float, ...], echoed: Tuple[float, float, float, float]
) -> bool:
    """ACK 回显是否就是这笔请求下发的那组值。

    设备回显来自 f32 打包，所以按相对容差比；``requested`` 为空（历史对象）
    时不做匹配，保持旧的"任何 PID_ACK 都算"行为，避免误伤。
    """
    if not requested:
        return True
    if len(requested) != 4:
        return False
    for want, got in zip(requested, echoed):
        if abs(float(got) - float(want)) > max(1e-6, abs(float(want)) * 1e-4):
            return False
    return True


class MainThreadDispatchError(RuntimeError):
    """下发动作没能在主线程及时执行（映射 504）。"""


@dataclass
class _PendingWrite:
    """一笔等待设备应答的写请求。"""

    kind: str                       # "pid" / "sp"
    event: threading.Event
    baseline_samples: int = 0
    target_sp: float = 0.0
    #: pid 请求下发的四个值：只有回显与之一致的 PID_ACK 才算这笔请求的结果。
    #: 否则人工点一次「下发 PID 参数」的 ACK 会被 HTTP 线程当成自己的成功。
    requested: Tuple[float, float, float, float] = ()
    outcome: Optional[WriteOutcome] = None


class ApiBridge(QObject):
    """``ApiServer`` 的运行时实现 + 主线程投递器。

    构造必须在 GUI 线程完成（QTimer 归属创建线程）。测试可直接替换
    ``window._worker``：所有读写都按调用时刻现取，不缓存旧对象。
    """

    def __init__(self, window, parent=None) -> None:
        super().__init__(parent if parent is not None else window)
        self._window = window
        self._server: Optional[ApiServer] = None
        self._write_timeout = DEFAULT_WRITE_TIMEOUT_S
        self._pending_lock = threading.Lock()
        self._pending: Optional[_PendingWrite] = None
        self._write_lock = threading.Lock()
        self._last_ack: Optional[Dict[str, Any]] = None
        self._last_ack_at = 0.0
        #: card58：最近一次辨识结果（POST /api/model/identify 或界面「立即辨识」写入）
        self._identify_lock = threading.Lock()
        self._last_identify: Optional[Dict[str, Any]] = None
        self._started_at = time.monotonic()
        # 界面输入框的值必须由 GUI 线程读出后缓存，HTTP 线程只读缓存，
        # 否则就是"HTTP 线程碰 Qt 对象"——卡片红线。
        self._ui_lock = threading.Lock()
        self._ui_params: Dict[str, Optional[float]] = {
            "kp": None, "ki": None, "kd": None, "sp": None
        }
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(500)
        self._ui_timer.timeout.connect(self._snapshot_ui_params)
        self._ui_timer.start()
        self._snapshot_ui_params()
        self._jobs: "queue.Queue[Tuple[Any, tuple, threading.Event, dict]]" = queue.Queue()
        self._job_timer = QTimer(self)
        self._job_timer.setInterval(_JOB_POLL_MS)
        self._job_timer.timeout.connect(self._drain_jobs)
        self._job_timer.start()

    # ---- 生命周期 ---------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._server is not None and self._server.running

    @property
    def port(self) -> int:
        return self._server.port if self._server is not None else 0

    @property
    def port_note(self) -> str:
        """端口顺延说明（8321 被占时由服务端填），供启动日志使用。"""
        return getattr(self._server, "port_note", "") if self._server is not None else ""

    def set_write_timeout(self, seconds: float) -> float:
        """命令级等待改档时同步 API 504 口径；只影响后续请求，不重发。"""
        self._write_timeout = max(float(seconds), 0.1)
        return self._write_timeout

    def start(
        self,
        port: int,
        token: str = "",
        *,
        write_timeout: float = DEFAULT_WRITE_TIMEOUT_S,
    ) -> int:
        """启动服务，返回实际端口（占用时自动顺延）。失败抛 ``ApiBindError``。"""
        if self._server is not None and self._server.running:
            return self._server.port
        self._write_timeout = max(float(write_timeout), 0.1)
        server = ApiServer(self, port=int(port), token=token)
        actual = server.start()
        self._server = server
        # 服务重启时再把主线程定时器拉起来；stop() 会停掉它们，
        # 避免 API 关闭后每 500 ms 仍读一次界面、窗口销毁后还留 QTimer 回调。
        self._ui_timer.start()
        self._job_timer.start()
        self._snapshot_ui_params()
        return actual

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.stop()
        self._ui_timer.stop()
        self._job_timer.stop()
        # 还没等到应答的写请求立刻收口，别让 HTTP 线程白等到超时
        with self._pending_lock:
            pending, self._pending = self._pending, None
        if pending is not None:
            pending.outcome = self._unknown_outcome(
                "API 已关闭，下发结果未知"
            )
            pending.event.set()

    def __del__(self) -> None:  # pragma: no cover - 解释器退出时兜底
        try:
            self.stop()
        except Exception:  # noqa: BLE001
            pass

    # ---- ApiRuntime：读取 -------------------------------------------------

    @property
    def param_limits(self) -> Dict[str, Dict[str, float]]:
        limits = getattr(self._window, "_param_limits", None)
        if isinstance(limits, dict) and limits:
            return limits
        return DEFAULT_PARAM_LIMITS

    def status(self) -> Dict[str, Any]:
        worker = getattr(self._window, "_worker", None)
        buffer = getattr(self._window, "_buffer", None)
        connected = bool(getattr(worker, "connected", False))
        link = self._link_dict(worker)
        samples = buffer.samples() if buffer is not None else []
        rate_hz = 0.0
        if len(samples) >= 2:
            dt = samples[-1].t_ms - samples[-2].t_ms
            if dt > 0:
                rate_hz = 1000.0 / dt
        return {
            "ok": True,
            "connected": connected,
            "channel": self._channel_dict(),
            "params": self._params_dict(),
            "link": link,
            "samples": len(samples),
            "rate_hz": round(rate_hz, 2),
            "last_sample": (
                {
                    "t_ms": int(samples[-1].t_ms),
                    "sp": self._num(samples[-1].sp),
                    "pv": self._num(samples[-1].pv),
                    "out": self._num(samples[-1].out),
                    "err": self._num(samples[-1].err),
                }
                if samples
                else None
            ),
            "fw_version": getattr(self._window, "_fw_ver", None),
            "uptime_s": round(time.monotonic() - self._started_at, 1),
            "last_error": getattr(self._window, "_last_open_error", "") or None,
        }

    def telemetry(self, limit: int) -> List[Dict[str, Any]]:
        buffer = getattr(self._window, "_buffer", None)
        if buffer is None:
            return []
        return [
            {
                "t_ms": int(s.t_ms),
                "sp": self._num(s.sp),
                "pv": self._num(s.pv),
                "out": self._num(s.out),
                "err": self._num(s.err),
            }
            for s in buffer.tail(limit)
        ]

    def telemetry_csv(self) -> bytes:
        buffer = getattr(self._window, "_buffer", None)
        samples = buffer.samples() if buffer is not None else []
        return render_telemetry_csv(samples)

    def frames(self, limit: int) -> List[Dict[str, Any]]:
        worker = getattr(self._window, "_worker", None)
        trace = getattr(worker, "trace", None)
        if trace is None:
            return []
        entries = trace.snapshot()
        if limit > 0:
            entries = entries[-int(limit):]
        result: List[Dict[str, Any]] = []
        for entry in entries:
            try:
                summary = entry.describe()
            except Exception:  # noqa: BLE001 - 单帧解析失败也要留在日志里
                summary = "（解析失败，见 payload 十六进制）"
            result.append(
                {
                    "t_ms": int(entry.t_ms),
                    "dir": entry.direction,          # docs/AI_API.md 的字段名
                    "direction": entry.direction,    # 同一值，保留直白字段名
                    "dir_label": DIR_LABELS.get(entry.direction, entry.direction),
                    "type": int(entry.pkt_type),
                    "name": entry.name,
                    "len": len(entry.payload),
                    "payload": entry.payload.hex(),
                    "summary": summary,
                }
            )
        return result

    def model(self, limit: int = 10) -> Dict[str, Any]:
        """读定时辨识器写的漂移记录（只读，不触发辨识、不改任何参数）。"""
        try:
            records = read_records(limit=limit)
        except OSError as exc:
            return {
                "available": False,
                "count": 0,
                "latest": None,
                "history": [],
                "identify": None,
                "message": f"漂移记录读取失败：{exc}"[:200],
            }
        summary = summarize(records)
        if not summary["available"]:
            summary["message"] = (
                "还没有模型漂移记录；运行 tools/model_tracker.py --once 采集一次"
            )
        # card58：最近一次辨识结果（内存里的优先，否则从漂移记录最后一条摊平）。
        # 只读缓存，**不**在这里跑一次辨识——GET 不该有计算副作用。
        summary["identify"] = self.last_identify() or self._identify_from_drift(summary)
        return summary

    # ---- 辨识（card58）：纯计算，只读遥测快照 ---------------------------------

    def last_identify(self) -> Optional[Dict[str, Any]]:
        """本进程内最近一次辨识结果（``POST /api/model/identify`` 或界面触发）。"""
        with self._identify_lock:
            return dict(self._last_identify) if self._last_identify else None

    def identify(
        self,
        *,
        window_s: Optional[float] = None,
        start_ms: Optional[int] = None,
        end_ms: Optional[int] = None,
        model: str = "auto",
        smooth: int = 5,
    ) -> Dict[str, Any]:
        """从遥测缓冲里取一段数据做一次辨识。

        * 只读 ``TelemetryBuffer`` 的线程安全快照，**不**碰串口、**不**写任何设备参数；
        * 没有样本 -> :class:`IdentifyUnavailable`（服务端映射 409）；
        * 指定的时间段里没有样本 -> ``ValueError``（映射 400，属于调用方范围写错）；
        * 数据够但质量不够 -> 照常返回 ``not_identifiable``，**不给参数**。
        """
        buffer = getattr(self._window, "_buffer", None)
        all_samples = buffer.samples() if buffer is not None else []
        if not all_samples:
            raise IdentifyUnavailable(
                "遥测缓冲里没有任何样本，无法辨识（界面还没连接 / 还没开始采集）"
            )

        picked, requested = self._pick_samples(all_samples, window_s, start_ms, end_ms)
        return self._identify_picked(picked, requested, str(model), int(smooth))

    def _pick_samples(
        self,
        all_samples: List[Any],
        window_s: Optional[float],
        start_ms: Optional[int],
        end_ms: Optional[int],
    ) -> Tuple[List[Any], Dict[str, Any]]:
        """按"最近 window_s 秒"或"start_ms..end_ms"挑一段样本（卡88 复用）。"""
        if start_ms is not None and end_ms is not None:
            picked = [s for s in all_samples if start_ms <= int(s.t_ms) <= end_ms]
            if not picked:
                raise ValueError(
                    f"指定时间段 [{int(start_ms)}, {int(end_ms)}] ms 内没有遥测样本；"
                    f"当前缓冲覆盖 {int(all_samples[0].t_ms)}–{int(all_samples[-1].t_ms)} ms"
                )
            requested = {"start_ms": int(start_ms), "end_ms": int(end_ms)}
        else:
            span_ms = float(window_s or 0.0) * 1000.0
            last_t = int(all_samples[-1].t_ms)
            cutoff = last_t - span_ms
            picked = [s for s in all_samples if int(s.t_ms) >= cutoff] if span_ms > 0 else list(all_samples)
            if not picked:
                raise ValueError("窗口内没有遥测样本")
            requested = {"window_s": float(window_s or 0.0)}
        if len(picked) < 2:
            raise ValueError(f"窗口内只有 {len(picked)} 个样本，至少要 2 个才能辨识")
        return picked, requested

    def _series_from_picked(self, picked: List[Any]):
        """样本 -> ``ident.Series``（辨识与瞬态扫描共用同一条数据准备路径）。"""
        from ..ident import series_from_arrays

        t = [int(s.t_ms) / 1000.0 for s in picked]
        out = [float(s.out) for s in picked]
        pv = [float(s.pv) for s in picked]
        sp_values = [self._num(s.sp) for s in picked]
        sp = None if any(v is None for v in sp_values) else sp_values
        return series_from_arrays(t, out, pv, sp, t_unit="s", name="telemetry-window")

    def _identify_picked(
        self,
        picked: List[Any],
        requested: Dict[str, Any],
        model: str,
        smooth: int,
    ) -> Dict[str, Any]:
        """对已选好的样本跑一次辨识并写入缓存（卡88 的"辨识"一步）。"""
        from ..ident import IdentConfig, IdentDataError, identify_series

        series = self._series_from_picked(picked)
        config = IdentConfig(model=str(model), smooth=int(smooth))
        try:
            result = identify_series(series, config)
        except IdentDataError as exc:
            raise ValueError(f"数据不满足辨识前提：{exc}") from None

        payload = self._identify_payload(result, picked, requested, str(model), int(smooth))
        with self._identify_lock:
            self._last_identify = payload
        return payload

    def suggest(
        self,
        *,
        refresh: bool = False,
        window_s: Optional[float] = None,
        start_ms: Optional[int] = None,
        end_ms: Optional[int] = None,
        model: str = "auto",
        smooth: int = 5,
        level: str = "中",
        form: str = "simc",
    ) -> Dict[str, Any]:
        """卡88：辨识 → IMC 三档 → 建议报告（**只读**，绝不写设备）。

        * ``refresh=True``：现场从遥测缓冲取数跑一次辨识（用户点"生成建议"＝显式动作），
          顺带做一次瞬态扫描；没有样本时抛 :class:`IdentifyUnavailable`（映射 409）；
        * ``refresh=False``：只读本进程最近一次辨识缓存（``GET /api/suggest`` 走这条，
          保证 GET 没有计算副作用），没有缓存就返回 ``available=False`` 的报告。
        """
        from ..auto_tune_suggest import build_suggestion, summarize_transients

        transient = None
        if refresh:
            buffer = getattr(self._window, "_buffer", None)
            all_samples = buffer.samples() if buffer is not None else []
            if not all_samples:
                raise IdentifyUnavailable(
                    "遥测缓冲里没有任何样本，无法生成建议（界面还没连接 / 还没开始采集）"
                )
            picked, requested = self._pick_samples(all_samples, window_s, start_ms, end_ms)
            try:
                transient = summarize_transients(self._series_from_picked(picked))
            except Exception as exc:  # noqa: BLE001 - 扫描失败只降级为"未执行"
                transient = {"count": 0, "segments": [], "error": str(exc)[:120]}
            payload = self._identify_picked(picked, requested, str(model), int(smooth))
        else:
            payload = self.last_identify()

        current = self.status().get("params")
        report = build_suggestion(payload, current, level=str(level), form=str(form),
                                 transient=transient)
        report = _finite_json(report)
        # 卡92（B1）：只有"用户显式生成"这一次才追加历史（GET 只读，不记）。
        # 记录失败不许毁掉这次建议：带上错误说明，报告照常给。
        if refresh and report.get("available"):
            try:
                from ..suggest_history import append_report

                report["history_path"] = append_report(report)
            except Exception as exc:  # noqa: BLE001
                report["history_error"] = str(exc)[:120]
        return report

    def suggest_history(self, limit: int = 10) -> Dict[str, Any]:
        """卡92：读建议历史 + 漂移/建议叠加序列（纯读盘，不触发辨识、不写设备）。"""
        from ..suggest_history import overlay, read_records, summarize

        records = read_records(limit=limit)
        summary = summarize(records)
        summary["overlay"] = overlay(records)
        summary["limit"] = int(limit)
        if not summary["available"]:
            summary["message"] = (
                "还没有建议历史；在「建议 · 只读链」点一次「生成建议」就会记一条"
            )
        return _finite_json(summary)

    def suggest_compare(self, limit: int = 10, level: str = "中") -> Dict[str, Any]:
        """card98：建议比较（纯读两份 JSONL + 当前参数，**不**触发辨识、不下发）。"""
        from ..model_drift import read_records as read_drift
        from ..suggest_compare import compare
        from ..suggest_history import read_records as read_suggest

        raw = read_suggest(limit=limit)
        drift_limit = max(20, int(limit) * 4)
        drift = read_drift(limit=drift_limit)
        current = None
        try:
            current = self.status().get("params")
        except Exception:  # noqa: BLE001 - 状态读失败只降级为“当前未知”
            current = None
        report = compare(raw, drift, current=current, level=level)
        if not report.get("available"):
            report["message"] = "还没有建议历史；先点「生成建议」积累至少两次。"
        return _finite_json(report)

    def _identify_payload(
        self,
        result,
        samples,
        requested: Dict[str, Any],
        model: str,
        smooth: int,
    ) -> Dict[str, Any]:
        """把 ``IdentResult`` 翻成 API/界面共用的字典（不含逐点残差数组）。"""
        status = str(result.status)
        usable = status in ("ok", "low_confidence")
        params = None
        if usable and isinstance(result.params, dict):
            params = {
                "gain": result.params.get("gain"),
                "tau1_s": result.params.get("tau1_s"),
                "tau2_s": result.params.get("tau2_s"),
                "delay_s": result.params.get("delay_s"),
            }
        residual = None
        if result.residuals is not None and len(result.residuals):
            values = [abs(float(r)) for r in result.residuals]
            residual = {
                "points": len(values),
                "rmse": None if result.rmse is None else round(float(result.rmse), 6),
                "max_abs": round(max(values), 6),
            }
        start_ms = int(samples[0].t_ms)
        end_ms = int(samples[-1].t_ms)
        return _finite_json({
            "available": True,
            "source": "session",
            "at": now_iso(),
            "status": status,
            "identifiable": usable,
            "kind": result.kind,
            "family": result.kind,
            "params": params,
            "confidence": {
                "r2": None if result.r2 is None else round(float(result.r2), 6),
                "rmse": None if result.rmse is None else round(float(result.rmse), 6),
                "n": int(result.n),
                "dt_s": round(float(result.dt_s), 6),
                "smooth": int(result.smooth),
            },
            "residual": residual,
            "window": {
                "source": "telemetry",
                "requested": requested,
                "rows": len(samples),
                "duration_s": round((end_ms - start_ms) / 1000.0, 3),
                "start_ms": start_ms,
                "end_ms": end_ms,
            },
            "segment": result.segment,
            "models_tried": result.models_tried,
            "notes": list(result.notes),
            "reason": result.reason,
            "engine": {"model": model, "smooth": smooth},
        })

    @staticmethod
    def _identify_from_drift(summary: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """漂移记录最后一条 -> 与 ``identify`` 同形的 ``identify`` 块。"""
        latest = summary.get("latest")
        if not isinstance(latest, dict):
            return None
        model = latest.get("model") if isinstance(latest.get("model"), dict) else latest
        status = str(latest.get("status") or "")
        usable = status in ("ok", "low_confidence")
        params = None
        if usable:
            params = {
                "gain": model.get("gain"),
                "tau1_s": model.get("tau1_s"),
                "tau2_s": model.get("tau2_s"),
                "delay_s": model.get("delay_s"),
            }
        return {
            "available": True,
            "source": "drift",
            "at": latest.get("recorded_at"),
            "status": status or None,
            "identifiable": usable,
            "kind": model.get("family"),
            "family": model.get("family"),
            "params": params,
            "confidence": {"r2": model.get("r2"), "rmse": model.get("rmse")},
            "residual": None,
            "window": {"source": "drift_record"},
            "segment": None,
            "models_tried": [],
            "notes": [],
            "reason": str(latest.get("reason") or ""),
            "engine": {"model": "auto", "smooth": None},
        }

    # ---- ApiRuntime：写入 -------------------------------------------------
    def write_pid(self, kp: float, ki: float, kd: float, sp: float) -> WriteOutcome:
        with self._write_lock:
            try:
                pending = self._call_in_main(
                    self._begin_pid, (kp, ki, kd, sp), MAIN_THREAD_DISPATCH_TIMEOUT_S
                )
            except DisconnectedError:
                return WriteOutcome(409, self._not_connected_body())
            except MainThreadDispatchError as exc:
                return WriteOutcome(504, self._timeout_body(str(exc)))
            except (ProtocolError, OverflowError, ValueError) as exc:
                return WriteOutcome(
                    400, {"ok": False, "error": "invalid_param", "message": str(exc)}
                )
            if not pending.event.wait(self._write_timeout):
                with self._pending_lock:
                    if self._pending is pending:
                        self._pending = None
                return WriteOutcome(
                    504,
                    self._unknown_outcome(
                        f"已下发，{self._write_timeout:g} s 内没等到 PID_ACK"
                    ).body,
                )
            assert pending.outcome is not None
            return pending.outcome

    def write_sp(self, sp: float) -> WriteOutcome:
        with self._write_lock:
            try:
                pending = self._call_in_main(
                    self._begin_sp, (sp,), MAIN_THREAD_DISPATCH_TIMEOUT_S
                )
            except DisconnectedError:
                return WriteOutcome(409, self._not_connected_body())
            except MainThreadDispatchError as exc:
                return WriteOutcome(504, self._timeout_body(str(exc)))
            except (ProtocolError, OverflowError, ValueError) as exc:
                return WriteOutcome(
                    400, {"ok": False, "error": "invalid_param", "message": str(exc)}
                )
            deadline = time.monotonic() + self._write_timeout
            while time.monotonic() < deadline:
                if self._sp_confirmed(pending):
                    return WriteOutcome(
                        200,
                        {
                            "ok": True,
                            "accepted": True,
                            "sp": pending.target_sp,
                            "confirmed_by": "telemetry",
                            "message": f"遥测已回显 SP={pending.target_sp:g}（SP_SET 无独立 ACK）",
                        },
                    )
                time.sleep(0.02)
            return WriteOutcome(
                504,
                self._unknown_outcome(
                    f"已下发 SP={sp:g}，{self._write_timeout:g} s 内没看到遥测回显"
                    "（SP_SET 没有独立 ACK；结果未知请查 /api/status 的 params）"
                ).body,
            )

    # ---- ACK 归账（由 main_window 的帧分发调用，GUI 线程） ----------------

    def note_pid_ack(self, kp: float, ki: float, kd: float, sp: float, result: int) -> None:
        """收到 ``PID_ACK``：更新「最近一次 ACK」并唤醒等待中的写请求。"""
        accepted = int(result) == 0
        record = {
            "kp": float(kp),
            "ki": float(ki),
            "kd": float(kd),
            "sp": float(sp),
            "result": int(result),
            "accepted": accepted,
            "at": time.monotonic(),
        }
        self._last_ack = record
        self._last_ack_at = record["at"]
        body = {
            "ok": accepted,
            "accepted": accepted,
            "kp": float(kp),
            "ki": float(ki),
            "kd": float(kd),
            "sp": float(sp),
            "result": int(result),
        }
        if not accepted:
            body["error"] = "device_rejected"
            body["message"] = f"设备拒绝（PID_ACK result={int(result)}），参数未生效"
        with self._pending_lock:
            pending = self._pending
        if pending is None or pending.kind != "pid":
            return
        if not _same_pid_params(pending.requested, (kp, ki, kd, sp)):
            # 这条 ACK 属于另一次写入（多半是人工点了「下发 PID 参数」）：
            # 记进「最近一次 ACK」供 /api/status 用，但**不**替 API 那笔请求结账。
            return
        pending.outcome = WriteOutcome(200 if accepted else 400, body)
        with self._pending_lock:
            if self._pending is pending:
                self._pending = None
        pending.event.set()

    # ---- 主线程投递 -------------------------------------------------------

    def _call_in_main(self, fn, args: tuple, timeout: float):
        """把 ``fn(*args)`` 投到主线程执行并等结果；主线程自己调用时直接执行。"""
        if threading.current_thread() is threading.main_thread():
            return fn(*args)
        box: Dict[str, Any] = {}
        event = threading.Event()
        self._jobs.put((fn, args, event, box))
        if not event.wait(timeout):
            raise MainThreadDispatchError(
                f"下发动作 {timeout:g} s 内没有在主线程执行（界面卡住或正在退出）"
            )
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _drain_jobs(self) -> None:
        while True:
            try:
                fn, args, event, box = self._jobs.get_nowait()
            except queue.Empty:
                return
            try:
                box["value"] = fn(*args)
            except BaseException as exc:  # noqa: BLE001 - 异常要原样交回 HTTP 线程
                box["error"] = exc
            finally:
                event.set()

    # ---- 写请求的两段式：主线程里"检查连接 + 登记 + 下发" -----------------

    def _begin_pid(self, kp: float, ki: float, kd: float, sp: float) -> _PendingWrite:
        worker = getattr(self._window, "_worker", None)
        if not bool(getattr(worker, "connected", False)):
            raise DisconnectedError("未连接")
        # 先做 float32 有限性校验：宁可 400，也不要把 inf 打进串口
        pack_pid_set(kp, ki, kd, sp)
        pending = _PendingWrite(
            kind="pid",
            event=threading.Event(),
            requested=(float(kp), float(ki), float(kd), float(sp)),
        )
        with self._pending_lock:
            self._pending = pending
        try:
            self._window._param.send_pid(kp, ki, kd, sp)
        except Exception:
            with self._pending_lock:
                if self._pending is pending:
                    self._pending = None
            raise
        return pending

    def _begin_sp(self, sp: float) -> _PendingWrite:
        worker = getattr(self._window, "_worker", None)
        if not bool(getattr(worker, "connected", False)):
            raise DisconnectedError("未连接")
        pack_sp_set(sp)
        buffer = getattr(self._window, "_buffer", None)
        baseline = len(buffer) if buffer is not None else 0
        pending = _PendingWrite(
            kind="sp", event=threading.Event(), baseline_samples=baseline, target_sp=float(sp)
        )
        with self._pending_lock:
            self._pending = pending
        try:
            self._window._param.send_sp(sp)
        except Exception:
            with self._pending_lock:
                if self._pending is pending:
                    self._pending = None
            raise
        return pending

    def _sp_confirmed(self, pending: _PendingWrite) -> bool:
        buffer = getattr(self._window, "_buffer", None)
        if buffer is None:
            return False
        if len(buffer) <= pending.baseline_samples:
            return False
        latest = buffer.last()
        if latest is None:
            return False
        return abs(latest.sp - pending.target_sp) <= max(
            _SP_TOLERANCE, abs(pending.target_sp) * 1e-4
        )

    # ---- 快照辅助 ---------------------------------------------------------

    def _link_dict(self, worker) -> Dict[str, Any]:
        try:
            snapshot = worker.stats_snapshot()
        except Exception:  # noqa: BLE001 - 统计读取失败不该让 /api/status 500
            return {"quality": "unknown", "quality_reason": "统计不可用"}
        return {
            "quality": snapshot.quality,
            "quality_reason": snapshot.quality_reason,
            "rx_frames": int(snapshot.rx_frames),
            "tx_frames": int(snapshot.tx_frames),
            "bad_frames": int(snapshot.bad_frames),
            "lost_frames": int(snapshot.lost_frames),
            "fps": round(float(snapshot.fps), 2),
            "rtt_last_ms": snapshot.rtt_last_ms,
            "rtt_avg_ms": snapshot.rtt_avg_ms,
            "rtt_max_ms": snapshot.rtt_max_ms,
            "jitter_ms": snapshot.jitter_ms,
            "heartbeat_misses": int(snapshot.heartbeat_misses),
            "uptime_s": round(float(snapshot.uptime_s), 1),
        }

    def _channel_dict(self) -> Dict[str, Any]:
        args = getattr(self._window, "_reconnect_args", None)
        result: Dict[str, Any] = {"kind": None, "target": None, "baud": None}
        if isinstance(args, (tuple, list)) and len(args) == 3:
            result["kind"], result["target"], result["baud"] = args[0], args[1], args[2]
        return result

    def _params_dict(self) -> Dict[str, Any]:
        """当前生效参数：优先最近一次 ACK 的回显，没有 ACK 就用界面输入框值。"""
        with self._pending_lock:
            last = self._last_ack
        if last is not None:
            return {
                "kp": last["kp"],
                "ki": last["ki"],
                "kd": last["kd"],
                "sp": last["sp"],
                "source": "ack",
                "result": last["result"],
                "age_s": round(time.monotonic() - self._last_ack_at, 1),
            }
        values: Dict[str, Any] = {"kp": None, "ki": None, "kd": None, "sp": None}
        with self._ui_lock:
            values.update(self._ui_params)
        values.update({"source": "ui", "result": None, "age_s": None})
        return values

    def _snapshot_ui_params(self) -> None:
        """GUI 线程：把四个输入框的当前值抄进缓存（HTTP 线程只读这份）。"""
        panel = getattr(self._window, "_param", None)
        if panel is None:
            return
        try:
            values = {
                "kp": float(panel._kp.value()),
                "ki": float(panel._ki.value()),
                "kd": float(panel._kd.value()),
                "sp": float(panel._sp.value()),
            }
        except Exception:  # noqa: BLE001 - 面板销毁过程中读不到就保持上一份
            return
        with self._ui_lock:
            self._ui_params.update(values)

    @staticmethod
    def _num(value: Any) -> Any:
        """非有限浮点转 ``None``：JSON 里不能出现 NaN / Infinity。"""
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    # ---- 固定响应体 -------------------------------------------------------

    @staticmethod
    def _not_connected_body() -> Dict[str, Any]:
        return {
            "ok": False,
            "error": "not_connected",
            "message": "上位机未连接设备，参数没有下发。请先在串口 / TCP 通道点「连接」",
        }

    @staticmethod
    def _timeout_body(message: str) -> Dict[str, Any]:
        return {
            "ok": False,
            "error": "dispatch_timeout",
            "message": message,
            "hint": "结果未知，请查 GET /api/status",
        }

    @staticmethod
    def _unknown_outcome(message: str) -> WriteOutcome:
        return WriteOutcome(
            504,
            {
                "ok": False,
                "error": "ack_timeout",
                "message": message,
                "hint": "等待超时不等于失败：帧可能还在路上，结果未知。"
                "命令级等待器给出的细节是“已下发、未收到确认”，同样不会自动重发；"
                "请查 GET /api/status 再决定是否重发",
            },
        )
