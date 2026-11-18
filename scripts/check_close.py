#!/usr/bin/env python3
"""每张卡收尾的只读校验（卡81）。

三检：
1. 工作区净度：``git status --porcelain`` 必须为空（git 忽略的构建 / 缓存不参与）；
2. 产物新鲜度：``dist/`` 的发布物必须晚于全部实现源码（复用
   ``scripts/check_artifact_freshness.py`` 的唯一判据）；
3. 测试缓存：``pc/.pytest_cache/v/cache/lastfailed`` 里若仍有失败项，按缓存
   新旧给硬红或软黄（旧缓存只提醒，不冒充本批次失败）。

只读，不提交、不打包、不改时间戳。纯文档 / 规划卡用 ``--scope docs`` /
``--scope plan`` 豁免产物新鲜度（工作区仍查）。

退出码：0 = 通过（可带软黄）；1 = 有硬红（或 ``--strict`` 时软黄也升级）；
2 = 参数 / 环境无法执行。

首战验证（卡86，2026-11-18）：对“4 项未提交 + exe 落后最新源码 30.2 分钟”的真实
遗留状态报 2 项硬红；4 项入库、用 ``release.py --clean-tree`` 重打后复跑全绿。
抓取能力与“抓到 → 修好 → 通过”的闭环均通过；本文件只记录事实，不把首战写成
永久豁免。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

PASS = "pass"
WARN = "warn"
FAIL = "fail"
SKIP = "skip"


@dataclass
class CheckResult:
    name: str
    status: str = PASS
    details: List[str] = field(default_factory=list)
    hint: str = ""

    @property
    def hard(self) -> bool:
        return self.status == FAIL

    @property
    def soft(self) -> bool:
        return self.status == WARN


def _run(cmd: Sequence[str], cwd: Path) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            list(cmd), cwd=str(cwd), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, f"{type(exc).__name__}: {exc}"
    return proc.returncode, proc.stdout or ""


def _shorten(items: Iterable[str], limit: int = 20) -> List[str]:
    values = list(items)
    if len(values) <= limit:
        return values
    return values[:limit] + [f"... 另有 {len(values) - limit} 项"]


def check_workspace(root: Path = ROOT) -> CheckResult:
    """检查 ""git status --porcelain`` 是否干净（忽略文件不在 porcelain 里）。"""
    code, output = _run(
        ["git", "-c", "core.quotepath=false", "status", "--porcelain",
         "--untracked-files=normal"], root,
    )
    if code != 0:
        return CheckResult("工作区净度", FAIL,
                           [f"git status 无法执行（exit {code}）"], output.strip())
    lines = [line for line in output.splitlines() if line.strip()]
    if not lines:
        return CheckResult("工作区净度", PASS, ["git status 干净"])
    return CheckResult(
        "工作区净度", FAIL,
        [f"{len(lines)} 项未提交 / 未跟踪改动"] + _shorten(lines),
        "先按卡收口提交，或确认它们是本卡要带入的改动；不要用忽略规则掩盖",
    )


def check_freshness(root: Path = ROOT, dist_dir: Optional[Path] = None,
                    pattern: str = "SerialPID-Tuner*") -> CheckResult:
    """复用 check_artifact_freshness.py，不另写一套源码 glob。"""
    try:
        import check_artifact_freshness as freshness
    except ImportError as exc:
        return CheckResult("产物新鲜度", FAIL, [f"无法导入 check_artifact_freshness: {exc}"])
    dist = dist_dir or (root / "dist")
    code, lines = freshness.check(dist, pattern, root=root)
    if code == 1:
        return CheckResult("产物新鲜度", FAIL, lines)
    if code != 0:
        return CheckResult("产物新鲜度", FAIL, lines)
    if not freshness.artifacts(dist, pattern):
        return CheckResult("产物新鲜度", WARN,
                           [f"{dist} 里没有产物，无法验证新旧"],
                           "正式发布必须重新打包；若只是文档 / 规划卡可忽略")
    return CheckResult("产物新鲜度", PASS, lines)


def _latest_test_mtime(root: Path) -> float:
    tests = [p for p in (root / "pc" / "tests").rglob("*.py") if p.is_file()]
    return max((p.stat().st_mtime for p in tests), default=0.0)


def check_test_cache(root: Path = ROOT) -> CheckResult:
    """读 pytest 的 lastfailed 缓存；旧缓存只软黄，新缓存才硬红。"""
    candidates = [
        root / "pc" / ".pytest_cache" / "v" / "cache" / "lastfailed",
        root / ".pytest_cache" / "v" / "cache" / "lastfailed",
    ]
    existing = [p for p in candidates if p.is_file()]
    if not existing:
        return CheckResult("测试缓存", PASS, ["没有 lastfailed 缓存"])
    latest_test = _latest_test_mtime(root)
    details: List[str] = []
    failures: List[str] = []
    stale_failures: List[str] = []
    bad_cache = False
    for path in existing:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            bad_cache = True
            details.append(f"{path.relative_to(root)} 读取失败：{type(exc).__name__}: {exc}")
            continue
        if not isinstance(data, dict) or not data:
            details.append(f"{path.relative_to(root)}：无失败项")
            continue
        count = len(data)
        details.append(f"{path.relative_to(root)}：{count} 个失败项")
        details.extend(f"  - {name}" for name in list(data)[:8])
        if path.stat().st_mtime >= latest_test and latest_test > 0:
            failures.append(
                f"{path.relative_to(root)} 的失败缓存晚于最近测试改动（可能是本批次未清）"
            )
        else:
            stale_failures.append(f"{path.relative_to(root)}：缓存早于最近测试改动")
    if failures:
        return CheckResult("测试缓存", FAIL, details + failures,
                           "在 pc/ 下重跑全量 pytest；全绿会自动清空 lastfailed")
    if bad_cache or stale_failures:
        return CheckResult("测试缓存", WARN, details + stale_failures,
                           "若最近已全绿，重跑一次清缓存；否则先定位失败")
    return CheckResult("测试缓存", PASS, details)


def run_checks(root: Path = ROOT, scope: str = "code",
               dist_dir: Optional[Path] = None, pattern: str = "SerialPID-Tuner*",
               check_cache: bool = True) -> List[CheckResult]:
    """执行三检；scope=docs/plan 时只查工作区。"""
    results = [check_workspace(root)]
    if scope == "code":
        results.append(check_freshness(root, dist_dir, pattern))
        if check_cache:
            results.append(check_test_cache(root))
    else:
        results.append(CheckResult("产物新鲜度", SKIP,
                                   [f"scope={scope}：纯文档 / 规划卡豁免"]))
        if check_cache:
            results.append(CheckResult("测试缓存", SKIP,
                                       [f"scope={scope}：不检查测试缓存"]))
    return results


def render(results: Sequence[CheckResult]) -> str:
    lines: List[str] = ["# close-check（只读收口校验）", ""]
    hard = sum(1 for r in results if r.hard)
    soft = sum(1 for r in results if r.soft)
    for result in results:
        label = {PASS: "[PASS]", WARN: "[SOFT]", FAIL: "[HARD]", SKIP: "[SKIP]"}[result.status]
        lines.append(f"{label} {result.name}")
        lines.extend(f"        {detail}" for detail in result.details)
        if result.hint:
            lines.append(f"        处理：{result.hint}")
    if hard:
        verdict = "FAIL"
    elif soft:
        verdict = "PASS（有软黄）"
    else:
        verdict = "PASS"
    lines += ["", f"结论：{verdict}（硬红 {hard} / 软黄 {soft}）"]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="每张卡收尾的只读三检")
    parser.add_argument("--repo-root", default=str(ROOT),
                        help="仓库根（默认脚本上一级）")
    parser.add_argument("--scope", choices=("code", "docs", "plan"), default="code",
                        help="code=三检；docs/plan=只查工作区，豁免新鲜度")
    parser.add_argument("--dist-dir", default="", help="产物目录（默认 <repo>/dist）")
    parser.add_argument("--pattern", default="SerialPID-Tuner*",
                        help="产物文件名通配")
    parser.add_argument("--strict", action="store_true",
                        help="软黄也按失败退出（默认软黄不阻塞）")
    parser.add_argument("--no-test-cache", action="store_true",
                        help="跳过 pytest lastfailed 缓存检查")
    args = parser.parse_args(argv)

    root = Path(args.repo_root).expanduser().resolve()
    if not (root / ".git").exists() and not (root / ".git").is_file():
        print(f"[HARD] 工作区净度\n        {root} 不是 git 仓库")
        return 2
    dist = Path(args.dist_dir).expanduser() if args.dist_dir else None
    results = run_checks(root, scope=args.scope, dist_dir=dist,
                         pattern=args.pattern, check_cache=not args.no_test_cache)
    print(render(results))
    hard = any(result.hard for result in results)
    soft = any(result.soft for result in results)
    return 1 if hard or (args.strict and soft) else 0


if __name__ == "__main__":
    raise SystemExit(main())
