# 小时级长稳压测（card38）

> 问题：挂机一夜后，内存会不会涨、界面会不会变卡？
> 答案不能靠"几分钟加速跑"推出来：加速跑验证的是**数据量封顶后是否退化**，
> 而真实挂机考验的是**定时器、事件循环、GC、线程池在几小时里的行为**。
> 这篇记录工具、口径与实测。

## 一、两种压测，别混用

| 目的 | 工具 | 时间尺度 | 判什么 |
| --- | --- | --- | --- |
| 数据管道 / 连接生命周期的等效载荷 | `tools/pressure_test.py`（见 [PRESSURE_TEST.md](PRESSURE_TEST.md)） | 秒级（几分钟跑完等效几小时的数据量） | 队列封顶后内存是否恒定、重连 N 次句柄是否累积 |
| **真实挂机** | `tools/soak_test.py`（本文） | **墙钟 30 min（日常标准档，卡103 起替代 2 h）/ 4 h / 8 h** | 内存曲线斜率、句柄 / 线程漂移、单帧渲染耗时是否爬升、偶发异常；30 min 档另判 API 延迟与定时辨识成功率（卡73） |

两者不能互相替代：前者能证明"队列不涨"，但证明不了"第 5 小时开始变卡"。

单点性能退化（单帧重绘 / 帧处理 / 辨识 / API P95）不归本文管，走 30 秒级的
[`docs/BENCH.md`](BENCH.md) 与 `tools/bench.py`；本文只负责小时级的斜率与漂移。
唯一例外是卡73 起纳入本文的 **API 长跑延迟分布**：BENCH 测的是单次 `/api/status`
的回环 P95（毫秒级、无设备 ACK），本文测的是**几小时里持续读写**的 P50/P95/最大与失败数，
两者口径不同，不要互相换算。

## 二、工具：`tools/soak_test.py`

### 30 分钟日常长稳档（卡103）

卡103 把日常标准档从 2 h 改为 **30 分钟**：B-09（资源漂移）已用 tracemalloc 分代
对比 + 4 h 完整数据 + 2.47 h 中断样本定案"无罪"，长稳的核心验证目的已兑现；30 分钟档
定位是"**合入前的冒烟式长稳**"，不是重新定罪。断点续跑（卡93）不再是 30 分钟档的
前置——一次性跑完，跑完即停，不延长。

一条命令启动（`--preset 30min` 带全负载画像）：

```powershell
python tools/soak_test.py --preset 30min
```

档位默认（`tools/soak_test.py` 的 `_PRESETS["30min"]`，显式 CLI 参数仍优先）：

- 时长 30 min、采样 10 s → 约 180 点；
- 每 10 s 调参（PID_SET / SP_SET 交替）、每 20 s 阶跃、每 25 s 断线重连；
- `--api` 打开：每 5 s GET 轮询、每 60 s POST 写；
- 定时辨识每 10 min → 本档只跑到 3 次；
- 输出前缀 `soak-30min-<时间>.csv`（同基名 `.md` / `.errors.log` / `.api.csv`）。

### 负载（全部走真实界面路径）

- 通道切「内置模拟器」后点**连接** → 20 Hz 遥测经 `CommWorker` 线程、跨线程信号进主线程；
- 每 `--param-every` 秒改一次 Kp/Ki 并下发（PID_SET / SP_SET 交替），模拟真实调参节奏；
- 每 `--step-every` 秒触发一次阶跃，`--step-hold-s` 秒后显式 STOP；
- 每 `--reconnect-every` 秒断开、3 s 后重连；
- 帧日志环形缓冲（默认 2000 帧 ≈ 100 s 满载）与曲线队列（20000 点 ≈ 17 min 满载）全程跑满。

卡73 起增加第二条负载——**本地 HTTP API + 定时辨识**（`--api` 打开，默认关）：

- 主窗口按 `config.json` 的 `http_api` 段启 API；长跑把这一段写进**隔离配置**
  `soak-config.json`（`--api-port` 默认 8399、`--api-token` 默认 `soak-token`），
  所以鉴权路径（`X-Token`）真的是被验证的，而不是被 token 为空绕过；
