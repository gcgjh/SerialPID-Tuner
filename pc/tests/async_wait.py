"""异步收敛断言工具（卡48）：轮询等待 + 失败自带线程栈。

为什么要有这个模块
------------------
偶发失败的共同形态是「用固定等待或即时断言去度量异步收敛」：

* ``time.sleep(0.5)`` 之后断言"线程已经退出"——负载高时线程还没被调度；
* 立刻 ``threading.enumerate()`` 断言"进程里没有某类线程"——这一瞬间别的
  用例起的同类线程、以及刚收到停止信号还在 sleep 切片里的线程都会撞进来。

两种写法的失败读数与"真泄漏"几乎无法区分，团队就会养成"重跑就好"的习惯，
而这类用例守护的恰恰是最重要的性质（线程退出、资源不泄漏）。

这里把正确写法收成三个函数：:func:`poll_until` / :func:`wait_threads_dead` /
:func:`thread_dump`。判据永远落在**调用方手里那个具体对象**（实例级），
等待永远是有界轮询（默认 50 ms 一次），超时失败时把当时的线程栈一起交出去。

注意：这里的 ``timeout_s`` 是"允许多久收敛"，不是"等这么久再断言"。
如果轮询结果显示线程真要好几次才退出，那是产品问题，应当转 BUGS 去查，
不要靠继续加时限把测试哄绿。
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from typing import Callable, Iterable, List, Optional, Sequence

#: 轮询间隔：50 ms。比 Qt 事件循环一个 tick 长一点，又短到不会掩盖真实延迟。
DEFAULT_POLL_S = 0.05

#: 默认收敛上限：3 s。SimEngine 的 sleep 切片 ≤10 ms、stop() 自己 join 1 s，
#: 3 s 已经覆盖了"被负载饿住但确实会退出"的情形；超过它就是真残留。
DEFAULT_TIMEOUT_S = 3.0


def poll_until(
    predicate: Callable[[], bool],
    timeout_s: float = DEFAULT_TIMEOUT_S,
    *,
    interval_s: float = DEFAULT_POLL_S,
    pump: Optional[Callable[[float], None]] = None,
) -> bool:
    """轮询 ``predicate`` 直到为真或超时；返回最终是否为真。

    ``pump`` 给 Qt 用例用：每轮拿它推进一次事件循环（``app.processEvents()``
    加短睡），否则界面驱动的状态根本不会往前走。纯线程场景可以不传。
    """
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while True:
        if predicate():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if pump is not None:
            pump(min(interval_s, remaining))
        else:
            time.sleep(min(interval_s, remaining))


def wait_threads_dead(
    threads: Iterable[Optional[threading.Thread]],
    timeout_s: float = DEFAULT_TIMEOUT_S,
    *,
    interval_s: float = DEFAULT_POLL_S,
    pump: Optional[Callable[[float], None]] = None,
) -> List[threading.Thread]:
    """等这批**具体**线程对象退出；返回超时后仍活着的（空列表即全部退出）。

    判据是实例级：传进来的是谁就只看谁，不再扫全进程的名字——
    别的用例同时起的同类线程、以及刚被回收的引擎都影响不到这里。
    """
    pending = [thread for thread in threads if thread is not None]
    poll_until(
        lambda: not any(thread.is_alive() for thread in pending),
        timeout_s,
        interval_s=interval_s,
        pump=pump,
    )
    return [thread for thread in pending if thread.is_alive()]


def _top_frame(thread: threading.Thread) -> str:
    """给存活线程取一行"卡在哪"：文件:行号 in 函数。"""
    frame = sys._current_frames().get(thread.ident)
    if frame is None:
        return "（拿不到栈帧，可能刚开始/结束）"
    for frame_info in traceback.extract_stack(frame):
        name = frame_info.name
        if name in {"_run", "run", "_bootstrap", "_bootstrap_inner"}:
            continue
        return f"{frame_info.filename}:{frame_info.lineno} in {name}"
    return "（只有线程启动帧）"


def describe_threads(threads: Iterable[threading.Thread]) -> str:
    """一行一条：名字、ident、是否存活、卡在哪。用于断言失败信息。"""
    lines = []
    for thread in threads:
        lines.append(
            f"{thread.name} ident={thread.ident} alive={thread.is_alive()} "
            f"daemon={thread.daemon} @ {_top_frame(thread)}"
        )
    return "\n".join(lines)


def _is_harness_frame(entry: str) -> bool:
    """pytest / pluggy / 解释器入口自身的栈帧：失败输出里没有诊断价值。"""
    markers = (
        os.sep + "_pytest" + os.sep,
        os.sep + "pluggy" + os.sep,
        os.sep + "pytest" + os.sep,
        "<frozen runpy>",
    )
    return any(marker in entry for marker in markers)


def thread_dump(
    threads: Optional[Sequence[threading.Thread]] = None,
    *,
    max_threads: int = 32,
    max_frames: int = 24,
    max_lines: int = 160,
) -> str:
    """当时的线程列表与栈：失败诊断用，默认列全进程、有上限。

    只对存活线程取栈（死线程的帧拿不到也没意义）。输出刻意压平：每线程一行头 +
    若干 frame 行，便于在 pytest 的失败段里直接读；测试框架自身的帧被滤掉。
    """
    targets = list(threads) if threads is not None else threading.enumerate()
    alive = [thread for thread in targets if thread.is_alive()]
    # 业务线程排在主线程前面：偶发失败要看的多半是"谁还活着、卡在哪"，
    # 而主线程此刻已经退出用例函数（栈里只剩 pytest 自己的调用链）。
    alive.sort(key=lambda thread: (thread is threading.main_thread(), thread.name))
    dead = len(targets) - len(alive)
    lines = [f"线程共 {len(targets)} 个（存活 {len(alive)}，已退出 {dead}），平台 {sys.platform}"]
    frames_by_ident = sys._current_frames()
    for thread in alive[:max_threads]:
        lines.append(
            f"- {thread.name} ident={thread.ident} daemon={thread.daemon}"
        )
        frame = frames_by_ident.get(thread.ident)
        if frame is None:
            lines.append("    （无栈帧）")
            continue
        stack = traceback.format_stack(frame)
        # 先滤掉测试框架的帧，再截尾：直接 limit 会先砍掉栈底（用例自己那几帧）
        # 只留下 pytest 内部的深栈，等于把现场丢了。
        useful = [
            entry for entry in stack
            if entry.strip() and not _is_harness_frame(entry.splitlines()[0])
        ][-max_frames:]
        shown = 0
        for entry in useful:
            block = [line.rstrip() for line in entry.rstrip().splitlines()]
            if not block:
                continue
            head = block[0].strip()
            lines.append("    " + head)
            if len(block) > 1 and block[-1].strip():
                lines.append("      " + block[-1].strip())
            shown += 1
        if not shown:
            lines.append("      （只有测试框架自身的帧）")
        if len(lines) >= max_lines:
            lines.append("…… 输出已达上限，剩余线程未展开")
            return "\n".join(lines)
    if len(alive) > max_threads:
        lines.append(f"…… 另有 {len(alive) - max_threads} 个存活线程未展开")
    return "\n".join(lines)
