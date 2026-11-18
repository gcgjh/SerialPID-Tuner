# 外部 AI 接入规范（本地 HTTP API）

> **2026-11-08 01:20 状态：服务与接线已落盘，并已在本机跑通过一轮真实闭环。**
> 端点契约以 `pc/serialpid/api/server.py` 的实现为准（本文按实现逐字段复核过）；
> `tools/ai_tune_demo.py` 已对它跑通「读 → 判 → 写 → 等 ACK → 观察 → 回滚 → 报告」，
> 报告见 `docs/ai_tune/`。注意：跑通的是**内置模拟器**路径，真机参数整定另需人工确认。

面向"外部 AI 在 PID 运行时读数据、写参数"的接入文档。API 只绑 `127.0.0.1`。

> 端口默认 `8321`；被占用时服务会向后顺延（最多 20 次到 `8340`），实际端口看
> `/api/status` 的 `api.port`，或界面顶部的 `API :<port>` 小字，或 `config.json` 的
> `http_api.port`。`http_api.enabled=false` 时整套端点不监听。
> `http_api.token` 非空时，所有 `/api/*` 请求必须带 `X-Token: <token>` 头，否则 `401`。
> 服务端比较用 `hmac.compare_digest`，长度不同也不会提前返回。

## 0. 10 分钟接入（从零到第一次成功调用）

> 本章命令是 **Windows PowerShell 实测**：`curl.exe` 是独立程序，不是
> `Invoke-WebRequest` 别名。Git Bash / WSL / Linux / macOS 把 `curl.exe` 换成
> `curl`，POST 体可以直接用 `-d '...'`；PowerShell 的 POST 体**必须走 stdin 管道**
> （`--data-binary "@-"`），原因见 §0.3。

### 0.1 起服务、确认端口

1. 启动上位机：打包版双击 exe；源码版在仓库根执行
   `cd pc` → `..\..\.venv\Scripts\python.exe -m serialpid.main`（虚拟环境在仓库的上一级
   `串口PID\.venv`；已激活 venv 时直接 `python -m serialpid.main`）。
2. 连接方式选 **「内置模拟器」**，点「连接」。先不接真机也能把这一章跑完。
3. 看顶部状态栏：出现 `API :8321` 小字，就说明本机 API 已监听。端口被占用时
   会自动顺延，**以这行小字为准**；`GET /api/status` 的 `api.port_note` 会写原因。
   不想要 API 时用 **「工具 → 关闭本地 API」**，端口当场释放，开关状态记进
   `config.json` 的 `http_api.enabled`。

### 0.2 第一次成功调用：读状态

```powershell
curl.exe -s http://127.0.0.1:8321/api/status
```

实测回包（字段有删节；内置模拟器刚连上时 `channel` 三个字段都是 `null`，这是
正常的，不代表"没通道"）：

```json
{"ok":true,"connected":true,"channel":{"kind":null,"target":null,"baud":null},
 "params":{"kp":2.0,"ki":0.5,"kd":0.1,"sp":25.0,"source":"ui","result":null,"age_s":null},
 "link":{"quality":"ok","quality_reason":"收发正常","rx_frames":365,"bad_frames":0,"fps":20.0},
 "samples":365,"rate_hz":20.0,"last_sample":{"t_ms":18407,"sp":25.0,"pv":25.002,"out":5.005,"err":-0.002},
 "last_error":null,"api":{"host":"127.0.0.1","port":8321,"token_required":false,"port_note":""}}
```

> 上例的计数、`last_sample` 数值随运行时间变，**形状不变**；`pv/out/err` 这里保留三位小数。

三条判读：

- `connected:true` + `link.quality:"ok"`：链路通了；
- `params.source:"ui"`：这组参数只是界面输入框的值，**还没向设备下发过**；
- `params.source:"ack"`：这才是最近一次设备 `PID_ACK` 回显的生效值。

### 0.3 读遥测 / 帧 / CSV

```powershell
# 最近 5 条遥测（t_ms 升序；samples 是数组，不是裸数组）
curl.exe -s "http://127.0.0.1:8321/api/telemetry?limit=5"

# 帧日志最近 50 条（原始十六进制 + 解析摘要，给"证据"）
curl.exe -s "http://127.0.0.1:8321/api/frames?limit=50"

# 导出 CSV（与界面「导出 CSV」同一份实现）
curl.exe -s http://127.0.0.1:8321/api/telemetry/csv -o telemetry.csv
```

实测 `telemetry?limit=5` 的形状是
`{"ok":true,"limit":5,"count":5,"samples":[{"t_ms":…,"sp":…,"pv":…,"out":…,"err":…}, …]}`。
CSV 第一行固定为 `t_ms,SP,PV,OUT,err`，UTF-8 BOM、CRLF、六位小数。

### 0.4 第一次写：下发 PID（等设备 ACK）

```powershell
'{"kp":2.0,"ki":0.05,"kd":0.1,"sp":60}' |
  curl.exe -s -X POST http://127.0.0.1:8321/api/pid `
    -H "Content-Type: application/json" --data-binary "@-"
```

实测回包：

```json
{"ok":true,"accepted":true,"kp":2.0,"ki":0.05000000074505806,
 "kd":0.10000000149011612,"sp":60.0,"result":0}
```

`accepted:true` 不是"已提交"的乐观答复：服务端确实等到了设备 `PID_ACK`，`kp/ki/kd/sp`
是**设备回显的 f32 值**（所以 `0.05` 会显示成 `0.05000000074505806`）。
设备拒绝时是 `400 device_rejected`，链路没连时是 `409`，等不到 ACK 时是 `504`。

> **PowerShell 的 `-d` 陷阱**：`curl.exe ... -d '{"kp":2}'` 会返回
> `400 invalid_param：请求体不是合法 JSON`——PowerShell 会剥掉 JSON 的双引号，
> 服务端收到的是 `{kp:2}`。`--data-raw "{\"kp\":2}"` 同样不行。
> 实测唯一稳定写法就是上面这种 `'<json>' | curl.exe ... --data-binary "@-"`。

### 0.5 只改 SP（靠遥测回显确认）

```powershell
'{"sp":55}' |
  curl.exe -s -X POST http://127.0.0.1:8321/api/sp `
    -H "Content-Type: application/json" --data-binary "@-"
```

实测回包：

```json
{"ok":true,"accepted":true,"sp":55.0,"confirmed_by":"telemetry",
 "message":"遥测已回显 SP=55（SP_SET 无独立 ACK）"}