- 端口被占会自动顺延，**实际端口以 `win._api_port` 为准并写进报告**；
- 轮询线程（`ApiPoller`）独立于 Qt 主循环：每 `--api-poll-every` 秒
  `GET /api/status` + `GET /api/telemetry?limit=100`，每 `--api-write-every` 秒
  `POST /api/pid`（要等设备 ACK），每 `--ident-every` 秒跑一次
  `model_tracker.run_once`（只读采样、不下发，`--ident-window-min` 决定窗口）；
- 线程**不写主 CSV**（Recorder 是单写者）：API 事件另开 `<csv>.api.csv`
  （列 `t_s,kind,code,ms,ok,detail`），主 CSV 只取锁内计数快照
  `api_calls / api_fails / ident_runs / ident_ok`；辨识记录落 `<csv>.drift.jsonl`，
  每次辨识的图表落 `<csv>-model_drift/`。

### 采样（CSV 一行一个时刻）

`t_s / event / rss_mb / traced_mb / handles / threads / render_ms / rtt_ms / fps /
rx_frames / tx_frames / bad_frames / trace_frames / plot_points / buffer_points / log_rows / connected / errors /
api_calls / api_fails / ident_runs / ident_ok / segment`

- 末尾四列是卡73 追加的 API 负载计数（旧 CSV 不受影响：只追加，不改既有列序）；
- 最后的 `segment` 是卡93 的分段编号（首段 1，续跑段 2、3…；旧 CSV 无此列按单段处理）；

- 默认 10 s 一次（`--sample-every`）：高频采样本身会扰动结果；
- 事件时刻（param / step-start / step-stop / disconnect / reconnect / warmup-end / end）
  单独写行，便于把资源波动与事件对齐；
- 每行立即 flush：进程被杀也保留已有数据；
- `--tracemalloc` 额外记录 Python 已跟踪内存，用来区分"分配器行为"与"真泄漏"；
- `--tracemalloc-snapshots 60,1500` 在指定秒数取快照，跑完写 `<csv>.tracemalloc.txt`：
  首末已跟踪内存差、折合 MB/h，以及按 `lineno` 统计的净增长 Top 20 分配点；
  快照本身有约 2 倍记账开销，只用于对比，不进最终性能数字。

### 判定口径（脚本内置，报告逐项写明）

| 指标 | 阈值 | 依据 |
| --- | --- | --- |
| 内存 | 线性回归斜率 ≤ 5 MB/h **且** 首尾差 ≤ 20 MB → 平稳 | 斜率比首尾差更能排除单点抖动 |
| 句柄 | 窗口内 max−min ≤ 5 → 平稳 | 重连会短时 +1~2 个 socket 句柄，属正常 |
| 线程 | 窗口内 max−min ≤ 2 → 平稳 | 线程池收缩/扩张超过 2 条要按事件归因 |
| 渲染耗时 | 后半段均值 / 前半段均值 ≤ 1.2 → 未爬升 | 只看均价会漏掉缓慢爬升，按前后半对比 |
| 时长 | < 10 min 只算"跑通校验"，不给稳定性结论 | 前 17 分钟曲线队列仍在填充，判泄漏必然误报 |
| 预热 | 判定窗口跳过前 60 s | Qt 线程池、字体/位图缓存、socket 池在启动期建立 |

卡73 追加的三项（只在 `--api` 打开时判，单独一节写进报告）：

| 指标 | 阈值 | 依据 |
| --- | --- | --- |
| API 读延迟 P95（status + telemetry） | ≤ 150 ms | 回环 + 只读内存快照；1.5 ms 的量级上留两个数量级余量，防的是"长时间跑后回环也堵" |
| API 写延迟 P95（`POST /api/pid`） | ≤ 2500 ms | 写要等设备 ACK（固件超时 1 s 量级），与读**必须分账**，混算只会得到一个没意义的数字 |
| 定时辨识成功率 | ≥ 90% | 成功率指"辨识流程跑通"（拿到数据、跑完拟合、写出记录），不是"拟合优度合格" |

