"""上位机数据模型与遥测缓冲。"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from typing import Deque, List, Optional


@dataclass
class PidParams:
    kp: float
    ki: float
    kd: float
    sp: float


@dataclass
class TelemetrySample:
    t_ms: int
    sp: float
    pv: float
    out: float
    err: float


class TelemetryBuffer:
    """定长遥测环形缓冲；线程追加由通信线程完成，读取在 UI 线程。

    卡 46 起多了一个读者：本机 HTTP API 的请求线程会在任意时刻取快照。
    追加与快照因此统一走一把锁——``deque`` 自身虽然对 ``append`` 是原子的，
    但 ``list(deque)`` 在并发追加时可能抛 ``RuntimeError``，也不能让
    HTTP 线程读到"表头一半旧一半新"的序列。
    """

    def __init__(self, max_len: int = 20000) -> None:
        self._buf: Deque[TelemetrySample] = deque(maxlen=max_len)
        self._lock = threading.Lock()

    def append(self, sample: TelemetrySample) -> None:
        with self._lock:
            self._buf.append(sample)

    def samples(self) -> List[TelemetrySample]:
        with self._lock:
            return list(self._buf)

    def tail(self, limit: int) -> List[TelemetrySample]:
        """最近 ``limit`` 条（时间升序）；HTTP 端点用，避免整缓冲复制。"""
        count = max(int(limit), 0)
        with self._lock:
            if count == 0:
                return []
            if count >= len(self._buf):
                return list(self._buf)
            return list(self._buf)[-count:]

    def last(self) -> Optional[TelemetrySample]:
        with self._lock:
            return self._buf[-1] if self._buf else None

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._buf)