```

`SP_SET` 没有独立 ACK，所以它靠**下一条遥测的 `sp` 回显**确认。注意：
`GET /api/status` 的 `params.sp` 是**最近一次 `PID_ACK`** 的快照，`/api/sp` 成功后
它可能还是旧值；要看当前设定值，读 `last_sample.sp` 或 `/api/telemetry` 的最后一条。

### 0.6 读模型 / 触发一次辨识

```powershell
# 只读缓存：最近一次辨识 + 漂移历史；不会替你重算
curl.exe -s "http://127.0.0.1:8321/api/model?limit=2"

# 触发一次辨识（纯计算，不下发任何参数）
'{"window_s":120}' |
  curl.exe -s -X POST http://127.0.0.1:8321/api/model/identify `
    -H "Content-Type: application/json" --data-binary "@-"
```

刚连上模拟器、只有几秒数据时，实测回包是 **`200` + `status:"not_identifiable"`**，
不是错误：

```json
{"ok":true,"available":true,"source":"session","status":"not_identifiable",
 "identifiable":false,"params":null,
 "confidence":{"r2":0.0,"rmse":1.141844,"n":604,"dt_s":0.05,"smooth":5},
 "segment":{"source":"out_step","rows":604,"duration_s":30.482,"t_step_s":0.0,
            "delta_u":null,"delta_y":null},
 "reason":"拟合优度太低（R²=0.000 < 0.45），不硬给参数",
 "writes_device":false}
