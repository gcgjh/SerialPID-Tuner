# -*- coding: utf-8 -*-
"""card42 回归：内置模拟器反复重连 50 次，内存 / 句柄 / 线程 / Qt 信号不得累积。

背景：70 秒冒烟压测曾报「内存 120 MB/h、句柄 +7、线程 +4」。拉长到 30 分钟后
RSS 在曲线队列满载（20000 点）后稳定在 111.7 MB，属有界缓冲填充；本用例把
最可疑的「每次重连新建 SimEngine / 传输对象」路径单独拉出来，跑 50 轮并检查：

* 每轮断开后引擎对象必须被回收（weakref 全死）；
* Python 已跟踪内存净增长 < 1 MB；
* 进程句柄漂移 ≤ 4、线程漂移 ≤ 2；
* **每轮引擎自己的那条线程**在 3 s 内退出（实例级判据：只看本用例手里这些
  ``Thread`` 对象，不扫全进程的名字，见 ``_one_cycle`` 的注释与
  ``async_wait.wait_threads_dead``）；
* worker 三个信号的 receiver 数在 50 轮前后完全一致（Qt 重复 connect 的经典泄漏）。

运行：cd pc && python -m pytest tests/test_reconnect_resources.py -q
"""

from __future__ import annotations

import gc
import os
import sys
import threading
import time
import weakref

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from async_wait import describe_threads, wait_threads_dead  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication  # noqa: E402

    _HAS_QT = True
except Exception:  # pragma: no cover - 依赖环境
    _HAS_QT = False

pytestmark = pytest.mark.skipif(not _HAS_QT, reason="PySide6 不可用")

CYCLES = 50
WARMUP = 5
_SIGNATURES = (
    "2frameReceived(int,PyObject)",
    "2connectionChanged(bool,QString)",
    "1errorOccurred(QString)",
)


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _pump(seconds: float) -> None:
    app = _app()
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


@pytest.fixture()
def win(monkeypatch, tmp_path):
    import serialpid.selftest as st
    import serialpid.gui.main_window as mw

    monkeypatch.setattr(st, "run_selftest", lambda **_kw: st.SelfTestReport(checks=[]))
    monkeypatch.setenv("SERIALPID_CONFIG", str(tmp_path / "config.json"))
    _app()  # 必须先有 QApplication 再构造任何 QWidget，否则进程静默 abort
    window = mw.MainWindow()
    window.show()
    _app().processEvents()
    yield window
    if window._worker.connected:
        window._connect_btn.click()
    window.close()
    _app().processEvents()


def _one_cycle(win) -> threading.Thread | None:
    """连一次、断一次；返回本轮引擎**自己的**那条线程（断开前握住）。

    判据为什么要在这里握句柄：``SimEngine.stop()`` 先 ``self._thread = None``
    再 ``join(timeout)``，断开之后引擎对象已经不认识自己的线程了，所以只有断开
    之前那一刻能拿到"这条引擎的线程对象"。拿到它之后，断言就只看这一个对象
    （``wait_threads_dead``），不再扫全进程的名字——别的用例同时在跑的同类线程、
    以及 ident 复用都撞不进来。
    """
    assert not win._worker.connected, "上一轮没有断开干净"
    win._connect_btn.click()
    _pump(0.12)
    assert win._worker.connected
    engine = win._sim_engine
    assert engine is not None
    thread = getattr(engine, "_thread", None)
    win._connect_btn.click()
    _pump(0.12)
    assert not win._worker.connected
    assert win._sim_engine is None
    return thread


def _receiver_counts(win) -> tuple:
    return tuple(win._worker.receivers(sig) for sig in _SIGNATURES)


def _open_handles(proc) -> int:
    """进程打开的 OS 资源数：Windows 是句柄，POSIX 是文件描述符。

    ``num_handles()`` 只在 Windows 上存在，macos-latest 上直接 AttributeError
    （2026-11-07 跨平台观测 job 就红在这一行）。两者是同一类泄漏面，按平台取
    即可，不要因此把整条重连用例在非 Windows 上跳过。
    """
    if hasattr(proc, "num_handles"):
        return proc.num_handles()
    return proc.num_fds()


def test_fifty_reconnects_do_not_grow_resources(win) -> None:
    import tracemalloc

    import psutil

    from serialpid.gui.main_window import CHANNEL_SIM

    win._transport.setCurrentText(CHANNEL_SIM)
    proc = psutil.Process()

    # 预热：首轮有一次性 socket / Qt 线程池分配，不计入基线
    engine_threads: list[threading.Thread] = []
    for _ in range(WARMUP):
        thread = _one_cycle(win)
        if thread is not None:
            engine_threads.append(thread)
    _pump(0.3)
    gc.collect()

    receivers_before = _receiver_counts(win)
    handles_before = _open_handles(proc)
    threads_before = proc.num_threads()
    started_tm = False
    if not tracemalloc.is_tracing():
        tracemalloc.start(10)
        started_tm = True
    mem_before = tracemalloc.get_traced_memory()[0]

    engines: list[weakref.ReferenceType] = []
    for _ in range(CYCLES - WARMUP):
        engine = win._sim_engine
        thread = _one_cycle(win)
        if thread is not None:
            engine_threads.append(thread)
        if engine is not None:
            engines.append(weakref.ref(engine))

    _pump(0.4)
    gc.collect()
    _pump(0.1)

    handles_after = _open_handles(proc)
    threads_after = proc.num_threads()
    mem_after = tracemalloc.get_traced_memory()[0]
    receivers_after = _receiver_counts(win)

    alive_engines = [ref for ref in engines if ref() is not None]
    # 实例级判据 + 有界轮询：只等本用例自己记下的这些线程对象，50 ms 一次，
    # 3 s 内不全退出才失败（失败信息带当时的线程栈）。
    leftover_threads = wait_threads_dead(engine_threads, timeout_s=3.0, pump=_pump)

    if started_tm:
        tracemalloc.stop()

    growth_mb = (mem_after - mem_before) / (1024.0 * 1024.0)
    print(
        f"[probe] {CYCLES} 次重连：句柄/fd {handles_before}→{handles_after}，"
        f"线程 {threads_before}→{threads_after}，Python 内存 "
        f"{mem_before / 1048576.0:.2f}→{mem_after / 1048576.0:.2f} MB，"
        f"信号 receivers {receivers_before}→{receivers_after}，"
        f"未退出的引擎线程 {len(leftover_threads)}/{len(engine_threads)}"
    )
    assert not alive_engines, f"{len(alive_engines)}/{len(engines)} 个 SimEngine 未被回收"
    assert not leftover_threads, (
        f"3 s 内仍有 {len(leftover_threads)}/{len(engine_threads)} 条"
        f"引擎自己的线程未退出（窗口外仍活着即真残留）：\n"
        f"{describe_threads(leftover_threads)}"
    )
    assert receivers_after == receivers_before, (
        f"Qt 信号 receiver 数变化：{receivers_before} → {receivers_after}"
    )
    assert handles_after - handles_before <= 4, (
        f"{CYCLES} 轮重连句柄增长 {handles_before} → {handles_after}"
    )
    assert threads_after - threads_before <= 2, (
        f"{CYCLES} 轮重连线程增长 {threads_before} → {threads_after}"
        "（只判增长；线程数下降是前置用例清理，不是泄漏）"
    )
    assert growth_mb < 1.0, f"{CYCLES} 轮重连 Python 内存增长 {growth_mb:.2f} MB"
