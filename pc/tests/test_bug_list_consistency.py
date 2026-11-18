"""BUGS 清单的自洽性守护（card39）。

清单是给人看的信任资产，最怕的不是"还有开放项"，而是同一份文件里两种说法：

* 同一条缺陷在两张表里各写一个状态（既说已修复又说仍存在）；
* 开放项没标级别，读者无法判断先修哪条；
* 已修复项没带得走的引证（提交号 / 用例名 / 文件行号），过两个月没人能复查；
* 第五节统计和上面三张表数不上——数字一旦对不上，整份清单就没人信了。

这里只断言"文件内部自洽"，不判定缺陷真假：真假归人，格式归测试。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[2]
BUGS = ROOT / "docs" / "BUGS.md"

ENTRY_RE = re.compile(r"^\|\s*([FBP]-\d+)")


def _sections() -> Dict[str, List[str]]:
    sections: Dict[str, List[str]] = {}
    current = ""
    for line in BUGS.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = []
        elif current:
            sections[current].append(line)
    return sections


def _rows(prefix: str, mark: str) -> List[str]:
    for title, lines in _sections().items():
        if title.startswith(prefix):
            return [line for line in lines if line.startswith(f"| {mark}")]
    raise AssertionError(f"BUGS.md 缺少以「{prefix}」开头的表")


def _ids(rows: List[str]) -> List[str]:
    out = []
    for row in rows:
        match = ENTRY_RE.match(row)
        if match:
            out.append(match.group(1))
    return out


def _fixed_rows() -> List[str]:
    """已修复项：第一节的 F/B 表 + 二·B 安全验收表里标“已修”的行。

    卡53 把 HTTP API 安全的 B-15–B-18 单独放在「二·B」表，B-19 是加固记录、
    不是修复项；统计只数标了“已修”的行，避免把记录项混进已修复数。
    """
    rows = _rows("一、", "F-") + _rows("一、", "B-")
    rows += [row for row in _rows("二·B", "B-") if "已修" in row]
    return rows


def test_bugs_file_exists_and_has_three_tables() -> None:
    assert BUGS.exists(), f"缺少 {BUGS}"
    titles = list(_sections())
    for prefix in ("一、", "二、", "三、", "五、"):
        assert any(title.startswith(prefix) for title in titles), f"缺少「{prefix}」段：{titles}"


def test_every_entry_appears_exactly_once() -> None:
    all_ids = _ids(_rows("一、", "F-")) + _ids(_rows("一、", "B-"))
    all_ids += _ids(_rows("二、", "B-")) + _ids(_rows("三、", "P-")) + _ids(_rows("二·B", "B-"))
    duplicated = {i for i in all_ids if all_ids.count(i) > 1}
    assert not duplicated, f"同一条缺陷出现在多张表里：{duplicated}"


def test_open_entries_carry_a_level() -> None:
    for row in _rows("二、", "B-"):
        cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
        assert len(cells) >= 2, f"开放项缺少级别列：{row}"
        assert cells[1] in {"低", "中", "高"}, f"级别只能取 低/中/高，实际是「{cells[1]}」：{row}"


def test_fixed_entries_carry_evidence() -> None:
    for row in _fixed_rows():
        assert "引证" in row, f"已修复项必须写「引证：…」，否则无法复查：{row}"


def _claimed(label: str) -> int:
    for title, lines in _sections().items():
        if not title.startswith("五、"):
            continue
        for line in lines:
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) >= 2 and label in cells[0]:
                return int(cells[1])
    raise AssertionError(f"第五节缺少「{label}」统计行")


def test_stats_match_the_tables() -> None:
    assert _claimed("开放缺陷") == len(_rows("二、", "B-"))
    # 卡83/85 把第三节标题从“待真机确认”扩成“待真机 / 待环境确认”（P-04
    # 已从真机依赖分离），统计行标签随之改名。这里取共同前缀，避免文档改
    # 一个标题就整份清单回归变红。
    assert _claimed("待真机") == len(_rows("三、", "P-"))
    assert _claimed("已修复") == len(_fixed_rows())
