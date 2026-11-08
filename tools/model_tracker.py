# -*- coding: utf-8 -*-
"""定时模型辨识器（card52）：定时截取数据 → 辨识 → 漂移记录 → 人话报告。

只读边界（写死在代码结构里）：

- 对接口只发 ``GET``（``/api/status`` / ``/api/telemetry``）；本文件里没有
  任何 POST / 下发参数的函数，也没有 import 协议层的 ``pack_*``；
- 辨识数值全部来自辨识引擎（card51）；本文件只做字段改名与 JSON 表达，
  **不重算、不平滑、不二次加工任何模型参数**；
- LLM 只收到摘要与参数（不发原始采样），输出永远标注「AI 生成，仅供参考」；
- 无网络 / 无密钥 / LLM 报错时降级为「纯数值报告」，功能不残废。

用法（在仓库根目录）：

    python tools/model_tracker.py --once
    python tools/model_tracker.py --loop
    python tools/model_tracker.py --once --config docs/model_tracker.example.json
"""

from __future__ import annotations

import argparse
import html
import importlib
import inspect
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# 与 GUI 共用同一份漂移存储与路径口径
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PC_DIR = os.path.join(_REPO_ROOT, "pc")
if _PC_DIR not in sys.path:
    sys.path.insert(0, _PC_DIR)

from serialpid.model_drift import (  # noqa: E402
    MODEL_FIELDS,
    append_record,
    drift_path,
    finite_or_none,
    read_records,
)

#: 引擎默认入口（card51 的契约名；可用 --engine 覆盖）
DEFAULT_ENGINE_SPEC = "serialpid.ident:identify"
#: 单次窗口最多向 API 要多少点（API 上限 5000）
MAX_WINDOW_SAMPLES = 5000
#: 低于这个样本数就标「样本不足」
DEFAULT_MIN_SAMPLES = 60

DEFAULT_CONFIG: Dict[str, Any] = {
    "tracker": {
        "interval_min": 10.0,
        "window_min": 3.0,
        "min_samples": DEFAULT_MIN_SAMPLES,
        "drift_path": "",
        "report_dir": "docs/model_drift",
        "chart": True,
        "engine": DEFAULT_ENGINE_SPEC,
        "model": "auto",
    },
    "llm": {
        "enabled": True,
        "base_url": "",
        "model": "",
        "api_key": "",
        "timeout_s": 60.0,
        "temperature": 0.2,
        "max_tokens": 800,
    },
}

# 引擎字段别名：只做改名，不做数值换算
_FAMILY_KEYS = ("family", "model", "model_type", "structure", "kind", "type")
_GAIN_KEYS = ("gain", "K", "kp_static", "steady_gain")
_TAU1_KEYS = ("tau1_s", "tau1", "T1", "tau_s", "tau")
_TAU2_KEYS = ("tau2_s", "tau2", "T2")
_DELAY_KEYS = ("delay_s", "delay", "L", "theta", "dead_time_s")
_R2_KEYS = ("r2", "R2", "r_squared", "rsq")
_RMSE_KEYS = ("rmse", "residual_std", "fit_rmse")
_REASON_KEYS = ("reason", "message", "note", "detail")
_IDENTIFIABLE_KEYS = ("identifiable", "identified", "valid")


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def _merge(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    result = json.loads(json.dumps(base))
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key].update(value)
        else:
            result[key] = value
    return result


def load_config(path: Optional[str] = None) -> Dict[str, Any]:
    """读 JSON 配置（缺省 / 缺字段回落到内置默认值）。"""
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    target = path
    if target is None:
        candidate = os.path.join(os.path.expanduser("~"), ".serialpid_model_tracker.json")
        if os.path.isfile(candidate):
            target = candidate
    if not target:
        return config
    with open(target, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"配置文件不是 JSON 对象：{target}")
    return _merge(config, payload)


# ---------------------------------------------------------------------------
# 采集（只读）
# ---------------------------------------------------------------------------


class CollectorError(RuntimeError):
    """采集失败（API 不可达 / 返回不是预期形状）。"""


