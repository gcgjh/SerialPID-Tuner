"""哨兵自身的判据（卡61）：别让 lint 变成新的假红来源。"""

from __future__ import annotations

from pathlib import Path

import pytest

from async_lint import scan_paths, scan_source


def test_flags_sleep_then_assert():
    src = (
        "import time\n"
        "def test_x():\n"
        "    time.sleep(0.2)\n"
        "    assert True\n"
    )
    findings = scan_source(src, Path("test_demo.py"))
    assert [f.kind for f in findings] == ["sleep-assert"]
    assert findings[0].line == 3


def test_does_not_flag_when_sleep_is_not_followed_by_assert():
    src = (
        "import time\n"
        "def test_x():\n"
        "    time.sleep(0.2)\n"
        "    value = 1\n"
    )
    assert scan_source(src, Path("test_demo.py")) == []


def test_allow_marker_on_previous_line():
    src = (
        "import time\n"
        "def test_x():\n"
        "    # async-ok: 负向观察窗，验证不发心跳\n"
        "    time.sleep(0.3)\n"
        "    assert True\n"
    )
    assert scan_source(src, Path("test_demo.py")) == []


def test_allow_marker_on_same_line():
    src = (
        "import time\n"
        "def test_x():\n"
        "    time.sleep(0.3)  # async-ok: 测量窗\n"
        "    assert True\n"
    )
    assert scan_source(src, Path("test_demo.py")) == []


def test_flags_unbounded_while_true():
    src = (
        "def test_x():\n"
        "    while True:\n"
        "        pass\n"
    )
    findings = scan_source(src, Path("test_demo.py"))
    assert [f.kind for f in findings] == ["unbounded-loop"]


def test_bounded_loop_is_allowed():
    src = (
        "def test_x():\n"
        "    while True:\n"
        "        if done():\n"
        "            break\n"
    )
    assert scan_source(src, Path("test_demo.py")) == []


def test_scan_paths_only_reads_test_modules(tmp_path):
    (tmp_path / "test_one.py").write_text(
        "import time\ndef test_x():\n    time.sleep(0.1)\n    assert True\n",
        encoding="utf-8",
    )
    (tmp_path / "helper.py").write_text(
        "import time\ndef f():\n    time.sleep(0.1)\n    assert True\n",
        encoding="utf-8",
    )
    findings = scan_paths([tmp_path / "helper.py", tmp_path / "test_one.py"])
    assert len(findings) == 1
    assert findings[0].path.name == "test_one.py"


def test_current_repo_has_no_unannotated_offenders():
    """仓库现状：合法观察窗都已标注，剩余告警必须为零。"""
    tests_dir = Path(__file__).resolve().parent
    findings = scan_paths(sorted(tests_dir.glob("test_*.py")))
    assert findings == [], "\n".join(f.message for f in findings)
