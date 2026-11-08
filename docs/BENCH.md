# 轻量性能基线哨兵（卡64）

> 目的：在每批卡合入前用 **30 秒级**的小基准发现"单点性能退化"。
> 小时级内存 / 句柄 / 线程漂移仍由 `docs/SOAK_TEST.md` 负责，本哨兵不测内存。

## 1. 四个指标

| 指标 | 测量对象 | 基线（2026-11-08，Windows 11 / Python 3.13.3 / offscreen） | 报警规则 |
| --- | --- | --- | --- |
| `render_frame_ms` | `PlotPanel(window_seconds=None)` 满载 20000 点，`render_now()` 单帧 | **0.6505 ms** | `max(基线 × 3, 3 ms)` |
| `comm_frame_us` | `SimEngine.feed()` 注入 1000 帧 `PID_SET`，每帧耗时 | **7.203 µs/帧** | 基线 × 1.5 |
| `ident_ms` | 标准仿真数据集（快速小惯性、无噪声、492 点）辨识耗时 | **73.3288 ms** | 基线 × 1.5 |
| `api_p95_ms` | `ApiServer` 起在 `port=0`，`/api/status` 100 次/轮 × 3 轮的 P95 | **1.0131 ms** | 基线 × 1.5 |

`ident_ms` 同时守住精度：`status` 必须是 `ok`、增益误差 ≤ **2%**、R² ≥ **0.98**。
这四项是唯一指标；不要往哨兵里堆更多项——二十个指标看不过来，等于没有哨兵。

为什么 render 用 3 ms：这是卡18 曲线面板的原设计预算（20000 点满载重绘），
比例阈值 3× 与绝对值 3 ms 取较宽者；基线 1 ms 时不会因为 1.5 倍就误报。
其余三项没有历史绝对预算，只按比例判断。

`api_p95_ms` 只测**单次、无设备 ACK** 的 `/api/status` 回环。几小时持续读写下的
读 / 写延迟分布（写要走 `/api/pid` 等 ACK，与读不同量级）和定时辨识成功率，
由 [`docs/SOAK_TEST.md`](SOAK_TEST.md) 的卡73 章节按长跑口径判定，两边数字**不可互比**。

## 2. 跑法

```powershell
# 只输出当前 JSON（stdout 是单个 JSON 文档）
python tools\bench.py

# 更新基线（必须单独提交，提交信息写明"为什么变快"）
python tools\bench.py --save-baseline

# 本地 / 固定规格 runner 上的合入门槛；超阈值退出码 1
python tools\bench.py --compare

# 保存本次结果，便于 CI / 复盘
python tools\bench.py --compare --out dist\bench.json
```

- 每项指标取 **中位数**（render 15 次、comm 5 轮、ident 3 轮、api 3 轮 P95），
  单次测量不写入基线。
- `--compare` 在读取基线失败时立即退出 **2**，不会先白跑 20k 点渲染。
- `--save-baseline` 与 `--compare` 可以同时用：先比旧基线，再写新基线；
  正常更新基线时只跑 `--save-baseline`，不要用它"把红变绿"。

## 3. 基线文件与维护纪律

`tools/bench-baseline.json` 入库，结构：

```json
{
  "schema": "serialpid-bench-baseline/1",
  "generated_at": "...",
  "environment": {"platform": "...", "machine": "...", "python": "...", "cpu_count": 32},
  "limits": {
    "render_frame_ms": {"rel": 3.0, "abs": 3.0},
    "comm_frame_us": {"rel": 1.5},
    "ident_ms": {"rel": 1.5},
    "api_p95_ms": {"rel": 1.5}
  },
  "metrics": {"render_frame_ms": {"unit": "ms", "value": 0.6505}, "...": {}},
  "checks": {"ident_status": "ok", "ident_gain_error_pct": 0.1652, "ident_r2": 0.999958}
}
```

纪律：

1. **性能改进后允许更新基线**，但必须单独提交，提交信息写清"为什么变快"
   （例如"抽稀从 Python 循环改为 reduceat"），不接受混在功能卡里顺手改基线。
2. 退化时**先修代码**，不允许直接抬高基线。基线是防线，不是结论。
3. 更新基线必须重新跑 `--save-baseline`，不能手改 JSON 里的 `value`；
   环境标注（机器 / Python / Qt 平台）随文件一起更新。
4. 跨机器只比**比例**（±50%），不拿本机绝对值去判另一台机器；
   本机基线用于本地合入，CI 只记录趋势。

## 4. CI 与本地职责分开

- **本地 / 固定 runner**：`--compare` 是硬门槛，超阈值退出码 1。
- **CI**：`.github/workflows/ci.yml` 的 `pc-bench` job 只跑 `--out` 并上传
  `bench-ci.json`，不做 `--compare`。GitHub 托管 runner 的 CPU / 负载会漂，
  用它当发布门槛会制造误报；趋势文件留给人工复盘。
- 如果将来给 CI 配固定规格的自托管 runner，再把 `--compare` 加上；
  不要在没有固定规格时把它挂成硬门槛。

## 5. 已知边界

- 不测内存、句柄、线程——短基准对这几项没有判别力，交给 soak。
- render 测的是 `render_now` 的同步重绘（数据切片 + 抽稀 + `setData`），
  不包含窗口合成 / 显卡呈现；后者受驱动与窗口系统影响，不适合做合入门槛。
- 关闭抽稀在本机不一定变慢：pyqtgraph 的 `setData` 由 C++ 承担，20k 点全量
  有时比 Python 抽稀还快。哨兵的报警链路用注入 10 ms 慢化验证（见
  `pc/tests/test_bench_tool.py::test_injected_render_slowdown_trips_alarm`），
  不把"抽稀开销"本身当成机器无关的判据。
- 首次运行会创建 QApplication 与 HTTP server；CI 需 `QT_QPA_PLATFORM=offscreen`。
- 不测"长跑后的 API 延迟漂移"与"定时辨识成功率"：这两项要几小时才有判别力，
  归 `docs/SOAK_TEST.md`（卡73 的 2 h 标准档）。本哨兵的 `api_p95_ms` 只防单点退化。
