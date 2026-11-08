#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""card47 · AI 自动调参的最小可信样本：读 → 判 → 写 → 验 → 回退 → 报告。

前置：上位机正在运行且已连上真机或内置模拟器（`GET /api/status` 报 connected=true），
API 端口见 `docs/AI_API.md`（默认 `http://127.0.0.1:8321`）。

典型用法：

    python tools/ai_tune_demo.py                          # 闭环跑一轮，观察 60 s
    python tools/ai_tune_demo.py --dry-run                # 只读只判，不下发
    python tools/ai_tune_demo.py --observe 90 --interval 5
    python tools/ai_tune_demo.py --token secret --base-url http://127.0.0.1:8321

安全约束在脚本里真实生效（不是只写在文档里）：

* 单次 Ki 变化幅度不超过当前值的 ±50%（``MAX_REL_CHANGE``）；
* 两次写入至少间隔 ``COOLDOWN_S`` 秒，冷却时间落 ``--state`` 文件，跨进程有效；
* 观察期指标变差（|err| 均值 ≥ +10% 或过零次数 ≥ +50%）→ 自动回滚上一组参数；
* 指标失控（|err| 均值 > 3× 基线）→ 先回滚参数，再把 SP 恢复成基线值（紧急停止路径）；
* 观察期不足 10 个采样或短于 10 s 时不下结论，只报告"证据不足"。

退出码：0 完成（含"无需调整"）；2 未连接；3 API / 网络异常；4 安全约束拒绝下发。

只依赖标准库 + requests；生产环境请换成更聪明的策略，或保留人工确认。
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import requests
except ImportError:  # pragma: no cover - 仅提示
    print("需要 requests：pip install requests", file=sys.stderr)
    raise SystemExit(3)

DEFAULT_BASE_URL = "http://127.0.0.1:8321"
DEFAULT_OBSERVE_S = 60.0
DEFAULT_INTERVAL_S = 5.0
COOLDOWN_S = 30.0
MAX_REL_CHANGE = 0.5
KI_UP = 1.25
KI_DOWN = 0.8
WORSE_RATIO = 0.10
WORSE_ZC_RATIO = 0.50
PANIC_RATIO = 3.0
MIN_OBSERVE_S = 10.0
MIN_OBSERVE_ROWS = 10
MIN_ROWS_FOR_METRICS = 20
HTTP_TIMEOUT_S = 5.0


class ApiError(RuntimeError):
    """网络层或协议层失败；脚本不会因此崩溃，只会在报告里写明原因。"""


# 只走本机回环：不读系统代理环境变量，避免 http_proxy 把 127.0.0.1 也劫走
_SESSION = requests.Session()
_SESSION.trust_env = False


def _headers(token: str) -> dict[str, str]:
    return {"X-Token": token} if token else {}


