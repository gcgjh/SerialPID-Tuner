# -*- coding: utf-8 -*-
"""本机 HTTP API（card46）：只绑 127.0.0.1，读快照 / 写参数。

设计口径（与卡片一致，改代码前先读这一节）：

* **只读端点**直接消费线程安全快照（遥测缓冲、链路统计、帧日志），
  HTTP 线程不碰任何 Qt 对象；
* **写端点**不在本模块里碰串口，交给 ``runtime.write_pid / write_sp``：
  GUI 适配层把"下发"投递回主线程，再回到 HTTP 线程等 ACK（2 s 超时）；
* **没有原始帧写入端点**。参数必须逐个通过有限性与量程校验后才打包，
  这是第二入口，不是后门（真机 ``Kp=1e9`` 被接受已经证明核心侧不设量程）；
* 状态码映射固定：200 已接受 / 400 参数或请求非法 / 401 token 不对 /
  404 未知端点 / 405 方法不对 / 409 未连接 / 413 请求体过大 /
  501 二期功能未实现 / 504 等 ACK 超时（结果未知）。

线程模型：``ThreadingHTTPServer`` + 守护线程；每个请求一个 handler 线程，
``shutdown()`` 后线程自行退出。``stop()`` 可重复调用。
"""

from __future__ import annotations

import hmac
import json
import logging
import math
import socket
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Protocol
from urllib.parse import parse_qs, urlsplit

from ..protocol import ProtocolError, pack_pid_set, pack_sp_set

#: 默认端口（卡片指定）
DEFAULT_PORT = 8321
#: 端口被占用时向后顺延的最大次数（8321 → 8340）
PORT_FALLBACK_ATTEMPTS = 20
#: 停止服务时等在处理的请求自己退出连接的最长秒数（见 server_close 的注释）
_CONNECTION_DRAIN_S = 1.0

#: 遥测默认条数与上限（卡片：默认 100、上限 5000）
DEFAULT_TELEMETRY_LIMIT = 100
MAX_TELEMETRY_LIMIT = 5000
#: 帧日志默认条数与上限（环形缓冲默认 2000，给到 5000 也不会越界）
DEFAULT_FRAME_LIMIT = 100
MAX_FRAME_LIMIT = 5000
#: /api/model 默认返回的漂移历史条数（只读摘要，不需要全量）
DEFAULT_MODEL_HISTORY_LIMIT = 10
MAX_MODEL_HISTORY_LIMIT = 100
#: /api/suggest/history 默认 / 上限（建议是用户动作产生的，量本来就小）
DEFAULT_SUGGEST_HISTORY_LIMIT = 10
MAX_SUGGEST_HISTORY_LIMIT = 200
#: /api/suggest/compare 默认 / 上限（同历史；只读比较，不新增记录）
DEFAULT_SUGGEST_COMPARE_LIMIT = DEFAULT_SUGGEST_HISTORY_LIMIT
MAX_SUGGEST_COMPARE_LIMIT = MAX_SUGGEST_HISTORY_LIMIT

#: POST /api/model/identify 的默认数据窗口（最近多少秒遥测）
DEFAULT_IDENTIFY_WINDOW_S = 120.0
#: 单次辨识可指定的最长窗口（秒）：再长也只是抽稀到 900 点，没有信息增益
MAX_IDENTIFY_WINDOW_S = 3600.0
#: 支持的模型族（与 serialpid.ident.IdentConfig.model 同源）
IDENTIFY_MODELS = ("auto", "fopdt", "sopdt")
#: 平滑窗口上限（拍）：窗口开到几百拍会把阶跃前沿抹平，结果更不可信
MAX_IDENTIFY_SMOOTH = 121
#: POST /api/model/identify 允许出现的键（其它一律 400，避免"拼错键被静默忽略"）
IDENTIFY_KEYS = ("window_s", "start_ms", "end_ms", "model", "smooth")

#: 请求体上限（POST 只收四个数，64 KiB 足够；挡住误发的巨型 payload）
MAX_BODY_BYTES = 64 * 1024
#: JSON 最大嵌套层数（含最外层对象/数组）。Python 3.13.3 的 C JSON 解析器
#: 对超深嵌套可能不抛 RecursionError 而是直接 abort 整个进程；64 KiB 体积
#: 上限拦不住"几百字节、几千层"的 payload，所以必须在进解析器前做深度预检。
JSON_MAX_NESTING = 64
#: 深嵌套拒绝的机器码（与其它错误码同为 snake_case，便于客户端按码分支）
JSON_TOO_DEEP_ERROR = "json_nesting_too_deep"
#: 拒绝超大请求体时最多再读掉多少字节：不读完成就 close 会直接发 RST，
#: 客户端连 413 都看不到（Windows 上表现为 WinError 10053）。上限防止被拖成长连接。
#: 必须覆盖常见误发体量（测试真发 10 MB）：上限小于请求体时服务端读一半就回 413
#: 并 close，客户端仍在 sendall 剩余部分，macOS/Linux 上直接 EPIPE，413 也读不到。
MAX_BODY_DISCARD_BYTES = 16 * 1024 * 1024
#: 丢弃超大请求体时的单次读取块大小
_DISCARD_CHUNK = 64 * 1024

_LOG = logging.getLogger("serialpid.api")


