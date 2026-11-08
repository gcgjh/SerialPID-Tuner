# 定时模型辨识与 AI 报告（card52）

> 只读分析层：定时截取遥测 → 调辨识引擎（card51）→ 记录模型参数随时间的
> 变化 → 生成漂移图与人话报告。**本工具没有任何写参数的代码路径。**

工具：`tools/model_tracker.py`（Python，仅标准库 + numpy 引擎）。

---

## 1. 它回答什么问题

单次辨识是"快照"，定时辨识是"**模型漂移曲线**"：

- 对象增益 K、时间常数 τ1/τ2、纯延迟 L 随工况 / 温度 / 老化怎么变；
- 最近两次辨识之间，参数变化是否值得重新整定；
- 当前 PID 参数与"对象现在是什么样"是否还匹配。

数值由辨识引擎给出（可验证、可复现）；LLM 只负责把数值变成人话与假设，
**不参与测量**。

---

## 2. 前置：辨识引擎（card51）

本卡与卡51 通过**一个函数契约**解耦。默认入口是
`serialpid.ident:identify`（card51 已落地），也支持自定义 `module:function`。
两种签名都接：

```python
# 形状 A（card51）：传一条 Series（t / out / pv / sp）
def identify(series, *, model="auto", **config) -> IdentResult

# 形状 B：直接传三列
def identify(t, out, pv, *, sample_period_s=None, model="auto") -> dict
```

本工具按**第一个位置参数的名称**识别（`series` / `data` 走 A，否则看参数个数走
B 或 `identify(samples)`）；A 形状的 `Series` 由引擎自带的
`series_from_arrays()` 封装，本工具不碰原始采样。

返回字段（card51 的 `IdentResult` 形状）：

```json
{
  "status": "ok",
  "kind": "fopdt",
  "params": {"gain": 2.0, "tau1_s": 10.0, "tau2_s": 0.0,
             "delay_s": 1.0, "r2": 0.98, "rmse": 0.2},
  "r2": 0.98,
  "rmse": 0.2,
  "reason": ""
}
```

本工具会把嵌套 `params` 摊平（只读键），并把 `kind` 当作 `family`。
引擎不可辨识时返回 `status: "not_identifiable"`（或 `identifiable: false`）并
说明原因；本工具会如实记录，**不会硬凑一个数字**。

### 2.1 字段别名（只改名，不改数值）

| 记录字段 | 接受的引擎键 |
| --- | --- |
| `family` | `family` / `model` / `model_type` / `structure` / `kind` / `type` |
| `gain` | `gain` / `K` / `kp_static` / `steady_gain` |
| `tau1_s` | `tau1_s` / `tau1` / `T1` / `tau_s` / `tau` |
| `tau2_s` | `tau2_s` / `tau2` / `T2` |
| `delay_s` | `delay_s` / `delay` / `L` / `theta` / `dead_time_s` |
| `r2` | `r2` / `R2` / `r_squared` / `rsq` |
| `rmse` | `rmse` / `residual_std` / `fit_rmse` |

**本工具对模型参数只做 `float` 与 JSON 表达（NaN/Infinity 转 `null`），
不做平滑、不重算、不二次加工。** 报告里的百分比变化明确标为"算术派生量"。

### 2.2 引擎入口覆盖

```powershell
python tools/model_tracker.py --once --engine my_module:my_identify
```

---

## 3. 运行

在仓库根目录（需要上位机已连上真机或内置模拟器，HTTP API 已启动）：

```powershell
# 跑一轮：采集最近 3 分钟 → 辨识 → 写记录 + 图 + 报告
python tools\model_tracker.py --once

# 持续运行（默认 10 分钟一次）
python tools\model_tracker.py --loop

# 用配置文件（LLM 端点和密钥都在这里）
python tools\model_tracker.py --loop --config docs\model_tracker.example.json

# 只出纯数值报告（不调 LLM）
python tools\model_tracker.py --once --no-llm

# 导出漂移历史 CSV
python tools\model_tracker.py --export-csv docs\model_drift\drift.csv
```

