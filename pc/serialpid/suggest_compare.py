# -*- coding: utf-8 -*-
"""建议比较（card98 / 0.3.0 主线 B2）——只读，不决策、不下发。

B1 只负责“把每次建议记下来、画出来”，B2 回答三个用户问题：

1. 哪次建议最“新”（时间新鲜度，最近的权重高）；
2. 当前 PID 参数离哪次建议最近（对 Kp/Ki/Kd 的量级做归一化后再算距离）；
3. 各次建议的模型变化与 ``model_drift`` 漂移曲线是否一致（保守阈值）。

这里**不**自动选择“该采纳哪次”，也**不**生成可下发参数。输出的
``recommendation`` 只允许“建议人工复核 / 继续积累 / 当前参数未知 / 无历史”
这几种结论。所有函数都是纯函数或纯读盘，不碰串口、不写设备。

阈值刻意保守：漂移小于 20% 一律写“未检测到明显漂移”，不判失配；
只有漂移方向相反，或漂移幅度与建议幅度差 ≥ 50 个百分点，才标
``drift_detected``。宁可漏报，也不误报。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .model_drift import finite_or_none, now_iso
from .model_drift import read_records as read_drift_records
from .suggest_history import LEVELS, read_records as read_suggestion_records

#: 新鲜度半衰期：7 天。权重只用于排序/解释，不参与“自动采纳”。
FRESHNESS_HALF_LIFE_H = 7 * 24.0
#: 漂移达到该相对幅度才进入一致性判定（20%）。
DRIFT_SIGNIFICANT = 0.20
#: 方向相反时，两边至少各有 10% 变化才判失配。
DRIFT_OPPOSITE_MIN = 0.10
#: 同向但幅度差达到 50 个百分点，才判“明显不一致”。
DRIFT_DIVERGENCE = 0.50
#: 距离分档（相对距离，0 表示完全一致）。
DISTANCE_NEAR = 0.15
DISTANCE_MID = 0.35
DISTANCE_FAR = 0.70

DEFAULT_LEVEL = "中"
MODEL_KEYS = ("gain", "tau1_s", "delay_s")
PARAM_KEYS = ("kp", "ki", "kd")


def _parse_time(value: Any) -> Optional[datetime]:
    """宽松解析 ISO 时间；无法解析返回 ``None``（不猜时间）。"""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = None
    if parsed is None:
        for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        # 无时区的时间按当前本地时区理解，避免把本地时间当成 UTC。
        parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return parsed


def _now(value: Optional[datetime] = None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return value


def _age_hours(value: Any, now: datetime) -> Optional[float]:
    parsed = _parse_time(value)
    if parsed is None:
        return None
    seconds = (now - parsed).total_seconds()
    return max(0.0, seconds / 3600.0)


def freshness_weight(age_hours: Optional[float], half_life_h: float = FRESHNESS_HALF_LIFE_H) -> Optional[float]:
    """指数半衰期权重：0 h=1.0，7 天=0.5；时间未知返回 ``None``。"""
    if age_hours is None:
        return None
    if half_life_h <= 0:
        return None
    return round(math.pow(0.5, max(0.0, float(age_hours)) / float(half_life_h)), 4)


def _model(record: Dict[str, Any]) -> Dict[str, Optional[float]]:
    block = record.get("model") if isinstance(record.get("model"), dict) else {}
    return {key: finite_or_none(block.get(key)) for key in MODEL_KEYS}


def _suggestions(record: Dict[str, Any]) -> Dict[str, Dict[str, Optional[float]]]:
    source = record.get("suggestions") if isinstance(record.get("suggestions"), dict) else {}
    result: Dict[str, Dict[str, Optional[float]]] = {}
    for level in LEVELS:
        block = source.get(level) if isinstance(source.get(level), dict) else {}
        result[level] = {key: finite_or_none(block.get(key)) for key in PARAM_KEYS}
    return result


def _normalize_current(value: Any) -> Optional[Dict[str, Optional[float]]]:
    if not isinstance(value, dict):
        return None
    result = {key: finite_or_none(value.get(key)) for key in PARAM_KEYS}
    if not any(result.values()):
        return None
    for key in ("sp", "source"):
        if key in value:
            result[key] = value.get(key)  # type: ignore[assignment]
    return result


def _distance_detail(current: Dict[str, Any], suggested: Dict[str, Any]) -> Dict[str, Any]:
    """按每个参数的量级归一化后的均方根相对距离（0=一致，1≈差一倍）。

    不做“Kp 大就天然占主导”的裸欧氏距离：Ki 常常比 Kp 小两个数量级，
    直接用欧氏距离会被 Kp 完全支配。这里每个分量除以 ``max(|a|,|b|)``，
    再对可用分量取均方根；缺一个分量就只算剩下的，并在 ``missing`` 里写明。
    """
    terms: List[float] = []
    missing: List[str] = []
    for key in PARAM_KEYS:
        current_value = finite_or_none(current.get(key))
        suggested_value = finite_or_none(suggested.get(key))
        if current_value is None or suggested_value is None:
            missing.append(key)
            continue
        denom = max(abs(current_value), abs(suggested_value), 1e-9)
        terms.append(((suggested_value - current_value) / denom) ** 2)
    distance = round(math.sqrt(sum(terms) / len(terms)), 4) if terms else None
    return {"distance": distance, "components": len(terms), "missing": missing}


def distance_label(distance: Optional[float]) -> str:
    if distance is None:
        return "无法计算"
    if distance <= DISTANCE_NEAR:
        return "接近"
    if distance <= DISTANCE_MID:
        return "有差距"
    if distance <= DISTANCE_FAR:
        return "差距明显"
    return "差距大"


def _distance_text(distance: Optional[float]) -> str:
    return "无法计算" if distance is None else f"{distance:.3f}"


def _relative_change(old: Optional[float], new: Optional[float]) -> Optional[float]:
    if old is None or new is None or abs(old) < 1e-12:
        return None
    return (new - old) / abs(old)


def _model_evolution(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    usable = [row for row in rows if any(value is not None for value in row["model"].values())]
    if len(usable) < 2:
        return {
            "available": False,
            "note": "少于两条可用模型记录，不能算趋势",
            "from": None,
            "to": None,
            "changes": {},
        }
    first, last = usable[0], usable[-1]
    changes = {key: _relative_change(first["model"].get(key), last["model"].get(key)) for key in MODEL_KEYS}
    span = None
    first_time = _parse_time(first.get("recorded_at"))
    last_time = _parse_time(last.get("recorded_at"))
    if first_time is not None and last_time is not None:
        span = round((last_time - first_time).total_seconds() / 3600.0, 2)
    return {
        "available": True,
        "from": {"index": first["index"], "recorded_at": first.get("recorded_at"), **first["model"]},
        "to": {"index": last["index"], "recorded_at": last.get("recorded_at"), **last["model"]},
        "changes": changes,
        "span_hours": span,
        "note": "相对变化 (新-旧)/|旧|；旧值为 0 时无法计算，置 null",
    }


def _pick_drift_records(drift_records: List[Dict[str, Any]], rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """优先取建议时间窗内的漂移点；时间不可比时整段不用，避免错配。"""
    first_time = _parse_time(rows[0].get("recorded_at")) if rows else None
    last_time = _parse_time(rows[-1].get("recorded_at")) if rows else None
    points = []
    for item in drift_records:
        model = item.get("model") if isinstance(item.get("model"), dict) else {}
        if not any(finite_or_none(model.get(key)) is not None for key in MODEL_KEYS):
            continue
        when = _parse_time(item.get("recorded_at"))
        if first_time is None or last_time is None or when is None:
            continue
        if first_time <= when <= last_time:
            points.append((when, item))
    points.sort(key=lambda pair: pair[0])
    return [item for _, item in points]


def _consistency(drift_records: List[Dict[str, Any]], rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    picked = _pick_drift_records(drift_records, rows)
    thresholds = {
        "significant_pct": round(DRIFT_SIGNIFICANT * 100, 1),
        "opposite_min_pct": round(DRIFT_OPPOSITE_MIN * 100, 1),
        "divergence_pct": round(DRIFT_DIVERGENCE * 100, 1),
    }
    if len(rows) < 2:
        return {
            "status": "insufficient_drift",
            "detected": False,
            "thresholds": thresholds,
            "drift_count": len(picked),
            "drift_changes": {},
            "suggestion_changes": {},
            "mismatches": [],
            "drift_pct": None,
            "note": "少于两次建议，无法判断漂移与建议是否一致",
        }
    if not picked:
        return {
            "status": "no_drift_data",
            "detected": False,
            "thresholds": thresholds,
            "drift_count": 0,
            "drift_changes": {},
            "suggestion_changes": {},
            "mismatches": [],
            "drift_pct": None,
            "note": "建议时间窗内没有可比的漂移记录；不猜旧建议是否失配",
        }
    if len(picked) < 2:
        return {
            "status": "insufficient_drift",
            "detected": False,
            "thresholds": thresholds,
            "drift_count": len(picked),
            "drift_changes": {},
            "suggestion_changes": {},
            "mismatches": [],
            "drift_pct": None,
            "note": "建议时间窗内只有 1 条漂移记录，不能算趋势",
        }

    first_drift = _model(picked[0])
    last_drift = _model(picked[-1])
    first_row = next((row for row in rows if any(v is not None for v in row["model"].values())), None)
    last_row = next((row for row in reversed(rows) if any(v is not None for v in row["model"].values())), None)
    if first_row is None or last_row is None or first_row is last_row:
        return {
            "status": "insufficient_drift",
            "detected": False,
            "thresholds": thresholds,
            "drift_count": len(picked),
            "drift_changes": {},
            "suggestion_changes": {},
            "mismatches": [],
            "drift_pct": None,
            "note": "没有足够的可用建议模型，无法与漂移对齐",
        }

    drift_changes = {key: _relative_change(first_drift.get(key), last_drift.get(key)) for key in MODEL_KEYS}
    suggestion_changes = {
        key: _relative_change(first_row["model"].get(key), last_row["model"].get(key))
        for key in MODEL_KEYS
    }
    significant = {
        key: value
        for key, value in drift_changes.items()
        if value is not None and abs(value) >= DRIFT_SIGNIFICANT
    }
    mismatch: List[Dict[str, Any]] = []
    for key, drift_change in significant.items():
        suggestion_change = suggestion_changes.get(key)
        if suggestion_change is None:
            continue
        if (
            suggestion_change * drift_change < 0
            and abs(suggestion_change) >= DRIFT_OPPOSITE_MIN
        ):
            mismatch.append(
                {
                    "field": key,
                    "suggestion_change": round(suggestion_change, 4),
                    "drift_change": round(drift_change, 4),
                    "reason": "方向相反",
                }
            )
        elif abs(suggestion_change - drift_change) >= DRIFT_DIVERGENCE:
            mismatch.append(
                {
                    "field": key,
                    "suggestion_change": round(suggestion_change, 4),
                    "drift_change": round(drift_change, 4),
                    "reason": "幅度差超过阈值",
                }
            )

    drift_pct = round(max(abs(value) for value in significant.values()) * 100, 1) if significant else None
    if not significant:
        status = "stable"
        note = "漂移未达到 20% 阈值，不判定旧建议失配（宁可漏报，不误报）"
    elif mismatch:
        status = "drift_detected"
        note = "漂移与建议模型变化明显不一致，旧建议可能已失配"
    else:
        status = "consistent"
        note = "漂移与建议模型变化方向/幅度基本一致"
    return {
        "status": status,
        "detected": bool(mismatch),
        "thresholds": thresholds,
        "drift_count": len(picked),
        "drift_window": {
            "from": picked[0].get("recorded_at"),
            "to": picked[-1].get("recorded_at"),
        },
        "drift_changes": {key: (round(value, 4) if value is not None else None) for key, value in drift_changes.items()},
        "suggestion_changes": {
            key: (round(value, 4) if value is not None else None) for key, value in suggestion_changes.items()
        },
        "mismatches": mismatch,
        "drift_pct": drift_pct,
        "note": note,
    }


def _recommendation(
    rows: List[Dict[str, Any]],
    current: Optional[Dict[str, Any]],
    nearest: Optional[Dict[str, Any]],
    latest: Optional[Dict[str, Any]],
    consistency: Dict[str, Any],
    latest_distance: Optional[float],
) -> Dict[str, Any]:
    if not rows:
        return {
            "action": "no_data",
            "text": "还没有建议历史；先生成至少两次建议，再来比较。本报告不自动下发。",
            "nearest_index": None,
            "latest_index": None,
        }
    if len(rows) == 1:
        return {
            "action": "collect_more",
            "text": "只有 1 次建议，无法比较新鲜度、漂移一致性与距离；请再积累一次不同对象状态下的建议。本报告不自动下发。",
            "nearest_index": 1,
            "latest_index": 1,
        }
    if current is None:
        return {
            "action": "current_unknown",
            "text": "当前 PID 参数未知，无法算与各次建议的距离；只能看模型趋势，建议人工复核。本报告不自动下发。",
            "nearest_index": nearest.get("index") if nearest else None,
            "latest_index": latest.get("index") if latest else None,
        }
    if nearest is None:
        return {
            "action": "manual_review",
            "text": "各次建议缺少完整 Kp/Ki/Kd，无法算距离；只能看模型趋势，建议人工复核。本报告不自动下发。",
            "nearest_index": None,
            "latest_index": latest.get("index") if latest else None,
        }

    pieces: List[str] = []
    if nearest.get("index") != latest.get("index"):
        pieces.append(
            f"第 {nearest['index']} 次建议离当前最近（相对距离 {nearest['distance']:.3f}，"
            f"{distance_label(nearest.get('distance'))}），最新是第 {latest['index']} 次"
            f"（{_distance_text(latest_distance)}）"
        )
    else:
        pieces.append(
            f"最近一次建议（第 {latest['index']} 次）与当前参数相对距离 "
            f"{_distance_text(latest_distance)}（{distance_label(latest_distance)}）"
        )
    state = consistency.get("status")
    if state == "drift_detected":
        pieces.append(
            f"对象漂移约 {consistency.get('drift_pct')}%，与建议模型变化不一致，旧建议可能已失配"
        )
    elif state == "consistent":
        pieces.append(
            f"对象漂移约 {consistency.get('drift_pct')}%，与建议模型变化基本一致"
        )
    elif state == "stable":
        pieces.append("漂移未达到 20% 阈值，暂不判定旧建议失配")
    else:
        pieces.append("漂移证据不足，暂不判定旧建议是否失配")
    pieces.append("建议人工复核是否更新；是否采纳由你决定，本报告不自动下发")
    return {
        "action": "manual_review",
        "text": "；".join(pieces) + "。",
        "nearest_index": nearest["index"],
        "latest_index": latest["index"],
    }


def compare(
    records: List[Dict[str, Any]],
    drift_records: Optional[List[Dict[str, Any]]] = None,
    current: Optional[Dict[str, Any]] = None,
    level: str = DEFAULT_LEVEL,
    now: Optional[datetime] = None,
    half_life_h: float = FRESHNESS_HALF_LIFE_H,
) -> Dict[str, Any]:
    """生成建议比较报告（纯函数，不读盘、不下发）。

    ``records`` 按时间从旧到新（与 ``suggest_history.read_records`` 一致）。
    ``current`` 优先用调用方给的实时参数；没有就回退到最近一条历史里的
    ``current`` 快照，并在 ``current_source`` 里写明来源。
    """
    if level not in LEVELS:
        raise ValueError(f"level 必须是 {'/'.join(LEVELS)}，收到 {level!r}")
    moment = _now(now)
    rows: List[Dict[str, Any]] = []

    for index, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            continue
        age = _age_hours(record.get("recorded_at"), moment)
        model = _model(record)
        suggestions = _suggestions(record)
        snapshot = _normalize_current(record.get("current"))
        rows.append(
            {
                "index": index,
                "recorded_at": record.get("recorded_at"),
                "age_hours": round(age, 2) if age is not None else None,
                "freshness_weight": freshness_weight(age, half_life_h),
                "freshness_rank": None,  # 最后统一按时间/顺序填
                "status": record.get("status"),
                "usable_for_tuning": bool(record.get("usable_for_tuning")),
                "model": model,
                "model_ratio": {},
                "suggestions": suggestions,
                "current_snapshot": snapshot,
                "distance": None,
                "distance_label": "无法计算",
                "distance_detail": {"distance": None, "components": 0, "missing": list(PARAM_KEYS)},
                "is_latest": False,
                "is_nearest": False,
                "stale_risk": False,
            }
        )

    # 时间未知的记录按出现顺序排在已知时间之后，避免伪造“最新”。
    rows.sort(
        key=lambda row: (
            0 if _parse_time(row.get("recorded_at")) is not None else 1,
            _parse_time(row.get("recorded_at")) or datetime.min.replace(tzinfo=timezone.utc),
            row["index"],
        )
    )
    for index, row in enumerate(rows):
        row["freshness_rank"] = len(rows) - index
    first_model_row = next((row for row in rows if any(v is not None for v in row["model"].values())), None)
    if first_model_row is not None:
        for row in rows:
            row["model_ratio"] = {
                key: (
                    round(row["model"].get(key) / first_model_row["model"].get(key), 4)
                    if row["model"].get(key) is not None
                    and first_model_row["model"].get(key) not in (None, 0)
                    else None
                )
                for key in MODEL_KEYS
            }

    current_block = _normalize_current(current)
    current_source = "live"
    if current_block is None:
        latest_record = records[-1] if records and isinstance(records[-1], dict) else {}
        current_block = _normalize_current(latest_record.get("current"))
        current_source = "latest_record" if current_block is not None else "unknown"

    for row in rows:
        if current_block is None:
            continue
        detail = _distance_detail(current_block, row["suggestions"].get(level, {}))
        row["distance_detail"] = detail
        row["distance"] = detail["distance"]
        row["distance_label"] = distance_label(detail["distance"])

    candidates = [row for row in rows if row.get("distance") is not None]
    nearest = min(candidates, key=lambda row: (row["distance"], -row["index"])) if candidates else None
    latest = rows[-1] if rows else None
    if nearest is not None:
        nearest["is_nearest"] = True
    latest_distance = latest.get("distance") if latest else None
    if latest is not None:
        latest["is_latest"] = True

    evolution = _model_evolution(rows)
    consistency = _consistency(drift_records or [], rows)
    if consistency.get("status") == "drift_detected" and latest is not None:
        for row in rows:
            if row is not latest:
                row["stale_risk"] = True

    recommendation = _recommendation(rows, current_block, nearest, latest, consistency, latest_distance)
    report: Dict[str, Any] = {
        "ok": True,
        "available": bool(rows),
        "count": len(rows),
        "level": level,
        "generated_at": now_iso(),
        "writes_device": False,
        "auto_apply": False,
        "current": current_block,
        "current_source": current_source,
        "weights": {
            "half_life_hours": half_life_h,
            "note": "指数半衰期；权重只用于排序/解释，不参与自动采纳",
        },
        "rows": rows,
        "latest": latest,
        "nearest": nearest,
        "latest_distance": latest_distance,
        "latest_distance_label": distance_label(latest_distance),
        "nearest_distance": nearest.get("distance") if nearest else None,
        "nearest_distance_label": distance_label(nearest.get("distance")) if nearest else "无法计算",
        "model_evolution": evolution,
        "consistency": consistency,
        "recommendation": recommendation,
    }
    if not rows:
        report["message"] = "还没有建议历史；先生成至少两次建议，再来比较。"
    else:
        report["message"] = recommendation["text"]
    return report


def render_text(report: Dict[str, Any]) -> str:
    """人读报告：表格化列出每次建议 + 模型趋势 + 一致性 + 一句结论。"""
    report = report or {}
    lines: List[str] = ["建议比较报告（只读）"]
    if not report.get("available"):
        lines.append("状态：还没有可比较的建议历史")
        lines.append(str(report.get("message") or "先生成至少两次建议。"))
        lines.append("边界：不自动选择、不自动下发。")
        return "\n".join(lines)

    level = report.get("level", DEFAULT_LEVEL)
    lines.append(f"档位：{level}")
    current = report.get("current")
    if current:
        lines.append(
            "当前参数："
            f"Kp={current.get('kp')} Ki={current.get('ki')} Kd={current.get('kd')}"
            f"（来源：{report.get('current_source')}）"
        )
    else:
        lines.append("当前参数：未知（无法算距离）")

    lines.append("")
    lines.append("各次建议：")
    for row in report.get("rows") or []:
        model = row.get("model") or {}
        suggested = (row.get("suggestions") or {}).get(level, {})
        distance = row.get("distance")
        distance_text = "—" if distance is None else f"{distance:.3f}"
        lines.append(
            f"  {row.get('index')}. {str(row.get('recorded_at') or '—').replace('T', ' ')} "
            f"[{row.get('status') or '—'}] "
            f"K={model.get('gain')} τ={model.get('tau1_s')} L={model.get('delay_s')} "
            f"Kp={suggested.get('kp')} Ki={suggested.get('ki')} Kd={suggested.get('kd')} "
            f"距离={distance_text} 新鲜度={row.get('freshness_weight')} "
            f"{'← 最近' if row.get('is_nearest') else ''}"
            f"{' 最新' if row.get('is_latest') else ''}"
        )

    evolution = report.get("model_evolution") or {}
    if evolution.get("available"):
        changes = evolution.get("changes") or {}
        lines.append("")
        lines.append("模型演变（相对第一次可用建议）：")
        for key in MODEL_KEYS:
            value = changes.get(key)
            lines.append(f"  {key}: {'—' if value is None else f'{value * 100:+.1f}%'}")
    else:
        lines.append("")
        lines.append(f"模型演变：{evolution.get('note') or '不足两条记录'}")

    consistency = report.get("consistency") or {}
    lines.append("")
    lines.append(f"漂移一致性：{consistency.get('status')}（{consistency.get('note')}）")
    if consistency.get("status") in ("stable", "drift_detected", "consistent"):
        lines.append(
            f"  阈值：漂移≥{consistency.get('thresholds', {}).get('significant_pct')}%才判定；"
            f"方向相反或幅度差≥{consistency.get('thresholds', {}).get('divergence_pct')}个百分点才标失配"
        )
    if consistency.get("mismatches"):
        for item in consistency["mismatches"]:
            lines.append(
                f"  失配：{item.get('field')} 建议{item.get('suggestion_change')} "
                f"vs 漂移{item.get('drift_change')}（{item.get('reason')}）"
            )

    lines.append("")
    lines.append("结论：")
    lines.append(str((report.get("recommendation") or {}).get("text") or "建议人工复核。"))
    lines.append("边界：不自动选择、不自动写参数、不自动下发。")
    return "\n".join(lines)


def read_and_compare(
    limit: int = 10,
    level: str = DEFAULT_LEVEL,
    current: Optional[Dict[str, Any]] = None,
    suggestion_path: Optional[str] = None,
    drift_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """读两份 JSONL 并比较（只读；坏行由各自 ``read_records`` 跳过）。"""
    records = read_suggestion_records(path=suggestion_path, limit=limit)
    drift_limit = max(20, int(limit) * 4)
    drift_records = read_drift_records(path=drift_path, limit=drift_limit)
    return compare(records, drift_records, current=current, level=level, now=now)


__all__ = [
    "DEFAULT_LEVEL",
    "FRESHNESS_HALF_LIFE_H",
    "DRIFT_SIGNIFICANT",
    "DRIFT_OPPOSITE_MIN",
    "DRIFT_DIVERGENCE",
    "compare",
    "read_and_compare",
    "render_text",
    "freshness_weight",
    "distance_label",
]
