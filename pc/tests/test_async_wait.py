"""``async_wait`` 与 conftest 线程栈诊断的自检（卡48）。

这些用例守的是"诊断工具本身别坏"：轮询真的等到了、真的会因超时失败、
线程栈真的能指出卡在哪一行、失败段真的被追加。工具一旦静默失效，
偶发失败又会退化回"重跑就好"。
"""

from __future__ import annotations

import os
import sys
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from async_wait import (  # noqa: E402
    describe_threads,
    poll_until,
    thread_dump,
    wait_threads_dead,
)


def test_poll_until_returns_true_when_condition_met() -> None:
    flag = {"done": False}

    def _set() -> None:
        time.sleep(0.08)
        flag["done"] = True

    threading.Thread(target=_set, daemon=True).start()
    assert poll_until(lambda: flag["done"], 1.0)
    # 条件已经成立时立刻返回，不等满上限
    assert poll_until(lambda: True, 1.0)


def test_poll_until_returns_false_after_timeout() -> None:
    started = time.monotonic()
    assert not poll_until(lambda: False, 0.2)
    elapsed = time.monotonic() - started
    assert 0.15 <= elapsed <= 0.6, f"超时等待时长异常：{elapsed:.3f}s"


def test_poll_until_pumps_between_rounds() -> None:
    calls: list[float] = []
    state = {"n": 0}

    def _pump(seconds: float) -> None:
        calls.append(seconds)
        state["n"] += 1

    assert poll_until(lambda: state["n"] >= 3, 1.0, interval_s=0.05, pump=_pump)
    assert len(calls) >= 3


def test_wait_threads_dead_waits_for_slow_exit() -> None:
    """线程晚一点退出不算失败：这正是固定 sleep 会假红的场景。"""
    gate = threading.Event()
    thread = threading.Thread(target=gate.wait, name="ConvergeLate", daemon=True)
    thread.start()
    threading.Timer(0.15, gate.set).start()

    leftover = wait_threads_dead([thread], timeout_s=1.5)
    assert leftover == []


def test_wait_threads_dead_reports_stuck_thread_with_location() -> None:
    """真卡住的线程要被报出来，且诊断里有名字和卡住位置。"""
    gate = threading.Event()
    thread = threading.Thread(target=gate.wait, name="NeverExits", daemon=True)
    thread.start()
    try:
        leftover = wait_threads_dead([thread], timeout_s=0.2)
        assert leftover == [thread]
        text = describe_threads(leftover)
        assert "NeverExits" in text
        assert "alive=True" in text
        assert "wait" in text, f"诊断里应指出卡在哪个函数：{text}"
    finally:
        gate.set()
        thread.join(0.5)


def test_thread_dump_lists_live_thread_and_frames() -> None:
    gate = threading.Event()
    thread = threading.Thread(target=gate.wait, name="DumpProbe", daemon=True)
    thread.start()
    try:
        text = thread_dump([thread])
        assert "DumpProbe" in text
        assert "存活" in text
        assert "wait" in text or "threading.py" in text
    finally:
        gate.set()
        thread.join(0.5)


def test_thread_dump_is_bounded() -> None:
    threads = [threading.main_thread()] * 1
    text = thread_dump(threads, max_threads=1)
    assert "线程共 1 个" in text
    assert len(text.splitlines()) < 200, "线程栈输出必须是有界的"


def test_conftest_appends_thread_dump_on_failure() -> None:
    import conftest

    gen = conftest.pytest_runtest_makereport(SimpleNamespace(nodeid="x"), None)
    next(gen)  # 走到 yield，等 pytest 回填 report
    report = SimpleNamespace(failed=True, sections=[])
    try:
        gen.send(report)
    except StopIteration:
        pass
    titles = [title for title, _ in report.sections]
    assert "thread dump" in titles
    body = dict(report.sections)["thread dump"]
    assert "存活" in body


def test_conftest_keeps_passing_report_untouched() -> None:
    import conftest

    gen = conftest.pytest_runtest_makereport(SimpleNamespace(nodeid="x"), None)
    next(gen)
    report = SimpleNamespace(failed=False, sections=[])
    try:
        gen.send(report)
    except StopIteration:
        pass
    assert report.sections == []