可选参数：`--base-url`（默认 `http://127.0.0.1:8321`）、`--token`、
`--window-min`、`--interval-min`、`--drift`、`--report-dir`、`--no-chart`、
`--print-json`。

退出码：`0` 完成；`2` 无记录（导出时）；`3` API 不可达 / 引擎不可用 / 窗口空。

---

## 4. 产物

| 产物 | 默认位置 | 说明 |
| --- | --- | --- |
| 漂移记录 | `%APPDATA%\SerialPID-Tuner\model_drift.jsonl`（`SERIALPID_MODEL_DRIFT` 可覆盖） | 每次辨识追加一行；GUI 的 `/api/model` 读同一份 |

> 用 `--drift` 改到别的文件时，GUI 进程要读同一个文件，请在启动 GUI 前设置同样的
> `SERIALPID_MODEL_DRIFT`（或直接用默认路径）。
| 漂移图 | `docs/model_drift/model_drift.svg` / `.html` | 四面板：K、τ1、τ2、L；HTML 带明细表 |
| 报告 | `docs/model_drift/model-report-<时间>.md` | LLM 成功时标「AI 生成，仅供参考」；失败时是纯数值报告 |
| CSV | `--export-csv` 指定 | 漂移历史导出，便于外部分析 |

一条记录的形状（节选）：

```json
{
  "recorded_at": "2026-11-08T02:10:00+0800",
  "source": "api",
  "engine": "serialpid.ident:identify",
  "window": {"window_min": 3.0, "count": 1201, "rate_hz": 20.0, "truncated": false},
  "model": {"family": "FOPDT", "gain": 2.0, "tau1_s": 10.0, "tau2_s": null, "delay_s": 1.0, "r2": 0.98},
  "status": "ok",
  "notes": [],
  "data": {"count": 1201, "stimulus_ok": true, "sp_min": 20.0, "sp_max": 30.0},
  "pid": {"kp": 3.2, "ki": 0.15, "kd": 0.4, "sp": 32.0, "source": "ack"}
}
```

---

## 5. LLM 接入（可选，OpenAI 兼容）

配置（`docs/model_tracker.example.json`）：

```json
{
  "llm": {
    "enabled": true,
    "base_url": "http://127.0.0.1:8080/v1",
    "model": "qwen2.5-7b-instruct",
    "api_key": "",
    "timeout_s": 60,
    "temperature": 0.2,
    "max_tokens": 800
  }
}
```

- 本地 `llama.cpp` / `vLLM`：`base_url` 指到其 OpenAI 兼容端点，`api_key` 可空；
- 云端：填 `base_url`、`model`、`api_key`（只从配置文件读，不写进日志/报告）；
- **降级规则**：`enabled=false`、`base_url/model` 为空、网络失败、非 200、返回空
  → 自动改为纯数值报告，退出码仍是 `0`，不残废；
- **只发摘要**：最近两次辨识参数 + 窗口数据特征 + 当前 PID 参数，不发原始采样，
  控制 token 成本。

### 5.1 LLM 的边界（写死）

LLM 输出是**解释**，不是**测量**。报告顶部固定标注：

> AI 生成，仅供参考。测量值来自辨识引擎，AI 只负责把数值变成人话与假设。

所以：

- 不要把 LLM 说的"增益可能变成 2.3"当成辨识结果；
- 不要依据报告自动下发参数——本工具本身也没有下发能力；
- 证据不足（激励不足 / 不可辨识）时报告会明确写出来。

---

## 6. 只读保证

- 对 HTTP API 只发 `GET`（`/api/status`、`/api/telemetry`）；源码里没有
  `POST /api/pid`、`/api/sp` 的调用，也没有 import 协议层 `pack_*`；