```

这正好是"宁可不说话，不说错话"：`200` 只表示计算完成，`params:null` 表示**没有可用模型**。
等遥测里出现一次干净的开环 OUT 阶跃，再跑一次，才会看到 `params` 和 `status:"ok"`。
怎么读这些字段、什么时候别信，见
[`IDENTIFICATION.md` 的「报告解读指南」](IDENTIFICATION.md#四补1报告解读指南拿到一份报告先看什么)。

### 0.7 看到错误码，先看这一张表

| 你看到 | 实际含义 | 现在做什么 |
| --- | --- | --- |
| `401 unauthorized` | `config.json` 配了 `http_api.token`，请求没带或带错 `X-Token` | 读配置拿 token，加 `-H "X-Token: …"`；不要用 `?token=` |
| `409 not_connected` | 上位机还没连设备（或辨识缓冲一条样本都没有） | 先点「连接」；`/api/status.connected` 应为 `true` |
| `400 invalid_param` | 字段缺失 / 不是数字 / 超出与界面同源的量程 / PowerShell 吃了 JSON 引号 | 读 `message`；POST 改用 §0.4 的 stdin 写法 |
| `404 not_found` | 路径写错 | 对照 §1 端点表；`/api/step` 是 `501`，不是 `404` |
| `405 method_not_allowed` | 方法不对，例如 `GET /api/pid` | 读端点表；写端点只接受 POST |
| `501 not_implemented` | `/api/step` 是二期功能，当前版本没实现 | 阶跃测试用界面「阶跃测试」面板 |
| `504 ack_timeout` | **结果未知**：ACK 没在 2 s 内回来，帧可能还在路上 | 查 `GET /api/status`，**不要重发**；重发会下发两次 |
| `500 internal` | 服务端内部错误，异常只进上位机日志 | 记下时间点，重启 API；持续出现带日志反馈 |

完整错误码与逐条建议动作见 §2。

## 1. 端点一览

| 方法 | 路径 | 参数 | 成功返回（顶层形状） | 语义 |
| --- | --- | --- | --- | --- |
| GET | `/api/status` | — | `{ok, connected, channel:{kind,target,baud}, params:{kp,ki,kd,sp,source,result,age_s}, link:{…}, samples, rate_hz, last_sample, fw_version, uptime_s, last_error, api:{host,port,token_required,port_note}}` | 连接状态 + **最近一次 ACK 的生效参数** + 链路质量 |
| GET | `/api/telemetry` | `limit`（默认 100，上限 5000） | `{ok, limit, count, samples:[{t_ms,sp,pv,out,err}, …]}` | 最近 N 条遥测，**按时间升序**；`samples` 是数组，不是顶层裸数组 |
| GET | `/api/telemetry/csv` | — | `text/csv; charset=utf-8`（带 BOM） | 与界面「导出 CSV」**同源同格式**，可直接存文件 |
| GET | `/api/frames` | `limit`（默认 100，上限 5000） | `{ok, limit, count, frames:[{t_ms,dir,dir_label,type,name,len,payload,summary}, …]}` | 帧日志最近 N 条，给原始证据而不只是加工后的遥测 |
| GET | `/api/model` | `limit`（漂移历史条数，默认 10、上限 100） | `{ok, available, limit, count, latest, history:[{recorded_at,status,family,gain,tau1_s,tau2_s,delay_s,r2,rmse}, …], identify}` | **最近一次辨识结果 + 漂移历史**（`identify` 块见 §3.1）；只读缓存，**不触发**新的辨识 |
| GET | `/api/suggest` | `level`（`快`/`中`/`慢`，默认 `中`）、`form`（`simc`/`rivera`，默认 `simc`） | `{ok, available, auto_apply, writes_device, generated_at, level, form, level_order, identify, model:{k,tau,l,kind,status,source,notes}, confidence:{status,label,usable_for_tuning,r2,rmse,n,dt_s}, suggestions:{快/中/慢:{lam_s,form,params:{kp,ki,kd,ti,td},sensitivity,sensitivity_text,simulation:{…}}}, comparison:{available,current,default_level,default,levels}, transient, warnings, notes, reason, reason_code, hint}` | **建议报告（辨识 → IMC 三档）**；**只读**：只用最近一次辨识缓存，**不触发**辨识、**不下发**任何参数（见 §3.2） |
| GET | `/api/suggest/history` | `limit`（1–200，默认 `10`） | `{ok, available, count, limit, latest, history:[{recorded_at,status,usable_for_tuning,family,gain,tau1_s,tau2_s,delay_s,r2,rmse,level,kp:{快/中/慢},current_kp}], overlay:{count,baseline_at,points:[{index,recorded_at,k,tau,delay,r2,kp,current_kp}],normalized:{k,tau,delay,kp:{快/中/慢}},note}, message?, writes_device}` | **建议历史（只读 JSONL）**；只在用户「生成建议」时追加记录，读接口不写盘、不触发辨识、不下发（见 §3.3） |
| GET | `/api/suggest/compare` | `limit`（1–200，默认 `10`）、`level`（`快`/`中`/`慢`，默认 `中`） | `{ok, available, count, level, current, current_source, weights, rows:[{index,recorded_at,age_hours,freshness_weight,freshness_rank,status,model,suggestions,current_snapshot,distance,distance_label,distance_detail,is_latest,is_nearest,stale_risk}], latest, nearest, latest_distance, nearest_distance, model_evolution, consistency, recommendation, message?, writes_device:false, auto_apply:false}` | **建议比较（只读）**：新鲜度、与 `model_drift` 的一致性、当前参数距离；只读两份 JSONL，**不选择、不写盘、不下发**（见 §3.4） |
| POST | `/api/pid` | `{kp, ki, kd, sp}` | `200` + `{ok, accepted, kp, ki, kd, sp, result}`（设备 ACK 回显） | 改 PID 参数；与界面「下发 PID 参数」同一条 pack→发送→等 ACK 路径 |
| POST | `/api/sp` | `{sp}` | `200` + `{ok, accepted, sp, confirmed_by:"telemetry", message}` | 只改目标值；紧急停止也走这里 |
| POST | `/api/model/identify` | `{window_s}` 或 `{start_ms,end_ms}`，可选 `{model,smooth}` | `200` + `{ok, status, identifiable, kind, family, params, confidence, residual, window, segment, models_tried, notes, reason, engine, writes_device}` | **触发一次辨识**：只读遥测做计算，**不写任何设备参数**（见 §3.1） |
| POST | `/api/step` | `{amp, hold_ms}` | —— | 二期功能，**当前恒返回 `501 not_implemented`**，调参脚本不依赖它 |

`/api/pid` 的 `200` 是**设备 ACK 回显**，不是"已提交"的乐观答复；设备拒绝时回
`400 {ok:false, error:"device_rejected", message:"…result=N…"}`。
`/api/sp` 没有独立 ACK（`SP_SET` 帧设备不回 ACK），所以它靠**遥测回显**确认：
服务端把 `sp` 下发后等新遥测里 `sp` 与目标差 ≤0.01 才回 200；等不到就 `504`。

### 1.1 PONG.status 三态（协议 0x02，B-01）

| 值 | 名称 | 产生条件 |
| --- | --- | --- |
| `0` | `IDLE` | ① `pid_app_init` 之后、第一拍 `pid_app_tick()` 之前；② 显式 `pid_app_stop()` 之后（保持空闲，tick 不自动恢复）；③ 软复位回 PONG 的瞬间（下一拍 tick 自动转 RUNNING） |
| `1` | `RUNNING` | 第一拍 tick 自动进入控制循环；或 IDLE 下收到有效 `PID_SET` / `SP_SET` / `STEP_START` 后恢复 |
| `2` | `STEPPING` | 阶跃进行中（`step_active`）。`STEP_STOP` 只中止阶跃，控制循环仍在跑，因此回 `RUNNING` 而不是 `IDLE` |

模拟器侧同口径：`SimEngine.stop_control()` 对应固件 `pid_app_stop()`，
`tick()` 在显式停机后不会自动恢复，有效 `PID_SET` / `SP_SET` / `STEP_START` 才回 `RUNNING`。

`/api/status` **不返回 PONG.status 字段**（当前实现只给 `connected`、`params`、
`link`、`fw_version` 等）。外部 AI 需要判断三态时，看故障排查页/串口帧日志里的
PONG，或调用 `/api/telemetry` 观察是否有新遥测：IDLE 期间遥测仍按节拍上报，但
PID/对象不推进，不能仅凭"有遥测"推断 RUNNING。

## 2. 错误码与建议动作

响应体统一是 `{"ok": false, "error": "<机器码>", "message": "<中文说明>"}`（部分分支还带
`hint`），`error` 取值：`invalid_param` / `invalid_limit` / `bad_request` /
`unsupported_media_type` / `body_too_large` / `json_nesting_too_deep` /
`unauthorized` / `not_found` / `method_not_allowed` / `not_connected` /
`not_implemented` / `device_rejected` / `ack_timeout` / `dispatch_timeout` / `internal`。

| 状态码 | 含义 | 建议动作 |
| --- | --- | --- |
| `200` | 已接受并拿到 ACK / 遥测回显 | 用回显值与预期比对，不一致以回显为准 |
| `400` | 参数非法（缺字段、非数字、`NaN/inf`、超出界面同源量程、float32 溢出；辨识端点的窗口/模型/平滑窗口写错也落这里），或设备拒绝（`device_rejected`） | 读 `message` 修正后重发；**不要**用改小步长去猜边界 |
| `400` | 请求格式错：坏 JSON、空体、`Content-Length` 非法、`chunked`（不支持）、深嵌套（`json_nesting_too_deep`）、`Content-Type` 不是 `application/json`（`bad_request` / `unsupported_media_type`） | 按 `message` 改正请求本身；`Content-Type: application/json` 必须带对 |
| `401` | `X-Token` 缺失或错误（`unauthorized`） | 到 `config.json` 取 `http_api.token`，不要重试风暴 |
| `404` | 路径不存在（`not_found`） | 查本节端点表；`/api/step` 是 `501` 而不是 `404` |
| `405` | 方法不对（如 `GET /api/pid`、`GET /api/model/identify`，`method_not_allowed`） | 用表里的方法 |
| `409` | 未连接（`not_connected`），或**辨识时缓冲里一段数据都没有** | 先看 `/api/status.connected`；辨识要等遥测累积 ≥30 拍再调。注意"数据不够、判不可辨识"是 `200` + `not_identifiable`，不是 409 |
| `413` | 请求体超过 64 KiB（`body_too_large`） | POST 只该发四个数，检查是不是发错内容。服务端会先有界地排掉超量部分再回包，所以客户端能正常读到 413（不会被连接重置掩盖） |
| `501` | 二期功能未实现（`not_implemented`：`/api/step`，或运行时没接辨识引擎时的 `/api/model/identify`） | 阶跃测试用界面面板；辨识请用当前版本的上位机 |
| `504` | 等 ACK/回显超时（`ack_timeout`），或下发动作没能投到主线程（`dispatch_timeout`），**结果未知** | **查 `/api/status` 的 `params`**，不要立刻重发 |
| `500` | 服务端内部错误（`internal`），响应体是**固定文案**，不含异常类名 / 路径 / 栈 | 记录时间点与响应体，重启上位机 API；详细异常只在上位机日志（logger `serialpid.api`）里 |

`504` 的关键约定：帧可能仍在路上，重发会导致"同一参数下发两次"。演示脚本
（`tools/ai_tune_demo.py`）在 `504` 时改成查询 `/api/status`，并在报告里记
"结果未知 → 查询"。

## 3. curl 示例（逐条可复制）

> 本节是 **bash / Git Bash / WSL / Linux / macOS** 写法，`curl -d '…'` 在这些环境正常。
> **Windows PowerShell 不要直接抄**：它会剥掉 JSON 的双引号，实测返回
> `400 invalid_param`。PowerShell 的等价写法见 §0.2–§0.6（POST 体走
> `--data-binary "@-"` stdin 管道），或只看 GET 示例。

```bash
# 状态（无 token 时不用带 X-Token）
curl -s http://127.0.0.1:8321/api/status

