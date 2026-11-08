# -*- coding: utf-8 -*-
"""内嵌 AI 通道（card46）：本机 HTTP API，读遥测 / 帧日志 / CSV，写 PID 与 SP。

对外只暴露 :class:`serialpid.api.server.ApiServer` 与写入结果类型；
Qt 侧的接线在 ``serialpid.gui.api_bridge``，本包不导入 PySide6。
"""

from __future__ import annotations

from .server import (
    DEFAULT_IDENTIFY_WINDOW_S,
    DEFAULT_PORT,
    DEFAULT_TELEMETRY_LIMIT,
    IdentifyUnavailable,
    MAX_IDENTIFY_WINDOW_S,
    MAX_TELEMETRY_LIMIT,
    ApiBindError,
    ApiServer,
    WriteOutcome,
)

__all__ = [
    "ApiServer",
    "ApiBindError",
    "IdentifyUnavailable",
    "WriteOutcome",
    "DEFAULT_IDENTIFY_WINDOW_S",
    "DEFAULT_PORT",
    "DEFAULT_TELEMETRY_LIMIT",
    "MAX_IDENTIFY_WINDOW_S",
    "MAX_TELEMETRY_LIMIT",
]