**失败调用计入 P95**：超时 / 5xx 本身就是最慢的延迟样本，把它们剔出去会让报告漏掉最坏的长尾
（`pc/tests/test_soak_tool.py::test_api_latency_and_failures_are_summarized` 钉住这条口径：
P50 反映常态、P95 包含失败）。

**唯一的例外是链路状态**：断线重连期间 `POST /api/pid` 会返回 409 `not_connected`
（上位机未连接设备，参数没有下发）。这是链路状态不是 API 缺陷，报告单列一栏
"断线窗口 409 not_connected N 次"，不计入 API 判据的失败数——但**照记不隐瞒**，
数量异常增长同样要在报告里解释。

### 运行卫生

- 配置隔离：`SERIALPID_CONFIG` 指向输出目录旁的 `soak-config.json`，不碰用户真实配置；
- 睡眠：Windows 上 `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`，
  结束（含异常路径）恢复；
- 异常：任何回调异常都写 `<csv>.errors.log` 并计数，**不中断长跑、也不吞掉**；
- 默认离屏（`--offscreen` 等价行为）：挂机窗口不会被人误点关闭；需要看真实窗口加 `--show`。

### 断点续跑（卡93）：关机也能继续攒时长

2 h 标准长稳第三次被关机截断在 1.54 h。现在的做法不是“等一个不会关机的时段”，
而是让脚本自己扛关机：**每次采样后原子落盘状态，下次用同一条命令启动就从断点累计**。

```powershell
python tools/soak_test.py --hours 2 `
  --out docs/soak/soak-2h.csv `
  --summary docs/soak/soak-2h.md `
  --api
```

- 第 1 次跑到 1.54 h 被关机：状态文件和 CSV 都已经有 1.54 h 的数据。
- 开机后**原样再执行一次上面这条命令**：脚本读 `docs/soak/soak-2h.soak-state.json`，
  把上一段标成 `interrupted`，从 1.54 h 处继续，再跑 0.46 h 即累计到 2 h。
- 想开新的一轮：换 `--out`（状态文件跟着 CSV 基名走），或删掉对应 `.soak-state.json`。

**状态与文件**

- 状态文件 = 主 CSV 同基名 + `.soak-state.json`，例如 `soak-2h.csv` →
  `soak-2h.soak-state.json`；`--out` 一改就是另一轮，不会误续。
- 状态内容：`version / mode / target_s / created_at / updated_at / total_s /
  segments[] / last_sample`。每段记 `index / started_at / ended_at / start_t_s /
  elapsed_s / end_reason / samples / last_t_s / csv / api_csv / metrics`。
- **原子写**：同目录临时文件 `path.tmp.<pid>.<time_ns>` → `flush` → `os.fsync` →
  `os.replace`。进程在写状态时被杀，旧状态仍完整，不会留下半截 JSON。
- 状态每采样写一次（默认 10 s），CSV 每行也立即 flush；关机的损失上限是一个采样周期。

**分段语义（必须看清）**

- 总时长 = 各段 `elapsed_s` 之和；`target_s = max(命令行目标, 状态里的目标)`，
  防止第二次用默认 1 h 把原来的 2 h 缩短。
- 内存平台期斜率、句柄漂移、线程漂移、渲染前后半比**只在段内 rows 上算**；
  段间不拼基线、不跨段回归。每段前 `--segment-warmup-s`（默认 60 s）单独跳过冷启动。
- 主 CSV **单文件追加**，末尾加 `segment` 列标识段号；不拆多个主 CSV，方便直接画全局曲线。
- API 事件每段独立一个文件：首段 `<stem>.api.csv`，续跑段
  `<stem>-segNN.api.csv`；报告逐段汇总，不把两段延迟混成一个 P95。
- 报告标题固定写「**分段累计，不是连续 2 h**」，并列出每段起止、墙钟、判定窗口、
  结束原因（`target / interrupted / ended_early`）。**总时长只用于“是否达标”**，
  不能用来声称“连续 2 h 通过”。
- 要回答“连续第 2 小时是否退化”，仍必须跑一次不中断的连续 2 h；分段累计只能回答
  “每段各自是否平稳、总墙钟是否攒够”。

**完成后的保护**

- 已达标且报告已存在：再用同命令启动会直接退出，提示“不重复追加”；换 `--out`
  或删状态才开新轮。
- 已达标但报告缺失：允许补一个 0.1 s 段生成报告。
- 旧 CSV 没有 `segment` 列：按单段处理；不要拿旧 CSV 配多段状态硬套。

**复算**

```powershell
python tools/soak_analyze.py --csv docs/soak/soak-2h.csv `
  --state docs/soak/soak-2h.soak-state.json `
  --out docs/soak/soak-2h-recheck.md