# 带 token
curl -s -H "X-Token: secret" http://127.0.0.1:8321/api/status

# 最近 200 条遥测（返回 {"ok":true,"limit":200,"count":…,"samples":[…]}）
curl -s "http://127.0.0.1:8321/api/telemetry?limit=200"

# 导出 CSV（与界面导出同源，byte 级一致）
curl -s http://127.0.0.1:8321/api/telemetry/csv -o telemetry.csv

# 帧日志最近 50 条
curl -s "http://127.0.0.1:8321/api/frames?limit=50"

# 写 PID 参数（Kp / Ki / Kd / SP）
curl -s -X POST http://127.0.0.1:8321/api/pid \
  -H "Content-Type: application/json" \
  -d '{"kp":2.0,"ki":0.05,"kd":0.1,"sp":60}'

# 只改 SP（紧急停止时也用它把 SP 拉回安全值）
curl -s -X POST http://127.0.0.1:8321/api/sp \
  -H "Content-Type: application/json" -d '{"sp":55}'

# 最近一次辨识结果 + 漂移历史（identify 为 null 表示本次进程还没辨识过）
curl -s "http://127.0.0.1:8321/api/model?limit=10"

# 触发一次辨识：最近 120 s 遥测（纯计算，不下发任何参数）
curl -s -X POST http://127.0.0.1:8321/api/model/identify \
  -H "Content-Type: application/json" -d '{"window_s":120}'

# 指定时间段（设备时间戳毫秒）：只拿阶跃那一段
curl -s -X POST http://127.0.0.1:8321/api/model/identify \
  -H "Content-Type: application/json" -d '{"start_ms":1730000000000,"end_ms":1730000600000}'
