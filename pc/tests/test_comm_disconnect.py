"""断流 / 重连线程生命周期回归测试。

对应缺陷卡：
- 空闲超时后线程必须退出，不能残留僵尸线程、不能忙等烧满一个核；
- 反复重连活跃线程数不增长；
- 旧线程收尾做身份比较，不得关掉后建立的新连接；
- 掉线只通知一次，不做自动重连。
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from async_wait import describe_threads, poll_until, wait_threads_dead  # noqa: E402
from serialpid.comm import CommCore  # noqa: E402

#: 断流后接收线程的收敛上限：2 s、每 50 ms 查一次（``async_wait`` 默认间隔）。
#: 判据是"这条线程对象退出"，等不到才失败；窗口内偶发调度延迟允许，窗口外仍活着
#: 即真残留——这个数不要往上调（调大只是把泄漏哄绿，见卡48 口径）。
THREAD_CONVERGE_S = 2.0


class _SilentServer:
    """接受一个连接后保持静默，不发任何数据，用于触发空闲超时。"""

    def __init__(self) -> None:
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(1)
        self.port = self._srv.getsockname()[1]
        self._conn: socket.socket | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        self._srv.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break  # 收尾时套接字已关，正常退出线程
            self._conn = conn
            conn.settimeout(0.2)
            while not self._stop.is_set():
                try:
                    if not conn.recv(1024):
                        break
                except socket.timeout:
                    continue
                except OSError:
                    break
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stop.set()
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
        try:
            self._srv.close()
        except OSError:
            pass


def test_idle_timeout_drops_and_thread_exits() -> None:
    srv = _SilentServer()
    connected: list[tuple[bool, str]] = []
    errors: list[str] = []
    core = CommCore(
        on_connect=lambda ok, detail: connected.append((ok, detail)),
        on_error=errors.append,
        idle_timeout=0.3,
    )
    cpu0 = time.process_time()
    try:
        assert core.open("tcp", f"127.0.0.1:{srv.port}")

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if connected and not connected[-1][0]:
                break
            time.sleep(0.02)

        assert connected[-1] == (False, "timeout"), connected
        assert errors == [], f"不应有错误回调: {errors}"

        thread = core._thread
        assert thread is not None, "线程句柄丢失"
        # 回调先于线程 return 触发，所以判据必须是有界轮询而不是即时断言。
        leftover = wait_threads_dead([thread], timeout_s=THREAD_CONVERGE_S)
        assert not leftover, (
            f"{THREAD_CONVERGE_S:g} s 内接收线程未退出（线程泄漏）：\n"
            f"{describe_threads(leftover)}"
        )

        cpu = time.process_time() - cpu0
        assert cpu < 0.2, f"忙等 CPU 过高: {cpu:.3f}s"
    finally:
        core.close()
        srv.close()


def test_reconnect_cycles_no_thread_growth() -> None:
    srv = _SilentServer()
    core = CommCore(idle_timeout=5.0)
    base = {t for t in threading.enumerate() if t.is_alive()}
    try:
        for _ in range(5):
            assert core.open("tcp", f"127.0.0.1:{srv.port}")
            core.close()

        def _extra_alive() -> list[threading.Thread]:
            return [t for t in threading.enumerate() if t.is_alive() and t not in base]

        # 按线程**对象**比，不按名字比：名字会被新线程复用，对象不会。
        poll_until(lambda: not _extra_alive(), THREAD_CONVERGE_S)
        alive = _extra_alive()
        assert alive == [], (
            f"重连后线程泄漏：\n{describe_threads(alive)}"
        )
    finally:
        core.close()
        srv.close()


def test_drop_then_reconnect_keeps_new_connection() -> None:
    srv1 = _SilentServer()
    srv2 = _SilentServer()
    connected: list[tuple[bool, str]] = []
    core = CommCore(
        on_connect=lambda ok, detail: connected.append((ok, detail)),
        idle_timeout=0.3,
    )
    try:
        # 第一轮：静默对端触发超时掉线
        assert core.open("tcp", f"127.0.0.1:{srv1.port}")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if connected and not connected[-1][0]:
                break
            time.sleep(0.02)
        assert connected[-1] == (False, "timeout")
        thread = core._thread
        assert thread is not None
        leftover = wait_threads_dead([thread], timeout_s=THREAD_CONVERGE_S)
        assert not leftover, (
            f"{THREAD_CONVERGE_S:g} s 内接收线程未退出（线程泄漏）：\n"
            f"{describe_threads(leftover)}"
        )

        # 第二轮：重连，旧线程收尾不得关掉新连接。
        # 旧线程可能在重连后才走到收尾分支；这里用有界负向观察窗等它"敢关"，
        # 而不是 sleep 0.2 后即时断言（负载下旧线程可能还没被调度，断言会假绿）。
        assert core.open("tcp", f"127.0.0.1:{srv2.port}")
        assert core.connected
        dropped = poll_until(lambda: not core.connected, timeout_s=0.2)
        assert not dropped, "新连接被旧线程收尾误关"
    finally:
        core.close()
        srv1.close()
        srv2.close()