```

`--state` 存在时走分段复算；不传 `--state` 仍是原来的单段复算。
若直接把多段 CSV 当单段分析，会把不同内存基线拼成假斜率——这是禁止的。

## 三、实测

环境：Windows 11 10.0.26200 · Python 3.13.3 · PySide6 6.9.3 · psutil 7.2.2 ·
解释器 `C:\Users\shehu\Desktop\串口PID\.venv\Scripts\python.exe`。

### 3.1 空跑基线（量脚本自身开销）

`--baseline --minutes 10 --sample-every 10`（`docs/soak/baseline-10min-20261107.csv`）：

| 指标 | 实测 | 说明 |
| --- | --- | --- |
| 内存 | 99.3 → 100.2 MB，斜率 1.64 MB/h | 只有窗口与采样，已经是"平稳"量级 |
| 句柄 | 310 → 278 | **首版误判为漂移**：全在启动几十秒里发生 |
| 线程 | 38 → 27 | 同上：Qt 线程池建完再回收 |
| 渲染耗时 | 0.20 → 0.17 ms（后/前 0.86） | 空跑时重画几乎不花钱 |

首版把上面两行读成"需要解释：句柄 / 线程"。3 分钟复核（`--warmup-s 60`）判定窗口内的
句柄 286→278、线程 28→25 仍在缓慢收敛，说明**启动期不止 60 s**——这类缓慢收敛在 4 h 档里
会被长时间平台期淹没，短跑里必须靠"短跑校验：不做稳定性判定"兜住。

> 结论 1：**采样与判定的成本可以忽略**（空跑斜率 1.64 MB/h、渲染 0.2 ms），
> 压测数字不是脚本自己制造的。

### 3.2 机制校验（6 分钟，所有负载各触发两次）

`--minutes 6 --param-every 30 --step-every 120 --reconnect-every 180`
（`docs/soak/smoke-6min-20261107.csv`，55 个采样点）：

| 指标 | 实测 |
| --- | --- |
| 内存 | 100.1 → 106.1 MB（期间曲线队列 7,027/20,000 点仍在填充） |
| 句柄 / 线程 | 314→305 / 40→36（启动期收敛） |
| 单帧渲染 | 均值 0.93 ms，最大 1.74 ms（预算 3 ms） |
| 帧日志 | 2,000 帧**顶满**（环形缓冲生效） |
| 收帧 / 发帧 / 坏帧 | 3,665 / 183 / 0 |
| 事件 | `start` → `param`×11 → `step-start`×2 → `step-stop`×2 → `disconnect`×1 → `reconnect`×1 → `end` |
| 脚本内捕获异常 | **0** |

事件链完整、两条缓冲都在跑、断线与重连都发生在预期时刻，`errors=0`：
说明**负载是在真实界面路径上施加的**，不是直接调内部函数凑出来的数字。

### 3.3 4 小时档 / 8 小时档

两档由 `scripts/soak_night.ps1` **顺序**跑（并行会互相抢 CPU，渲染耗时就不作数），
总耗时约 12 h。归档位置：

| 档 | CSV | 报告 |
| --- | --- | --- |
| 4 h（白天，窗口内可随时开 CSV 看） | `docs/soak/soak-4h-<启动时刻>.csv` | 同名 `.md`（跑完自动生成） |
| 8 h（过夜） | `docs/soak/soak-8h-<启动时刻>.csv` | 同名 `.md` |

判读顺序（也是报告"三件事"的顺序）：

1. **内存曲线是否平稳**：看 `rss_mb` 斜率与 `traced_mb`（开了 `--tracemalloc` 时）；
2. **渲染耗时是否爬升**：看 `render_ms` 前后半均值比，而不是单点最大值；
3. **有没有偶发异常**：`errors` 列是否非 0、是否生成 `<csv>.errors.log`；
   有异常就按下节流程登记 `docs/BUGS.md`，**不重试、不掩盖**。

> 一次完整记录落盘后，把 `.md` 的"结论"表与关键数字摘进本节即可；
> 原始 CSV 一律保留（体积约 10 万行/8 h，压缩后几百 KB）。

本轮已启动（2026-11-07 19:34，`scripts/soak_night.ps1` 顺序执行）：

| 档 | 文件 | 状态 |
| --- | --- | --- |
| 4 h | `docs/soak/soak-4h-20261107-1934.csv` | 已启动，边跑边写；同名 `.md` 由脚本收尾时生成 |
| 8 h | `docs/soak/soak-8h-<启动时刻>.csv` | 4 h 档退出码为 0 后自动接跑 |

启动后 7 分钟的中途读数（供对照，不作结论）：`rss` 100.3 → 108.2 MB（曲线队列 8,012/20,000
仍在填充）、句柄 307 稳定、线程 35–36、`fps` 20.3–20.7、`errors=0`、无 `.errors.log`。
期间 19:37 起跑了一次全量回归（约 45 s），与压测重叠——那几分钟的 `render_ms` 会偏高，
属已知干扰、已在 CSV 里留痕。

### 3.4 分代对比：70 秒冒烟"内存 120 MB/h"的定罪（card42）

[smoke-70s.md](soak/smoke-70s.md) 报的 RSS 99.0→103.2 MB（120.1 MB/h）、句柄漂移 7、
线程漂移 4，发生在**曲线队列仍在填充、Qt 线程池仍在收敛**的头 70 秒里。把同一负载拉长后，
斜率自己塌下来，不需要"修"任何对象。

4 h 正式跑（`docs/soak/soak-4h-20261107-1934.csv`，非事件行按 `t_s` 分段回归）：

| 窗口 | RSS 起→止 | 斜率 |
| --- | --- | --- |
| 0–60 s（启动） | 100.30 → 103.93 MB | +265.3 MB/h |
| 60–300 s | 104.96 → 107.36 MB | +23.7 MB/h |
| 300–900 s（队列填充） | 107.56 → 111.00 MB | +20.9 MB/h |
| 900–1900 s | 111.05 → 111.80 MB | +1.4 MB/h |
| **1030–1900 s（20000 点满载后）** | **111.70 → 111.80 MB** | **+0.37 MB/h** |

曲线与遥测缓冲在 `t=1030.7 s` 同时到 20000/20000，RSS 到 111.7 MB；之后 14.5 min 只涨 0.1 MB。
到 `t≈3511 s`（58.5 min）RSS 111.93 MB、句柄 307、线程 35：1030–3511 s 斜率 **0.35 MB/h**、极差 0.27 MB。
句柄 316→307、线程 41→35 是启动期**向下收敛**；稳态 307/35，重连瞬间临时 303↔309 句柄、
33↔38 线程，断开即回落（多出来的 5 条是 CommWorker + SimEngine + 线程池的工作线程及其内核句柄），
不跨轮累积。

tracemalloc 30 min 对照（`docs/soak/leak/leak-30min-20261107.csv` 与 `.tracemalloc.txt`，
71 次断线重连、89 次阶跃）：+60 s 已跟踪 25.89 MB → +1500 s 31.05 MB（+5.16 MB，+12.9 MB/h），
但缓冲在 1300 s 满后，1300–1800 s 斜率只有 **+2.6 MB/h**（1500–1800 s +2.0 MB/h）。
Top 20 增长点逐条都能落到容量上限内：

| 分配点 | 净增长 | 归因 |
| --- | --- | --- |
| `struct.unpack(fmt, payload)` | +2293 KiB / 94,718 块 | `TelemetrySample` 的 4 个 float（约 80k 个）+ 解析元组，被样本持有 |
| `TelemetrySample(...)` | +2074 KiB / 18,989 块 | `TelemetryBuffer(max_len=20000)` 满载 |
| `self.rows.append(dict(row))` | +319 KiB / 1,382 块 | 压测脚本自己的 838 行 CSV 记录 |
| `self._buf.append(sample)`（`TelemetryBuffer` 的 deque 指针块） | +153 KiB / 297 块 | 20000 项 ≈ 160 KiB 的定长队列本身 |
| `tracemalloc` 快照 `traces` / `TraceEntry` | +143 KiB | 快照自身开销（只在对比时存在） |

前三项合计 4.52 MB，占 5.16 MB 总增长的 87.6%，正好是 20000 个样本 ×（对象 112 B + 4 个 float）
再加上定长 deque 的指针块；它们到 20000 就停止增长。**结论：无罪**——不是"哪个对象持续涨多少 MB/h"的泄漏，
是 `TelemetryBuffer` 一次性的容量填充加分配器 arena 扩张；满载后 4 h 档 0.37 MB/h、30 min 末端 2.6 MB/h，
都在 5 MB/h 判据内。未做任何"手动 gc"式修补。

重连生命周期单独 50 次回归（`pc/tests/test_reconnect_resources.py`，50 轮连接→0.12 s 泵事件→断开）：
句柄 317→317、线程 39→39、Python 内存 0.00→0.14 MB、三个信号 receiver `(1,1,1)→(1,1,1)`，
每轮 `SimEngine` weakref 全部回收、无 `SimEngine` 线程残留。其余嫌疑逐条排除：
`FrameTrace` 容量 2000、`LinkStats` RTT `deque(maxlen=24)`、`SimTransport` 出站上限 256 KiB 都是有界的；
`CommCore.close()` 与 `SimEngine.stop()` 都 `join` 并用 `is_alive()` 真检查；`_connect_signals()` 只在
`MainWindow.__init__` 调一次，重连复用同一 worker——Qt 信号重复 connect 这条在架构上不成立。
所以本卡**没有泄漏点可修**，只补了这条守住"重连 50 次不增长"的回归用例。

### 3.5 2 小时标准档（卡73，新档位 + AI 通道长跑）

> 卡103（2026-11-29）起，日常标准档改为 **30 分钟档**（`--preset 30min`，见上文
> §二）。本节是 2 h 档的历史实测记录，保留为档案，不再作为日常口径。

档位决策：8 h（首次规划）→ 4 h 完成（结论无罪）→ 8 h 中途中止（用户关机）→
**2 h 为日常标准档**，需要更强证据时才上 4 h。2 h 档的负载 = 既有 soak 负载
（按卡73：每 10 s 调参、每 20 s 阶跃、每 25 s 断线重连）+ **本地 HTTP API 持续读写**
（每 5 s GET、每 60 s 写参数）+ **每 10 分钟定时辨识**。

**机制校验（5 分钟冒烟，`docs/soak/card73-smoke-20261108.*`）**：

| 项 | 实测 |
| --- | --- |
| GET status / telemetry | 120 次，失败 0；P50 2.3 ms、P95 8.6 ms、最大 49.7 ms（首次调用含 server 首连） |
| POST /api/pid | 9 次、失败 3 次，**全部是断线窗口的 409 `not_connected`**（与 4 次断线重连重合）；成功那几次 P50 21.8 ms、最大 279.4 ms（等 ACK） |
| 定时辨识 | 2 次全跑通（367.6 ms/次），结论均为 `not_identifiable`（闭环数据 R²≈0，见§七） |
| 事件链 | `api-start` → `param`×19 → `step-start/stop`×9 → `disconnect`×4 → `reconnect`×4 → `end` |
| 脚本内异常 | 0 |

冒烟证明三件事：API 线程真的在跑（不是"打开了但没人调"）、写参数真的等到了设备 ACK、
辨识真的在 10 分钟节拍上被触发并写出 `.drift.jsonl`。

**2 h 主跑**（2026-11-08 18:55 起，`docs/soak/soak-2h-20261108-1900.*`，2714 个采样点）：

| 指标 | 实测 | 判定 |
| --- | --- | --- |
| 工作集 | 115.4 → 97.9 MB，峰值 133.2（t≈2831 s），斜率 −20.4 MB/h | 非单调：0–30 min 抬升 +33 MB/h、30–60 min 最大回落 −81 MB/h，后 30 min −3.5 MB/h（极差 2.8 MB）、后 60 min −6.65 MB/h；未开 tracemalloc，峰值不拆到具体缓冲 |
| 句柄 / 线程 | 370→354（漂移 19）/ 42→36（漂移 7） | **超阈值但与重连锯齿吻合**：`handles≥370` 的 19 行全在 t=60.8–120.9 s 启动段；每周期断线点 357/37 → 重连点 361/39（+4/+2），287 次不累积；每 30 min 区间 355–367→355–364→354–364 逐段收窄（B-13 既有结论） |
| 单帧渲染 | 1.34 → 1.36 ms（后/前 1.01；中位数口径 1.11→1.10、0.99），最大 42.52 ms | 未爬升；最大值出现在 t=3600.9 的 `disconnect` 采样行（断线瞬间单帧） |
| 心跳 RTT | P50 7.5 ms / P95 10.7 ms | 正常 |
| 收帧 / 坏帧 | 459（每次重连清零）/ 0 | 无坏帧 |
| 脚本内异常 | **0** | 无 `.errors.log` |
| API 读 | 2880 次、**0 失败**；P50 2.2 / P95 8.4 / 最大 104.7 ms | 远低于 150 ms 判据 |
| API 写 | 119 次、22 次失败（**全部 409 `not_connected`**）；P50 38.0 / P95 79.7 / 最大 111.5 ms | 远低于 2500 ms；22 次每次距最近 `disconnect` 0.5–1.2 s，落在 3 s 断链窗口 |
| 定时辨识 | 12 次、成功 11 次（91.7%）；P95 622 ms、最大 2081 ms | 达到 ≥90% 判据；`not_identifiable` 6 次属预期（闭环），1 次失败是工具收尾竞态（已修，见下） |
| 事件 | param 719 / step-start 359 / step-stop 358 / disconnect 287 / reconnect 287 | 负载链完整 |

**首跑暴露并当场修掉的工具缺陷**：最后一轮辨识在 `app.quit` 之后才连 API，
记成一条假的 `CollectorError`（t=7202.9 s，`WinError 10061`）。修法是
`ApiPoller.past_deadline()`：距本轮结束不足 60 s 不再起新动作（代价是最后一分钟
少 12 次 GET，可接受）。3 分钟复核跑在 118 s 收尾、边界辨识未再发起、34 行事件 0 失败；
`pc/tests/test_soak_tool.py::test_poller_skips_actions_in_teardown_window` 钉住。

### 3.6 结论汇总

- **档位可用**：2 h 档能跑满（1.98 h 判定窗口、2714 点），判定链路与报告生成一次跑通；
- **内存**：无泄漏方向（30–60 min 最大回落 −81 MB/h、后 30 min −3.5 MB/h，末端 96.5–99.3 窄带）；
- **句柄 / 线程**：漂移超阈值但**与 287 次重连的锯齿一一对应**（峰值只在启动 60 s 段，
  每周期 +4/+2 后回落，区间值逐段收窄），按卡73 的口径与 B-13 既有结论不计新账；
- **API（AI 通道长跑）首份基线**：读 P95 **8.4 ms**、写 P95 **79.7 ms**、读失败 **0/2880**；
- **定时辨识基线**：成功率 **91.7%**（11/12）、P95 **622 ms**；
- **诚实标注**：本轮前 40 分钟本机有其他卡的 pytest 与 Zephyr 构建并行（4–6 个 python 进程、
  CPU 8–16%），该时段的 `render_ms` / RTT 不作绝对预算；后半段并行任务收口（2 个进程、CPU 3–10%）。


## 四、偶发异常怎么登记

脚本不会让异常中断长跑（否则 8 小时就白跑了），但也**绝不吞掉**：

1. 异常写进 `<csv>.errors.log`，一行含时刻、位置标签、完整 traceback；
2. CSV 的 `errors` 列变成非 0，报告结论直接带出"有 N 次异常"；
3. 登记到 [BUGS.md](BUGS.md)：编号、现象、触发时刻（可从 CSV 精确到秒）、
   当时的负载事件（`param` / `step` / `reconnect`）、判定与责任方。

> 硬规矩：**不用重试掩盖**。偶发失败就是证据，重跑到"看起来通过"等于把证据删了。

## 五、复现命令

```powershell
# 机制校验：6 分钟，把所有负载都触发一遍（参数 30s、阶跃 120s、断线 180s）
python tools\soak_test.py --minutes 6 --param-every 30 --step-every 120 --reconnect-every 180