```

### 3.1 模型与辨识端点（card58）

`GET /api/model` 只读：返回最近一次辨识（`identify`，本进程里跑过的优先，否则摊平
漂移记录最后一条）与定时辨识器写下的漂移历史（`latest` / `history`）。**它不会
替你算一次辨识**——打开面板/轮询状态不该有计算副作用。

`POST /api/model/identify` 才触发计算，body 只接受四个键（其它键一律 `400`，
不静默忽略）：

| 字段 | 类型 | 缺省 | 约束 |
| --- | --- | --- | --- |
| `window_s` | 数字（秒） | `120` | `[1, 3600]`；与 `start_ms/end_ms` **互斥** |
| `start_ms` / `end_ms` | 整数毫秒 | — | 必须同时给；`0 ≤ start < end`；跨度 `[1, 3600] s` |
| `model` | 字符串 | `auto` | `auto` / `fopdt` / `sopdt`（大小写不敏感） |
| `smooth` | 整数（拍） | `5` | `[0, 121]`；开口别开到几百拍，会把阶跃前沿抹平 |

一次**成功计算**的实测回包（内置模拟器刚连上、窗口里只有约 30 s 数据；字段有删节）。
注意 `200` 只表示"算完了"，`status` 才决定有没有参数：

```json
{
  "ok": true,
  "available": true,
  "source": "session",
  "status": "not_identifiable",
  "identifiable": false,
  "kind": null,
  "family": null,
  "params": null,
  "confidence": {"r2": 0.0, "rmse": 1.141844, "n": 604, "dt_s": 0.05, "smooth": 5},
  "residual": null,
  "window": {"source": "telemetry", "requested": {"window_s": 120.0},
             "rows": 604, "duration_s": 30.482, "start_ms": 0, "end_ms": 30482},
  "segment": {"source": "out_step", "rows": 604, "duration_s": 30.482,
              "t_step_s": 0.0, "delta_u": null, "delta_y": null,
              "closed_loop": false, "baseline_end_s": null,
              "response_end_s": null, "truncated": false,
              "transient_index": null, "notes": []},
  "models_tried": [{"kind": "FOPDT", "gain": 0.0, "tau1_s": 0.1,
                    "tau2_s": 0.0, "delay_s": 0.0, "tau_eff_s": null,
                    "r2": 0.0, "rmse": 1.14184, "aic": 166.23, "n": 604},
                   {"kind": "SOPDT", "gain": 0.0, "tau1_s": 0.05,
                    "tau2_s": 0.1, "delay_s": 0.0, "tau_eff_s": null,
                    "r2": 0.0, "rmse": 1.14184, "aic": 168.23, "n": 604}],
  "notes": ["拟合前做了 5 拍滑动平均"],
  "reason": "拟合优度太低（R²=0.000 < 0.45），不硬给参数",
  "engine": {"model": "auto", "smooth": 5},
  "writes_device": false
}
```

`segment.delta_u: null` 不是字段丢了：这段数据从窗口第一拍就开始变化、没有阶跃前
基线，Δu 无法定义；以前这种段里的 NaN 会让 JSON 序列化把整条响应打成 `500`，
现在统一落成 `null`（用例 `test_segment_describe_non_finite_delta_is_none` 钉住）。

三条必须读对的语义：

1. `status` 三态 `ok / low_confidence / not_identifiable`；**闭环数据最高只给
   `low_confidence`**，`ok` 只出现在有干净阶跃激励的开环段。
2. `params` 为 `null` 且 `status == "not_identifiable"` 时，**就是没有可用模型**——
   `confidence.r2` 仍会给（诊断用），但不许把它当"参数只是没显示"。真机
   `Ki015_19.6min_20000frames.csv` 就是这个结论：R²=0.162，闭环无阶跃激励。
3. `writes_device: false` 是回包里的承诺：这个端点不碰串口、不改 SP、不改 PID。
   想改参数仍然只能走 `/api/pid`、`/api/sp`。

字段怎么从"数字"翻成"能不能用 / 怎么接 IMC"，见
[`IDENTIFICATION.md` §四·补.1「报告解读指南」](IDENTIFICATION.md#四补1报告解读指南拿到一份报告先看什么)；
面向操作的版本见 [`user_guide.md` §9.3–9.5](user_guide.md#93-让工具认识你的对象辨识报告)。

错误分支：窗口/模型/平滑写错 → `400 invalid_param`；缓冲区里**一段数据都没有**
→ `409 not_connected`（附 `hint`）；区间内查不到样本 → `400 invalid_param`
（`message` 会给出缓冲实际覆盖的时间范围）；运行时没接辨识引擎 → `501`。
**不会**出现"200 + 空参数"或"500 + 伪模型"。

未连接时写参数的返回示例（实测）：

```json
{"ok": false, "error": "not_connected", "message": "上位机未连接设备，参数没有下发。请先在串口 / TCP 通道点「连接」"}
```

### 3.2 建议报告端点（card88 / 0.3.0 B0）

`GET /api/suggest` 把已有三块拼图串成一条**只读链**：

```
最近一次辨识结果 → 模型（K/τ/L）→ IMC 三档（λ = 1×τ / 2×τ / 3×τ）→ 建议报告
```

```bash
# 建议报告：默认「中」档 + SIMC 形式；不会重跑辨识、不会下发
curl -s "http://127.0.0.1:8321/api/suggest"
curl -s "http://127.0.0.1:8321/api/suggest?level=快&form=rivera"
```

三条硬口径：

1. **GET 没有计算副作用**：只用 `POST /api/model/identify`（或界面「立即辨识」）
   写下的缓存。本进程还没辨识过时返回 `200 + available:false + reason_code:"no_identify"`，
   这不是错误（不是 `409`），照 `hint` 先跑一次辨识即可。
2. **永远不下发**：回包固定 `writes_device:false`、`auto_apply:false`；报告只是数值建议，
   要改设备仍然只能走 `/api/pid`、`/api/sp`（或界面按钮）。
3. **低置信不粉饰**：`status == "low_confidence"` 时照给三档数字，但
   `confidence.usable_for_tuning:false`、`warnings` 里写明"只作方向参考"；
   `not_identifiable` 时 `available:false` 且 `suggestions:{}`——**一个参数都不给**。

`level` 写错（例如 `fast`）会 `400 invalid_param`，不静默回落到默认档；运行时没接
建议链（无 `suggest` 能力）时 `501 not_implemented`。界面入口在 Z-N/IMC 面板的
第四个页签「建议 · 只读链」，点「生成建议（辨识 → IMC）」才显式跑一次辨识
（用户动作，不是 GET），报告区直接渲染同一份 JSON 的文字版。

### 3.3 建议历史与漂移叠加（card92 / 0.3.0 B1）

```bash
# 最近 10 条建议历史 + 叠加序列（只读；不会触发辨识、不会下发）
curl -s "http://127.0.0.1:8321/api/suggest/history"
curl -s "http://127.0.0.1:8321/api/suggest/history?limit=30"
```

回包：

```json
{
  "ok": true, "available": true, "count": 2, "limit": 10, "writes_device": false,
  "history": [{"recorded_at": "…", "status": "ok", "usable_for_tuning": true,
               "family": "FOPDT", "gain": 1.0, "tau1_s": 20.0, "tau2_s": 0.0,
               "delay_s": 5.0, "r2": 0.99, "level": "中",
               "kp": {"快": 4.2, "中": 2.1, "慢": 1.4}, "current_kp": 1.2}],
  "overlay": {"count": 2, "baseline_at": "…",
              "points": [{"index": 0, "k": 1.0, "tau": 20.0, "kp": {"快": 4.2}}],
              "normalized": {"k": [1.0, 2.0], "tau": [1.0, 2.0],
                             "kp": {"快": [1.0, 0.5], "中": [1.0, 0.5], "慢": [1.0, 0.5]}},
              "note": "归一化以第一条记录为 1.0；null 表示该项缺失或基线为 0"}
}
```

三条口径：

1. **谁写历史**：只有用户显式「生成建议」且辨识可用才追加一条（JSONL 在
   `%APPDATA%/SerialPID-Tuner/suggest_history.jsonl`，`SERIALPID_SUGGEST_HISTORY`
   可覆盖）。`GET /api/suggest` 与 `GET /api/suggest/history` **都不写**——读接口有
   副作用，轮询也会改历史。
2. **字段与漂移对齐**：`recorded_at` / `status` / `model.{gain,tau1_s,tau2_s,delay_s,r2,rmse}`
   与 `model_drift.jsonl` 同名（`tau1_s` 是 FOPDT 等效 τ，`tau2_s` 恒 0），以后合并视图
   不必改格式；两套文件仍分开存（写入者与生命周期不同）。
3. **只呈现、不决策**：`overlay` 只给归一化倍数与序号 x 轴（同一秒两次建议也算两个点），
   不推荐"该采纳哪一次"；回包固定 `writes_device:false`。`limit` 越界一律
   `400 invalid_limit`（范围 1–200）；无历史时 `200 + available:false + message`。

界面入口：同一页签下方的历史表格（时间/置信/K/τ/L/R²/中档 Kp）+「刷新历史」+
「漂移 + 建议叠加视图」（上图对象 K/τ/L、下图三档建议 Kp，均按"相对首次记录"归一化）。

参数越界时（实测，`limit` 来自 `config.json` 的 `param_limits`，与界面输入框同源）：

```json
{"ok": false, "error": "invalid_param", "message": "kp=1e9 超出允许范围 [0, 100]（与上位机输入框同源，可在 config.json 的 param_limits 调整）"}
```

### 3.4 建议比较（card98 / 0.3.0 B2）

```bash
# 比较最近 10 条建议：新鲜度、漂移一致性、当前参数距离（只读；不选择、不下发）
curl -s "http://127.0.0.1:8321/api/suggest/compare"
curl -s "http://127.0.0.1:8321/api/suggest/compare?limit=30&level=慢"
```

回包（节选）：

```json
{
  "ok": true, "available": true, "count": 3, "level": "中",
  "current": {"kp": 1.2, "ki": 0.05, "kd": 0.0, "source": "ui"},
  "current_source": "live",
  "weights": {"half_life_hours": 168.0,
              "note": "指数半衰期；权重只用于排序/解释，不参与自动采纳"},
  "rows": [{"index": 1, "recorded_at": "…", "age_hours": 408.0,
            "freshness_weight": 0.1873, "freshness_rank": 3,
            "model": {"gain": 1.0, "tau1_s": 20.0, "delay_s": 5.0},
            "suggestions": {"中": {"kp": 1.0, "ki": 0.1, "kd": 0.0}},
            "distance": 0.3043, "distance_label": "有差距",
            "is_latest": false, "is_nearest": false, "stale_risk": false}],
  "latest": {"index": 3, "distance": 0.3043},
  "nearest": {"index": 2, "distance": 0.2900},
  "latest_distance": 0.3043,
  "model_evolution": {"available": true,
                      "changes": {"gain": 1.0, "tau1_s": 1.0, "delay_s": 0.0}},
  "consistency": {"status": "consistent", "detected": false,
                  "thresholds": {"significant_pct": 20.0,
                                 "opposite_min_pct": 10.0,
                                 "divergence_pct": 50.0},
                  "drift_pct": 100.0,
                  "note": "漂移与建议模型变化方向/幅度基本一致"},
  "recommendation": {"action": "manual_review",
                     "text": "…建议人工复核是否更新；是否采纳由你决定，本报告不自动下发。"},
  "writes_device": false, "auto_apply": false
}
```

口径：

1. **新鲜度**：`freshness_weight = 0.5^(age_hours/168)`，7 天减半；只用于排序和
   解释，**不**作为“自动采纳”的分数。
2. **一致性**：只在建议时间窗内取 `model_drift.jsonl` 的漂移点。漂移幅度
   `<20%` 写 `stable`，不判失配；只有方向相反（两边都 ≥10%）或幅度差
   ≥50 个百分点才写 `drift_detected`。**宁可漏报，不误报**。
3. **距离**：对 Kp/Ki/Kd 每个分量除以 `max(|当前|,|建议|)` 后再取均方根，
   避免 Ki 比 Kp 小两个数量级时被 Kp 支配。`latest_distance` 是最近一次建议
   的差距，`nearest` 是历史上离当前最近的一次；两者不一定相同。
4. **只读边界**：只读建议历史与漂移 JSONL，不触发辨识、不追加记录、不写参数。
   无历史返回 `200 + available:false + message`；`limit` 非法 400
   `invalid_limit`，`level` 非法 400 `invalid_level`；无能力 runtime 501。
5. **结论用语**：只允许“建议人工复核 / 继续积累 / 当前参数未知 / 无历史”，
   不写“应该更新”，不自动选择某一次建议。

界面入口：建议页签的「比较历史建议」按钮——表格（每次建议 + 新鲜度 + 距离）、
对象模型趋势（相对第一次可用建议）、一句结论；没有下发按钮。

## 4. Python 示例（仅 requests + 标准库）

读遥测并算指标：

```python
import statistics
import requests