class _BodyTooLarge(ValueError):
    """``Content-Length`` 超上限：单独一类，便于"先丢包再回 413"。"""

    def __init__(self, length: int) -> None:
        super().__init__(f"请求体 {length} 字节超过上限 {MAX_BODY_BYTES} 字节")
        self.length = length


class JsonNestingTooDeep(ValueError):
    """请求体 JSON 嵌套超过 :data:`JSON_MAX_NESTING` 层（进解析器前就被拦下）。"""


class IdentifyUnavailable(RuntimeError):
    """运行时没有可辨识的数据（buffer 为空 / 采集未开始）——映射 409。

    与"数据不够、判不可辨识"不是一回事：后者仍返回 200 + ``not_identifiable``，
    因为那是对**已有数据**的诚实结论；这里连一段数据都没有，属于前置条件缺失。
    """


#: 500 的固定文案：不含异常类名、异常文本、绝对路径、栈帧。
#: 排障信息只进服务端日志（``_LOG.exception``），不出现在响应体里。
INTERNAL_ERROR_BODY = {
    "ok": False,
    "error": "internal",
    "message": "服务端内部错误，本次请求未完成；详情见上位机日志（logger serialpid.api）",
    "hint": "重试 GET /api/status 确认服务仍在；持续出现请带上时间点反馈",
}


class ApiBindError(RuntimeError):
    """所有候选端口都绑定失败（通常是被别的程序占满或防火墙拦截）。"""


def _port_in_use(port: int) -> bool:
    """探测回环端口是否已有程序在监听。

    Windows 上 ``SO_REUSEADDR`` 的语义与 POSIX 不同：即使另一个进程正
    监听该端口，``bind`` 依然可能**成功**（随后两边的请求都归先来的那个
    进程处理）。只靠 ``bind`` 判占用，在 Windows 上会得到"启动成功但外部
    AI 的请求全打到别的程序"这种最难查的结果。因此先做一次 connect 探测：
    能连上就是被占用，拒绝连接才视为空闲。
    """
    if port <= 0:
        return False
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.05)
    try:
        return probe.connect_ex(("127.0.0.1", int(port))) == 0
    finally:
        probe.close()


@dataclass
class WriteOutcome:
    """写端点的结果：HTTP 状态码 + 直接回给客户端的 JSON。"""

    status: int
    body: Dict[str, Any]


@dataclass
class RawBody:
    """非 JSON 的响应体（CSV 端点用）：直接按给定 MIME 类型发出。"""

    content_type: str
    data: bytes


class ApiRuntime(Protocol):
    """GUI 适配层要实现的最小接口（见 ``serialpid.gui.api_bridge``）。"""

    #: {kp/ki/kd/sp: {"min":..,"max":..}}，与界面输入框同源（config.param_limits）
    param_limits: Dict[str, Dict[str, float]]

    def status(self) -> Dict[str, Any]: ...

    def telemetry(self, limit: int) -> List[Dict[str, Any]]: ...

    def telemetry_csv(self) -> bytes: ...

    def frames(self, limit: int) -> List[Dict[str, Any]]: ...

    def write_pid(self, kp: float, ki: float, kd: float, sp: float) -> WriteOutcome: ...

    def write_sp(self, sp: float) -> WriteOutcome: ...

    # -- 可选能力（card58）------------------------------------------------
    #: 最近一次辨识结果（``GET /api/model`` 的 ``identify`` 字段）；
    #: 没有实现时该字段为 ``None``，不影响旧的 ``latest`` / ``history``。
    # def last_identify(self) -> Optional[Dict[str, Any]]: ...
    #: 触发一次辨识（**纯计算**，不下发任何设备参数）。
    # def identify(self, *, window_s, start_ms, end_ms, model, smooth) -> Dict[str, Any]: ...

    # -- 可选能力（card88）------------------------------------------------
    #: 建议报告（辨识 → IMC 三档 → 报告）。``refresh=False`` 时**只读**
    #: 最近一次辨识缓存（``GET /api/suggest`` 走这条），绝不触发辨识或写设备。
    # def suggest(self, *, refresh: bool = False, level: str = "中",
    #             form: str = "simc") -> Dict[str, Any]: ...

    # -- 可选能力（card92 / B1）------------------------------------------
    #: 建议历史 + 漂移/建议叠加序列（``GET /api/suggest/history``）；
    #: 只读 JSONL，不触发辨识、不下发。
    # def suggest_history(self, limit: int = 10) -> Dict[str, Any]: ...

    # -- 可选能力（card98 / B2）------------------------------------------
    #: 建议比较：新鲜度、漂移一致性、当前参数距离（``GET /api/suggest/compare``）；
    #: 只读两份 JSONL，不触发辨识、不下发。
    # def suggest_compare(self, limit: int = 10, level: str = "中") -> Dict[str, Any]: ...


# ---------------------------------------------------------------------------
# JSON 入口（所有端点共用；解析前先做深度预检）
# ---------------------------------------------------------------------------