# 空跑基线：量脚本自身开销（只开窗口 + 采样，不连链路）
python tools\soak_test.py --baseline --minutes 10

# 白天 4 小时档
python tools\soak_test.py --hours 4 --out docs/soak/soak-4h.csv

# 过夜 8 小时档（跑完自动写报告）
python tools\soak_test.py --hours 8 --out docs/soak/soak-8h.csv

# 日常标准档：2 小时 + 本地 API 持续读写 + 每 10 分钟定时辨识（卡73 主跑口径）
python tools\soak_test.py --minutes 120 --api --api-port 8399 --api-token soak-token `
  --api-poll-every 5 --api-write-every 60 --ident-every 600 --ident-window-min 5 `
  --param-every 10 --step-every 20 --reconnect-every 25 --sample-every 10 `
  --out docs\soak\soak-2h.csv

# 只验证 API / 辨识链路是否挂得起来（5 分钟，间隔压短）
python tools\soak_test.py --minutes 5 --api --api-poll-every 5 --api-write-every 30 --ident-every 120

# 两档顺序跑（4h 后接 8h，约 12 小时；不要并行，两个实例互相抢 CPU）
.\scripts\soak_night.ps1
```

> 2 h 标准档**保留**每 25 s 断线重连（卡面第三节第 1 条要求），写法参数落在 3 s 断链窗口里
> 会拿到 409 `not_connected`——这类失败**单列一栏、不计入 API 判据**，其余失败才进 problems。
> `--api-port` 用 8399 是为了避开默认 8321（长稳时 8321 常被别的 API 用例占着）；
> 若本机 `config.json` 用的是 8321，直接改 `--api-port 8321` 即可，判据不变。