BASE = "http://127.0.0.1:8321"
HEAD = {"X-Token": ""}          # token 非空时填真实值
s = requests.Session()
s.trust_env = False             # 别让 http_proxy 劫走 127.0.0.1

st = s.get(f"{BASE}/api/status", headers=HEAD, timeout=5).json()
if not st["connected"]:
    raise SystemExit("未连接：连上真机或模拟器再试")
print("当前参数", st["params"])          # {kp,ki,kd,sp,source,result,age_s}

rows = s.get(f"{BASE}/api/telemetry?limit=200", headers=HEAD, timeout=5).json()["samples"]
errs = [r["err"] for r in rows]
print("|err| 均值", sum(abs(e) for e in errs) / len(errs),
      "σ", statistics.pstdev(errs))
```

写参数并核对 ACK 回显：

```python
import requests

BASE = "http://127.0.0.1:8321"
body = {"kp": 2.0, "ki": 0.05, "kd": 0.1, "sp": 60}
r = requests.post(f"{BASE}/api/pid", json=body, timeout=5)
print(r.status_code, r.json())        # 200 时回显四值与 result（0 = 设备接受）
if r.status_code == 504:              # 结果未知：查状态，别重发
    st = requests.get(f"{BASE}/api/status", timeout=5).json()
    print("实际生效", st["params"])
```

完整闭环（读 → 判 → 写 → 观察 → 回退 → Markdown 报告）见
`tools/ai_tune_demo.py`：`python tools/ai_tune_demo.py --dry-run` 先看判断，
去掉 `--dry-run` 才会真正下发。退出码：`0` 完成 / `2` 未连接或样本不足 /
`3` API 与网络异常 / `4` 安全约束或观察期不足。

## 5. 自动调参安全规范（写死，外部 AI 必须遵守）

外部 AI 一旦能自动写参数，"调坏了自动回滚"就是它敢自动操作的前提。以下五条不是
建议，是接入前提；演示脚本里逐条真实实现（括号内为脚本常量）。

1. **单次变化幅度上限**：每轮每个参数的变化不超过当前值的 ±50%
   （`MAX_REL_CHANGE = 0.5`）。比例按绝对值算，当前值为 0 的通道不动。
2. **变更冷却**：同一入口两次写入至少间隔 30 s（`COOLDOWN_S = 30`）。冷却计时
   必须落盘（脚本用 `--state` 文件），否则换个进程就等于没有冷却。
3. **连续恶化自动回退**：观察期结束若 `|err|` 均值比调参前差 ≥10%
   （`WORSE_RATIO = 0.1`）或过零次数增加 ≥50%（`WORSE_ZC_RATIO = 0.5`），
   自动把参数写回上一组，并在报告里标"已自动回滚"。
   恶化超限（`|err|` 均值 > 3× 基线，`PANIC_RATIO = 3`）时额外走紧急停止。
4. **紧急停止**：`POST /api/sp` 把 SP 恢复到安全值（脚本 `--safe-sp`，缺省为
   调参前的 SP），并在报告里要求人工介入；不要再用 `/api/pid` 继续试探。
5. **观察期不足不下结论**：至少 10 个采样、且不短于 10 s（脚本
   `MIN_OBSERVE_S` / `MIN_OBSERVE_ROWS`）；否则返回退出码 `4` 并不写结论。
   真机上建议 ≥60 s，覆盖一个完整的对象响应周期。

另外三条硬约束（写进 API 设计而不是写进协议）：

- **不提供原始帧写入端点**：参数必须逐个过有限性与量程校验（`runtime.param_limits`
  与界面同源，再跑一次 `pack_pid_set` 守 float32），API 是第二入口，不是后门。
- **写入必须等 ACK**：`200` 才是生效；`504` 只代表"不知道"，要查询而不是重发。
- **单写入口互斥**：API 与界面共用一条下发路径（`_write_lock` 串行化），外部脚本不要
  与人工操作同时写。

## 6. 数据契约

遥测 JSON（`samples` 数组的每一项）：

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
- `limit` 超过 5000 会被截到 5000；返回条数可能少于请求值（启动初期缓冲区未满），
  以 `count` 为准。
- `/api/status.params` 的 `source` 说明参数来源：`ack`（最近一次 PID_ACK 回显，
  最可信）/ `ui`（界面输入框缓存，尚未下发过）。`age_s` 是距最近一次 ACK 的秒数。
- `/api/telemetry/csv` 与界面导出同源，字段顺序与 BOM 完全一致；不要自己拼 CSV，
  否则列顺序一变就对不上。

## 7. 已知限制

- **没有有效数据的情形**：未连接、刚连接（缓冲区不足 20 点）、链路大量丢帧时，
  遥测可能为空或稀疏；此时任何调参结论都不成立，先看 `/api/status.link.quality`。
- **模拟器 ≠ 真机**：内置模拟器已闭环，但对象模型仍是简化体（缺执行器动态、
  参数漂移、扰动、传感器动态、采样抖动），且**积分项有上限**（`INTEGRAL_LIMIT = 50`，
  即 Ki×积分最多贡献 50 个输出单位）。于是"Ki 从 0.02 升到 0.025"这类小步长在
  积分已饱和时**测不出改善**——2026-11-08 实跑就是这样：前后 `|err|` 差异 0.2%，
  报告给的是"变化未超出 ±10% 阈值"而不是"改善"。这既是模拟器的特性，也是本演示
  "只升一档 25%、幅度 ≤ ±50%"的固有保守性；模拟器上的整定结果不能直接搬到真机。
- **单写入口**：API 与界面共用同一条下发路径，所以界面正在做的事会互斥；
  两边同时写以设备 ACK 回显为最终事实。
- **只有本机**：绑定 `127.0.0.1`，token 只是防本机其它程序误调，不是鉴权体系；
  不要暴露到局域网或公网。
- **`/api/step` 是二期**：恒 `501`，调参脚本不依赖它。
- **回滚验证方式**：剧本里的"变差自动回滚"在 2026-11-08 用**工况突变注入**
  （运行期改对象 `ambient`，`|err|` 12.48 → 15.05，+20.5%）在真实 API 路径上验过，
  不是靠 `Ki` 自身把系统调坏；`Ki` 小步长在模拟器上很难触发真恶化。

## 8. 快速开始

```powershell
# 1) 起上位机，连上真机或内置模拟器（顶栏出现 "API :8321"）
# 2) 只读体检
curl -s http://127.0.0.1:8321/api/status

