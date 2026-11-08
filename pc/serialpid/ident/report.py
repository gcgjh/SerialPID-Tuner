"""辨识结果导出：JSON / Markdown / 残差 CSV。"""

from __future__ import annotations

import csv
import io
import json
import os
from typing import Optional

from .fit import IdentResult

_STATUS_TEXT = {
    "ok": "可用（模型与数据匹配）",
    "low_confidence": "低置信（可定性参考，别直接用于整定）",
    "not_identifiable": "不可辨识（数据不足或优度太低）",
}


def write_json(result: IdentResult, path: str, include_residuals: bool = True) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(result.to_dict(include_residuals=include_residuals), fh,
                  ensure_ascii=False, indent=2)
    return path


def residuals_csv_text(result: IdentResult) -> str:
    """残差表：t_s, pv, model, resid；四列可直接进 Excel / 画图。"""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["t_s", "pv", "model", "resid"])
    if result.residuals is not None:
        for t, ym, yf, r in zip(result.t_s, result.y_meas, result.y_model,
                                result.residuals):
            w.writerow([f"{float(t):.6f}", f"{float(ym):.6f}",
                        f"{float(yf):.6f}", f"{float(r):.6f}"])
    return buf.getvalue()


def write_residuals_csv(result: IdentResult, path: str) -> Optional[str]:
    if result.residuals is None:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(residuals_csv_text(result))
    return path


def markdown(result: IdentResult, title: str = "辨识报告") -> str:
    """一页可读报告：结论 → 参数 → 质量 → 选型过程 → 数据段 → 限制。"""
    seg = result.segment or {}
    lines = [f"# {title}", ""]
    lines.append(f"- 状态：**{_STATUS_TEXT.get(result.status, result.status)}**")
    if result.status == "not_identifiable":
        lines += [f"- 原因：{result.reason}", ""]
    else:
        p = result.params or {}
        lines += [
            f"- 模型族：**{result.kind}**",
            f"- 稳态增益 K：**{p.get('gain')}** PV/OUT",
            f"- 时间常数 τ1：**{p.get('tau1_s')} s**"
            + (f"；τ2：**{p.get('tau2_s')} s**" if result.kind == "SOPDT" else ""),
            f"- 纯延迟 D：**{p.get('delay_s')} s**",
            f"- 等效 63% 时间：{result.fit.tau_eff_s if result.fit else float('nan'):.3f} s",
            f"- 拟合优度 R²：**{result.r2:.4f}**，RMSE：{result.rmse:.5g}，样本 {result.n} 拍 "
            f"（dt={result.dt_s:.4g} s，平滑窗口 {result.smooth}）",
            "",
        ]
    if result.models_tried:
        if result.status == "not_identifiable":
            lines += ["## 候选模型（只作诊断，参数不采用）", "",
                      "> 本次判定不可辨识：下表只保留拟合优度，用于说明为什么不给参数；",
                      "> 增益/时间常数是过拟合噪声的产物，**不要引用**。", "",
                      "| 模型 | R² | RMSE | AIC |", "| --- | --- | --- | --- |"]
            for m in result.models_tried:
                lines.append(
                    f"| {m['kind']} | {m['r2']:.4f} | {m['rmse']:.5g} | {m['aic']:.1f} |"
                )
        else:
            lines += ["## 候选模型（粗网格 + 坐标下降）", "",
                      "| 模型 | 增益 | τ1 (s) | τ2 (s) | 延迟 (s) | R² |",
                      "| --- | --- | --- | --- | --- | --- |"]
            for m in result.models_tried:
                lines.append(
                    f"| {m['kind']} | {m['gain']:.4g} | {m['tau1_s']:.4g} | "
                    f"{m['tau2_s']:.4g} | {m['delay_s']:.4g} | {m['r2']:.4f} |"
                )
        lines.append("")
    if seg:
        lines += ["## 数据段", "",
                  f"- 来源：{seg.get('source')}",
                  f"- 长度：{seg.get('rows')} 拍 / {seg.get('duration_s')} s",
                  f"- 阶跃时刻：{seg.get('t_step_s')} s",
                  f"- 激励：Δu={seg.get('delta_u')}, Δy={seg.get('delta_y')}",
                  f"- 闭环：{'是' if seg.get('closed_loop') else '否'}",
                  ""]
    if result.notes:
        lines += ["## 说明与限制", ""] + [f"- {n}" for n in result.notes] + [""]
    if result.residuals is not None:
        lines += ["## 残差", "",
                  "残差序列已导出为 CSV（t_s/pv/model/resid）；均方残差 "
                  f"{result.rmse:.5g}，请先看残差有没有结构性趋势再决定是否信参数。", ""]
    return "\n".join(lines) + "\n"


def write_markdown(result: IdentResult, path: str, title: str = "辨识报告") -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(markdown(result, title))
    return path


def export_all(result: IdentResult, outdir: str, stem: str,
               title: Optional[str] = None,
               include_residuals_in_json: bool = False) -> dict:
    """一次导出三件套，返回 {json, md, residuals} 路径（残差可能为 None）。

    残差进 CSV（好画图、好进 Excel），JSON 默认不带残差数组，避免几十 KB 的
    逐点列表把参数结果埋掉。
    """
    base = os.path.join(outdir, stem)
    return {
        "json": write_json(result, base + "-ident.json",
                           include_residuals=include_residuals_in_json),
        "md": write_markdown(result, base + "-ident.md", title or stem),
        "residuals": write_residuals_csv(result, base + "-residuals.csv"),
    }
