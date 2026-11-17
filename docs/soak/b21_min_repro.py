# -*- coding: utf-8 -*-
"""B-21 最小复现探针（非 pytest，临时诊断脚本）。

复刻 test_api_bridge 的窗口生命周期，再夹带多实例 ApiServer + 并发客户端：
  建 MainWindow -> 关 -> deleteLater -> processEvents（不 flush DeferredDelete）
  建 ApiServer -> 多客户端并发 GET -> stop
每轮 gc.collect()，观察进程是否原生退出。
"""
from __future__ import annotations

import gc
import os
import sys
import tempfile
import threading
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PC = os.path.join(ROOT, "pc")
TESTS = os.path.join(PC, "tests")
sys.path.insert(0, PC)
sys.path.insert(0, TESTS)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("SERIALPID_NO_API", "1")
os.environ.setdefault(
    "SERIALPID_CONFIG", os.path.join(tempfile.mkdtemp(prefix="b21-"), "config.json")
)

from PySide6.QtWidgets import QApplication  # noqa: E402
import shiboken6  # noqa: E402

from serialpid.api.server import ApiServer  # noqa: E402
from serialpid.gui.main_window import MainWindow  # noqa: E402
from test_api_bridge import FakeWorker  # noqa: E402
from test_api_server import FakeRuntime  # noqa: E402


def one_window(app) -> None:
    win = MainWindow()
    fake = FakeWorker(win._worker.trace)
    win._worker = fake
    win._param._worker = fake
    win._api.stop()
    win.close()
    win.deleteLater()
    app.processEvents()          # 与 test_api_bridge fixture 完全一致
    print("window valid after processEvents:", shiboken6.isValid(win), flush=True)
    del win
    gc.collect()


def one_server() -> None:
    srv = ApiServer(FakeRuntime(), port=0)
    port = srv.start()
    errors: list[BaseException] = []

    def get() -> None:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/status", timeout=2.0
            ) as resp:
                resp.read()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=get, daemon=True) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=3.0)
    srv.stop()
    gc.collect()
    if errors:
        print("client errors:", [repr(e) for e in errors], flush=True)


def main() -> None:
    app = QApplication.instance() or QApplication([])
    for i in range(12):
        print(f"--- cycle {i} ---", flush=True)
        one_window(app)
        one_server()
    print("all cycles survived", flush=True)


if __name__ == "__main__":
    main()