# 3) dry-run：只看判断，不下发
python tools/ai_tune_demo.py --dry-run

# 4) 真跑一轮（读 → 判 → 写 → 观察 60 s → 报告）
python tools/ai_tune_demo.py

# 5) 报告在 docs/ai_tune/tune-<时间戳>.md，Markdown 可直接归档
```

## 9. 安全模型（威胁模型 / 信任边界 / token 局限 / 写入互斥）

> 本节是卡53「AI 通道安全验收」的结论落档。下面每一条都被
> `pc/tests/test_api_security.py`（七组 74 例，随全量回归常驻）钉住，写的是**实测行为**，
> 不是设计意图。改 API 行为时这七组必须一起改绿；新增端点先回答"它属于哪条信任边界"。

### 9.1 威胁模型：防谁、不防谁

| 对手 | 能否打到端点 | 现存防线 | 结论 |
| --- | --- | --- | --- |
| 本机同一用户下的任意进程（自动调参脚本、别的 AI 工具、误发的循环） | 能。`127.0.0.1` 不区分进程 | 只有 token（可选，默认空）；写端点还有量程 / 有限性 / float32 三道校验 | **视为已授权**。token 防误调，不防恶意——同用户读得到 `config.json` |
| 本机其他用户 / 低权限沙箱程序 | 能。Windows 回环端口对本机所有用户开放 | token（若配置） | token 是唯一门槛，且明文、无 TLS、无过期；多人共用一台机器时必须设 token |
| 本机浏览器里的任意网页（跨站请求） | **不能（卡53 已收口）** | POST 必须 `application/json`；`text/plain` / 表单这类"简单请求"直接 400；响应不带任何 CORS 头，浏览器预检必然失败 | 收口前：任意网页可用 `text/plain` 体无预检 POST `/api/pid` 真下发 |
| 局域网 / 公网主机 | 不能 | 绑定硬编码 `127.0.0.1`（构造期非回环直接 `ValueError`）；配置里没有 host 键；实测从本机非回环网卡 IP 连接被拒 | 红线，不可配置 |

明确**不做**的（记为加固项，不是缺陷）：

- 不做速率限制 / 连接数上限。`ThreadingHTTPServer` 每请求一线程；被本机进程打满属本机资源问题，
  加限流会先伤正常调参脚本的突发请求。
- 不做 Origin / Referer 校验。非浏览器客户端可以随便伪造，当不了防线；真正的防线是
  "Content-Type 只认 JSON + 不带 CORS 头"。
- 不做 token 过期 / 轮换 / 每客户端 token。单用户桌面工具，收益低于复杂度；换 token =
  改配置重启服务。
- 不做 TLS。回环内传输，证书与握手成本没有对应收益。
- 不提供原始帧写端点。参数只能逐个过量程校验，API 是第二入口，不是后门。

### 9.2 端点信任边界

| 端点 | 属于哪条边界 | 必须过的关卡 | 明确不能做 |
| --- | --- | --- | --- |
| `GET /api/status`、`/api/telemetry`、`/api/frames`、`/api/telemetry/csv`、`/api/model` | 只读 | token（若配）→ `limit` 解析（≤5000 / ≤100）→ 读线程安全快照 | 不写参数、不触发辨识 / 阶跃 / 连接动作；HTTP 线程不碰 Qt 对象 |
| `POST /api/pid` | 写（与界面同一条下发路径） | token → Content-Type → 64 KiB → JSON 对象 → 四字段齐全 → 每项必须是数字且有限（拒 bool / 字符串 / NaN / Inf / 超 float 范围的大整数）→ 量程（`config.param_limits`，与输入框同源）→ `pack_pid_set` 的 float32 范围 → 主线程下发 → 等 `PID_ACK` | 不能跳过任何一道；不能乐观返回"已提交"；设备拒绝必须回 400 |
| `POST /api/sp` | 写 | 同上（单字段）；确认靠遥测回显（`SP_SET` 无独立 ACK） | 没有回显就只能是 504，不能假报 200 |
| `POST /api/model/identify` | 只读（计算，但不写设备） | token → Content-Type → 64 KiB → JSON 对象 → 只认四个键（未知键 400，不静默忽略）→ 窗口/区间/模型/平滑边界 → 只读 `TelemetryBuffer` 线程安全快照 + numpy 引擎 → 结果进内存缓存 | 不下发任何帧（回包 `writes_device:false`，用例钉住 handler 里不出现写入/打包函数）；不伪造 `not_identifiable` 的参数；不在 GET 侧偷偷跑计算 |
| `POST /api/step` | 二期 | token → 直接 `501` | 当前不做任何动作 |
| 未知路径 / 方法不对 | 路由 | `404 not_found` / `405 method_not_allowed` | 不泄露路由表以外的东西 |
| 非 `/api` 前缀 | 无鉴权 | 直接 `404` | 没有数据面，也没有可用路由 |

`500` 的边界：异常一律不外泄。响应体是**固定文案**（`INTERNAL_ERROR_BODY`），异常类名、异常文本、
绝对路径、栈帧只进上位机日志（logger `serialpid.api`）。两个不同的异常给的是同一段文字，
不能用错误文本反推实现。运行时若把 NaN 混进响应，序列化失败也回落成同一段 500，不会无声断连。

### 9.3 token 的保护范围与局限

**覆盖**：所有 path 以 `/api` 开头的请求（读 + 写）。`401` 在**读取请求体之前**返回，
所以带大 body 的未授权请求不会先把数据读进内存。

**位置**：只认 `X-Token` 请求头。query 里的 `?token=` 不认——它会进日志、进 shell 历史、
被别人从 URL 里抄走。

**比较**：`hmac.compare_digest`，恒时；长度不同也不提前返回（用例同时钉住"不许退回 `==`"）。

**局限（逐条写清，别当成缺陷）**：

1. **静态明文**：token 存在 `config.json`，没有过期、没有轮换。泄露即永久授权，
   唯一的补救是改配置并重启服务。
2. **空 token = 全放行**（默认）。这不是漏洞，是已定义语义：`/api/status` 的
   `api.token_required` 会如实报 `false`，调用方必须先看这一位再决定敢不敢写。
3. **配错会静默降级成"无鉴权"**：`http_api.token` 不是字符串或超过 128 字符时，
   `load_config` 会把 token **置空**并给一条 warning——等于把鉴权关掉。启动后请
   `GET /api/status` 核对 `token_required` 是否符合预期（卡53 归为语义类风险，
   记在 `docs/BUGS.md` B-16）。
4. **不防同用户进程**：本机同用户的任何程序都能读 `config.json` 拿到 token，
   所以 token 的价值是"防手滑/防误连"，不是身份认证体系。
5. **不区分调用方**：拿到 token 的任意进程权限完全相同，服务端没有 per-client 身份、
   没有审计日志（只有 `logger.debug` 的请求行）。

### 9.4 并发与互斥语义（API 写入 / 自动调参 / 人工操作）

1. **单服务端串行化**：`ApiBridge._write_lock` 让所有写请求排队。50 路并发实测每笔都拿到
   明确响应（各自的 200，或自己那笔的超时 504），服务端不丢请求、不串账。
2. **每笔都有明确结果**：200（设备 ACK 回显）/ 400（设备拒绝或参数非法）/ 409（未连接）/
   504（等不到 ACK——**结果未知**，去查 `/api/status`，不要重发）。没有"已提交"这种含糊态。
3. **人机并发不串账**：API 的请求只被"回显等于它自己下发那组值"的 `PID_ACK` 结账。
   人工点「下发 PID 参数」产生的 ACK 会写进 `/api/status.params`，但**不会**让在等的 API
   请求提前返回 200——否则 API 会拿到别人的回显当自己的结果。
4. **后写生效**：API 与人工交错时两笔都会真实下发、都记账；设备侧以最后到达的帧为准，
   `/api/status.params` 显示最后一条 ACK（`source` 为 `ack`）。任何一方都不许"以为自己赢了"。
5. **自动调参与 API 写入没有服务端互斥**：服务端**无法**识别调用方是不是自动调参，
   因此不会返回 `409 Conflict`。互斥必须由使用者保证——同一时刻只跑一个自动调参进程、
   冷却状态落盘、人与脚本不同时写。§5 的五条是**客户端义务**，不是服务端强制。
6. **为什么不做 409**：要识别"自动调参运行中"就得引入租约/会话概念，让单用户桌面工具
   承担多租户服务的复杂度；而租约本身也会被误用（忘记释放 → API 永久 409）。
   当前选择是把语义写死 + 用例钉住，而不是加一个能被绕过的开关。

### 9.5 请求体与格式边界（卡53 收口清单）

- 64 KiB 上限。真发 10 MB 会拿到**可读的 413**：服务端先有界地排掉超量部分再回包，
  客户端不会再看到连接重置（WinError 10053）。
- `Content-Type` 必须 `application/json`（带 `; charset=utf-8` 可以）；**缺头仍放行**
  （兼容极简客户端）。带头但类型不对 → `400 unsupported_media_type`。
- 不支持 `chunked`（没有 `Content-Length` → `400`），但也不会把连接挂住。
- 坏 `Content-Length`（负数 / 非整数）→ `400 bad_request`；只有"真的超限"才是 413。
- 深嵌套 JSON、400 位大整数 → 都是 `400`（不变量：**调用方输入问题永远不许变成 500**）。
- **深嵌套的具体防线（卡56）**：请求体在进入 C 解析器之前，先由 `safe_json_loads()`
  逐字节跟踪 `{` / `[` 的深度（字符串字面量与转义引号内的括号不计），超过 64 层直接
  `400 json_nesting_too_deep`，不写设备；恰好 64 层放行。根因是 Python 3.13.3 的
  `_json` C 解析器对超深嵌套可能**直接 abort 整个进程**、不抛 `RecursionError`，
  Python 侧的 `except` 接不住；64 KiB 体积上限也拦不住“几百字节、几千层”的 payload。
  所有 HTTP body 统一走 `safe_json_loads()` 这一个入口，库内不再散落 `json.loads(body)`，
  并由 `test_api_security.py` 的静态用例守住。升级 Python 3.13.4+ 可复核，但**不是修复
  方案的一部分**——防线必须在解析器之前。
- 响应头：`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、
  `Connection: close`；`Server` 头不含解释器版本。
- 每个响应都 `Connection: close`：HTTP/1.1 也不复用连接，省掉半个连接状态机。

### 9.6 攻击套件

```powershell
python -m pytest pc/tests/test_api_security.py -q      # 8 组 146 例，约 22 s
python -m pytest pc/tests/test_api_identify.py -q      # 辨识集成链路 14 例，约 4 s
```

- 组名对应上面的七个面：量程注入 / 格式攻击 / Token 边界 / 并发写入 / ACK 超时语义 /
  绑定边界 / 信息泄露；第八组是 `card58` 的辨识端点（鉴权 / 参数边界 / 前置条件 /
  不写设备），断言同时要求 `runtime.identify_calls == []`（"被拒 ≠ 白跑一次计算"）。
- **不触发真机动作**：服务端组用假 `ApiRuntime`，写入组用 `MainWindow` + 假 `CommWorker`，
  没有任何真实串口；`/api/step` 恒 501，不会被这套用例意外调用。
- 每个"被拒绝"的断言同时验 `runtime.writes == []`——只看状态码会漏掉
  "回 400 但其实已经下发"这类最难查的缺陷。

