# 外部 AI 接入规范（本地 HTTP API）

> **2026-11-08 状态：服务草稿已落盘，尚未接线。** 本文件描述的目标端点与行为已经冻结；
> `pc/serialpid/api/server.py` 的本地草稿已在工作区出现，但 GUI 侧 `serialpid.gui.api_bridge`
> 尚不存在、主窗口没有启动 HTTP 服务，`tools/ai_tune_demo.py` 目前只能对测试桩或自建服务跑。
> 该目录也**未纳入 0.2.2 提交**。不要把本文当成"上位机已可被外部 AI 直接连接"的说明书。

面向"外部 AI 在 PID 运行时读数据、写参数"的接入文档。API 只绑 `127.0.0.1`，
实现计划见 `pc/serialpid/api/`，演示脚本见 `tools/ai_tune_demo.py`。

> 端口默认 `8321`；被占用时实现会顺延并写日志，实际端口看界面连接状态区的
> `API :<port>` 小字，或 `config.json` 的 `http_api.port`。
> `http_api.token` 非空时，所有 `/api/*` 请求必须带 `X-Token: <token>` 头，否则 `401`。

## 1. 端点一览

| 方法 | 路径 | 参数 | 成功返回 | 语义 |
| --- | --- | --- | --- | --- |
| GET | `/api/status` | — | `{connected, channel, params:{kp,ki,kd,sp}, quality:{rtt_ms,bad_frames,loss}, uptime_s, samples}` | 当前连接状态、**最近一次 ACK 的生效参数**、链路质量摘要 |
| GET | `/api/telemetry` | `limit`（默认 100，上限 5000） | `[{t_ms, sp, pv, out, err}, …]` 按时间升序 | 最近 N 条遥测；不足 N 条时返回实际条数 |
| GET | `/api/telemetry/csv` | — | `text/csv`（UTF-8 BOM） | 与界面「导出 CSV」**同源同格式**，可直接存文件 |
| GET | `/api/frames` | `limit`（默认 200，上限 5000） | `[{t_ms, dir, type, len, summary}, …]` | 帧日志最近 N 条，给出原始证据而不只是加工后的遥测 |
| POST | `/api/pid` | `{kp, ki, kd, sp}` | `200` + 生效四值回显 | 改 PID 参数；与界面「下发 PID 参数」走同一条 pack→发送→等 ACK 路径 |
| POST | `/api/sp` | `{sp}` | `200` + `{sp}` 回显 | 只改目标值；紧急停止也走这里（把 SP 恢复到安全值） |
| POST | `/api/step` | `{amp, hold_ms}` | `200` + 阶跃序号 | 触发阶跃响应（二期，可选；未实现时返回 `501`） |

`/api/pid` 与 `/api/sp` 的返回体就是**设备 ACK 回显**，不是"已提交"的乐观答复：
拿到 `200` 才算生效，参数被设备拒绝时返回 `400` 并给出原因。

## 2. 错误码与建议动作

| 状态码 | 含义 | 建议动作 |
| --- | --- | --- |
| `200` | 已接受并拿到 ACK 回显 | 用回显值与预期比对，不一致以回显为准 |
| `400` | 参数非法（非有限数、越界、缺字段） | 读 `error` 原因，修正后重发；**不要**用改小步长绕过去猜边界 |
| `401` | `X-Token` 缺失或错误 | 到界面/`config.json` 取 `http_api.token`，不要重试风暴 |
| `404` | 路径或端点不存在（含未实现的 `/api/step`） | 查本节端点表；升级版本后再调 |
| `409` | 未连接（没插板、没连模拟器、链路已断） | 先 `/api/status` 确认 `connected`，再让人工接线/连接 |
| `504` | 已发出但等 ACK 超时，**结果未知** | **查 `/api/status` 的 params**，不要立刻重发；确认未生效再补发 |
| `500` | 服务端内部错误 | 记录响应体与时间点，重启上位机 API，必要时附 `docs/soak/*.log` |

`504` 的关键约定：帧可能仍在路上，重发会导致"同一参数下发两次"。演示脚本
（`tools/ai_tune_demo.py`）在 `504` 时改成查询 `/api/status`，并在报告里记
"结果未知 → 查询"。

## 3. curl 示例（逐条可复制）

```bash
# 状态（无 token 时不用带 X-Token）
curl -s http://127.0.0.1:8321/api/status

# 带 token
curl -s -H "X-Token: secret" http://127.0.0.1:8321/api/status

# 最近 200 条遥测
curl -s "http://127.0.0.1:8321/api/telemetry?limit=200"

# 导出 CSV（与界面导出同源，byte 级一致）
curl -s http://127.0.0.1:8321/api/telemetry/csv -o telemetry.csv

# 帧日志最近 50 条
curl -s "http://127.0.0.1:8321/api/frames?limit=50"

# 写 PID 参数（Kp / Ki / Kd / SP）
curl -s -X POST http://127.0.0.1:8321/api/pid \
  -H "Content-Type: application/json" \
  -d '{"kp":2.0,"ki":0.5,"kd":0.05,"sp":100}'

# 只改 SP（紧急停止时也用它把 SP 拉回安全值）
curl -s -X POST http://127.0.0.1:8321/api/sp \
  -H "Content-Type: application/json" -d '{"sp":90}'
```

未连接时写参数的返回示例：

```json
{"error": "未连接", "hint": "先在界面上连接真机或内置模拟器"}
```

## 4. Python 示例（仅 requests + 标准库）

读遥测并算指标：