def _json_exceeds_nesting_limit(
    raw: bytes, limit: int = JSON_MAX_NESTING
) -> bool:
    """逐字节跟踪 ``{`` / ``[`` 的嵌套深度，超过 ``limit`` 立即返回。

    字符串字面量里的花括号不算深度（``"a{b}"`` 只是文本）；转义引号
    ``\\"`` 不结束字符串，``\\\\`` 之后的反斜杠才重新获得转义能力。
    只做深度判断，不做语法校验：括号不配对留给 ``json.loads`` 去报错。

    纯 Python 扫描一个 ≤64 KiB 的 body 是毫秒级；这里刻意不用正则，
    因为正则要同时处理转义、引号和两种括号，写错的代价是把合法请求误拒。
    """
    depth = 0
    in_string = False
    escaped = False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # double quote
                in_string = False
            continue
        if byte == 0x22:
            in_string = True
        elif byte == 0x7B or byte == 0x5B:  # { [
            depth += 1
            if depth > limit:
                return True
        elif byte == 0x7D or byte == 0x5D:  # } ]
            if depth > 0:
                depth -= 1
    return False


def safe_json_loads(body: bytes) -> Any:
    """唯一 JSON 解析入口：深度预检 → UTF-8 解码 → ``json.loads``。

    深度预检必须先于解析器执行：Python 3.13.3 的 ``_json`` C 解析器在
    超深嵌套时可能直接 abort（不抛 ``RecursionError``），任何 Python 侧
    ``except`` 都接不住。64 层对正常参数对象绰绰有余（实际只有 2 层）。
    """
    if not body:
        raise ValueError("请求体为空，需要 JSON 对象")
    if _json_exceeds_nesting_limit(body):
        raise JsonNestingTooDeep(
            f"请求体 JSON 嵌套超过 {JSON_MAX_NESTING} 层，请改为扁平对象"
        )
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"请求体不是合法 JSON：{exc}") from None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"请求体不是合法 JSON：{exc}") from None
    except RecursionError:
        # 预检已挡住超深 payload；这里只是防御性兜底（比如未来预检上限被调大）。
        raise JsonNestingTooDeep(
            f"请求体 JSON 嵌套超过 {JSON_MAX_NESTING} 层，请改为扁平对象"
        ) from None


# ---------------------------------------------------------------------------
# 参数校验（服务端是第二入口，必须自己守防线）
# ---------------------------------------------------------------------------


