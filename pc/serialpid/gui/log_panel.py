"""事件日志与 CSV 导出面板。

导出只做两件事：从遥测缓冲取样本、弹保存对话框；格式（列序、六位小数、
UTF-8 带 BOM、CRLF、原子写）全部由 ``serialpid.csv_export.export_telemetry``
一处实现 —— 不要在按钮回调里自己 ``csv.writer`` 拼字符串（card12：
同一能力只允许一个实现，否则"测试测的"和"用户拿到的"会分叉）。
"""

from __future__ import annotations

import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Deque, Optional, Tuple

from PySide6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..csv_export import CsvExportError, export_telemetry
from ..messages import UserMessage
from ..model import TelemetryBuffer


class LogPanel(QWidget):
    #: 界面显示与事件落盘共用的环形上限（B-05b）
    EVENT_LIMIT = 2000

    def __init__(self, buffer: TelemetryBuffer, parent=None) -> None:
        super().__init__(parent)
        self._buffer = buffer
        self._events: Deque[Tuple[str, str, str]] = deque(maxlen=self.EVENT_LIMIT)

        self._view = QPlainTextEdit()
        self._view.setReadOnly(True)
        self._view.setMaximumBlockCount(self.EVENT_LIMIT)

        self._export = QPushButton("导出 CSV")
        self._export_log = QPushButton("导出日志")
        self._clear_log = QPushButton("清空日志")
        self._clear_plot = QPushButton("清空曲线")

        btn_row = QHBoxLayout()
        btn_row.addWidget(self._export)
        btn_row.addWidget(self._export_log)
        btn_row.addWidget(self._clear_log)
        btn_row.addWidget(self._clear_plot)

        box = QGroupBox("日志 / 记录")
        layout = QVBoxLayout(box)
        layout.addWidget(self._view)
        layout.addLayout(btn_row)

        outer = QVBoxLayout(self)
        outer.addWidget(box)

        self._export.clicked.connect(self._on_export_clicked)
        self._export_log.clicked.connect(self._on_export_log_clicked)
        self._clear_log.clicked.connect(self._on_clear_log_clicked)

    def log(self, message: str, level: Optional[str] = None) -> None:
        """记一条事件：界面保留 HH:MM:SS，落盘保留日期 + 级别。"""
        now = datetime.now()
        stamp = now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        level_text = (level or self._infer_level(message)).upper()
        self._events.append((stamp, level_text, message))
        self._view.appendPlainText(f"[{now.strftime('%H:%M:%S')}] {message}")

    @staticmethod
    def _infer_level(message: str) -> str:
        """兼容既有 ``log(message)`` 调用：从文案推断级别，不要求 51 处调用方改签名。"""
        text = message or ""
        error_words = ("失败", "错误", "异常", "拒绝", "不合法", "不可写", "崩溃")
        warn_words = ("超时", "断开", "重连", "未连接", "警告", "为空", "无数据", "已停止")
        if any(word in text for word in error_words):
            return "ERROR"
        if any(word in text for word in warn_words):
            return "WARN"
        return "INFO"

    def _on_clear_log_clicked(self) -> None:
        """清空可见日志时同步清空事件环形缓冲，避免导出到用户已清掉的旧记录。"""
        self._events.clear()
        self._view.clear()

    def event_count(self) -> int:
        return len(self._events)

    def events(self) -> list[Tuple[str, str, str]]:
        """返回事件快照（时间戳、级别、消息），供诊断与测试。"""
        return list(self._events)

    def clear_buffer_signal(self):
        """由主窗口连接：清空曲线与缓冲。"""
        return self._clear_plot

    def clear_log_signal(self):
        """由主窗口连接：清空日志文字与事件环形缓冲（聚合状态由主窗口一并重置）。"""
        return self._clear_log

    # ------------------------------------------------------------------ 导出

    def _on_export_log_clicked(self) -> None:
        if not self._events:
            self._view.appendPlainText(
                f"[{time.strftime('%H:%M:%S')}] 事件日志为空，无可导出"
            )
            return
        default = f"pid_events_{time.strftime('%Y%m%d_%H%M%S')}.txt"
        path, _ = QFileDialog.getSaveFileName(
            self, "导出日志", default, "文本日志 (*.txt)"
        )
        if not path:
            return
        self.export_log_to(path)

    def export_log_to(self, path: str) -> int:
        """把事件环形缓冲写到 ``path``（UTF-8 文本），返回写入条数。

        文件头明确写出环形上限与本次条数，避免收件人把"最近 N 条"当成完整历史。
        """
        if not self._events:
            self._view.appendPlainText(
                f"[{time.strftime('%H:%M:%S')}] 事件日志为空，无可导出"
            )
            return 0
        exported_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        header = [
            "# SerialPID 事件日志",
            f"# 导出时间：{exported_at}",
            (
                f"# 仅含最近 {self.EVENT_LIMIT} 条（事件环形缓冲上限）；"
                f"本次导出 {len(self._events)} 条，不代表完整历史。"
            ),
            "# 格式：[YYYY-MM-DD HH:MM:SS.mmm] LEVEL 消息",
            "",
        ]
        body = []
        for stamp, level, message in self._events:
            one_line = str(message).replace("\r\n", "\n").replace("\r", "\n")
            one_line = one_line.replace("\n", " | ")
            body.append(f"[{stamp}] {level} {one_line}")
        text = "\n".join(header + body) + "\n"
        try:
            target = Path(path)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(target)
        except OSError as exc:
            self.log(
                UserMessage(
                    "导出失败，事件日志没有写出来",
                    f"目标路径不可写或不合法：{exc}",
                    "换一个有写权限的目录（例如桌面）再导出；事件仍在内存缓冲里，不会丢。",
                    detail=str(exc),
                ).as_block()
            )
            return 0
        count = len(body)
        self.log(f"已导出 {count} 条事件日志 -> {Path(path).name}")
        return count

    def _on_export_clicked(self) -> None:
        if not self._buffer.samples():
            self.log("缓冲为空，无数据可导出")
            return
        default = f"pid_log_{time.strftime('%Y%m%d_%H%M%S')}.csv"
        path, _ = QFileDialog.getSaveFileName(self, "导出 CSV", default, "CSV (*.csv)")
        if not path:
            return
        self.export_to(path)

    def export_to(self, path: str) -> int:
        """把缓冲内全部样本写到 ``path``，返回写入行数（失败返回 0 并记日志）。

        这是界面侧的导出入口；不弹对话框，便于自动化测试与交叉验证。
        """
        samples = self._buffer.samples()
        if not samples:
            self.log("缓冲为空，无数据可导出")
            return 0
        try:
            rows = export_telemetry(samples, path)
        except (CsvExportError, OSError) as exc:
            # 卡30：日志里的失败也按「现象 / 原因 / 下一步」三段式
            self.log(
                UserMessage(
                    "导出失败，CSV 没有写出来",
                    f"目标路径不可写或不合法：{exc}",
                    "换一个有写权限的目录（例如桌面）再导出；当前数据仍在缓冲里，不会丢。",
                    detail=str(exc),
                ).as_block()
            )
            return 0
        self.log(f"已导出 {rows} 条记录（六位小数）-> {Path(path).name}")
        return rows
