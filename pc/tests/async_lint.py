"""异步断言规范的静态哨兵（卡61）。

为什么要有它
------------
卡48 把“异步收敛必须用有界轮询”写成了文档，但文档不会在写新用例时自动出现。
结果是同一形态的偶发失败长了三回：P-03（断流线程）、B-12（fifty_reconnects）、
卡61 的回滚用例。这个模块把最容易被写错的两个形状做成收集期警告：

* ``time.sleep(...)`` 之后**同一层**紧跟 ``assert``——固定窗口 + 即时判定；
* 没有 ``break`` 的 ``while True``——没有退出条件。

它只警告，不改判定：合法的“负向观察窗”（验证某件事在窗口内**不发生**）用
``# async-ok: <理由>`` 标在 sleep 前一行或同一行即可放行。误报必须人工评估，
不允许脚本自动改写测试。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

ALLOW_MARK = "async-ok"


@dataclass(frozen=True)
class Finding:
    path: Path
    line: int
    kind: str
    message: str


def _is_sleep_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr == "sleep"
    if isinstance(func, ast.Name):
        return func.id == "sleep"
    return False


def _has_allow_marker(lines: Sequence[str], lineno: int) -> bool:
    # lineno 是 1-based；本行直接标注，或向上读连续注释块（理由可换行写）。
    index = lineno - 1
    if 0 <= index < len(lines) and ALLOW_MARK in lines[index]:
        return True
    index -= 1
    while 0 <= index < len(lines) and index >= lineno - 6:
        text = lines[index]
        if ALLOW_MARK in text:
            return True
        stripped = text.strip()
        if stripped and not stripped.startswith("#"):
            break
        index -= 1
    return False


def scan_source(source: str, path: Path | str) -> list[Finding]:
    """扫描一份测试源码，返回需要人工评估的位置。"""
    path = Path(path)
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return []
    lines = source.splitlines()
    findings: list[Finding] = []

    # 形状一：同一语句块内，sleep 表达式紧跟 assert。
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if not isinstance(body, list):
                continue
            for current, following in zip(body, body[1:]):
                if not isinstance(current, ast.Expr) or not _is_sleep_call(current.value):
                    continue
                if not isinstance(following, ast.Assert):
                    continue
                if _has_allow_marker(lines, current.lineno):
                    continue
                findings.append(Finding(
                    path=path,
                    line=current.lineno,
                    kind="sleep-assert",
                    message=(
                        f"{path.name}:{current.lineno} time.sleep() 后直接 assert："
                        "改用 async_wait.poll_until 有界轮询；若是合法的负向观察窗，"
                        f"在 sleep 前标注 # {ALLOW_MARK}: <理由>"
                    ),
                ))

    # 形状二：while True 且循环体内没有任何 break。
    for node in ast.walk(tree):
        if not isinstance(node, ast.While):
            continue
        if not (isinstance(node.test, ast.Constant) and node.test.value is True):
            continue
        if any(isinstance(child, ast.Break) for child in ast.walk(node)):
            continue
        findings.append(Finding(
            path=path,
            line=node.lineno,
            kind="unbounded-loop",
            message=(
                f"{path.name}:{node.lineno} while True 没有 break："
                "轮询必须有界（deadline）或至少一个明确退出条件"
            ),
        ))
    return findings


def scan_paths(paths: Iterable[Path | str]) -> list[Finding]:
    """只扫 ``test_*.py``；返回去重后的清单（按文件、行号排序）。"""
    seen: set[tuple[str, int, str]] = set()
    findings: list[Finding] = []
    for raw in paths:
        path = Path(raw)
        if not path.name.startswith("test_") or path.suffix != ".py":
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for finding in scan_source(source, path):
            key = (str(path), finding.line, finding.kind)
            if key in seen:
                continue
            seen.add(key)
            findings.append(finding)
    findings.sort(key=lambda item: (str(item.path), item.line, item.kind))
    return findings
