# -*- coding: utf-8 -*-
"""模型漂移记录（card52 的只读存储层）。

一条记录 = 一次定时辨识的结果。JSONL 追加写，HTTP API 与报告脚本都只读。

为什么单独一层：
- ``tools/model_tracker.py``（采集/辨识/报告）与 GUI 的 ``GET /api/model``
  必须看到同一份文件、同一套解析规则；
- 解析要能容忍"写了一半的末行"和人工编辑过的坏行——报告不能因为一条坏
  记录整份失败。
"""

from __future__ import annotations

import json
import math
import os
import time
from typing import Any, Dict, List, Optional

from .config import model_drift_path

#: 单条记录里允许出现的模型参数字段（写入方与读取方共用）
MODEL_FIELDS = ("gain", "tau1_s", "tau2_s", "delay_s")


def drift_path() -> str:
    """当前生效的漂移记录路径（``SERIALPID_MODEL_DRIFT`` 可覆盖）。"""
    return model_drift_path()


def finite_or_none(value: Any) -> Optional[float]:
    """JSON 不允许 NaN/Infinity；非有限数转 ``None``（不改变有限数的值）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def append_record(record: Dict[str, Any], path: Optional[str] = None) -> str:
    """追加一条记录并落盘（写完即 flush + fsync，崩溃也不丢已完成的辨识）。"""
    target = path or drift_path()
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


def read_records(path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """读取漂移记录；坏行跳过（返回的每条都保证是对象）。

    ``limit`` 取**最近** N 条，返回顺序仍是从旧到新。
    """
    target = path or drift_path()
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
    if limit is not None and limit > 0:
        records = records[-int(limit):]
    return records


def summarize(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """给 API 的紧凑摘要：不改变任何数值，只挑字段。"""
    latest = records[-1] if records else None
    history = []
    for item in records:
        model = item.get("model") if isinstance(item.get("model"), dict) else {}
        history.append(
            {
                "recorded_at": item.get("recorded_at"),
                "status": item.get("status"),
                "family": model.get("family"),
                **{key: model.get(key) for key in MODEL_FIELDS},
                "r2": model.get("r2"),
                "rmse": model.get("rmse"),
            }
        )
    return {
        "available": bool(records),
        "count": len(records),
        "latest": latest,
        "history": history,
    }


def now_iso() -> str:
    """本地时区的秒级 ISO 时间戳（人看报告时不用再换算）。"""
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")
