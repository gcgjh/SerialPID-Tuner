# -*- coding: utf-8 -*-
"""B-05b：事件日志落盘（时间戳 + 级别 + 消息）与环形缓冲上限。

覆盖验收：
    * 「导出日志」按钮存在且走 ``export_log_to``；
    * 文件头注明“仅含最近 N 条”，N 等于环形缓冲上限；
    * 每行带完整日期时间戳与级别；
    * 超过上限时旧事件被淘汰，导出条数等于上限；
    * 「清空日志」同时清空可见文本与事件缓冲，避免导出已清掉的旧记录。
"""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from serialpid.gui.log_panel import LogPanel  # noqa: E402
from serialpid.model import TelemetryBuffer  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    return app


def _panel() -> LogPanel:
    return LogPanel(TelemetryBuffer())


def test_export_button_exists(qapp):
    panel = _panel()
    try:
        buttons = [b.text() for b in panel.findChildren(QPushButton)]
        assert "导出日志" in buttons
    finally:
        panel.close()


def test_log_events_export_with_header_and_levels(qapp, tmp_path):
    panel = _panel()
    try:
        panel.log("已连接 COM5 @115200")
        panel.log("ACK 已接受：Kp=3.200 Ki=0.150 Kd=0.400 SP=32.00")
        panel.log("下发失败：串口未打开")
        panel.log("设备已断开连接")
        panel.log("多行消息第一行\n第二行")

        assert panel.event_count() == 5
        out = tmp_path / "events.txt"
        count = panel.export_log_to(str(out))
        assert count == 5

        text = out.read_text(encoding="utf-8")
        assert "# 仅含最近 2000 条" in text, "文件头缺少环形上限说明"
        assert "本次导出 5 条" in text
        assert "不代表完整历史" in text

        body = [line for line in text.splitlines() if line.startswith("[")]
        assert len(body) == 5
        assert re.match(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}\] (INFO|WARN|ERROR) ", body[0])
        assert " ERROR 下发失败" in body[2]
        assert " WARN 设备已断开" in body[3]
        assert " | 第二行" in body[4], "多行消息应压成单行，避免破坏逐行格式"
    finally:
        panel.close()


def test_ring_buffer_keeps_latest_n_and_header_says_so(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(LogPanel, "EVENT_LIMIT", 5)
    panel = _panel()
    try:
        for i in range(8):
            panel.log(f"事件 {i}")
        assert panel.event_count() == 5, "事件缓冲没有按上限淘汰旧记录"
        messages = [message for _ts, _lv, message in panel.events()]
        assert messages == ["事件 3", "事件 4", "事件 5", "事件 6", "事件 7"]

        out = tmp_path / "events.txt"
        assert panel.export_log_to(str(out)) == 5
        text = out.read_text(encoding="utf-8")
        assert "# 仅含最近 5 条" in text
        assert "本次导出 5 条" in text
        assert "事件 0" not in text and "事件 1" not in text and "事件 2" not in text
        assert "事件 7" in text
    finally:
        panel.close()


def test_clear_log_clears_visible_and_ring(qapp, tmp_path):
    panel = _panel()
    try:
        panel.log("一条旧事件")
        assert panel.event_count() == 1
        panel.clear_log_signal().click()
        assert panel.event_count() == 0
        assert panel._view.toPlainText() == ""
        assert panel.export_log_to(str(tmp_path / "empty.txt")) == 0
    finally:
        panel.close()


def test_explicit_level_is_honored(qapp):
    panel = _panel()
    try:
        panel.log("普通文案", level="warn")
        assert panel.events()[0][1] == "WARN"
    finally:
        panel.close()
