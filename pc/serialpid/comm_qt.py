"""CommCore 的 Qt 适配：把通信线程回调转成队列信号，供 UI 线程安全接收。

链路统计与帧日志挂在核心上（而不是信号里逐帧推给界面）：界面按自己的节奏
拉快照（1 Hz 足够），帧日志按需导出/回放，避免 20 Hz 遥测再叠加一路信号开销。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from .comm import CommCore
from .frame_trace import DEFAULT_CAPACITY, FrameTrace
from .link_stats import LinkSnapshot, LinkStats
from .protocol import PACKET_NAMES


class CommWorker(QObject):
    frameReceived = Signal(int, bytes)
    connectionChanged = Signal(bool, str)
    errorOccurred = Signal(str)
    #: 命令级等待超时（card77）：(命令名, 已等待毫秒)。只报告，不自动重发。
    pendingAckTimeout = Signal(str, int)

    def __init__(
        self,
        parent=None,
        *,
        heartbeat_interval: float = 0.0,
        heartbeat_max_missed: int = 3,
        idle_timeout: float = 1.0,
        trace_capacity: int = DEFAULT_CAPACITY,
        ack_timeout: float = 2.0,
    ) -> None:
        super().__init__(parent)
        self._trace = FrameTrace(capacity=trace_capacity)
        self._stats = LinkStats()
        self._core = CommCore(
            on_frame=lambda t, p: self.frameReceived.emit(t, p),
            on_connect=lambda ok, detail: self.connectionChanged.emit(ok, detail),
            on_error=self.errorOccurred.emit,
            on_ack_timeout=self._emit_ack_timeout,
            idle_timeout=idle_timeout,
            heartbeat_interval=heartbeat_interval,
            heartbeat_max_missed=heartbeat_max_missed,
            stats=self._stats,
            trace=self._trace,
            ack_timeout=ack_timeout,
        )

    def _emit_ack_timeout(self, pkt_type: int, waited_ms: int) -> None:
        name = PACKET_NAMES.get(pkt_type, f"0x{pkt_type:02X}")
        self.pendingAckTimeout.emit(name, int(waited_ms))

    def open(self, kind: str, target: str, baud: int = 115200, transport=None) -> bool:
        """``transport`` 给定时走进程内通道（内置模拟器），否则按 kind 现造。"""
        return self._core.open(kind, target, baud, transport=transport)

    def close(self) -> None:
        self._core.close()

    def send(self, pkt_type: int, payload: bytes = b"") -> None:
        self._core.send(pkt_type, payload)

    @property
    def connected(self) -> bool:
        return self._core.connected

    @property
    def heartbeat_interval(self) -> float:
        return self._core.heartbeat_interval

    @property
    def heartbeat_max_missed(self) -> int:
        return self._core.heartbeat_max_missed

    @property
    def idle_timeout(self) -> float:
        return self._core.idle_timeout

    @property
    def ack_timeout(self) -> float:
        return self._core.ack_timeout

    def set_ack_timeout(self, seconds: float) -> float:
        return self._core.set_ack_timeout(seconds)

    def set_heartbeat(self, interval_s: float, max_missed: int | None = None) -> tuple:
        """界面改心跳参数：原连接上立即生效，返回夹取后的 (间隔, 次数)。"""
        return self._core.set_heartbeat(interval_s, max_missed)

    def reset_stats(self) -> None:
        """清空链路统计（界面「统计清零」按钮走这里）。"""
        self._core.reset_stats()

    def stats_snapshot(self) -> LinkSnapshot:
        """当前链路质量快照（界面线程调用，线程安全）。"""
        return self._core.stats_snapshot()

    @property
    def trace(self) -> FrameTrace:
        return self._trace

    def export_trace_text(self) -> str:
        return self._trace.to_text()

    def export_trace_jsonl(self) -> str:
        return self._trace.to_jsonl()
