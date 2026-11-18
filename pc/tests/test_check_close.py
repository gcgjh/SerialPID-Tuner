# -*- coding: utf-8 -*-
"""卡81：每卡收口校验（check_close）的回归用例。

覆盖：三检分级、文档/规划豁免、失败缓存新旧、产物源码 glob，以及
release.py --check-only 确实只委托给同一实现。
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check_close = _load(SCRIPTS / "check_close.py", "card81_check_close")
freshness = _load(SCRIPTS / "check_artifact_freshness.py", "card81_freshness")


def _git_repo(path: Path) -> Path:
    if not shutil.which("git"):
        pytest.skip("git 不可用")
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "config", "user.name", "test"], cwd=path, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "config", "user.email", "test@example.com"], cwd=path, check=True)
    (path / "README.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.txt"], cwd=path, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-q", "-m", "init"], cwd=path, check=True)
    return path


def _touch(path: Path, when: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    os.utime(path, (when, when))


def _make_stale_repo(path: Path) -> tuple[Path, Path]:
    root = _git_repo(path)
    source = root / "pc" / "serialpid" / "api" / "server.py"
    _touch(source, 200.0)
    exe = root / "dist" / "SerialPID-Tuner-v0.1.exe"
    _touch(exe, 100.0)
    subprocess.run(["git", "add", "pc", "dist"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-q", "-m", "stale"], cwd=root, check=True)
    return root, exe


def test_workspace_clean_passes_and_untracked_is_hard(tmp_path):
    root = _git_repo(tmp_path)
    clean = check_close.check_workspace(root)
    assert clean.status == check_close.PASS
    (root / "untracked.txt").write_text("x\n", encoding="utf-8")
    dirty = check_close.check_workspace(root)
    assert dirty.status == check_close.FAIL
    assert "untracked.txt" in "\n".join(dirty.details)


def test_source_globs_cover_api_but_exclude_tests_and_stubs(tmp_path):
    root = tmp_path
    _touch(root / "pc" / "serialpid" / "api" / "server.py", 100.0)
    _touch(root / "pc" / "serialpid" / "gui" / "panel.py", 100.0)
    _touch(root / "pc" / "tests" / "test_server.py", 100.0)
    _touch(root / "mcu" / "stubs" / "fake.c", 100.0)
    names = {path.relative_to(root).as_posix() for path in freshness.source_files(root)}
    assert "pc/serialpid/api/server.py" in names, "api 子目录也是实现源码"
    assert "pc/serialpid/gui/panel.py" in names
    assert "pc/tests/test_server.py" not in names
    assert "mcu/stubs/fake.c" not in names


def test_freshness_stale_is_hard_and_fresh_passes(tmp_path):
    root = tmp_path
    source = root / "pc" / "serialpid" / "api" / "server.py"
    exe = root / "dist" / "SerialPID-Tuner-v0.1.exe"
    _touch(source, 200.0)
    _touch(exe, 100.0)
    stale = check_close.check_freshness(root, root / "dist")
    assert stale.status == check_close.FAIL
    assert any("[STALE]" in line for line in stale.details)

    os.utime(exe, (300.0, 300.0))
    fresh = check_close.check_freshness(root, root / "dist")
    assert fresh.status == check_close.PASS


def test_newer_test_cache_is_hard_and_older_is_soft(tmp_path):
    root = tmp_path
    _touch(root / "pc" / "tests" / "test_x.py", 100.0)
    cache = root / "pc" / ".pytest_cache" / "v" / "cache" / "lastfailed"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"tests/test_x.py::test_a": True}), encoding="utf-8")
    os.utime(cache, (200.0, 200.0))
    newer = check_close.check_test_cache(root)
    assert newer.status == check_close.FAIL

    os.utime(cache, (50.0, 50.0))
    older = check_close.check_test_cache(root)
    assert older.status == check_close.WARN
    assert "失败项" in "\n".join(older.details)


def test_docs_scope_skips_stale_but_workspace_still_checked(tmp_path):
    root = _git_repo(tmp_path)
    _touch(root / "pc" / "serialpid" / "api" / "server.py", 200.0)
    _touch(root / "dist" / "SerialPID-Tuner-v0.1.exe", 100.0)
    subprocess.run(["git", "add", "pc", "dist"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-q", "-m", "docs fixture"], cwd=root, check=True)
    results = check_close.run_checks(root, scope="docs", check_cache=False)
    assert results[0].status == check_close.PASS, "工作区仍要查"
    assert results[1].status == check_close.SKIP, "文档卡豁免产物新鲜度"


def test_cli_reports_dirty_and_stale_as_red(tmp_path, capsys):
    root, _ = _make_stale_repo(tmp_path)
    (root / "untracked.txt").write_text("x\n", encoding="utf-8")
    code = check_close.main(["--repo-root", str(root), "--no-test-cache"])
    output = capsys.readouterr().out
    assert code == 1
    assert "[HARD] 工作区净度" in output
    assert "[HARD] 产物新鲜度" in output
    assert "结论：FAIL" in output


def test_cli_clean_repo_passes(tmp_path, capsys):
    root = _git_repo(tmp_path)
    _touch(root / "pc" / "serialpid" / "api" / "server.py", 100.0)
    _touch(root / "dist" / "SerialPID-Tuner-v0.1.exe", 200.0)
    subprocess.run(["git", "add", "pc", "dist"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-q", "-m", "fresh"], cwd=root, check=True)
    code = check_close.main(["--repo-root", str(root), "--no-test-cache"])
    output = capsys.readouterr().out
    assert code == 0
    assert "结论：PASS" in output


def test_release_check_only_delegates_to_check_close(monkeypatch):
    release = _load(SCRIPTS / "release.py", "card81_release")
    calls = []

    def fake_main(argv):
        calls.append(argv)
        return 7

    # release.py 内部执行 ``import check_close``；这里把已加载的实例放进
    # sys.modules，确保断言的正是同一个实现，而不是另一份重载副本。
    monkeypatch.setitem(sys.modules, "check_close", check_close)
    monkeypatch.setattr(check_close, "main", fake_main)
    assert release.main(["--check-only", "--scope", "docs"]) == 7
    assert calls and "--scope" in calls[0] and "docs" in calls[0]