def _request(
    base_url: str, path: str, token: str, method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    url = base_url.rstrip("/") + path
    try:
        resp = _SESSION.request(
            method,
            url,
            json=payload,
            headers=_headers(token),
            timeout=HTTP_TIMEOUT_S,
        )
    except requests.RequestException as exc:  # 网络层失败：不抛到调用方崩掉
        raise ApiError(f"{method} {path} 请求失败：{exc}") from exc
    try:
        body = resp.json()
    except ValueError:
        body = resp.text[:200]
    return resp.status_code, body


def _status(base_url: str, token: str) -> dict[str, Any]:
    code, body = _request(base_url, "/api/status", token)
    if code != 200 or not isinstance(body, dict):
        raise ApiError(f"/api/status 返回 {code}：{body}")
    return body


def _params_of(status: dict[str, Any]) -> dict[str, float]:
    """取当前生效参数；兼容参数放顶层或放 ``params`` 子对象两种实现。"""
    src = status.get("params") if isinstance(status.get("params"), dict) else status
    out: dict[str, float] = {}
    for key in ("kp", "ki", "kd", "sp"):
        raw = src.get(key)
        if raw is None and isinstance(status.get("params"), dict):
            raw = status["params"].get(key)
        if raw is None:
            raise ApiError(f"/api/status 缺少参数 {key}：{status}")
        out[key] = float(raw)
    return out


def _telemetry(base_url: str, token: str, limit: int) -> list[dict[str, float]]:
    """读遥测。服务端返回 ``{ok, limit, count, samples:[...]}``（卡46 实现），
    同时兼容裸数组形态，免得契约一变脚本就崩。"""
    code, body = _request(base_url, f"/api/telemetry?limit={limit}", token)
    if code != 200:
        raise ApiError(f"/api/telemetry 返回 {code}：{body}")
    raw_rows = body.get("samples") if isinstance(body, dict) else body
    if not isinstance(raw_rows, list):
        raise ApiError(f"/api/telemetry 响应缺 samples 数组：{body}")
    rows: list[dict[str, float]] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        try:
            sp, pv = float(row["sp"]), float(row["pv"])
            err = float(row["err"]) if row.get("err") is not None else sp - pv
        except (KeyError, TypeError, ValueError):
            continue
        rows.append({"t_ms": int(row.get("t_ms", 0)), "sp": sp, "pv": pv, "err": err,
                     "out": float(row.get("out", 0.0))})
    return rows


def metrics(rows: list[dict[str, float]]) -> dict[str, float]:
    """|err| 均值 / 标准差 / 带符号均值 / 过零次数（带 1% 死区）。"""
    errs = [r["err"] for r in rows]
    if not errs:
        return {"n": 0, "abs_mean": math.nan, "std": math.nan, "signed_mean": math.nan,
                "zero_cross": 0, "sp_mean": math.nan}
    abs_mean = sum(abs(e) for e in errs) / len(errs)
    sp_mean = sum(abs(r["sp"]) for r in rows) / len(rows)
    deadband = max(sp_mean * 0.01, 1e-9)
    zero_cross = sum(
        1 for a, b in zip(errs, errs[1:]) if a < -deadband <= b or a > deadband >= b
    )
    return {
        "n": float(len(errs)),
        "abs_mean": abs_mean,
        "std": statistics.pstdev(errs),
        "signed_mean": sum(errs) / len(errs),
        "zero_cross": float(zero_cross),
        "sp_mean": sp_mean,
    }


def decide(before: dict[str, float], params: dict[str, float]) -> tuple[dict[str, float] | None, str]:
    """保守规则：只动 Ki；同号偏差且收敛慢 → 加；振荡（过零多、离散大）→ 减。"""
    abs_mean = before["abs_mean"]
    if not math.isfinite(abs_mean) or before["n"] < MIN_ROWS_FOR_METRICS:
        return None, "样本不足，先不下结论"
    rel_err = abs_mean / max(abs(params["sp"]), 1e-9)
    if rel_err < 0.01:
        return None, f"|err| 均值仅为 SP 的 {rel_err:.1%}，已足够小，不建议调整"
    persistent_offset = abs(before["signed_mean"]) / max(abs_mean, 1e-9) >= 0.6
    oscillating = before["zero_cross"] >= before["n"] / 4 or before["std"] > abs_mean
    if oscillating and not persistent_offset:
        return {**params, "ki": params["ki"] * KI_DOWN}, (
            f"振荡判据成立（过零 {int(before['zero_cross'])} 次、σ={before['std']:.3f}）："
            f"Ki {params['ki']:.4g} → {params['ki'] * KI_DOWN:.4g}（降一档）"
        )
    if persistent_offset:
        return {**params, "ki": params["ki"] * KI_UP}, (
            f"偏差持续同号（err 均值 {before['signed_mean']:.3f}，占 |err| 均值 "
            f"{abs(before['signed_mean']) / abs_mean:.0%}）：判定积分追不上扰动，"
            f"Ki {params['ki']:.4g} → {params['ki'] * KI_UP:.4g}（升一档）"
        )
    return None, "偏差方向不稳定，加 Ki 可能加剧振荡，本轮不动"


def safety_check(proposal: dict[str, float], current: dict[str, float],
                 last_write_ts: float | None, now: float, cooldown: float,
                 max_rel: float) -> tuple[bool, str]:
    """返回 (是否允许下发, 原因)。只检查"幅度 + 冷却"这两条硬约束。"""
    for key in ("kp", "ki", "kd"):
        old = current[key]
        new = proposal[key]
        if not math.isfinite(new):
            return False, f"{key} 不是有限数"
        limit = abs(old) * max_rel
        if abs(new - old) > limit + 1e-12:
            return False, (f"{key} 变化 {new - old:+.4g} 超过当前的 ±{max_rel:.0%}"
                           f"（上限 {limit:.4g}）")
    if last_write_ts is not None:
        waited = now - last_write_ts
        if waited < cooldown:
            return False, f"距上次写入仅 {waited:.0f} s，冷却要求 {cooldown:.0f} s"
    return True, "幅度与冷却均满足"


def _post(base_url: str, path: str, token: str, payload: dict[str, Any],
          status_after_timeout: bool) -> tuple[dict[str, Any] | None, str]:
    """下发并处理 ACK；504 表示"结果未知"，改为查 /api/status 而不是重试风暴。"""
    code, body = _request(base_url, path, token, method="POST", payload=payload)
    if code == 200:
        return (body if isinstance(body, dict) else {}), "200 已接受"
    if code == 400:
        return None, f"400 参数非法：{body}"
    if code == 401:
        return None, "401 token 无效（检查 --token 与界面 http_api.token）"
    if code == 409:
        return None, f"409 未连接：{body}"
    if code == 504:
        if status_after_timeout:
            try:
                st = _status(base_url, token)
                return st, "504 ACK 超时，已改用 /api/status 读取实际生效值（结果未知→查询）"
            except ApiError as exc:
                return None, f"504 ACK 超时且状态查询失败：{exc}"
        return None, "504 ACK 超时（结果未知，请查 /api/status）"
    return None, f"{code} 未预期响应：{body}"


def _load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(path: Path, state: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        print(f"[warn] 冷却状态写不进去（下次运行将重新计时）：{exc}", file=sys.stderr)


def _sample_rows(base_url: str, token: str, observe: float, interval: float) -> list[dict[str, float]]:
    """观察期采样：每 interval 秒取一次最新数据，汇总后统一算指标。"""
    rows: list[dict[str, float]] = []
    deadline = time.time() + observe
    while time.time() < deadline:
        rows.extend(_telemetry(base_url, token, limit=40))
        time.sleep(min(interval, max(0.0, deadline - time.time())))
    return rows


def _fmt(m: dict[str, float]) -> str:
    return (f"| {int(m['n'])} | {m['abs_mean']:.4f} | {m['std']:.4f} | "
            f"{m['signed_mean']:+.4f} | {int(m['zero_cross'])} |")


def render_report(
    *, base_url: str, before: dict[str, float], after: dict[str, float],
    params_before: dict[str, float], params_after: dict[str, float],
    verdict: str, reasons: list[str], actions: list[str], acks: list[str],
    observe: float, interval: float,
) -> str:
    lines = [
        "# AI 自动调参报告",
        "",
        f"- 时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- API：`{base_url}`（本机回环）",
        f"- 观察期：{observe:.0f} s，采样间隔 {interval:.0f} s",
        f"- 结论：**{verdict}**",
        "",
        "## 1. 指标对比",
        "",
        "| 窗口 | 样本 | |err| 均值 | err 标准差 | err 均值 | 过零次数 |",
        "| --- | --- | --- | --- | --- | --- |",
        f"| 调参前 {_fmt(before)}",
        f"| 调参后 {_fmt(after)}",
        "",
        "## 2. 参数变化",
        "",
        "| 参数 | 调参前 | 调参后 |",
        "| --- | --- | --- |",
    ]
    for key in ("kp", "ki", "kd", "sp"):
        lines.append(f"| {key} | {params_before[key]:.6g} | {params_after[key]:.6g} |")
    lines += ["", "## 3. 决策与动作", ""]
    lines += [f"- 判断：{r}" for r in reasons] or ["- 判断：（无）"]
    lines += [f"- 动作：{a}" for a in actions] or ["- 动作：（无）"]
    lines += [f"- ACK：{a}" for a in acks] or ["- ACK：（无）"]
    lines += [
        "",
        "## 4. 口径与限制",
        "",
        "- 决策函数是**示范用法**，不是最优调参器；生产环境请换更聪明的策略或保留人工确认。",
        "- 指标只看 `err = SP − PV`：|err| 均值看偏差大小，err 带符号均值看偏移方向，",
        "  过零次数（1% SP 死区）看振荡；单次调整只动 Ki，幅度 ≤ ±50%。",
        "- 写入是否生效以 API 的 ACK 回显为准；504 表示**结果未知**，脚本改为查询而不是重试。",
        "- 模拟器整定结果不能直接搬到真机：内置对象模型仍是简化体。",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI 自动调参演示（HTTP API 闭环）")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--token", default="")
    parser.add_argument("--observe", type=float, default=DEFAULT_OBSERVE_S,
                        help="观察期秒数（≥10 s 且 ≥10 个采样才下结论）")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    parser.add_argument("--cooldown", type=float, default=COOLDOWN_S)
    parser.add_argument("--max-rel-change", type=float, default=MAX_REL_CHANGE)
    parser.add_argument("--dry-run", action="store_true", help="只读只判，不下发参数")
    parser.add_argument("--safe-sp", type=float, default=None,
                        help="紧急停止恢复的 SP；缺省用调参前的 SP")
    parser.add_argument("--state", default=None, help="冷却状态文件（默认报告同目录 .ai_tune_state.json）")
    parser.add_argument("--report", default=None, help="Markdown 报告路径")
    args = parser.parse_args(argv)

    if args.observe < MIN_OBSERVE_S or args.observe / max(args.interval, 1e-9) < MIN_OBSERVE_ROWS:
        print(f"[error] 观察期太短（{args.observe}s / {args.interval}s），至少要 "
              f"{MIN_OBSERVE_S:.0f} s 且 {MIN_OBSERVE_ROWS} 个采样；观察期不足不下结论。",
              file=sys.stderr)
        return 4

    report_path = Path(args.report) if args.report else (
        Path("docs") / "ai_tune" / f"tune-{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
    )
    state_path = Path(args.state) if args.state else report_path.parent / ".ai_tune_state.json"
    state = _load_state(state_path)

    try:
        status = _status(args.base_url, args.token)
        if not status.get("connected", False):
            print("[error] 未连接：先在界面上连上真机或内置模拟器，再跑本脚本。", file=sys.stderr)
            return 2
        params_before = _params_of(status)
        print(f"[1/6] 已连接；当前参数 kp={params_before['kp']:.4g} "
              f"ki={params_before['ki']:.4g} kd={params_before['kd']:.4g} "
              f"sp={params_before['sp']:.4g}")

        before_rows = _telemetry(args.base_url, args.token, limit=200)
        before = metrics(before_rows)
        print(f"[2/6] 调参前 {int(before['n'])} 点：|err|={before['abs_mean']:.4f} "
              f"σ={before['std']:.4f} err={before['signed_mean']:+.4f} "
              f"过零={int(before['zero_cross'])}")
        if before["n"] < MIN_ROWS_FOR_METRICS:
            print(f"[error] 遥测只有 {int(before['n'])} 点，至少需要 {MIN_ROWS_FOR_METRICS} 点。",
                  file=sys.stderr)
            return 2

        proposal, reason = decide(before, params_before)
        reasons = [reason]
        actions: list[str] = []
        acks: list[str] = []
        params_after = dict(params_before)
        if proposal is None:
            after = before
            verdict = "无需调整（未下发）"
            print(f"[3/6] 判断：{reason}；跳过写入")
        else:
            ok, why = safety_check(proposal, params_before, state.get("last_write_ts"),
                                   time.time(), args.cooldown, args.max_rel_change)
            if not ok:
                print(f"[error] 安全约束拒绝下发：{why}", file=sys.stderr)
                return 4
            if args.dry_run:
                after = before
                verdict = "dry-run：给出建议但未下发"
                actions.append(f"建议下发 {json.dumps(proposal, ensure_ascii=False)}（dry-run 未执行）")
                print(f"[3/6] {reason}；dry-run 不下发")
            else:
                print(f"[3/6] {reason}")
                body, note = _post(args.base_url, "/api/pid", args.token,
                                   {k: proposal[k] for k in ("kp", "ki", "kd", "sp")},
                                   status_after_timeout=True)
                acks.append(note)
                if body is None:
                    print(f"[error] 下发失败：{note}", file=sys.stderr)
                    return 3
                params_after = {k: float(body.get(k, proposal[k])
                                         if isinstance(body.get(k), (int, float))
                                         else proposal[k]) for k in ("kp", "ki", "kd", "sp")}
                actions.append(f"下发 PID 参数 {json.dumps({k: round(v, 6) for k, v in proposal.items()}, ensure_ascii=False)}")
                state["last_write_ts"] = time.time()
                state["prev_params"] = params_before
                _save_state(state_path, state)

                print(f"[4/6] 观察 {args.observe:.0f} s（每 {args.interval:.0f} s 采样一次）…")
                after_rows = _sample_rows(args.base_url, args.token, args.observe, args.interval)
                after = metrics(after_rows)
                print(f"[5/6] 调参后 {int(after['n'])} 点：|err|={after['abs_mean']:.4f} "
                      f"σ={after['std']:.4f} err={after['signed_mean']:+.4f} "
                      f"过零={int(after['zero_cross'])}")

                worse = after["abs_mean"] > before["abs_mean"] * (1.0 + WORSE_RATIO)
                better = after["abs_mean"] < before["abs_mean"] * (1.0 - WORSE_RATIO)
                more_osc = (after["zero_cross"] > before["zero_cross"] * (1.0 + WORSE_ZC_RATIO)
                            and after["zero_cross"] >= 3)
                panic = after["abs_mean"] > before["abs_mean"] * PANIC_RATIO
                if panic:
                    verdict = "恶化超限：已回滚参数并恢复安全 SP"
                elif worse or more_osc:
                    verdict = "指标变差：已自动回滚到上一组参数"
                elif better:
                    verdict = "指标改善：保留新参数"
                else:
                    # 变化落在 ±10% 噪声带里：不冒充"改善"，参数留着但不下结论
                    verdict = "变化未超出 ±10% 阈值：留下一轮观察，暂不判定改善"
                    delta = (after["abs_mean"] - before["abs_mean"]) / max(before["abs_mean"], 1e-9)
                    reasons.append(
                        f"前后差异 {delta:+.1%}，不足 ±{WORSE_RATIO:.0%}，属噪声带；"
                        "该参数已保留，建议再观察一个窗口"
                    )

                if worse or more_osc or panic:
                    reasons.append(f"判定变差：|err| {before['abs_mean']:.4f} → "
                                   f"{after['abs_mean']:.4f}，过零 {int(before['zero_cross'])} → "
                                   f"{int(after['zero_cross'])}")
                    body2, note2 = _post(args.base_url, "/api/pid", args.token,
                                         {k: params_before[k] for k in ("kp", "ki", "kd", "sp")},
                                         status_after_timeout=True)
                    acks.append("回滚：" + note2)
                    if body2 is None:
                        print(f"[error] 回滚失败：{note2}", file=sys.stderr)
                        return 3
                    params_after = dict(params_before)
                    actions.append("回滚到调参前的参数（安全规范第 3 条）")
                    state["last_write_ts"] = time.time()
                    _save_state(state_path, state)
                if panic:
                    safe_sp = args.safe_sp if args.safe_sp is not None else params_before["sp"]
                    body3, note3 = _post(args.base_url, "/api/sp", args.token,
                                         {"sp": safe_sp}, status_after_timeout=True)
                    acks.append("紧急停止：" + note3)
                    if body3 is not None:
                        actions.append(f"紧急停止：SP 恢复为 {safe_sp:.6g}，请人工介入")
                    else:
                        reasons.append(f"紧急停止失败：{note3}")

        report = render_report(
            base_url=args.base_url, before=before, after=after,
            params_before=params_before, params_after=params_after, verdict=verdict,
            reasons=reasons, actions=actions, acks=acks,
            observe=args.observe, interval=args.interval,
        )
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report, encoding="utf-8")
        print(f"[6/6] 报告已写入 {report_path}")
        print(f"结论：{verdict}")
        return 0
    except ApiError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("\n[abort] 用户中断；若已下发参数，请查 /api/status 确认生效值。", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