def _parse_number(raw: Any, name: str) -> float:
    """严格取数：拒绝 bool / 字符串 / NaN / inf，返回 float。

    字符串 ``"1e9"`` 也不收：外部 AI 该发数字，收了字符串就得替它猜格式，
    猜错一次就是一次"参数已接受"的假象。
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{name} 必须是数字，收到 {raw!r}")
    try:
        value = float(raw)
    except OverflowError:
        # 合法 JSON 里可以塞 400 位整数，`float()` 会抛 OverflowError。
        # 这是**调用方**输入的问题，必须是 400，不能漏成 500 + 异常文本。
        raise ValueError(f"{name} 数值过大，超出浮点可表示范围") from None
    if not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数值，收到 {raw!r}")
    return value


def _check_range(value: float, name: str, limits: Dict[str, Dict[str, float]]) -> None:
    """按界面同源量程判越界；缺该项配置时不拦（只留有限性防线）。"""
    rule = limits.get(name) if isinstance(limits, dict) else None
    if not isinstance(rule, dict):
        return
    try:
        low = float(rule["min"])
        high = float(rule["max"])
    except (KeyError, TypeError, ValueError):
        return
    if not (math.isfinite(low) and math.isfinite(high)):
        return
    if value < low or value > high:
        raise ValueError(
            f"{name}={value:g} 超出允许范围 [{low:g}, {high:g}]"
            "（与上位机输入框同源，可在 config.json 的 param_limits 调整）"
        )


def _validate_fields(
    body: Any, names: tuple, limits: Dict[str, Dict[str, float]]
) -> Dict[str, float]:
    """POST 体 -> 四个合法 float；任何一项不合法都抛 ``ValueError``（带原因）。"""
    if not isinstance(body, dict):
        raise ValueError("请求体必须是 JSON 对象，例如 {\"kp\":2.0,\"ki\":0.5,\"kd\":0.1,\"sp\":25.0}")
    values: Dict[str, float] = {}
    for name in names:
        if name not in body:
            raise ValueError(f"缺少字段 {name}")
        value = _parse_number(body[name], name)
        _check_range(value, name, limits)
        values[name] = value
    return values


def _parse_limit(
    query: Dict[str, List[str]],
    default: int,
    maximum: int,
    *,
    clamp: bool = True,
) -> int:
    raw = (query.get("limit") or [""])[0]
    if not raw:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"limit 必须是整数，收到 {raw!r}")
    if value <= 0:
        raise ValueError("limit 必须大于 0")
    if value > maximum and not clamp:
        raise ValueError(f"limit 不能超过 {maximum}")
    return min(value, maximum)


def _single(query: Dict[str, List[str]], key: str) -> Optional[str]:
    """取查询参数的第一个值（无参返回 ``None``；重复键只认第一个）。"""
    values = query.get(key) or []
    if not values:
        return None
    text = str(values[0]).strip()
    return text or None


def _parse_int_number(raw: Any, name: str) -> int:
    """整数型参数：拒绝 bool / 字符串 / 非有限浮点；浮点带小数位也不收。"""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{name} 必须是整数（毫秒时间戳或拍数），收到 {raw!r}")
    try:
        value = float(raw)
    except OverflowError:
        raise ValueError(f"{name} 数值过大") from None
    if not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数值，收到 {raw!r}")
    if value != int(value):
        raise ValueError(f"{name} 必须是整数，收到 {raw!r}")
    return int(value)


def _parse_identify_options(body: Any) -> Dict[str, Any]:
    """``POST /api/model/identify`` 的 body -> 运行时调用的关键字参数。

    允许两种窗口写法（互斥）：
    * ``{"window_s": 120}`` —— 最近 N 秒遥测；
    * ``{"start_ms": .., "end_ms": ..}`` —— 指定时间段（设备时间戳，毫秒）。
    ``model`` / ``smooth`` 可选；不传则用默认 ``auto`` / ``5``。
    """
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise ValueError(
            "请求体必须是 JSON 对象，例如 {\"window_s\":120} 或 "
            "{\"start_ms\":0,\"end_ms\":60000}"
        )
    unknown = [key for key in body if key not in IDENTIFY_KEYS]
    if unknown:
        raise ValueError(
            f"不认识的字段 {unknown}；允许：{list(IDENTIFY_KEYS)}"
            "（window_s 与 start_ms/end_ms 二选一）"
        )

    has_window = "window_s" in body
    has_range = "start_ms" in body or "end_ms" in body
    if has_window and has_range:
        raise ValueError("window_s 与 start_ms/end_ms 不能同时给，请二选一")

    options: Dict[str, Any] = {}
    if has_range:
        missing = [k for k in ("start_ms", "end_ms") if k not in body]
        if missing:
            raise ValueError(f"指定时间段要同时给 start_ms 与 end_ms，缺 {missing}")
        start = _parse_int_number(body["start_ms"], "start_ms")
        end = _parse_int_number(body["end_ms"], "end_ms")
        if start < 0 or end < 0:
            raise ValueError("start_ms / end_ms 必须是非负毫秒时间戳")
        if end <= start:
            raise ValueError(f"end_ms({end}) 必须大于 start_ms({start})")
        span_s = (end - start) / 1000.0
        if span_s > MAX_IDENTIFY_WINDOW_S:
            raise ValueError(
                f"时间段 {span_s:g} s 超过上限 {MAX_IDENTIFY_WINDOW_S:g} s"
            )
        if span_s < 1.0:
            raise ValueError(f"时间段 {span_s:g} s 太短，至少要 1 s")
        options["start_ms"] = start
        options["end_ms"] = end
    else:
        if has_window:
            window = _parse_number(body["window_s"], "window_s")
            if window < 1.0 or window > MAX_IDENTIFY_WINDOW_S:
                raise ValueError(
                    f"window_s={window:g} 超出允许范围 [1, {MAX_IDENTIFY_WINDOW_S:g}] s"
                )
            options["window_s"] = window
        else:
            options["window_s"] = DEFAULT_IDENTIFY_WINDOW_S

    model = body.get("model", "auto")
    if not isinstance(model, str):
        raise ValueError(f"model 必须是字符串，收到 {model!r}")
    model = model.strip().lower()
    if model not in IDENTIFY_MODELS:
        raise ValueError(f"model 只能是 {'/'.join(IDENTIFY_MODELS)}，收到 {model!r}")
    options["model"] = model

    if "smooth" in body:
        smooth = _parse_int_number(body["smooth"], "smooth")
        if smooth < 0 or smooth > MAX_IDENTIFY_SMOOTH:
            raise ValueError(
                f"smooth={smooth} 超出允许范围 [0, {MAX_IDENTIFY_SMOOTH}] 拍"
            )
        options["smooth"] = smooth
    else:
        options["smooth"] = 5
    return options


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------


class _ApiHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    #: socketserver 默认 backlog 只有 5：50 路并发 POST（硬门槛用例）在 Linux
    #: runner 上会溢出 accept 队列，多余的 SYN 走 1/3/7 s 重传，测试等到 25~30 s
    #: 仍收不齐。listen 队列放大到 128，让并发连接先排队而不是被内核丢掉。
    request_queue_size = 128

    def __init__(self, address, handler, app: "ApiServer"):
        self.app = app
        # 活动连接要显式记账。shutdown() 只停 accept 循环，已经进来的
        # keep-alive 连接仍会阻塞在 handler 的 readinto 里；server_close()
        # 时逐个 shutdown，让这些线程收到 EOF 自己退出，而不是留到
        # 解释器退出/GC 阶段被强拆（Windows + Qt 下会直接 Aborted）。
        self._connections: set = set()
        self._connections_lock = threading.Lock()
        super().__init__(address, handler)

    def process_request(self, request, client_address):  # noqa: D401 - socketserver 钩子
        with self._connections_lock:
            self._connections.add(request)
        try:
            super().process_request(request, client_address)
        except Exception:
            with self._connections_lock:
                self._connections.discard(request)
            raise

    def shutdown_request(self, request) -> None:
        with self._connections_lock:
            self._connections.discard(request)
        super().shutdown_request(request)

    def server_close(self) -> None:
        # 只 shutdown、不当场 close：请求线程正卡在 ``sendall``/``recv`` 上时，
        # 从本线程直接 ``close()`` 同一个 socket 是"一边用一边释放 fd"，
        # Windows 上实测会打出 ``Windows fatal exception: access violation``
        # （栈停在 socketserver 的 write，随后 Fatal Python error: Aborted，
        # 不是断言失败）。shutdown 只让阻塞的收发返回错误，fd 由请求线程自己在
        # ``shutdown_request`` 里关闭。
        with self._connections_lock:
            connections = list(self._connections)
        for request in connections:
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        # 给请求线程一点时间自己收尾；正常路径几十毫秒内就清空。
        deadline = time.monotonic() + _CONNECTION_DRAIN_S
        while time.monotonic() < deadline:
            with self._connections_lock:
                if not self._connections:
                    break
            time.sleep(0.01)
        # 仍留下的只在一种情况下出现：处理线程卡在别处（例如用户回调死锁）。
        # 这时候宁可漏一个 fd（进程内，daemon 线程）也不在别人的收发路径上 close。
        with self._connections_lock:
            self._connections.clear()
        super().server_close()


class _Handler(BaseHTTPRequestHandler):
    server_version = "SerialPID-Tuner-API/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # ---- 入口 -------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._serve("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._serve("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._serve("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._serve("DELETE")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._serve("OPTIONS")

    def log_message(self, fmt: str, *args: Any) -> None:
        # 默认会往 stderr 打印每一行请求；GUI 下没有控制台，改送 logger.debug。
        _LOG.debug("%s - %s", self.address_string(), fmt % args)

    # ---- 分发 -------------------------------------------------------------

    def _serve(self, method: str) -> None:
        app: ApiServer = self.server.app  # type: ignore[attr-defined]
        split = urlsplit(self.path)
        path = split.path.rstrip("/") or "/"
        query = parse_qs(split.query)

        if path.startswith("/api") and not app._authorized(self.headers):
            self._send_json(
                401,
                {
                    "ok": False,
                    "error": "unauthorized",
                    "message": "缺少或错误的 X-Token 头（config.json 的 http_api.token 非空时必填）",
                },
            )
            return

        try:
            body = self._read_body() if method == "POST" else b""
        except _BodyTooLarge as exc:
            # 先把超量部分有界地读掉再回 413：直接 close 会让客户端只看到连接重置
            self._discard_body(exc.length)
            self._send_json(
                413, {"ok": False, "error": "body_too_large", "message": str(exc)}
            )
            return
        except ValueError as exc:
            self._send_json(
                400, {"ok": False, "error": "bad_request", "message": str(exc)}
            )
            return

        if method == "POST" and body:
            mime = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if mime and mime != "application/json":
                # 不校验 Content-Type 时，本机任意网页都能用"简单请求"（text/plain
                # 体）无预检地 POST 进来，等于把写端点暴露给 CSRF。缺头仍放行
                # （curl / 极简客户端兼容），带头就只认 application/json。
                self._send_json(
                    400,
                    {
                        "ok": False,
                        "error": "unsupported_media_type",
                        "message": f"POST 请求体必须是 application/json，收到 {mime}",
                    },
                )
                return

        try:
            status, payload = app.dispatch(method, path, query, body)
        except Exception:  # noqa: BLE001 - 单个请求出错不能打死服务线程
            _LOG.exception("API 请求处理异常：%s %s", method, path)
            status, payload = 500, dict(INTERNAL_ERROR_BODY)
        if isinstance(payload, RawBody):
            self._send_raw(status, payload.content_type, payload.data)
        else:
            self._send_json(status, payload)

    def _discard_body(self, length: int) -> None:
        """有界地读掉被拒的请求体（最多 :data:`MAX_BODY_DISCARD_BYTES`）。"""
        remaining = min(max(int(length), 0), MAX_BODY_DISCARD_BYTES)
        try:
            self.connection.settimeout(2.0)
        except OSError:  # pragma: no cover - 套接字已断就没什么可读的
            return
        while remaining > 0:
            try:
                chunk = self.rfile.read(min(_DISCARD_CHUNK, remaining))
            except OSError:
                return
            if not chunk:
                return
            remaining -= len(chunk)

    def _read_body(self) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return b""
        try:
            length = int(raw_len)
        except (TypeError, ValueError):
            raise ValueError("Content-Length 不是整数")
        if length < 0:
            raise ValueError("Content-Length 为负")
        if length > MAX_BODY_BYTES:
            raise _BodyTooLarge(length)
        return self.rfile.read(length) if length else b""

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            # 运行时若混进 NaN/Infinity，序列化会在这里失败；绝不能让它无声断连
            _LOG.exception("API 响应序列化失败（状态码 %s），改回固定 500", status)
            status = 500
            body = json.dumps(INTERNAL_ERROR_BODY, ensure_ascii=False).encode("utf-8")
        self._send_raw(status, "application/json; charset=utf-8", body)

    def _send_raw(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # 本机浏览器可能直接打开 /api 响应：禁止 MIME 嗅探，避免 CSV 被当 HTML 执行
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True


class ApiServer:
    """本机 HTTP 服务：绑定、路由、鉴权、状态码都在这里。

    ``runtime`` 由 GUI 适配层提供；``port=0`` 让系统分配端口（测试用），
    否则从 ``port`` 起向后顺延最多 ``PORT_FALLBACK_ATTEMPTS`` 个。
    """

    def __init__(
        self,
        runtime: ApiRuntime,
        *,
        host: str = "127.0.0.1",
        port: int = DEFAULT_PORT,
        token: str = "",
        logger: Optional[logging.Logger] = None,
        fallback_attempts: int = PORT_FALLBACK_ATTEMPTS,
    ) -> None:
        if host != "127.0.0.1":
            # 卡片红线：调试工具不对外服务，绑定地址硬编码回环
            raise ValueError("API 只允许绑定 127.0.0.1")
        self.runtime = runtime
        self.host = host
        self.token = token or ""
        self._requested_port = int(port)
        self._fallback_attempts = max(int(fallback_attempts), 1)
        self._log = logger or _LOG
        self._server: Optional[_ApiHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.port: int = 0
        #: 端口顺延记录（启动日志与 /api/status 都会带上，别让用户猜为什么不是 8321）
        self.port_note: str = ""

    # ---- 生命周期 ---------------------------------------------------------

    @property
    def running(self) -> bool:
        with self._lock:
            return self._server is not None

    def start(self) -> int:
        """启动服务并返回实际端口；全部候选端口都占用时抛 :class:`ApiBindError`。"""
        with self._lock:
            if self._server is not None:
                return self.port
            last_error: Optional[OSError] = None
            attempts = 1 if self._requested_port == 0 else self._fallback_attempts
            for offset in range(attempts):
                candidate = self._requested_port + offset
                if candidate != 0:
                    # Windows 的 bind 不认"已被监听"（见 _port_in_use），单独探测
                    if _port_in_use(candidate):
                        last_error = OSError(f"端口 {candidate} 已被占用")
                        self._log.debug("端口 %s 已被监听，跳过", candidate)
                        continue
                try:
                    server = _ApiHTTPServer((self.host, candidate), _Handler, self)
                except OSError as exc:
                    last_error = exc
                    if candidate != 0:
                        self._log.debug("端口 %s 绑定失败：%s", candidate, exc)
                    continue
                self._server = server
                self.port = int(server.server_address[1])
                if offset:
                    self.port_note = (
                        f"端口 {self._requested_port} 被占用，已顺延到 {self.port}"
                    )
                elif self._requested_port == 0:
                    self.port_note = "端口由系统分配（0）"
                else:
                    self.port_note = ""
                self._thread = threading.Thread(
                    target=server.serve_forever,
                    kwargs={"poll_interval": 0.1},
                    name="serialpid-api",
                    daemon=True,
                )
                self._thread.start()
                self._log.info(
                    "API 已启动 http://%s:%s%s", self.host, self.port,
                    f"（{self.port_note}）" if self.port_note else "",
                )
                return self.port
        raise ApiBindError(
            f"端口 {self._requested_port}~{self._requested_port + attempts - 1} 全部绑定失败"
            f"（最后一个错误：{last_error}）。请先关闭占用该端口的程序，"
            "或在 config.json 的 http_api.port 换一个端口。"
        )

    def stop(self) -> None:
        """停止服务；可在未启动 / 重复调用时安全返回。"""
        with self._lock:
            server, thread = self._server, self._thread
            self._server = None
            self._thread = None
        if server is None:
            return
        try:
            server.shutdown()
        finally:
            server.server_close()
        if thread is not None:
            thread.join(timeout=1.0)
        self._log.info("API 已停止（原端口 %s）", self.port)

    def __enter__(self) -> "ApiServer":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    # ---- 鉴权 -------------------------------------------------------------

    def _authorized(self, headers: Any) -> bool:
        if not self.token:
            return True
        supplied = headers.get("X-Token")
        if not supplied:
            return False
        return hmac.compare_digest(str(supplied), self.token)

    # ---- 路由 -------------------------------------------------------------

    def dispatch(
        self,
        method: str,
        path: str,
        query: Dict[str, List[str]],
        body: bytes,
    ) -> tuple:
        """返回 ``(status, payload)``；路由与状态码的唯一实现。"""
        get_routes = {
            "/api/status": self._get_status,
            "/api/telemetry": self._get_telemetry,
            "/api/telemetry/csv": self._get_csv,
            "/api/frames": self._get_frames,
            "/api/model": self._get_model,
            "/api/suggest": self._get_suggest,
            "/api/suggest/history": self._get_suggest_history,
            "/api/suggest/compare": self._get_suggest_compare,
        }
        post_routes = {
            "/api/pid": self._post_pid,
            "/api/sp": self._post_sp,
            "/api/step": self._post_step,
            "/api/model/identify": self._post_identify,
        }

        if method == "GET":
            handler = get_routes.get(path)
            if handler is None:
                if path in post_routes:
                    return self._method_not_allowed("GET", "POST")
                return self._not_found(path)
            return handler(query)

        if method == "POST":
            handler = post_routes.get(path)
            if handler is None:
                if path in get_routes:
                    return self._method_not_allowed("POST", "GET")
                return self._not_found(path)
            return handler(body)

        if path in get_routes or path in post_routes:
            allowed = "GET" if path in get_routes else "POST"
            return self._method_not_allowed(method, allowed)
        return self._not_found(path)

    # ---- 读取端点 ---------------------------------------------------------

    def _get_status(self, _query: Dict[str, List[str]]) -> tuple:
        status = dict(self.runtime.status())
        status.setdefault("ok", True)
        status["api"] = {
            "host": self.host,
            "port": self.port,
            "token_required": bool(self.token),
            "port_note": self.port_note,
        }
        return 200, status

    def _get_telemetry(self, query: Dict[str, List[str]]) -> tuple:
        try:
            limit = _parse_limit(query, DEFAULT_TELEMETRY_LIMIT, MAX_TELEMETRY_LIMIT)
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid_limit", "message": str(exc)}
        samples = self.runtime.telemetry(limit)
        return 200, {
            "ok": True,
            "limit": limit,
            "count": len(samples),
            "samples": samples,
        }

    def _get_csv(self, _query: Dict[str, List[str]]) -> tuple:
        data = self.runtime.telemetry_csv()
        return 200, RawBody("text/csv; charset=utf-8", data)

    def _get_frames(self, query: Dict[str, List[str]]) -> tuple:
        try:
            limit = _parse_limit(query, DEFAULT_FRAME_LIMIT, MAX_FRAME_LIMIT)
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid_limit", "message": str(exc)}
        frames = self.runtime.frames(limit)
        return 200, {
            "ok": True,
            "limit": limit,
            "count": len(frames),
            "frames": frames,
        }

    def _get_model(self, query: Dict[str, List[str]]) -> tuple:
        """最近一次辨识结果 + 漂移历史摘要（只读；不触发任何辨识或写入）。"""
        try:
            limit = _parse_limit(
                query,
                DEFAULT_MODEL_HISTORY_LIMIT,
                MAX_MODEL_HISTORY_LIMIT,
            )
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid_limit", "message": str(exc)}
        getter = getattr(self.runtime, "model", None)
        if not callable(getter):
            return 200, {
                "ok": True,
                "available": False,
                "limit": limit,
                "count": 0,
                "latest": None,
                "history": [],
                "identify": None,
                "message": "当前运行时没有模型漂移记录",
            }
        payload = dict(getter(limit) or {})
        payload.setdefault("ok", True)
        payload.setdefault("available", bool(payload.get("latest")))
        payload.setdefault("limit", limit)
        payload.setdefault("history", [])
        payload.setdefault("count", len(payload["history"]))
        payload.setdefault("latest", None)
        # card58：最近一次辨识结果（内存里刚跑过的优先，否则由运行时从漂移记录取）。
        # 读端点只读缓存，**不**触发一次新的辨识——"打开面板"不该有计算副作用。
        if "identify" not in payload:
            last = getattr(self.runtime, "last_identify", None)
            try:
                payload["identify"] = last() if callable(last) else None
            except Exception:  # noqa: BLE001 - 辨识缓存读失败不该让 /api/model 500
                _LOG.exception("读取最近一次辨识结果失败")
                payload["identify"] = None
        return 200, payload

    def _get_suggest(self, query: Dict[str, List[str]]) -> tuple:
        """卡88：建议报告（**只读**）——只编排最近一次辨识缓存，绝不写设备。

        GET 不允许有计算副作用：这里**不**触发辨识、不碰串口。没有辨识缓存时
        返回 200 ``available=false``（说明要先跑一次辨识），而不是 409——这不是
        错误，只是还没输入。
        """
        level = _single(query, "level") or "中"
        form = _single(query, "form") or "simc"
        suggest = getattr(self.runtime, "suggest", None)
        if not callable(suggest):
            return 501, {
                "ok": False,
                "error": "not_implemented",
                "message": "当前运行时不提供建议链（界面未接辨识/IMC 引擎）",
            }
        try:
            result = dict(suggest(refresh=False, level=level, form=form) or {})
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid_param", "message": str(exc)}
        except Exception:  # noqa: BLE001 - 只读端点不该把栈暴露成 500
            _LOG.exception("生成建议报告失败")
            return 500, {
                "ok": False,
                "error": "suggest_failed",
                "message": "生成建议报告失败（详见服务端日志）",
            }
        result.setdefault("ok", True)
        result.setdefault("writes_device", False)
        result.setdefault("auto_apply", False)
        return 200, result

    def _get_suggest_history(self, query: Dict[str, List[str]]) -> tuple:
        """卡92：建议历史 + 漂移/建议叠加序列（**只读**盘，不触发辨识、不下发）。"""
        try:
            limit = _parse_limit(
                query,
                DEFAULT_SUGGEST_HISTORY_LIMIT,
                MAX_SUGGEST_HISTORY_LIMIT,
            )
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid_limit", "message": str(exc)}
        getter = getattr(self.runtime, "suggest_history", None)
        if not callable(getter):
            return 501, {
                "ok": False,
                "error": "not_implemented",
                "message": "当前运行时不提供建议历史（界面未接建议链）",
            }
        try:
            payload = dict(getter(limit) or {})
        except Exception:  # noqa: BLE001 - 坏记录被 read_records 跳过，这里只兜底层异常
            _LOG.exception("读取建议历史失败")
            return 500, {
                "ok": False,
                "error": "suggest_history_failed",
                "message": "读取建议历史失败（详见服务端日志）",
            }
        payload.setdefault("ok", True)
        payload.setdefault("available", bool(payload.get("count")))
        payload.setdefault("count", 0)
        payload.setdefault("history", [])
        payload.setdefault("overlay", {"count": 0, "points": [], "normalized": {}})
        payload.setdefault("limit", limit)
        payload.setdefault("writes_device", False)
        return 200, payload

    def _get_suggest_compare(self, query: Dict[str, List[str]]) -> tuple:
        """card98：建议比较（**只读**，不选择、不下发）。

        读建议历史 + 模型漂移两份 JSONL，算新鲜度、漂移一致性与当前参数距离。
        与 ``/api/suggest/history`` 一样，GET 不触发辨识、不追加记录。
        """
        from ..suggest_history import LEVELS

        level = _single(query, "level") or "中"
        if level not in LEVELS:
            return 400, {
                "ok": False,
                "error": "invalid_level",
                "message": f"level 必须是 {'/'.join(LEVELS)}，收到 {level!r}",
            }
        try:
            limit = _parse_limit(
                query,
                DEFAULT_SUGGEST_COMPARE_LIMIT,
                MAX_SUGGEST_COMPARE_LIMIT,
            )
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid_limit", "message": str(exc)}
        getter = getattr(self.runtime, "suggest_compare", None)
        if not callable(getter):
            return 501, {
                "ok": False,
                "error": "not_implemented",
                "message": "当前运行时不提供建议比较（界面未接建议链）",
            }
        try:
            payload = dict(getter(limit=limit, level=level) or {})
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid_param", "message": str(exc)}
        except Exception:  # noqa: BLE001 - 坏记录已跳过，这里只兜底层异常
            _LOG.exception("生成建议比较报告失败")
            return 500, {
                "ok": False,
                "error": "suggest_compare_failed",
                "message": "生成建议比较报告失败（详见服务端日志）",
            }
        payload.setdefault("ok", True)
        payload.setdefault("available", bool(payload.get("count")))
        payload.setdefault("count", 0)
        payload.setdefault("level", level)
        payload.setdefault("rows", [])
        payload.setdefault("latest", None)
        payload.setdefault("nearest", None)
        payload.setdefault("latest_distance", None)
        payload.setdefault("model_evolution", {})
        payload.setdefault("consistency", {})
        payload.setdefault("recommendation", {})
        payload.setdefault("writes_device", False)
        payload.setdefault("auto_apply", False)
        return 200, payload

    # ---- 写入端点 ---------------------------------------------------------

    def _load_json(self, body: bytes) -> Any:
        """写端点的统一 JSON 入口：只调 :func:`safe_json_loads`，禁止直调解析器。"""
        return safe_json_loads(body)

    def _post_pid(self, body: bytes) -> tuple:
        try:
            payload = self._load_json(body)
            values = _validate_fields(payload, ("kp", "ki", "kd", "sp"), self.runtime.param_limits)
            # protocol 层再守一道有限性 / float32 范围（服务端与界面同一条打包函数）
            pack_pid_set(values["kp"], values["ki"], values["kd"], values["sp"])
        except JsonNestingTooDeep as exc:
            return 400, {"ok": False, "error": JSON_TOO_DEEP_ERROR, "message": str(exc)}
        except (ValueError, ProtocolError) as exc:
            return 400, {"ok": False, "error": "invalid_param", "message": str(exc)}
        outcome = self.runtime.write_pid(
            values["kp"], values["ki"], values["kd"], values["sp"]
        )
        return outcome.status, outcome.body

    def _post_sp(self, body: bytes) -> tuple:
        try:
            payload = self._load_json(body)
            values = _validate_fields(payload, ("sp",), self.runtime.param_limits)
            pack_sp_set(values["sp"])
        except JsonNestingTooDeep as exc:
            return 400, {"ok": False, "error": JSON_TOO_DEEP_ERROR, "message": str(exc)}
        except (ValueError, ProtocolError) as exc:
            return 400, {"ok": False, "error": "invalid_param", "message": str(exc)}
        outcome = self.runtime.write_sp(values["sp"])
        return outcome.status, outcome.body

    def _post_step(self, _body: bytes) -> tuple:
        return 501, {
            "ok": False,
            "error": "not_implemented",
            "message": "/api/step 在卡 46 里标为可选（二期），当前版本未实现；"
            "阶跃测试请用界面「阶跃测试」面板。",
        }

    def _post_identify(self, body: bytes) -> tuple:
        """触发一次辨识：**纯计算**，只读遥测快照，碰不到串口、改不了参数。"""
        try:
            options = _parse_identify_options(self._load_json(body) if body else None)
        except JsonNestingTooDeep as exc:
            return 400, {"ok": False, "error": JSON_TOO_DEEP_ERROR, "message": str(exc)}
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid_param", "message": str(exc)}
        identify = getattr(self.runtime, "identify", None)
        if not callable(identify):
            return 501, {
                "ok": False,
                "error": "not_implemented",
                "message": "当前运行时不提供辨识能力（界面未接辨识引擎）",
            }
        try:
            result = dict(identify(**options) or {})
        except IdentifyUnavailable as exc:
            return 409, {
                "ok": False,
                "error": "not_connected",
                "message": str(exc),
                "hint": "先在界面点「连接」（或用内置模拟器跑起来）让遥测累积几分钟，再调辨识",
            }
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid_param", "message": str(exc)}
        result.setdefault("ok", True)
        result.setdefault("writes_device", False)
        return 200, result

    # ---- 错误响应 ---------------------------------------------------------

    def _not_found(self, path: str) -> tuple:
        return 404, {
            "ok": False,
            "error": "not_found",
            "message": f"未知端点 {path}；可用：GET /api/status、/api/telemetry、"
            "/api/telemetry/csv、/api/frames、/api/model、/api/suggest、"
            "/api/suggest/history、/api/suggest/compare；"
            "POST /api/pid、/api/sp、/api/model/identify",
        }

    def _method_not_allowed(self, method: str, allowed: str) -> tuple:
        return 405, {
            "ok": False,
            "error": "method_not_allowed",
            "message": f"{method} 不被支持，该端点只接受 {allowed}",
        }
