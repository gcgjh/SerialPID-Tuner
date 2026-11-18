# -*- coding: utf-8 -*-
"""建议历史记录（卡92 / 0.3.0 主线 B1 的只读存储层）。

一条记录 = 用户在 B0 只读链上**生成的一次建议**（对象模型 + IMC 三档 + 置信 +
时间戳 + 数据窗口）。JSONL 追加写，GUI / HTTP API 只读。

为什么单独一层：

* 复用 :mod:`serialpid.model_drift` 的记录范式——``recorded_at`` / ``status`` /
  ``model.{gain,tau1_s,tau2_s,delay_s,r2,rmse}`` 字段名与漂移记录完全一致，
  以后要合并视图或迁移不会因为两套字段名而重构；
* 与漂移记录分开存（不同文件、不同写入者）：漂移是定时辨识器写的"对象在变"，
  建议是用户动作写的"我给过什么建议"；
* 解析要容忍坏行与写了一半的末行——历史视图不能因为一条坏记录整份打不开。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Iterable, List, Optional

from .config import suggest_history_path
from .model_drift import finite_or_none, now_iso

#: 记录里允许出现的建议参数字段（快/中/慢三档每档一套）
SUGGEST_FIELDS = ("kp", "ki", "kd", "ti", "td", "lam_s")

#: 建议档位固定顺序（与 ``imc_tuning.LAMBDA_LEVELS`` 一致，这里只做展示排序）
LEVELS = ("快", "中", "慢")

#: 与 ``model_drift.MODEL_FIELDS`` 同名的模型参数字段（对齐而非合并）
MODEL_FIELDS = ("gain", "tau1_s", "tau2_s", "delay_s")


def history_path() -> str:
    """当前生效的建议历史路径（``SERIALPID_SUGGEST_HISTORY`` 可覆盖）。"""
    return suggest_history_path()


# --------------------------------------------------------------------------- #
# 写
# --------------------------------------------------------------------------- #


def record_from_report(report: Dict[str, Any]) -> Dict[str, Any]:
    """把一份 B0 建议报告压成一条历史记录（纯函数，不落盘）。

    * 只接受 ``available=True`` 的报告：不可辨识那次没有建议可记，硬记一条
      全 ``null`` 的记录只会让趋势图变成噪声；
    * ``model.tau1_s`` 存的是报告里的 **FOPDT 等效 τ**（SOPDT 已在 B0 降档），
      所以 ``tau2_s`` 恒为 ``0``，并在 ``model.note`` 里写明。
    """
    if not report.get("available"):
        raise ValueError("不可用的建议报告没有可记录的参数")
    model = report.get("model") or {}
    ident = report.get("identify") or {}
    conf = report.get("confidence") or {}
    comp = report.get("comparison") or {}

    suggestions: Dict[str, Dict[str, Optional[float]]] = {}
    for name, block in (report.get("suggestions") or {}).items():
        if not isinstance(block, dict):
            continue
        params = block.get("params") or {}
        entry = {key: finite_or_none(params.get(key)) for key in SUGGEST_FIELDS}
        entry["lam_s"] = finite_or_none(block.get("lam_s"))
        suggestions[str(name)] = entry

    ratios: Dict[str, Dict[str, Optional[float]]] = {}
    for name, row in (comp.get("levels") or {}).items():
        if not isinstance(row, dict):
            continue
        ratios[str(name)] = {
            key: finite_or_none((row.get(key) or {}).get("ratio"))
            if isinstance(row.get(key), dict) else None
            for key in ("kp", "ki", "kd")
        }

    return {
        "recorded_at": now_iso(),
        "report_generated_at": report.get("generated_at"),
        "source": ident.get("source"),
        "status": conf.get("status") or ident.get("status"),
        "usable_for_tuning": bool(conf.get("usable_for_tuning")),
        "level": report.get("level"),
        "form": report.get("form"),
        "model": {
            "family": model.get("kind"),
            "gain": finite_or_none(model.get("k")),
            # 与 model_drift 同名：tau1_s 放 FOPDT 等效 τ，tau2_s 恒 0（已降档）
            "tau1_s": finite_or_none(model.get("tau")),
            "tau2_s": 0.0,
            "delay_s": finite_or_none(model.get("l")),
            "r2": finite_or_none(conf.get("r2")),
            "rmse": finite_or_none(conf.get("rmse")),
            "n": conf.get("n"),
            "note": "tau1_s 为 FOPDT 等效时间常数（SOPDT 已按 τ1+τ2 降档）",
        },
        "suggestions": suggestions,
        "comparison": ratios,
        "current": _current_block(report.get("current")),
        "window": ident.get("window"),
        "segment": ident.get("segment"),
        "auto_apply": False,
        "writes_device": False,
    }


def _current_block(current: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(current, dict):
        return None
    values = {key: finite_or_none(current.get(key)) for key in ("kp", "ki", "kd", "sp")}
    if all(value is None for value in values.values()):
        return None
    values["source"] = current.get("source")
    return values


def append_report(report: Dict[str, Any], path: Optional[str] = None) -> str:
    """追加一条建议历史；``available=False`` 的报告直接拒绝（返回空串不写）。"""
    if not report.get("available"):
        return ""
    record = record_from_report(report)
    return append_record(record, path=path)


def append_record(record: Dict[str, Any], path: Optional[str] = None) -> str:
    """追加一条已构造好的记录（写完 flush + fsync，与漂移记录同一口径）。"""
    target = path or history_path()
    directory = os.path.dirname(target)
    if directory:
        os.makedirs(directory, exist_ok=True)
    record.setdefault("recorded_at", now_iso())
    line = json.dumps(record, ensure_ascii=False, allow_nan=False)
    with open(target, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return target


# --------------------------------------------------------------------------- #
# 读
# --------------------------------------------------------------------------- #


def read_records(path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """读建议历史；坏行跳过，``limit`` 取最近 N 条（返回仍从旧到新）。"""
    target = path or history_path()
    if not os.path.isfile(target):
        return []
    records: List[Dict[str, Any]] = []
    with open(target, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(item, dict):
                records.append(item)
    if limit is not None and int(limit) > 0:
        records = records[-int(limit):]
    return records


def summarize(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """给 API / 表格用的紧凑摘要（数值不加工，只挑字段）。"""
    latest = records[-1] if records else None
    history: List[Dict[str, Any]] = []
    for item in records:
        model = item.get("model") if isinstance(item.get("model"), dict) else {}
        history.append(
            {
                "recorded_at": item.get("recorded_at"),
                "status": item.get("status"),
                "usable_for_tuning": bool(item.get("usable_for_tuning")),
                "family": model.get("family"),
                **{key: model.get(key) for key in MODEL_FIELDS},
                "r2": model.get("r2"),
                "rmse": model.get("rmse"),
                "level": item.get("level"),
                "kp": {
                    name: ((item.get("suggestions") or {}).get(name) or {}).get("kp")
                    for name in LEVELS
                },
                "current_kp": ((item.get("current") or {}).get("kp")),
            }
        )
    return {
        "available": bool(records),
        "count": len(records),
        "latest": latest,
        "history": history,
    }


def overlay(records: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """漂移 + 建议的叠加数据：每条记录一个点，并给出"相对第一次"的归一化序列。

    * x 轴用**序号**而不是时间：同一秒内连生成两次建议也算两个不同的点；
    * 归一化基准是第一条记录；基准缺失或为 0 时该点给 ``None``（画图断线，
      不是补 1.0 假装没变）。
    """
    points: List[Dict[str, Any]] = []
    for index, item in enumerate(records):
        model = item.get("model") if isinstance(item.get("model"), dict) else {}
        suggestions = item.get("suggestions") if isinstance(item.get("suggestions"), dict) else {}
        points.append(
            {
                "index": index,
                "recorded_at": item.get("recorded_at"),
                "status": item.get("status"),
                "usable_for_tuning": bool(item.get("usable_for_tuning")),
                "family": model.get("family"),
                "k": model.get("gain"),
                "tau": model.get("tau1_s"),
                "delay": model.get("delay_s"),
                "r2": model.get("r2"),
                "kp": {name: (suggestions.get(name) or {}).get("kp") for name in LEVELS},
                "current_kp": (item.get("current") or {}).get("kp"),
            }
        )

    base = points[0] if points else None
    normalized: Dict[str, Any] = {"k": [], "tau": [], "delay": [],
                                 "kp": {name: [] for name in LEVELS}}
    for point in points:
        for key, field in (("k", "k"), ("tau", "tau"), ("delay", "delay")):
            normalized[key].append(_ratio(point.get(field), base.get(field) if base else None))
        for name in LEVELS:
            normalized["kp"][name].append(
                _ratio((point.get("kp") or {}).get(name),
                       ((base or {}).get("kp") or {}).get(name))
            )
    return {
        "count": len(points),
        "baseline_at": base.get("recorded_at") if base else None,
        "points": points,
        "normalized": normalized,
        "note": ("归一化以第一条记录为 1.0；null 表示该项缺失或基线为 0"
                 "（画图时断线，不补值）"),
    }


def _ratio(value: Any, base: Any) -> Optional[float]:
    value_num = finite_or_none(value)
    base_num = finite_or_none(base)
    if value_num is None or base_num is None or abs(base_num) <= 1e-12:
        return None
    return round(value_num / base_num, 6)