- 定时器只截取**历史数据**，不注入任何激励，不干扰正在跑的控制；
- 报告只写 `docs/` 与用户配置目录，不改 `config.json` 的 PID 参数；
- 测试 `test_tracker_module_has_no_write_calls` 固化这条边界（常驻防回归）。

---

## 7. API：`GET /api/model`

GUI 的 HTTP API 新增只读端点（与其他端点同一套 token/绑定规则）：

```bash
curl.exe "http://127.0.0.1:8321/api/model?limit=10"
```

返回：

```json
{
  "ok": true,
  "available": true,
  "limit": 10,
  "count": 10,
  "latest": { "...完整记录..." },
  "history": [
    {"recorded_at": "...", "status": "ok", "family": "FOPDT",
     "gain": 2.0, "tau1_s": 10.0, "tau2_s": null, "delay_s": 1.0,
     "r2": 0.98, "rmse": 0.2}
  ]
}
```

- `limit` 默认 10、上限 100（超出自动截到 100）；非法值 `400 invalid_limit`；
- 没有记录时不报错：`available=false, count=0, message` 提示怎么采集；
- 文件里的坏行会被跳过，不影响其余记录；
- 返回里不含绝对路径（避免泄露用户名目录）。

### 7.1 `identify` 字段与手动触发（card58）

回包里还多一个 `identify`：**最近一次辨识结果**，与上文漂移记录同形但更全（多了
`confidence` / `residual` / `window` / `reason`）。取值顺序是"本进程里刚跑过的
（界面「立即辨识」或 API 触发）优先，否则摊平漂移记录最后一条"；两者都没有就是
`null`。这个字段让外部 AI 不必自己拼 `latest` 里的散字段，也能直接读到
"这条结果是不是闭环、R² 多少、数据窗口多长"。

想立刻算一次（不写设备、只读遥测）：

```bash
curl.exe -X POST "http://127.0.0.1:8321/api/model/identify" ^
  -H "Content-Type: application/json" -d "{\"window_s\":120}"
```

- 窗口可以按秒（`window_s`，1–3600，默认 120）或按设备时间戳（`start_ms/end_ms`）；
- 缓冲区里一段数据都没有 → `409`；区间内没样本 → `400`；运行时没接引擎 → `501`；
- 判 `not_identifiable` 时**照常 200**，但 `params` 为 `null`——这是结论，不是错误；
- 回包 `writes_device:false` 是契约：这个端点不下发任何帧，改参数仍走 `/api/pid`、`/api/sp`。

`GET /api/model` 不会替你触发计算（轮询不该有副作用）；定时辨识仍然要人手动跑
`tools/model_tracker.py --once`，默认不自动循环。

---

## 8. 数据窗口与激励

- 每次取最近 `window_min` 分钟（按 `/api/status.rate_hz` 折算点数）；
- HTTP API 单次遥测上限 5000 点：窗口超过上限时记录 `truncated: true`，
  报告里注明"窗口被 API 5000 点上限截断"——高采样率下请把 `window_min`
  控制在 4 分钟以内；
- 激励判定：窗口 `SP` 峰峰值 < `max(0.5%·|SP均值|, 0.05)` 或样本数 < 60
  时标"激励不足"，报告开头给出警告；恒定 SP 的窗口不能用来判断漂移；
- 闭环数据（PID 在跑）辨识会偏——定时辨识默认只做"趋势观察"，要定量整定
  仍应使用阶跃段数据（card51 的阶跃截取）。

---

## 9. 已知限制

- **依赖 card51**：引擎不可导入（精简安装 / 未同步 `serialpid/ident/`）时
  `--once` 会以退出码 `3` 明确报"无法导入辨识引擎"，不会伪造结果；
- 内置模拟器对象是简化体，漂移曲线只能验证机制，不能当真实对象结论；
- LLM 报告的质量取决于模型与提示词，报告里所有数值仍以引擎输出为准；
- 长时间 `--loop` 由外部进程管理（本工具不自带守护/开机自启）。