class ApiCollector:
    """只读 API 客户端：只有 GET，没有写参数的方法。"""

    def __init__(self, base_url: str, token: str = "", timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _get_json(self, path: str) -> Any:
        url = f"{self.base_url}{path}"
        request = urllib.request.Request(url, method="GET")
        if self.token:
            request.add_header("X-Token", self.token)
        # 127.0.0.1 不应被系统代理劫走
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
            raise CollectorError(f"读取 {url} 失败：{exc}") from exc
        if not isinstance(payload, dict):
            raise CollectorError(f"{path} 返回不是 JSON 对象")
        return payload

    def status(self) -> Dict[str, Any]:
        return self._get_json("/api/status")

    def samples(self, limit: int) -> List[Dict[str, Any]]:
        payload = self._get_json(f"/api/telemetry?limit={int(limit)}")
        rows = payload.get("samples")
        if not isinstance(rows, list):
            raise CollectorError("/api/telemetry 响应缺 samples 数组")
        return [row for row in rows if isinstance(row, dict)]


# ---------------------------------------------------------------------------
# 窗口与激励评估
# ---------------------------------------------------------------------------


def _number(row: Dict[str, Any], key: str) -> Optional[float]:
    return finite_or_none(row.get(key))


def select_window(
    samples: Sequence[Dict[str, Any]], window_min: float, rate_hz: float
    ) -> List[Dict[str, Any]]:
    """取最近 M 分钟（按采样率折算点数；不假设 t_ms 单调，只用尾部）。"""
    if not samples:
        return []
    wanted = int(math.ceil(max(window_min, 0.0) * 60.0 * max(rate_hz, 0.0)))
    if wanted <= 0:
        return list(samples)
    return list(samples[-wanted:])


def assess_stimulus(samples: Sequence[Dict[str, Any]], min_samples: int = DEFAULT_MIN_SAMPLES) -> Dict[str, Any]:
    """判断窗口内有没有足够激励（SU 无变化时辨识会偏，报告要标出来）。"""
    sp_values = [v for v in (_number(row, "sp") for row in samples) if v is not None]
    out_values = [v for v in (_number(row, "out") for row in samples) if v is not None]
    sp_span = (max(sp_values) - min(sp_values)) if sp_values else 0.0
    out_span = (max(out_values) - min(out_values)) if out_values else 0.0
    sp_mean = statistics.fmean(sp_values) if sp_values else 0.0
    threshold = max(abs(sp_mean) * 0.005, 0.05)
    enough_samples = len(samples) >= int(min_samples)
    return {
        "sp_min": min(sp_values) if sp_values else None,
        "sp_max": max(sp_values) if sp_values else None,
        "sp_mean": sp_mean if sp_values else None,
        "sp_span": sp_span,
        "out_span": out_span,
        "threshold": threshold,
        "samples": len(samples),
        "min_samples": int(min_samples),
        "ok": bool(enough_samples and sp_span >= threshold),
        "reason": "" if enough_samples else f"样本不足（{len(samples)} < {min_samples}）",
    }


def data_summary(samples: Sequence[Dict[str, Any]], stimulus: Dict[str, Any]) -> Dict[str, Any]:
    """窗口的数据特征（只描述，不参与辨识）。"""
    pv = [v for v in (_number(row, "pv") for row in samples) if v is not None]
    err = [v for v in (_number(row, "err") for row in samples) if v is not None]
    t0 = samples[0].get("t_ms") if samples else None
    t1 = samples[-1].get("t_ms") if samples else None
    duration = None
    if isinstance(t0, (int, float)) and isinstance(t1, (int, float)):
        duration = (float(t1) - float(t0)) / 1000.0
    return {
        "count": len(samples),
        "duration_s": duration,
        "sp_min": stimulus["sp_min"],
        "sp_max": stimulus["sp_max"],
        "sp_mean": stimulus["sp_mean"],
        "pv_min": min(pv) if pv else None,
        "pv_max": max(pv) if pv else None,
        "pv_mean": statistics.fmean(pv) if pv else None,
        "err_mean": statistics.fmean(err) if err else None,
        "err_std": statistics.pstdev(err) if len(err) >= 2 else None,
        "stimulus_ok": stimulus["ok"],
        "stimulus_reason": stimulus["reason"],
    }


# ---------------------------------------------------------------------------
# 引擎适配（card51 契约）
# ---------------------------------------------------------------------------


class EngineError(RuntimeError):
    """引擎不可用或输出无法解释。"""


def load_engine(spec: str) -> Callable[..., Any]:
    """``module:function`` → callable。"""
    module_name, sep, func_name = spec.partition(":")
    if not sep or not module_name or not func_name:
        raise EngineError(f"引擎入口格式应为 module:function，收到 {spec!r}")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise EngineError(f"无法导入辨识引擎 {module_name}：{exc}") from exc
    func = getattr(module, func_name, None)
    if not callable(func):
        raise EngineError(f"{module_name}:{func_name} 不是可调用对象")
    return func


_ALIASES: Dict[str, Tuple[str, ...]] = {
    "family": _FAMILY_KEYS,
    "gain": _GAIN_KEYS,
    "tau1_s": _TAU1_KEYS,
    "tau2_s": _TAU2_KEYS,
    "delay_s": _DELAY_KEYS,
    "r2": _R2_KEYS,
    "rmse": _RMSE_KEYS,
}


def _pick(payload: Dict[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in payload:
            return payload[key]
    return None


def normalize_result(raw: Any) -> Dict[str, Any]:
    """把引擎输出规整成记录格式；只改键名，不改数值。"""
    if raw is None:
        raise EngineError("辨识引擎返回空结果")
    if hasattr(raw, "to_dict"):
        raw = raw.to_dict()
    elif hasattr(raw, "__dataclass_fields__"):
        import dataclasses

        raw = dataclasses.asdict(raw)
    elif not isinstance(raw, dict):
        raw = dict(vars(raw))
    if not isinstance(raw, dict):
        raise EngineError(f"无法解释引擎输出类型：{type(raw)!r}")

    # 引擎可能把参数放在嵌套的 params 里（card51 的 IdentResult 就是这种形状）；
    # 摊平后只读键，不改任何数值。顶层键优先。
    nested = raw.get("params")
    if isinstance(nested, dict):
        merged = dict(nested)
        merged.update({k: v for k, v in raw.items() if k != "params"})
        raw = merged

    family = _pick(raw, _FAMILY_KEYS)
    if isinstance(family, dict):
        family = family.get("name") or family.get("family")
    model = {key: finite_or_none(_pick(raw, aliases)) for key, aliases in _ALIASES.items()}
    model["family"] = str(family) if family is not None else "unknown"

    identifiable_raw = _pick(raw, _IDENTIFIABLE_KEYS)
    status_raw = raw.get("status")
    if isinstance(identifiable_raw, bool):
        identifiable = identifiable_raw
    elif isinstance(status_raw, str):
        identifiable = status_raw.lower() in {"ok", "accepted", "success", "identified"}
    else:
        identifiable = model["tau1_s"] is not None and model["gain"] is not None
    reason = _pick(raw, _REASON_KEYS) or ""
    if not identifiable and not reason:
        reason = "引擎判定本窗口不可辨识"
    return {
        "model": model,
        "status": "ok" if identifiable else "not_identifiable",
        "reason": str(reason),
    }


def identify(
    engine: Callable[..., Any],
    samples: Sequence[Dict[str, Any]],
    *,
    model_kind: str = "auto",
    sample_period_s: Optional[float] = None,
) -> Dict[str, Any]:
    """调用引擎；输入三列 (t, out, pv)，不注入、不修改原始数据。"""
    if len(samples) < 2:
        raise EngineError("样本不足，无法辨识")
    t: List[float] = []
    for index, row in enumerate(samples):
        t_ms = _number(row, "t_ms")
        if t_ms is None:
            if sample_period_s is None:
                raise EngineError("样本缺 t_ms 且没有采样周期")
            t.append(index * float(sample_period_s))
        else:
            t.append(t_ms / 1000.0)
    out = [_number(row, "out") for row in samples]
    pv = [_number(row, "pv") for row in samples]
    if any(v is None for v in out) or any(v is None for v in pv):
        raise EngineError("窗口内 out/pv 存在非有限值，拒绝喂给引擎")

    dt = sample_period_s
    if dt is None and len(t) >= 2:
        diffs = [t[i + 1] - t[i] for i in range(len(t) - 1)]
        positive = [d for d in diffs if d > 0]
        if positive:
            dt = statistics.median(positive)

    try:
        signature = inspect.signature(engine)
        params = [
            p for p in signature.parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        ]
        kwargs: Dict[str, Any] = {}
        if "sample_period_s" in signature.parameters:
            kwargs["sample_period_s"] = dt
        if "model" in signature.parameters:
            kwargs["model"] = model_kind
        first = params[0].name if params else ""
        if first in ("series", "data"):
            # card51 的入口形状：identify(Series, model=...)。只做序列封装，
            # 平滑与拟合全部在引擎内部完成，本工具不改原始数值。
            from serialpid.ident import series_from_arrays

            sp_values = [_number(row, "sp") for row in samples]
            sp = None if any(v is None for v in sp_values) else sp_values
            raw = engine(series_from_arrays(t, out, pv, sp, t_unit="s"), **kwargs)
        elif len(params) <= 1:
            raw = engine(samples)
        else:
            raw = engine(t, out, pv, **kwargs)
    except EngineError:
        raise
    except Exception as exc:  # noqa: BLE001 - 引擎异常要变成可读的退出原因
        raise EngineError(f"辨识引擎执行失败：{exc}") from exc
    return normalize_result(raw)


# ---------------------------------------------------------------------------
# 漂移图表（纯 SVG / HTML，不引第三方绘图库）
# ---------------------------------------------------------------------------


_METRIC_LABELS = {
    "gain": ("对象增益 K", ""),
    "tau1_s": ("时间常数 τ1", "s"),
    "tau2_s": ("时间常数 τ2（仅 SOPDT）", "s"),
    "delay_s": ("纯延迟 L", "s"),
}


def _metric_points(records: Sequence[Dict[str, Any]], key: str) -> List[Tuple[int, float]]:
    points = []
    for index, record in enumerate(records):
        model = record.get("model") if isinstance(record.get("model"), dict) else {}
        value = finite_or_none(model.get(key))
        if value is not None:
            points.append((index, value))
    return points


def render_drift_svg(records: Sequence[Dict[str, Any]], width: int = 880, panel_h: int = 190) -> str:
    """四面板折线图；缺少某个参数（如 FOPDT 的 τ2）就留空并注明。"""
    height = panel_h * len(_METRIC_LABELS) + 60
    margin_left, margin_right, margin_top = 70, 30, 30
    plot_w = width - margin_left - margin_right
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="Segoe UI, Microsoft YaHei, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
    ]
    for panel, (key, (label, unit)) in enumerate(_METRIC_LABELS.items()):
        top = margin_top + panel * panel_h
        points = _metric_points(records, key)
        parts.append(f'<text x="{margin_left}" y="{top + 16}" font-size="15" fill="#222">{html.escape(label)}</text>')
        parts.append(
            f'<line x1="{margin_left}" y1="{top + 34}" x2="{margin_left + plot_w}" '
            f'y2="{top + 34}" stroke="#dddddd"/>'
        )
        parts.append(
            f'<line x1="{margin_left}" y1="{top + panel_h - 26}" x2="{margin_left + plot_w}" '
            f'y2="{top + panel_h - 26}" stroke="#dddddd"/>'
        )
        if not points:
            parts.append(
                f'<text x="{margin_left}" y="{top + 80}" font-size="13" fill="#999">'
                f'本窗口没有该参数（或全部不可辨识）</text>'
            )
            continue
        values = [value for _, value in points]
        low, high = min(values), max(values)
        if math.isclose(low, high):
            pad = max(abs(low) * 0.02, 1.0)
            low, high = low - pad, high + pad
        count = max(len(records) - 1, 1)
        base_y, plot_h = top + panel_h - 26, panel_h - 60

        def xy(index: int, value: float) -> Tuple[float, float]:
            x = margin_left + (index / count) * plot_w
            y = base_y - ((value - low) / (high - low)) * plot_h
            return x, y

        coords = " ".join(f"{xy(i, v)[0]:.1f},{xy(i, v)[1]:.1f}" for i, v in points)
        parts.append(f'<polyline points="{coords}" fill="none" stroke="#2b6cb0" stroke-width="2"/>')
        for index, value in points:
            x, y = xy(index, value)
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="#2b6cb0"/>')
        last_index, last_value = points[-1]
        x, y = xy(last_index, last_value)
        parts.append(
            f'<text x="{x:.1f}" y="{y - 8:.1f}" font-size="12" fill="#2b6cb0" text-anchor="end">'
            f'{last_value:.4g}{unit}</text>'
        )
        parts.append(
            f'<text x="{margin_left - 8}" y="{top + 40}" font-size="11" fill="#666" text-anchor="end">'
            f'{high:.4g}</text>'
        )
        parts.append(
            f'<text x="{margin_left - 8}" y="{base_y}" font-size="11" fill="#666" text-anchor="end">'
            f'{low:.4g}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def _record_time_label(record: Dict[str, Any]) -> str:
    stamp = str(record.get("recorded_at") or "")
    return stamp[5:16].replace("T", " ") if len(stamp) >= 16 else stamp


def render_drift_html(records: Sequence[Dict[str, Any]], svg: str, title: str = "对象模型漂移") -> str:
    rows = []
    for record in reversed(records):
        model = record.get("model") if isinstance(record.get("model"), dict) else {}
        cells = [
            html.escape(str(record.get("recorded_at") or "")),
            html.escape(str(model.get("family") or "")),
            *(f"{model.get(key):.6g}" if finite_or_none(model.get(key)) is not None else "-"
              for key in MODEL_FIELDS),
            f"{model.get('r2'):.4f}" if finite_or_none(model.get("r2")) is not None else "-",
            html.escape(str(record.get("status") or "")),
        ]
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    header = "".join(
        f"<th>{html.escape(name)}</th>"
        for name in ("时间", "模型", "K", "τ1(s)", "τ2(s)", "L(s)", "R²", "状态")
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>
body {{ font-family: "Segoe UI", "Microsoft YaHei", sans-serif; margin: 24px; color: #222; }}
h1 {{ font-size: 20px; margin-bottom: 4px; }}
p.note {{ color: #666; font-size: 13px; }}
table {{ border-collapse: collapse; margin-top: 18px; font-size: 13px; }}
th, td {{ border: 1px solid #ddd; padding: 4px 10px; text-align: right; }}
th {{ background: #f5f5f5; }}
td:first-child, td:nth-child(2), td:last-child {{ text-align: left; }}
</style></head><body>
<h1>对象模型漂移</h1>
<p class="note">数值来自辨识引擎（card51），未做二次加工；图表只画引擎给出的参数。共 {len(records)} 次辨识。</p>
{svg}
<table><tr>{header}</tr>{''.join(rows)}</table>
</body></html>
"""


def write_chart(records: Sequence[Dict[str, Any]], report_dir: str, title: str = "对象模型漂移") -> Tuple[str, str]:
    os.makedirs(report_dir, exist_ok=True)
    svg = render_drift_svg(records)
    svg_path = os.path.join(report_dir, "model_drift.svg")
    html_path = os.path.join(report_dir, "model_drift.html")
    with open(svg_path, "w", encoding="utf-8") as handle:
        handle.write(svg)
    with open(html_path, "w", encoding="utf-8") as handle:
        handle.write(render_drift_html(records, svg, title))
    return svg_path, html_path


# ---------------------------------------------------------------------------
# LLM 报告（只解释数字，不测量）
# ---------------------------------------------------------------------------


def _delta(new: Optional[float], old: Optional[float]) -> Optional[float]:
    if new is None or old is None or old == 0:
        return None
    return (new - old) / abs(old)


def drift_deltas(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """最近两次的百分比变化（算术派生量，报告里标清是派生）。"""
    if len(records) < 2:
        return {}
    new = records[-1].get("model") if isinstance(records[-1].get("model"), dict) else {}
    old = records[-2].get("model") if isinstance(records[-2].get("model"), dict) else {}
    result: Dict[str, Any] = {}
    for key in MODEL_FIELDS:
        rel = _delta(finite_or_none(new.get(key)), finite_or_none(old.get(key)))
        result[key] = {
            "before": finite_or_none(old.get(key)),
            "after": finite_or_none(new.get(key)),
            "relative": rel,
        }
    return result


def build_llm_prompt(
    records: Sequence[Dict[str, Any]],
    data: Dict[str, Any],
    pid: Optional[Dict[str, Any]],
) -> str:
    payload = {
        "说明": "以下数值来自系统辨识引擎；百分比变化是最近两次辨识的算术派生量。",
        "最近两次辨识": [
            {
                "recorded_at": record.get("recorded_at"),
                "model": record.get("model"),
                "status": record.get("status"),
            }
            for record in records[-2:]
        ],
        "最近两次相对变化": drift_deltas(records),
        "本窗口数据特征": data,
        "当前 PID 参数": pid,
    }
    return (
        "你是控制系统工程师。请只依据下面给出的数值写一份中文诊断报告，"
        "不要编造未给出的测量值，也不要给出任何自动下发参数的指令。\n"
        "报告按四节：\n"
        "1) 漂移幅度评估（哪些参数变了、变化多大、是否超出噪声可解释范围）；\n"
        "2) 是否建议重新整定（给出理由；证据不足时明确说证据不足）；\n"
        "3) 当前 PID 参数与辨识对象的适配度（只做定性判断）；\n"
        "4) 下一步建议（只读建议，例如补一次阶跃、延长观察窗口）。\n"
        "如果本窗口激励不足或辨识不可信，请在开头明确指出。\n\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )


def call_llm(config: Dict[str, Any], prompt: str) -> Tuple[Optional[str], str]:
    """调用 OpenAI 兼容 ``/chat/completions``；失败返回 ``(None, 原因)``。"""
    llm = config.get("llm") or {}
    if not llm.get("enabled", True):
        return None, "配置里关闭了 LLM"
    base_url = str(llm.get("base_url") or "").strip()
    model = str(llm.get("model") or "").strip()
    if not base_url or not model:
        return None, "未配置 llm.base_url / llm.model"
    url = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": "你是控制系统工程师，只解释给定数值，不编造测量。"},
                {"role": "user", "content": prompt},
            ],
            "temperature": float(llm.get("temperature", 0.2)),
            "max_tokens": int(llm.get("max_tokens", 800)),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    if llm.get("api_key"):
        request.add_header("Authorization", f"Bearer {llm['api_key']}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=float(llm.get("timeout_s", 60.0))) as response:
            payload = json.loads(response.read().decode("utf-8"))
        content = payload["choices"][0]["message"]["content"]
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        return None, f"LLM 调用失败：{exc}"
    if not isinstance(content, str) or not content.strip():
        return None, "LLM 返回空内容"
    return content.strip(), ""


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def _fmt(value: Any, digits: int = 4, unit: str = "") -> str:
    number = finite_or_none(value)
    return f"{number:.{digits}g}{unit}" if number is not None else "-"


def render_report(
    records: Sequence[Dict[str, Any]],
    *,
    data: Dict[str, Any],
    meta: Dict[str, Any],
    pid: Optional[Dict[str, Any]],
    llm_text: Optional[str],
    llm_reason: str,
    config: Dict[str, Any],
) -> str:
    """Markdown 报告；LLM 成功时标注「AI 生成，仅供参考」，失败时是纯数值报告。"""
    latest = records[-1]
    model = latest.get("model") if isinstance(latest.get("model"), dict) else {}
    deltas = drift_deltas(records)
    ai_mode = bool(llm_text)
    lines = [
        f"# 对象模型定时辨识报告 · {latest.get('recorded_at', '')}",
        "",
    ]
    if ai_mode:
        lines += [
            "> **AI 生成，仅供参考。** 下面的解释由语言模型基于辨识数值写成；",
            "> 测量值来自辨识引擎，AI 只负责把数值变成人话与假设。请勿把 AI 的",
            "> 推测当成测量结果，更不要据此自动下发参数。",
            "",
        ]
    else:
        lines += [
            "> **纯数值报告（LLM 未启用或不可用）。** 以下数值来自辨识引擎；",
            f"> 降级原因：{llm_reason or '未配置 LLM'}。",
            "",
        ]
    if not data.get("stimulus_ok", True):
        lines += [
            "> ⚠️ **本窗口激励不足。** "
            f"{data.get('stimulus_reason') or 'SP 变化幅度太小'}；"
            "辨识结果只能当参考，不能据此下结论。",
            "",
        ]
    lines += [
        "## 1. 本次辨识",
        "",
        "| 项 | 值 |",
        "| --- | --- |",
        f"| 模型档次 | {html.escape(str(model.get('family') or '-'))} |",
        f"| 对象增益 K | {_fmt(model.get('gain'))} |",
        f"| 时间常数 τ1 | {_fmt(model.get('tau1_s'), unit=' s')} |",
        f"| 时间常数 τ2 | {_fmt(model.get('tau2_s'), unit=' s')} |",
        f"| 纯延迟 L | {_fmt(model.get('delay_s'), unit=' s')} |",
        f"| 拟合优度 R² | {_fmt(model.get('r2'), digits=4)} |",
        f"| 残差 RMSE | {_fmt(model.get('rmse'))} |",
        f"| 可辨识状态 | {latest.get('status')} {html.escape(str(latest.get('reason') or ''))} |",
        f"| 引擎 | {html.escape(str(latest.get('engine') or '-'))} |",
        "",
        "## 2. 与上一次的漂移",
        "",
    ]
    if deltas:
        lines += ["| 参数 | 上一次 | 本次 | 相对变化 |", "| --- | --- | --- | --- |"]
        for key in MODEL_FIELDS:
            item = deltas.get(key) or {}
            rel = item.get("relative")
            lines.append(
                f"| {key} | {_fmt(item.get('before'))} | {_fmt(item.get('after'))} | "
                f"{'-' if rel is None else f'{rel * 100:+.2f}%'} |"
            )
        lines.append("")
    else:
        lines += ["只有一次辨识记录，暂无漂移可比。", ""]
    lines += [
        "## 3. 本窗口数据特征",
        "",
        f"- 采样点：{data.get('count')}（{_fmt(data.get('duration_s'), unit=' s')}）",
        f"- SP 范围：{_fmt(data.get('sp_min'))} ~ {_fmt(data.get('sp_max'))}"
        f"（均值 {_fmt(data.get('sp_mean'))}）",
        f"- PV 范围：{_fmt(data.get('pv_min'))} ~ {_fmt(data.get('pv_max'))}"
        f"（均值 {_fmt(data.get('pv_mean'))}）",
        f"- 误差均值 {_fmt(data.get('err_mean'))}，标准差 {_fmt(data.get('err_std'))}",
        f"- 激励判定：{'充足' if data.get('stimulus_ok') else '不足'}"
        f"（{html.escape(str(data.get('stimulus_reason') or 'SP 峰峰值达标'))}）",
        f"- 数据源：{html.escape(str(meta.get('source')))}"
        f"{'（窗口被 API 5000 点上限截断）' if meta.get('truncated') else ''}",
        "",
        "## 4. 当前 PID 参数（只读快照）",
        "",
    ]
    if pid:
        lines += [
            f"- Kp={_fmt(pid.get('kp'))}，Ki={_fmt(pid.get('ki'))}，"
            f"Kd={_fmt(pid.get('kd'))}，SP={_fmt(pid.get('sp'))}",
            f"- 来源：{html.escape(str(pid.get('source') or '-'))}"
            "（ack = 最近一次设备 ACK 回显；ui = 界面输入框缓存）",
            "",
        ]
    else:
        lines += ["- 未取到 PID 参数（API 未连接或无该字段）。", ""]
    lines += ["## 5. AI 诊断（解释，不是测量）", ""]
    if ai_mode:
        lines += [llm_text or "", ""]
    else:
        lines += [
            "LLM 不可用，本报告只给数值。可配置 `llm.base_url` / `llm.model`"
            "（OpenAI 兼容，本地 llama.cpp / vLLM 或云端均可）后重跑。",
            "",
        ]
    lines += [
        "",
        "## 6. 边界声明",
        "",
        "- 本报告全程只读：没有下发任何 PID / SP，也没有原始帧写入。",
        "- 模型参数来自辨识引擎；百分比变化与均值是报告层的算术派生量。",
        "- 辨识依赖窗口内的激励；恒定 SP 的窗口不能用来判断对象漂移。",
        "",
    ]
    return "\n".join(lines)


def write_report(markdown: str, report_dir: str) -> str:
    os.makedirs(report_dir, exist_ok=True)
    path = os.path.join(report_dir, f"model-report-{time.strftime('%Y%m%d_%H%M%S')}.md")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(markdown)
    return path


# ---------------------------------------------------------------------------
# 一次完整循环
# ---------------------------------------------------------------------------


def identify_window(
    samples: Sequence[Dict[str, Any]],
    *,
    engine: Callable[..., Any],
    engine_name: str,
    window_min: float,
    rate_hz: float,
    min_samples: int,
    model_kind: str,
    pid: Optional[Dict[str, Any]],
    source_meta: Dict[str, Any],
) -> Dict[str, Any]:
    """纯函数：窗口 → 引擎 → 记录（不落盘，便于测试）。"""
    window = select_window(samples, window_min, rate_hz)
    if not window:
        raise CollectorError("窗口内没有遥测数据")
    stimulus = assess_stimulus(window, min_samples)
    data = data_summary(window, stimulus)
    notes: List[str] = []
    if not stimulus["ok"]:
        notes.append(f"本窗口激励不足：{stimulus['reason'] or 'SP 峰峰值过小'}")
    dt = None
    diffs = [
        (float(window[i + 1]["t_ms"]) - float(window[i]["t_ms"])) / 1000.0
        for i in range(len(window) - 1)
        if _number(window[i + 1], "t_ms") is not None and _number(window[i], "t_ms") is not None
    ]
    positive = [d for d in diffs if d > 0]
    if positive:
        dt = statistics.median(positive)
    try:
        result = identify(engine, window, model_kind=model_kind, sample_period_s=dt)
    except EngineError as exc:
        result = {"model": {}, "status": "engine_error", "reason": str(exc)}
        notes.append(str(exc))
    record = {
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": source_meta.get("source", "api"),
        "engine": engine_name,
        "window": {
            "window_min": window_min,
            "count": len(window),
            "rate_hz": rate_hz,
            "truncated": bool(source_meta.get("truncated")),
            "t_start_ms": window[0].get("t_ms"),
            "t_end_ms": window[-1].get("t_ms"),
        },
        "model": result.get("model") or {},
        "status": result.get("status", "ok"),
        "reason": result.get("reason", ""),
        "notes": notes,
        "data": data,
        "pid": pid,
    }
    return record


def run_once(
    config: Dict[str, Any],
    *,
    engine: Optional[Callable[..., Any]] = None,
    engine_name: Optional[str] = None,
    collector: Optional[ApiCollector] = None,
    overrides: Optional[Dict[str, Any]] = None,
    do_chart: Optional[bool] = None,
    llm: Optional[Callable[[Dict[str, Any], str], Tuple[Optional[str], str]]] = None,
) -> Dict[str, Any]:
    """执行一次「采集 → 辨识 → 记录 → 图 → 报告」，返回结果摘要。"""
    overrides = overrides or {}
    tracker = config["tracker"]
    engine = engine or load_engine(
        str(overrides.get("engine") or tracker.get("engine") or DEFAULT_ENGINE_SPEC)
    )
    engine_name = engine_name or getattr(engine, "__module__", "?") + ":" + getattr(engine, "__name__", "?")
    collector = collector or ApiCollector(
        str(overrides.get("base_url") or "http://127.0.0.1:8321"),
        str(overrides.get("token") or ""),
        timeout=float(tracker.get("timeout_s", 10.0)),
    )
    status = collector.status()
    rate_hz = float(status.get("rate_hz") or 0.0) or 20.0
    window_min = float(overrides.get("window_min") or tracker["window_min"])
    wanted = max(1, min(MAX_WINDOW_SAMPLES, int(math.ceil(window_min * 60.0 * rate_hz)) + 1))
    samples = collector.samples(wanted)
    if not samples:
        raise CollectorError("遥测为空：先在上位机连上真机或模拟器")
    pid = status.get("params") if isinstance(status.get("params"), dict) else None
    source_meta = {"source": "api", "truncated": len(samples) >= MAX_WINDOW_SAMPLES}
    record = identify_window(
        samples,
        engine=engine,
        engine_name=engine_name,
        window_min=window_min,
        rate_hz=rate_hz,
        min_samples=int(overrides.get("min_samples") or tracker["min_samples"]),
        model_kind=str(tracker.get("model") or "auto"),
        pid=pid,
        source_meta=source_meta,
    )
    target = str(overrides.get("drift") or tracker.get("drift_path") or drift_path())
    append_record(record, target)
    records = read_records(target, limit=100)

    report_dir = str(overrides.get("report_dir") or tracker.get("report_dir") or "docs/model_drift")
    if not os.path.isabs(report_dir):
        report_dir = os.path.join(_REPO_ROOT, report_dir)
    chart_paths = None
    if do_chart if do_chart is not None else bool(tracker.get("chart", True)):
        chart_paths = write_chart(records, report_dir)

    prompt = build_llm_prompt(records, record["data"], pid)
    llm_call = llm or call_llm
    llm_text, llm_reason = (None, "本次以 --no-llm 运行")
    if config.get("llm", {}).get("enabled", True) and not overrides.get("no_llm"):
        llm_text, llm_reason = llm_call(config, prompt)
    report = render_report(
        records,
        data=record["data"],
        meta=source_meta,
        pid=pid,
        llm_text=llm_text,
        llm_reason=llm_reason,
        config=config,
    )
    report_path = write_report(report, report_dir)
    return {
        "ok": True,
        "record": record,
        "record_path": target,
        "report_path": report_path,
        "chart_paths": chart_paths,
        "llm_used": bool(llm_text),
        "llm_reason": llm_reason,
        "read_only": True,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="定时模型辨识与漂移报告（只读：只 GET 数据，不下发任何参数）"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="只跑一轮（默认）")
    mode.add_argument("--loop", action="store_true", help="按 tracker.interval_min 持续运行")
    parser.add_argument("--config", help="JSON 配置路径")
    parser.add_argument("--base-url", help="上位机 API 地址，默认 http://127.0.0.1:8321")
    parser.add_argument("--token", help="API token（配了 http_api.token 时需要）")
    parser.add_argument("--engine", help="辨识引擎入口 module:function")
    parser.add_argument("--interval-min", type=float, help="循环间隔（分钟）")
    parser.add_argument("--window-min", type=float, help="每次截取最近多少分钟")
    parser.add_argument("--drift", help="漂移记录 JSONL 路径")
    parser.add_argument("--report-dir", help="报告与图表目录")
    parser.add_argument("--no-chart", action="store_true", help="不生成 SVG/HTML 图表")
    parser.add_argument("--no-llm", action="store_true", help="只出纯数值报告")
    parser.add_argument("--print-json", action="store_true", help="把本次记录打到 stdout")
    parser.add_argument("--export-csv", help="把漂移历史导出为 CSV 后退出")
    return parser


def _export_csv(records: Sequence[Dict[str, Any]], path: str) -> int:
    import csv

    columns = ["recorded_at", "status", "family", *MODEL_FIELDS, "r2", "rmse", "stimulus_ok"]
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        for record in records:
            model = record.get("model") if isinstance(record.get("model"), dict) else {}
            data = record.get("data") if isinstance(record.get("data"), dict) else {}
            writer.writerow(
                [
                    record.get("recorded_at"),
                    record.get("status"),
                    model.get("family"),
                    *(model.get(key) for key in MODEL_FIELDS),
                    model.get("r2"),
                    model.get("rmse"),
                    data.get("stimulus_ok"),
                ]
            )
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except (OSError, ValueError) as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 3
    if args.interval_min:
        config["tracker"]["interval_min"] = float(args.interval_min)
    if args.window_min:
        config["tracker"]["window_min"] = float(args.window_min)
    if args.no_chart:
        config["tracker"]["chart"] = False
    if args.no_llm:
        config["llm"]["enabled"] = False

    overrides = {
        "base_url": args.base_url,
        "token": args.token,
        "engine": args.engine,
        "drift": args.drift,
        "report_dir": args.report_dir,
        "window_min": args.window_min,
        "no_llm": args.no_llm,
    }
    target = str(args.drift or config["tracker"].get("drift_path") or drift_path())

    if args.export_csv:
        records = read_records(target)
        if not records:
            print(f"[无记录] {target} 还不存在或为空", file=sys.stderr)
            return 2
        _export_csv(records, args.export_csv)
        print(f"已导出 {len(records)} 条 → {args.export_csv}")
        return 0

    if not args.loop:
        try:
            result = run_once(config, overrides=overrides)
        except (CollectorError, EngineError) as exc:
            print(f"[无法辨识] {exc}", file=sys.stderr)
            return 3
        print(
            f"已记录 → {result['record_path']}\n报告 → {result['report_path']}"
            + (f"\n图表 → {result['chart_paths'][1]}" if result["chart_paths"] else "")
        )
        if not result["llm_used"]:
            print(f"（纯数值报告：{result['llm_reason']}）")
        if args.print_json:
            print(json.dumps(result["record"], ensure_ascii=False, indent=2))
        return 0

    interval = max(0.2, float(config["tracker"]["interval_min"])) * 60.0
    print(f"定时辨识启动：每 {interval / 60:.1f} 分钟一次；Ctrl+C 停止。")
    try:
        while True:
            started = time.monotonic()
            try:
                result = run_once(config, overrides=overrides)
                print(f"[{time.strftime('%H:%M:%S')}] 已记录 → {result['record_path']}")
            except (CollectorError, EngineError) as exc:
                print(f"[{time.strftime('%H:%M:%S')}] 本轮失败：{exc}", file=sys.stderr)
            elapsed = time.monotonic() - started
            time.sleep(max(1.0, interval - elapsed))
    except KeyboardInterrupt:
        print("已停止定时辨识。")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
