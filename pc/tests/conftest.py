"""长稳压测用例的门控（card10）+ 全进程唯一的 QApplication + 失败自带线程栈（卡48）。

默认跳过带 ``slow`` 标记的用例，避免秒级日常回归被拖成分钟级；
显式开启：

    python -m pytest tests/test_long_run.py --long-run -v

``slow`` 标记在此登记，避免 pytest 报 "unknown marker" 警告。

卡48 起，任意用例失败时都会在失败段里追加一份「thread dump」：当时的线程列表
与栈。它原先只是卡44 查偶发失败时临时挂的插件（dump 到 ``docs/soak/full-run2.log``
才定的 B-12），现在转正——偶发失败最贵的是"现场"，而不是重跑一遍。
"""

from __future__ import annotations

import os
import sys
import warnings

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from async_wait import thread_dump  # noqa: E402 - 必须在 sys.path 调整之后
from qt_lifecycle import flush_deferred_deletes  # noqa: E402

# 本机直接跑 GUI 用例时给一个不必开窗的平台；CI 里已经显式设了 xcb / offscreen，
# setdefault 不会覆盖它。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# card46：全量测试会构造几十个 MainWindow，若每个都按默认配置启动 HTTP API，
# 8321 会被反复占用 / 顺延，还会在用例结束后留下监听线程。统一在测试进程里
# 关掉自动启动；API 自己的用例显式调 ``window._api.start(port=0)``。
os.environ.setdefault("SERIALPID_NO_API", "1")


@pytest.fixture(scope="session", autouse=True)
def qt_application():
    """会话级 QApplication：整个 pytest 进程共用一个，持有到会话结束。

    2026-11-07 的 ubuntu CI 里，pytest 全量（529 passed）跑完后解释器收尾时报
    ``QObject: shared QObject was deleted directly``，随后 Segfault / Bus error
    （exit 139 / 135），只在 Linux runner 复现，macOS 与 Windows 都没有。

    原因是各测试文件自己 ``QApplication([])``：没有全局引用时该 app 只是本文件
    的局部变量，用例结束就被回收，下一个文件再建一个。"建了又删"多轮之后 Qt 的
    全局对象（字体库、样式、事件分发）状态被揉碎，退出时才炸。这里会话级建一次
    并一直持有，测试文件里的 ``QApplication.instance()`` 自然拿到同一个。
    """
    try:
        from PySide6.QtWidgets import QApplication
    except Exception:  # pragma: no cover - 没装 PySide6 时 GUI 用例自己 skip
        yield None
        return

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def pytest_addoption(parser) -> None:
    parser.addoption(
        "--long-run",
        action="store_true",
        default=False,
        help="运行长稳压测用例（默认跳过；完整跑一次约 10-30 秒起）",
    )


def pytest_configure(config) -> None:
    config.addinivalue_line("markers", "slow: 长稳压测用例，需 --long-run 显式开启")


def pytest_collection_modifyitems(config, items) -> None:
    if config.getoption("--long-run"):
        return
    skip = pytest.mark.skip(reason="长稳用例默认跳过，加 --long-run 开启")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip)


@pytest.hookimpl(trylast=True)
def pytest_collection_finish(session) -> None:
    """收集完成后扫一遍新用例的异步断言写法（卡61）。

    只警告、不改变收集/判定；用 ``# async-ok: <理由>`` 放行合法观察窗。
    扫描器本身在 ``async_lint.py``，有单测守住它的判据。
    """
    try:
        from async_lint import scan_paths

        findings = scan_paths(item.path for item in session.items)
    except Exception as exc:  # noqa: BLE001 - 哨兵坏掉不能打断跑测
        warnings.warn(f"async_lint 扫描失败：{exc}", UserWarning)
        return
    for finding in findings:
        warnings.warn_explicit(
            finding.message, UserWarning, str(finding.path), finding.line
        )


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item, nextitem):
    """每个用例收尾后把 Qt 的 DeferredDelete 队列真正清掉（B-21）。

    `deleteLater()` 只排队，`processEvents()` 不处理 DeferredDelete；夹具里常见的
    `deleteLater(); processEvents()` 实际把 C++ 对象留到后续用例/GC 里直接析构。
    这会在组合跑时以 pyside6/shiboken 的 access violation 或 ucrtbase 的 fail-fast
    把整个 pytest 进程带走，且 faulthandler 只会把当时某个 server 写线程的栈
    当成“现场”，误导根因。收口放在所有 fixture 之后、下一个用例之前。
    """
    yield
    flush_deferred_deletes()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    """失败时把当时的线程列表与栈挂进失败段（卡48 转正临时插件）。

    为什么挂在所有失败上、而不是只给"线程/资源"用例：判断一条用例"涉不涉及线程"
    需要人工读代码，漏判的代价正好是偶发失败最需要的那种现场。代价只是失败时多
    打印几十行，全绿时零开销。

    边界：只追加诊断，不改判定、不改退出码——红了还是红。
    """
    report = yield
    if report.failed:
        try:
            report.sections.append(("thread dump", thread_dump()))
        except Exception as exc:  # noqa: BLE001 - 诊断本身失败不能盖住原失败
            report.sections.append(("thread dump", f"（线程栈获取失败：{exc}）"))
    return report


def pytest_sessionfinish(session, exitstatus) -> None:
    """Linux 上测试全绿时直接退出进程，绕开 Qt 6.12 的退出期崩溃。

    2026-11-07 连续四跑都是同一个现象：ubuntu 上 pytest 打印完
    ``529 passed, 7 skipped, 52 subtests passed``（全通过），紧接着
    ``QObject: shared QObject was deleted directly``，随后 Segfault / Bus error，
    进程以 139 / 135 收尾。Windows（offscreen）与 macOS（offscreen）跑同一套用例
    都没有这个问题；offscreen 与 xcb 两个平台插件下都会发生，说明是解释器收尾阶段
    PySide6/Qt 的清理顺序问题，不是某条用例的错，也不是本项目的析构缺陷。

    这里的边界写清楚：**只有 pytest 自己判定全绿（ExitCode.OK）才走这条捷径**。
    有用例失败、收集错误、中断时一切都按原样返回原退出码，CI 依然会红。
    非 Linux 平台不加这个绕过——那边本来就不会崩，出了问题应该让 CI 看见。
    """
    if exitstatus == pytest.ExitCode.OK and sys.platform.startswith("linux"):
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(0)