## 六、怎么读 CSV

任何能画折线的工具都行（Excel / Origin / `python -c` + matplotlib）。三条曲线最重要：

1. `rss_mb` 与 `traced_mb` 一起看：两条都涨才是泄漏；只有 RSS 涨多半是分配器缓存；
2. `render_ms`：后半段应落在前半段的 1.2 倍以内；
3. `handles` / `threads`：只应在 `disconnect` 事件附近小幅波动，事件过后回到基线。

## 七、限制

- 离屏渲染与真实窗口的合成路径不同，渲染耗时只能当作**相对趋势**，不能当绝对帧预算；
- 同机并行跑 pytest / PyInstaller 会抬高 `render_ms`，报告中已注明测量时的并发情况；
- 真实串口拔插、USB 掉电重枚举未纳入（没有硬件），仍属真机待验项；
- 曲线队列 20000 点约 17 分钟才满载，因此 < 20 分钟的跑不判"满载后是否退化"；
- 卡73 的辨识是**闭环**数据：模拟器里 PV 跟随 SP，5 分钟窗口常常没有可用的开环响应，
  所以 `not_identifiable`（R² 过低）是**预期结论**而不是故障——这一项要的是"长跑里
  定时辨识不崩、不抢主线程、不把遥测线程拖慢"，不是"每 10 分钟都能辨识成功一次"；
- API 判据只覆盖回环与模拟器链路：真机 ACK 的实际长尾（串口 115200 / 固件调度）
  要在板子在位后补测，不能拿本机的 P95 当准数。