```python
import statistics
import requests

BASE = "http://127.0.0.1:8321"
HEAD = {"X-Token": ""}          # token 非空时填真实值

st = requests.get(f"{BASE}/api/status", headers=HEAD, timeout=5).json()
if not st["connected"]:
    raise SystemExit("未连接：连上真机或模拟器再试")
print("当前参数", st["params"])

rows = requests.get(f"{BASE}/api/telemetry?limit=200", headers=HEAD, timeout=5).json()
errs = [r["err"] for r in rows]
print("|err| 均值", sum(abs(e) for e in errs) / len(errs),
      "σ", statistics.pstdev(errs))
```

写参数并核对 ACK 回显：

```python
import requests

BASE = "http://127.0.0.1:8321"
body = {"kp": 2.0, "ki": 0.5, "kd": 0.05, "sp": 100}
r = requests.post(f"{BASE}/api/pid", json=body, timeout=5)
print(r.status_code, r.json())
if r.status_code == 504:            # 结果未知：查状态，别重发
    st = requests.get(f"{BASE}/api/status", timeout=5).json()
    print("实际生效", st["params"])
```

完整闭环（读 → 判 → 写 → 观察 → 回退 → Markdown 报告）见
`tools/ai_tune_demo.py`：`python tools/ai_tune_demo.py --dry-run` 先看判断，
去掉 `--dry-run` 才会真正下发。

## 5. 自动调参安全规范（写死，外部 AI 必须遵守）

外部 AI 一旦能自动写参数，"调坏了自动回滚"就是它敢自动操作的前提。以下五条不是
建议，是接入前提；演示脚本里逐条真实实现（括号内为脚本常量）。

1. **单次变化幅度上限**：每轮每个参数的变化不超过当前值的 ±50%
   （`MAX_REL_CHANGE = 0.5`）。比例按绝对值算，`Ke` 为 0 的通道不动。
2. **变更冷却**：同一入口两次写入至少间隔 30 s（`COOLDOWN_S = 30`）。冷却计时
   必须落盘（脚本用 `--state` 文件），否则换个进程就等于没有冷却。
3. **连续恶化自动回退**：观察期结束若 `|err|` 均值比调参前差 ≥10%
   （`WORSE_RATIO = 0.1`）或过零次数增加 ≥50%（`WORSE_ZC_RATIO = 0.5`），
   自动把参数写回上一组，并在报告里标"已自动回滚"。
   恶化超限（`|err|` 均值 > 3× 基线，`PANIC_RATIO = 3`）时额外走紧急停止。
4. **紧急停止**：`POST /api/sp` 把 SP 恢复到安全值（脚本 `--safe-sp`，缺省为
   调参前的 SP），并在报告里要求人工介入；不要再用 `/api/pid` 继续试探。
5. **观察期不足不下结论**：至少 10 个采样、且不短于 10 s（脚本
   `MIN_OBSERVE_S` / `MIN_OBSERVE_ROWS`）；否则只报告"证据不足"。
   真机上建议 ≥60 s，覆盖一个完整的对象响应周期。

另外两条硬约束（写进 API 设计而不是写进协议）：

- **不提供原始帧写入端点**：越界参数（如 `Kp=1e9`）必须在服务端被 `protocol`
  层校验拦掉，API 是第二入口，不是后门。
- **写入必须等 ACK**：`200` 才是生效；`504` 只代表"不知道"，要查询而不是重发。

## 6. 数据契约

遥测 JSON：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `t_ms` | int | 设备侧毫秒时间戳（32 位无符号计数器） |
| `sp` | float | 目标值（Setpoint） |
| `pv` | float | 测量值（Process Value） |
| `out` | float | 控制器输出（0–100 %） |
| `err` | float | 偏差，**符号约定 `err = sp − pv`**（正偏差 = PV 低于目标） |

- `t_ms` 是 32 位计数器：约 49.7 天回绕一次，回绕时数值会突然变小。做窗口计算
  时按"相邻差值"判断，不要假设单调递增；设备重启也会出现负跳变（与回绕不同，
  伴随 `uptime_s` 归零）。
- `limit` 超过 5000 会被截到 5000；返回条数可能少于请求值（启动初期缓冲区未满）。
- `/api/telemetry/csv` 与界面导出同源，字段顺序与 BOM 完全一致；不要自己拼 CSV，
  否则列顺序一变就对不上。

## 7. 已知限制

- **没有有效数据的情形**：未连接、刚连接（缓冲区不足 20 点）、链路大量丢帧时，
  遥测可能为空或稀疏；此时任何调参结论都不成立，先看 `/api/status.quality`。
- **模拟器 ≠ 真机**：内置模拟器已闭环，但对象模型仍是简化体（缺执行器动态、
  参数漂移、扰动、传感器动态、采样抖动），模拟器上的整定结果不能直接搬到真机。
- **单写入口**：API 与界面共用同一条下发路径，所以界面正在做的事会互斥；
  两边同时写以设备 ACK 回显为最终事实。
- **只有本机**：绑定 `127.0.0.1`，不做鉴权体系（token 只是防本机其它程序误调），
  不要暴露到局域网或公网。
- **`/api/step` 是二期**：未实现时按 `404`/`501` 处理，调参脚本不依赖它。

## 8. 快速开始

```powershell
# 1) 起上位机，连上真机或内置模拟器（界面连接状态区出现 "API :8321"）
# 2) 只读体检
curl -s http://127.0.0.1:8321/api/status

# 3) dry-run：只看判断，不下发
python tools/ai_tune_demo.py --dry-run

# 4) 真跑一轮（读 → 判 → 写 → 观察 60 s → 报告）
python tools/ai_tune_demo.py

# 5) 报告在 docs/ai_tune/ 下，Markdown 可直接归档
```
