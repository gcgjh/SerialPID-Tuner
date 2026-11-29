# 任务分工与接口契约（主 Agent 统筹）

> 协作模式：主 Agent 分配任务、核对接口、验收产出；4 个 AI 按卡片交付。
> 所有跨模块接口以本文件与 `PROTOCOL.md` 为准；字节布局冻结，禁止私改。

## 依赖关系

```
AI-1 协议/通信层 ──┬──> AI-2 GUI 业务层 ──> AI-4 打包/文档
                   │            ▲
AI-3 MCU 固件 ─────┴── 协议对齐 ┘
AI-4 tools/fake_mcu.py 为 AI-2 提供离线闭环（TCP 传输，帧格式与串口一致）
```

## 固定接口约定

- PC 侧协议唯一实现：`pc/serialpid/protocol.py`（封包/解包/CRC/载荷辅助函数）。
- 通信层对外只暴露：帧类型 + 原始载荷字节；字段解析在 `model.py` / GUI 层完成。
- 传输层可替换：`SerialTransport`（实物）与 `TcpTransport`（模拟器/测试）实现同一接口。
- 线程模型：通信线程独占串口/socket；UI 线程只通过信号/队列接收帧，禁止跨线程直接画控件。

---

## AI-1 协议与通信层（PC）

**输入**：`docs/PROTOCOL.md`、`serialpid/protocol.py`（已冻结骨架）。

**产出**：

| 文件 | 职责 |
| --- | --- |
| `pc/serialpid/comm.py` | 通信线程：打开/关闭连接、端口枚举、收发调度、断流检测、线程安全写 |
| `pc/serialpid/model.py` | `PidParams`、`TelemetrySample` 数据结构；遥测环形缓冲 |
| `pc/serialpid/transport.py` | `Transport` 抽象 + `SerialTransport` + `TcpTransport` |
| `pc/tests/test_comm_loopback.py` | TCP 自收发闭环测试 |

**对外接口（GUI 只能依赖这些）**：

- `CommWorker`（QThread 或线程 + 回调）
  - `open(port: str, baud: int = 115200)` / `close()`
  - `send(pkt_type: int, payload: bytes = b"")`
  - 信号：`frame_received(int type, bytes payload)`、`connection_changed(bool connected, str detail)`、`error_occurred(str msg)`
- `list_ports() -> list[str]`
- 模型：`PidParams(kp, ki, kd, sp)`；`TelemetrySample(t_ms, sp, pv, out, err)`；环形缓冲 `append()` / `samples()` / `clear()`。

**验收标准**：

1. `test_protocol.py` 全过；TCP 自收发闭环通过。
2. 粘包/拆包/CRC 错帧/帧尾错帧均能重同步，不抛异常到 UI 层。
3. 断流 1 s 触发 `connection_changed(False, "timeout")`。
4. 不 import 任何 GUI 控件，可在无显示环境独立测试。

## AI-2 GUI 业务层（PC）

**输入**：AI-1 的 `comm.py` / `model.py` / `protocol.py`；AI-4 的 `fake_mcu.py`。

**产出**：

| 文件 | 职责 |
| --- | --- |
| `pc/serialpid/gui/main_window.py` | 主窗口：端口/地址选择、连接按钮、状态栏（连接态、遥测频率、告警） |
| `pc/serialpid/gui/plot_panel.py` | pyqtgraph 实时曲线：SP / PV / OUT；暂停/继续、清空、时间窗下拉、纵轴自动；内置 20000 点定长队列 |
| `pc/serialpid/gui/param_panel.py` | Kp/Ki/Kd/SP 输入与下发；`PID_ACK` 回显；越界拒绝提示 |
| `pc/serialpid/gui/log_panel.py` | 事件日志表；CSV 导出（`t_ms,SP,PV,OUT,err`） |
| `pc/serialpid/gui/step_panel.py` | 阶跃幅值/保持时长；开始/停止；`STEP_EVENT` 状态显示 |
| `pc/serialpid/main.py` | 组装入口，启动应用 |

**验收标准**：

1. 连 `fake_mcu` 可完成：连接 → 看曲线 → 改参数下发并收到 ACK → 触发阶跃 → 导出 CSV。
2. 断线后 UI 不卡死；重连后曲线缓冲不串数据。
3. 端口/波特率可在界面配置；曲线时间窗可在曲线面板下拉选择。
4. CSV 为 UTF-8（带 BOM，Excel 直开不乱码），首行表头。

## AI-3 MCU 固件（STM32）

**输入**：`docs/PROTOCOL.md`（含三个对齐向量）；PID 控制需求。

**产出**：

| 文件 | 职责 |
| --- | --- |
| `mcu/Inc/pid_comm.h` / `mcu/Src/pid_comm.c` | 帧解析/封包、CRC16-Modbus、环形缓冲、命令分发钩子 |
| `mcu/Inc/pid_calc.h` / `mcu/Src/pid_calc.c` | 位置式 / 增量式 PID：输出限幅、抗积分饱和、无扰切换 |
| `mcu/Src/pid_app.c` + `mcu/Inc/pid_app.h` | 帧分发、10ms 控制节拍、50ms 遥测、阶跃辨识、参数延迟落 Flash；控制 / 遥测周期、阶跃上限等可配置宏（`PID_CTRL_PERIOD_MS` 等） |
| `mcu/Src/main_example.c` | HAL 接线示例：UART 中断、时基、PWM 占位、可选仿真植物（主机不编译） |
| 构建脚本（CMakeLists / PlatformIO `platformio.ini`） | 待硬件选型拍板后补；芯片型号待确认后锁定 |

**验收标准**：

1. CRC 自测：`crc16_modbus("123456789") == 0x4B37`；三个协议向量解析/封包一致。
2. PID 离线仿真（Python 对照）：限幅内无积分饱和漂移；饱和退出后不反向深超调。
3. 收到 `PING` 回 `PONG`；收到 `PID_SET` 回 `PID_ACK`；周期上报 `TELEMETRY`。
4. 软复位命令 `0x71` 可在不拔线情况下重启固件。
5. **待确认**：具体 MCU 型号、晶振、串口引脚、执行器（PWM/继电器）与传感器接口，实物接入前按预留接口实现。

## AI-4 文档 / 打包 / 工具

**输入**：AI-1/2/3 全部产出。

**产出**：

| 文件 | 职责 |
| --- | --- |
| `README.md` | 功能概览、安装、连接步骤、目录结构、协议链接、开发指南、截图位 |
| `pc/requirements.txt` | 运行与开发依赖锁定 |
| `tools/fake_mcu.py` | 离线模拟器：TCP 监听，响应 PING/PID_SET/SP_SET，周期发 TELEMETRY，支持阶跃 |
| `scripts/build.bat` / `build.sh` | 一键打包：PyInstaller 命令行参数直接构建 onefile/windowed 产物，带版本资源与图标 |
| `docs/CHANGELOG.md` | 版本变更记录 |

**验收标准**：

1. 干净虚拟环境按 README 安装成功并启动。
2. `fake_mcu` 可被 GUI 通过 TCP 连接，全流程可演示。
3. 打包产物在无 Python 环境的机器上可启动连接。
4. 协议变更同步更新 `PROTOCOL.md` 与 CHANGELOG。

---

## 主 Agent 验收记录（持续更新）

| 日期 | 事项 | 状态 | 备注 |
| --- | --- | --- | --- |
| 2026-11-05 | 协议基准 v1.0 冻结，PC 协议层单测通过 | ✅ | 三个测试向量见 PROTOCOL.md 第 5 节 |
| 2026-11-05 | PC 通信层 / GUI / 模拟器 / 算法工具联调 | ✅ | `pytest tests/ -q`：99 passed, 52 subtests passed |
| 2026-11-05 | MCU 协议层 / PID 算法层 / 应用层主机侧测试 | ✅ | `host_test` + `app_host_test` 全部通过，`-Wextra` 零告警 |
| 2026-11-05 | 打包链路出包与启动冒烟 | ✅ | `dist/SerialPID-Tuner.exe` 约 52.5 MB，拉起 7 秒未崩溃；干净环境复测留 v0.3 |
| 2026-11-05 | 交付文档：README / CHANGELOG / TEST_REPORT / BUGS / wiring | ✅ | 见仓库根 `README.md` 与 `docs/` |
| 2026-11-05 | 二轮文档—代码一致性复核 | ✅ | `pytest tests/ -q`：147 passed, 52 subtests；断流专项 3 passed；MCU 两运行器通过（见 TEST_REPORT 第 6 节） |
| 2026-11-05 | MCU 具体型号 / 传感器 / 执行器待硬件确认 | ⏳ | 当前未枚举到串口设备；实物联调排 v0.3 |
| 2026-11-07 | 卡38 小时级压测工具与判定口径 | ✅ | `tools/soak_test.py`（CSV 采样 + 四类判定 + 预热窗口 + 异常不中断）；18 项新用例；全量 566 passed / 6 skipped / 52 subtests |
| 2026-11-07 | 卡38 4 h / 8 h 真实挂机记录 | ⏳ | 4 h 档 19:34 启动、8 h 档接续（`scripts/soak_night.ps1`）；CSV 落 `docs/soak/`，口径见 `docs/SOAK_TEST.md` |
| 2026-11-07 | 卡44 缺陷清单复核与补登 | ✅ | `docs/BUGS.md`：逐条三态复核（引证按现文件行号校正）、补登 B-09/B-10（待确认）与 B-11（可复现缺口）、B-12（测试时序断言已修）；开放 B 9 条 / P 5 条 / 已修复 13 条；`FEATURES.md` 交叉核对无矛盾；自洽用例 5 passed、全量 567 passed |
| 2026-11-08 | 卡47 AI 自动调参演示 + 外部接入规范 | ✅ | `tools/ai_tune_demo.py` 闭环脚本（±50% / 30 s 冷却 / 恶化回滚 / 急停 / 观察期下限全部真实生效）；`docs/AI_API.md` 按 `api/server.py` 实现复核的端点与错误码、curl+Python 示例、数据契约；`pc/tests/test_ai_tune_demo.py` 11 passed。已在内置模拟器 + 真实 API（8321）跑通：`docs/ai_tune/tune-20261108-011004.md` 判噪声带、`tune-20261108-011424.md` 工况突变下自动回滚真实生效（`/api/status` 复核参数已回滚） |
| 2026-11-08 | 卡41 目标板盘点与路线收敛 | ✅ | `docs/bringup.md` §0 盘点表 / 判定证据 / 路线决定；`tools/probe_serial_identity.py` 自动探针；H750 的 USART1 两处修复（SIM 16,948 B / 0 警告，未回烧） |
| 2026-11-08 | 卡45 ESP32 移植与真机首联 | ✅（MCU 测试暂停） | `mcu/esp32/` 9 文件入库；首联 1–5 PASS（PONG / ACK / 50 ms / NVS）；3b 记 `Kp=1e9` 缺口；闭环 16+ 分钟 1/1600 |
| 2026-11-08 | 卡50 版本收口 v0.2.2 | ✅ | 版本三处对齐；CHANGELOG 补 ESP32/H750/长稳/AI 进行中/Known Issues；新增 `PROJECT_STATUS.md`；全量 593 passed / 6 skipped；不发布、不推 tag、不出包 |
| 2026-11-08 | 卡51 系统辨识（FOPDT / SOPDT） | ✅ | 新包 `pc/serialpid/ident/`（纯 numpy、不引 scipy）；`python -m serialpid.ident` 导出 JSON/MD/残差 CSV；五组仿真真值 τ_eff 偏差 ≤2.3%（无噪声 ≤1.3%）、增益 ≤0.25%；真机 456 闭环无阶跃 → `not_identifiable`，878 s 段 → 实验性 K=0.193 / τ_eff=186 s；`test_ident.py` 21 passed；全量 750 passed / 6 skipped |
| 2026-11-08 | 卡52 定时模型辨识与漂移跟踪 | ✅ | `tools/model_tracker.py` 定时截遥测 → 调卡51 引擎 → 记录参数漂移并出报告；只读边界（仅 GET `/api/status`、`/api/telemetry`，无下发路径）；`docs/MODEL_TRACKING.md`；`test_model_tracker.py` 17 passed |
| 2026-11-08 | 卡53 AI 通道安全验收 | ✅ | `pc/tests/test_api_security.py` 74 例（量程注入、畸形/超大 body、token、并发、ACK 超时、绑定、信息泄露）；修 B-15–B-18，B-19 写死语义；`docs/AI_API.md` §9 安全模型与互斥；全量常驻 |
| 2026-11-08 | 卡54 v0.2.3 收口与长稳结论 | ✅ | B-09 关案（30 min / 4 h / 8 h 中断三证同向，不声称 8 h 通过）；修复 API 生命周期（连接记账 + 定时器 stop）；发布报告 `docs/releases/v0.2.3.md`；版本三处对齐；不发布、不推 tag；全量 750 passed / 6 skipped |
| 2026-11-08 | 卡55 固件量程与 fw_ver 口径 | ✅（固件待重烧） | `pid_app.c` 的 `PID_SET` / `SP_SET` / NVM 快照统一量程（Kp/Ki/Kd ≤10000、SP ≤100000），越界全不生效；`fw_ver` 0x02 对齐并加守护用例；`docs/PROTOCOL.md` 补拒绝语义，B-08 关闭；host_test 覆盖，真机未重烧 |
| 2026-11-08 | 卡56 深层 JSON DoS | ✅ | `safe_json_loads` 解析前扫 64 层嵌套，超限 `400 json_nesting_too_deep`；字符串内括号不计深；B-20 关闭，845 passed 无 abort |
| 2026-11-08 | 卡57 模拟器固件一致性 | ✅ | `SimEngine` 复刻固件量程/阶跃/丢弃语义，与固件 ACK 逐字节一致；B-11 关闭，首联第 3 步不再误判 |
| 2026-11-08 | 卡58 模型辨识报告与 API | ✅ | `model_report.py` 对话框 + `POST /api/model/identify`（纯计算、只读缓存、不下发）；空缓冲区 409、窗口越界 400 |
| 2026-11-08 | 卡59 真机八步人工确认 | ✅（5/6/7 不适用/未测） | `bringup.md` §8.3 关账表：1–4、8 PASS；5/6 因当前固件仿真对象标“不适用”；7 未做阶跃验收；八步不整体关账 |
| 2026-11-08 | 卡60 v0.2.3 遗留收口 | ✅ | 运行产物归入 `.gitignore`；CHANGELOG 补 API/安全、辨识、异步断言与环境差异；TASKS/ITERATION 勾选同步；全量 845 passed / 6 skipped，退出码 0 |
| 2026-11-08 | 卡65 BUGS 批量清账 | ✅ | 三态复核：开放 B 5 / 待真机 5 / 已修复 21；B-12、B-08 等补齐「提交号 + 覆盖用例」；B-21 判与 B-20 不同根因（卡56 后复跑 2/3 仍原生退出，栈在 socket write）；B-22 已由卡61 修复（`8609314`，单跑三次 1 passed）并关闭；B-23（pyqtgraph LabelItem 告警）留观察；自洽用例 5 passed，发布统计解析 5/21 |
| 2026-11-08 | 卡61 第三例偶发治理与 async_wait 规范 | ✅ | 回滚用例改桩事件 + 3 s 有界轮询，失败带写入历史与线程栈（定点 10/10、10.7 s）；全库扫描 `time.sleep` 30 处 / `while True` 3 处，逐条处置写入 `ASYNC_ASSERTIONS.md`；新增 `async_lint.py` + 收集期警告（`# async-ok` 放行合法观察窗）与 8 条自测；全量连续十次 **10/10 零失败**（每次 853 passed / 6 skipped / 52 subtests，退出码 0） |
| 2026-11-08 | 卡62 瞬态自动检测、截窗与一键辨识报告 | ✅（真机正样本缺失） | `ident/transients.py` + `tools/ident_demo.py`；真机 878 s / 19.6 min 均检出 0 次瞬态（负样本符合预期），TCP 模拟器 telemetry 检出 2 次；`test_ident.py` 32 passed；提交前全量 902 passed / 6 skipped / 52 subtests（158.34 s，rc=0）；**真机 SP 阶跃正样本未取得** |
| 2026-11-08 | 卡66 真机阶跃前置缺失登记与采集入口 | ⏳ | 仓库无“真机 SP 阶跃 + 足够长响应”CSV，未取得真机数据；只落前置登记与采集入口；`card66-dryrun*-transients.md` 的 3 次瞬态来自 TCP 模拟器，报告已标“非真机” |
| 2026-11-08 | 卡67 闭环两步辨识（实验性）与三级置信判据 | ✅（实验性） | `ident/two_stage.py` + `tools/ident_two_stage.py` + `test_ident_two_stage.py`；模拟器闭环 R² 0.99997 / RMSE 降 95.7%；模拟器日常直接法不可辨识、两步法 R² 0.9849；真机 878 s 反而更差（R² 0.46–0.51，RMSE 降幅 −157%～−169%），仍 `low_confidence`；闭环永不进 `validated` |
| 2026-11-08 | 卡68 IMC / λ 模型基整定建议 | ✅（模拟器，真机未验证） | `imc_tuning.py`（simc 默认 / rivera 备选，λ 1/2/3τ）；文献算例锁公式；真机定性模型 IMC 三档超调 0%、调节时间 577/1145/1586 s，Z-N Kp=19.62 / 超调 5.85%；Z-N 面板第三页签，只到建议不自动下发；`test_imc_tuning.py` + `test_imc_panel.py`；干净树全量 926 passed（净增 24 例） |
| 2026-11-08 | 卡69 B-01 三态 / B-05 曲线显隐与日志导出 | ✅（真机 PONG 未 OBSERVED） | 固件 `app_status()` IDLE 三态 + 模拟器 `stop_control()` + 主机断言同步；`plot_panel` 四曲线独立开关 + `plot_visibility` 持久化；`log_panel` 2000 条事件环形缓冲 + 手动导出；PC 全量 950 passed / 6 skipped / 52 subtests（rc=0）；B-01 真机 PONG.status 仍归 P-05 |
| 2026-11-08 | 卡70 v0.2.4 收口 | ✅ | 版本三处对齐 0.2.4；CHANGELOG 按 Added（稳定 / 实验性）/ Fixed / Known Issues 分级；CASE_STUDY 补辨识章节；PROJECT_STATUS 刷新；本地重打 v0.2.4 exe 并记哈希；不挂 Release、不推 tag |
| 2026-11-08 | 卡71 B-21 原生 abort 定性与收口 | ✅ | WER 模块+偏移定位 `pyside6.abi3.dll` `0xc0000005` offset `0x183ea` / `ucrtbase.dll` `0xc0000409`，非 winsock；实测 `processEvents()` 不处理 DeferredDelete；新增 `qt_lifecycle.flush_deferred_deletes` + `conftest` 每例收尾 + window/dialog fixture 收口 + `test_qt_lifecycle` 回归；五文件组合连跑 **10/10** 214 passed（`card71-b21-sentinel-final-1..10.log`），安全+辨识 160 passed；BUGS B-21 移入已修复（24），`server.py` 未改一行；完整 AV 栈未取得（VEH 未触发） |
| 2026-11-08 | 卡75 0.3.0 路线图（草案） | ⏳ | 新建 `docs/ROADMAP.md`：四方向（多对象复制 / 自适应闭环 / 多回路 / 分发）逐项给价值假设、依赖、S/M/L 工作量、风险，附不做清单与共同前置；INDEX / PROJECT_STATUS 已登记；**排序待主人确认**，确认前不作为出卡依据 |
| 2026-11-17 | 卡76 v0.2.4 补丁收口（3 项遗留提交 + 重打包） | ✅（`git status` 未净，见备注） | 提交 `3dfcd6d`（`bringup.md` §8.5）/ `8d90b8a`（B-21 两份探针）/ `da2d7ac`（发布报告 + CHANGELOG）；干净 worktree @ `8d90b8a` 全量 **968 passed / 10 skipped / 52 subtests / rc=0**（4 例因本机无 host gcc 跳过），B-21 五文件组合补跑 **215 passed**；重打包 55,530,705 B / 2026-11-17 22:24:19 / SHA-256 `1e87cdaa…d90097f`，产物自检 8 通过、冒烟 3 s 存活；卡面“补 B-21 修复”已证伪——`7f91e0c` 只改 `pc/tests` 与文档，旧包真正落后的是 `331e4b6` 的 `/api/model/identify` NaN 兜底；未 push。备注：收口时并行卡仍在提交（HEAD 已到 `1e8ba2f`，B-23 GUI 修复），故“工作区干净”由本卡无法达成，产物对应 `8d90b8a` |
| 2026-11-17 | 卡77 命令级 ACK/事件超时闭环（B-07） | ✅ | `CommCore` 按命令挂短生命周期等待器：`PID_SET` 等 `PID_ACK`（接受/拒绝都算回应）、`SP_SET` 等 SP 遥测回显（1e-4 容差）、`STEP_START` 只等 RUNNING 事件；`STEP_STOP` 不登记。默认 2 s、可配 0.5–10 s（`comm.ack_timeout_s`）；超时只提示“已下发但未收到确认”，**不自动重发**；GUI 参数/阶跃面板三段式提示，API 504 同口径。离线 `drop_ack` 故障注入只吞 ACK/事件、遥测照常。提交 `7c50d50`；新增 `test_command_ack.py` 11 例 + 吞 ACK GUI 端到端；PC 全量 **995 passed / 6 skipped / 52 subtests / rc=0**（175.14 s）。B-07 移入已修复（开放 2 / 待真机 5 / 已修复 26）；真机 ACK 时序归 P-05 |
| 2026-11-17 | 卡80 真机唤醒准备 / 路线图定稿 | ⏳（B 完成，A 待主人） | 复核 `serial.tools.list_ports.comports()` 为 0，PnP 无 CH340 / WCH-Link，ESP32 板未插回；`real_session.py` 用 `fake_mcu.py --port 19080` 干跑 exit 0，五段全走完（非真机）。`docs/BUGS.md` / `docs/PROJECT_STATUS.md` / `docs/bringup.md` 补复核；A 部分四方向排序未获回复，`docs/ROADMAP.md` 保持草案。提交 `beeb028`（与卡72 §8.5 同一提交） |
| 2026-11-18 | 卡85 开放项终清：BUGS 三态终核 + 状态页刷新 | ✅ | `docs/BUGS.md` 逐条终核：开放 B 类保持 **2**（B-02 待硬件、B-06 模拟器边界，均非主机侧可修）；P 类合计 **5**，**P-04 已从“待真机”分离为“待干净 PC 环境”**，P-01/P-02/P-03/P-05 仍待真机；已修复 **26**。B-06 行号按当前 `engine.py` / `plant.py` 更新；`docs/PROJECT_STATUS.md` 同步卡85 首跑 995 passed（2026-11-18，194.77 s，代码基线 `55a4c4c`）；卡81 的 8 例入库后，卡90 在干净 HEAD `0b65146` 复跑 1003 passed / 6 skipped / 52 subtests / rc=0（179.46 s；工作区 177.24 s 同结果），作为当前基线。版本 0.2.4、P-05 仍 0 串口；CHANGELOG 的 B-07 / B-23 / P-04 口径同步。产品代码零改动；卡88 B0 在途文件未提交 |
| 2026-11-18 | 卡82 路线图决策摘要（一页纸拍板视图） | ✅（待主人拍板） | `ROADMAP.md` 顶部新增“主人决策视图”：四方向各三行（价值 / 依赖·风险·工作量 / 推荐立场）+ 推荐排序（②先做只读 B0 → ①缓 → ④缓 → ③不做）+ 每个方向“选中后第一张卡”；§1/§8/§9 的旧排序同步改为与决策视图一致；拍板记录写明 2026-11-18 未收到选择，按“暂缓”处理、不出正式卡；纯文档，无代码改动 |
| 2026-11-18 | 卡84 2h 长稳收尾 + B-13 判据落地 | ✅（档位如实记为 1.54 h，未跑满 2 h） | 新增 `tools/soak_analyze.py`（只读 CSV，直接复用 `tools/soak_test.py` 的 `summarize`/`summarize_api`/`format_summary_md`，阈值不另抄）；报告 `docs/soak/soak-2h-20261117-2209.md`：`t_s` 0.9→5561.2 s（**1.54 h**），23:22:25 Event 1074 `shutdown.exe` 发起关机、23:42:34 停机，无 `end` 事件 → **关机截断，非崩溃、非正常收尾**，全文按 1.54 h 写，不写“2 h 通过”。判定（既有阈值）：**需要解释：句柄 / 线程 / 渲染耗时 / API / 辨识**；归因：句柄 380→368 为启动峰值 + 25 s 重连锯齿（断线行中位 362 / 重连 366，Δ+4，分箱峰值 380→374→372→368 收窄）、线程同型 45→39（Δ+2）、RSS 117.8→106.7（峰值 135.6，40 min 处一次性 −34.0 MB，之后 102–107 窄带、末 30 min +7.63 MB/h，**未开 tracemalloc 故未归因**）。API：读 2224 次 0 失败、P50 3.5 / **P95 13.7** / max 54.2 ms（阈值 150）；写 92 次 18 失败 = 17 × 409 `not_connected`（距断线 0.5–1.1 s，60 s 写与 25 s 断链拍频 LCM=300 s）+ 1 × 504 `ack_timeout`（t=302.9 s / 2032 ms / 距断线 1.9 s），P50 50.6 / **P95 92.5** ms（阈值 2500）；**辨识 9 次全成功（100%），ok 6 / not_identifiable 3，P50 301.9 / P95 541.6 / max 576.8 ms（阈值 5000）**，但只到 5561 s、没走收尾路径，故不宣称卡73 收尾竞态已验。唯一未归因项：渲染 10 min 分箱 p50 1.09→1.86 ms（1.28× 判据，11-08 是持平），已写“待单开排查卡”。B-13：新增 `docs/soak/b13-criterion-20261117.md`（判据定义 + 8 场景矩阵 + 机理 + 模拟器/固件差异），实测 `clear`（真机基线 / SP=700 瞬态顶格后收敛，假阳性对照）、`integral_clamp`（SP=2500/2900/3000，后两档正是原“OUT 触顶”判据盲区）、`actuator_saturation`（SP=3100/5000）；`BUGS.md` B-13 改“**有判据、待真机**”并写明 sim 无 `i_clamp`、与 `mcu/Src/pid_calc.c` 不等价；原始数据归档 `soak-2h-20261117-2209.{csv,api.csv,telemetry.csv,drift.jsonl}` + `-model_drift/`，`.gitignore` 放行 `docs/soak/b13-*.{csv,json}` |
| 2026-11-18 | 卡81 每卡收口三检 check_close | ✅ | 提交 `89a9e0f`：新增 `scripts/check_close.py`（工作区净度 / `dist` 产物新鲜度 / pytest `lastfailed` 缓存三检，`--scope docs/plan` 豁免新鲜度，`--strict` 可把软黄升级）；`check_artifact_freshness.py` 覆盖扩到 `api` / `ident` / `esp32`；`test_check_close.py` 8 例。卡90 干净 HEAD 全量 **1003 passed / 6 skipped / 52 subtests / rc=0**（179.46 s；工作区 177.24 s 同结果）已含这 8 例 |
| 2026-11-18 | 卡83 真机干跑证据归档 | ✅（非真机） | `tools/real_session.py` 对 `fake_mcu.py --port 19083` 干跑两轮，退出码 0、五段走完；证据归档 `docs/telemetry/2026-11-18/dryrun-19083{,-full}/`（`real_session_report.md` / frames / steps / telemetry / card72_step）。报告明确标“非真机”，判 OBSERVED/SKIP，不给 PASS；提交 `cd61997` |
| 2026-11-18 | 卡89 真机线终确认 | ✅（仍 BLOCKED） | 17:44 复核串口枚举 **0**（PnP 无 CH340 / CP210 / FTDI / USB-SERIAL / WCH-Link）；`docs/BUGS.md` / `docs/bringup.md` 回填 P-05 与会话就绪；真机五段仍待插板；提交 `0b65146` |
| 2026-11-18 | 卡86 exe 重打 + check_close 首战 | ✅ | 旧 exe 停在 11-17 22:24，落后已提交源码 30.2 min；`check_close` 对“4 项未提交 + exe 落后”报 2 项硬红。4 项入库后先用 `release.py --clean-tree` 从 HEAD `0b65146` 干净 worktree 出中间包（公平避开卡88 未提交改动；`c5a0ffc`，17:55:46 / 55,538,835 B / SHA `8b00…`，1003 passed）。卡88 B0 入库后源码再更新，18:07 从干净 HEAD `dbab4b6` 重打终包：`dist/SerialPID-Tuner-v0.2.4.exe` **18:07:37 / 55,558,746 B / SHA-256 `7d382d1b…8f6b`**；构建前 **1034 passed / 6 skipped / 52 subtests**（173.96 s），冒烟 3 s 存活；`dist/SHA256SUMS.txt` 同步；`check_close` 复跑 **PASS（硬红 0 / 软黄 0）**；终包提交 `bca560f` |
| 2026-11-18 | 卡90 版本状态终同步（三文档对齐） | ✅ | 版本决策：维持 **0.2.4**（不升 0.2.5 / 0.3.0；卡88 B0 在途未验收）。PROJECT_STATUS 刷新为干净 HEAD 全量 **1003 passed / 6 skipped / 52 subtests / rc=0**（179.46 s；工作区 177.24 s 同结果）、check_close 门禁与卡86 首战、exe 17:55 重打（含卡77、B0 未入包）、2 h 只到 1.54 h、路线图待拍板；CHANGELOG 补 Decision / 卡81 / 卡84 / 卡82 / 卡86 增量；TASKS / ITERATION 勾选追平；INDEX 38 条相对链接 0 缺失；纯文档，无代码改动 |
| 2026-11-18 | 卡93 2h 长稳断点续跑 | ✅ | 提交 `e2de7af`：`tools/soak_test.py` 每采样原子写 `.soak-state.json`（tmp+fsync+os.replace）；同命令续跑，未收尾段标 `interrupted`，总时长=各段之和，`target=max(CLI,状态)`；主 CSV 追加 `segment` 列，段内各自判 RSS/句柄/线程/渲染，段间不混；报告固定“**分段累计，不是连续 2 h**”并列每段起止/墙钟/结束原因；API 每段 `<stem>-segNN.api.csv`；`soak_analyze.py --state` 支持分段复算；`SOAK_TEST.md` 补口径。新增 8 例（原子写、追加、两段/三段两次中断累计 7200 s、不同基线不混、报告、分析器）；专项 34 passed；干净 worktree @ `e2de7af` 全量 **1057 passed / 6 skipped / 52 subtests / rc=0**（194.09 s） |
| 2026-11-18 | 卡94 真机离线准备：插板即用加固 | ✅（仍非真机） | `tools/real_session.py` 内置 12 项 `STEP_GUIDE`（模拟器可预验/真机专属/失败先查三条），新增 `--rehearsal` 与 `--card`；`docs/PLUG_IN_CARD.md` 一页插板卡；`docs/bringup.md` §8.6 同步边界。TCP 预演 `19094` 退出码 0，五段全走：段1 的 1/5/6/8 SKIP、2/3/4/7 OBSERVED；段2 220 行、段3 260 样本、段4 `IDLE→RUNNING→STEPPING→RUNNING`；证据 `docs/telemetry/2026-11-18/rehearsal-19094/`。定点 17 passed；干净 worktree @ `f3fc891` 全量 **1049 passed / 6 skipped / 52 subtests / rc=0**（200.66 s）；末态 HEAD `32f1ffe` 全量 **1070 passed / 6 skipped / 52 subtests / rc=0**（205.89 s）。预演 ≠ 真机 PASS，未开 COM/未烧录 |
| 2026-11-18 | 卡92 建议历史与叠加视图（0.3.0 B1） | ✅ | 新增 `pc/serialpid/suggest_history.py`（建议历史 JSONL：`recorded_at`/`status`/`model.{gain,tau1_s,tau2_s,delay_s,r2,rmse}` 与 `model_drift` 同名对齐，另带 `suggestions.{快,中,慢}` / `current` / `comparison` / `window`；`tau1_s` 存 FOPDT 等效 τ、`tau2_s` 恒 0，`auto_apply`/`writes_device` 恒 false）+ `config.suggest_history_path()`（`SERIALPID_SUGGEST_HISTORY` 可覆盖，默认与 `model_drift.jsonl` 同目录不同文件）；`ApiBridge.suggest(refresh=True)` 才追加一条（`refresh=False` 与 GET 都不写）、新增 `suggest_history(limit)`；`GET /api/suggest/history?limit=1–200`（空 200 / 有记录 / 只读 / 400 invalid_limit / 501 / 405）；GUI 建议页签加「刷新历史」「漂移 + 建议叠加视图」+ `gui/suggest_drift.py`（表格最新在上 + 两张归一化曲线：对象 K/τ/L 与三档建议 Kp，基准为第一条、缺失断线不补 1.0）；文档 `IDENTIFICATION.md` §四·补.2 讲记什么/在哪看/何时重新辨识/何时采纳；新增 `test_suggest_history.py` 13 例，全量 **1070 passed / 6 skipped / 52 subtests / rc=0**（210.91 s）；不做自动推荐采纳哪次、不自动下发、不做多对象管理 |
| 2026-11-18 | 卡98 建议比较与推荐（0.3.0 B2，仍不自动下发） | ✅ | 新增 `pc/serialpid/suggest_compare.py`：新鲜度（7 天半衰期权重）、当前 Kp/Ki/Kd 到各次建议的归一化距离（分量除以 `max(|当前|,|建议|)` 后取均方根）、建议模型 K/τ/L 变化与 `model_drift` 时间窗内漂移的一致性；阈值保守（漂移 <20% 写 `stable`，方向相反且两边 ≥10% 或幅度差 ≥50 个百分点才 `drift_detected`，无漂移点写 `no_drift_data` 不猜）。输出 `latest` / `nearest` / `latest_distance` / `model_evolution` / `consistency` / `recommendation`，结论只到“建议人工复核是否更新 / 继续积累 / 当前参数未知 / 无历史”，不选择某一次、不写参数、不下发（`writes_device`/`auto_apply` 恒 false）。新增 `ApiBridge.suggest_compare`（实时参数优先，缺失回退最近历史快照并标 `current_source`）；`GET /api/suggest/compare?limit=1–200&level=快/中/慢`（空 200 / 非法 400 / 501 / 405，只读两份 JSONL）；GUI 建议页签加「比较历史建议」+ `gui/suggest_compare_dialog.py`（表格 + 对象模型趋势 + 一句结论，无下发按钮）；文档 `AI_API.md` §3.4、`IDENTIFICATION.md` §四·补.3 同步。新增 `test_suggest_compare.py` 13 例，专项 13 passed；B0/B1 回归 44 passed；本轮工作区全量 **1096 passed / 6 skipped / 52 subtests / rc=0**（337.31 s，含并行 Pico 测试） |
| 2026-11-29 | 卡102 Pico 阶跃（步骤 7）+ 步骤 5/6 外设登记 | ⏳（板不在位，步骤 7 待真机） | 串口枚举 0（Pico 未插）。5/6 登记待外设+解锁条件（`PICO_SESSION.md` §7：GPIO26/ADC0 已配未接传感器、GPIO25/PWM 已配未接负载；`BOARD_SIM_PLANT` 为编译期宏，接传感器需重编译烧录）。步骤 7 工具链干跑复核：fake_mcu 19097 + `real_session.py --pico --rehearsal pico30` exit 0，五段全走、阶跃考卷 220 行 CSV（`docs/telemetry/2026-11-29/pico-dryrun-step7/`）；插板即跑 `python tools\real_session.py --pico --profile pico30 --budget-min 30 --skip-peripherals`。PC 回归：全量 **1090 passed + 6 项版本一致性 FAIL**（并行任务升版 0.3.0 中间态竞态，升版后 `test_version_consistency`+`test_packaging` 27 项复核全过 1.97 s）；第三次全量在并行 30 min soak + ESP-IDF 编译负载下 39 min 未跑完，已终止并如实记录 |
| 2026-11-29 | 卡107 Pico 步骤 7 阶跃真机执行 | ✅（开环演示） | 板在位：`COM6` / `2E8A:0005` / SER `343639353909264F`，`fw_ver=0x02`、`status=1`，基线 SP=30.000 / PV=30.002 / OUT=66.665。**7a SP 阶跃 32→36→32 PASS**：`real_session --pico --profile pico30 --only 2`，基线 20 s / 保持 90 s×2 / 尾 30 s，**4603 行 CSV**（PV 30.02–36.26、OUT 70.70–82.44），SP 三次下发均生效，收尾回写 30.0；脚本标题仍打印"32→40→32"是固定文案，实际生效以 JSON `sp_sequence:[32,36,32]` 为准。**7b `STEP_START` 输出阶跃 PASS**：`amp=+6.0% hold=8000ms`，事件 **RUNNING→DONE**，保持时长 `DONE.t_ms=8000` 与设定**偏差 0 ms**（PC 跨度 7943 ms），OUT 66.64→72.67（+6.00 精确）、PV 30.01→31.70，163 行 CSV。**7c 发现缺陷 B-25**：`RUNNING` 的 `t_ms=512730` 是全局时间戳，违反 `PROTOCOL.md:142` 的 `elapsed=0`；`DONE` 的 8000 符合规范；模拟器 `engine.py:467` 发 0，**两边不一致**，PC 单测走模拟器抓不到。按"核心不擅改"只登记不改（BUGS 开放 2→3，`test_bug_list_consistency` 5 项过）。报告 `docs/telemetry/2026-11-29/pico-step7/pico_step7_report.md` + `bringup.md` §8.3.1 回填。**全部标"开环演示"：PV 来自 `BOARD_SIM_PLANT=1` 仿真（K=0.45/T=8 s），不是真实被控量**；5/6 待外设、8 未执行、IMC 与 PONG 三态本轮 SKIP。用时约 7 分钟，在 30 分钟预算内 |
| 2026-11-18 | 卡96 Pico 固件入库 + 首联 1–4 PASS | ✅ | `mcu/pico/`（RP2040 + USB CDC，`2E8A:0005`）固件入库（`d256951` / `e6cc804`，含软复位 watchdog 延时修正）；真机首联 **1–4 + NVM 跨复位 PASS**（链路通路 60 帧 / PONG `fw_ver=0x02` / PID_ACK 四参一致 / 240 帧 12 s、`t_ms` 50.00 ms；NVM 写 37.25 → 复位 → 读回 37.25），证据 `docs/telemetry/2026-11-18/pico-run1/`；步骤 5/6/7（传感器/执行器/阶跃）未做，不把首联扩写成整条路线 PASS |
| 2026-11-18 | 卡97 Pico 真机会话适配 + 30 分钟干跑 | ✅（干跑非真机） | `tools/pico_bringup.py` 新增、`tools/real_session.py --pico` 按 `2E8A` 自动挑唯一 CDC、`--budget-min` 逐段超时记 SKIP、`--skip-peripherals` 标「待外设」、`--profile pico30`、`--check-plan`；识别口径按固件实现值 `2E8A:0005` 修正（`7f9d423`）；TCP 干跑 30 分钟预算全走完，证据 `pico-dryrun-19098` / `pico-budget-19100`，报告标「非真机｜载体：Pico（TCP 干跑：CDC 未参与）」，不计真机验收。真机六段未执行，差主人在场（第 8 步人工断电、阶跃/IMC 写参数）。提交 `dabce05` / `7f9d423` / `322ad75` |
| 2026-11-18 | 卡99 深色主题 QSS 补齐（QMenu/QMenuBar/弹出层） | ✅ | 修复深色主题下菜单文字浅底浅字不可读：QMenu/QMenuBar/弹出层 QSS 补齐（`d4a5817`） |
| 2026-11-29 | 卡104 B3 全自动闭环决策材料 | ✅（材料入库；拍板见卡105） | `docs/ROADMAP.md` §11：B3 是什么、价值/风险（自动写失控、客户端义务非硬门禁、真机验证底子薄）、三选项 A/B/C 与推荐 C；拍板记录曾写入“A”（`a809a51`），2026-11-29 卡105 交互确认主人拍板 **C 缓做**，已按 C 定稿并在记录中注明不一致。提交 `43857bd` / `a809a51` |
| 2026-11-29 | 卡101 0.3.0 升版收口 | ✅（产物新鲜度绿；工作区净度受并行卡在途改动，见备注） | `c3554e4`：`__init__.py` / `scripts/version_info.txt` / README 三处升 **0.3.0** 对齐 + CHANGELOG 0.3.0 条目（B0/B1/B2 分门别类、只读边界、Pico 首联 1-4+NVM）；`68cc4a9`：B3 措辞（当时按卡104 写 A，卡105 已更正为 C）。**重打包**：`release.py --clean-tree --allow-dirty` 从 `68cc4a9` 干净 worktree 出包 `dist/SerialPID-Tuner-v0.3.0.exe`（15:30:42，53.0 MB，SHA-256 `5dd710b3…2ba0d`，FileVersion 0.3.0.0），干净 worktree 全量 **1092 passed / 10 skipped / 52 subtests / rc=0**（336.02 s）、自检 8/0/0、冒烟 3 s；报告 `docs/releases/v0.3.0.md` 入库。`check_close`：产物新鲜度 PASS、lastfailed PASS、工作区净度受并行卡在途文件红（PICO_SESSION/SOAK_TEST/bringup/test_soak_tool/soak_test/telemetry），非本卡路径。未推 tag、未 push |
| 2026-11-29 | 卡105 全状态终同步 + 路线图定稿 | ✅ | 主人拍板（卡105 交互确认）：**② 自适应闭环为本阶段主线**、①④ 暂缓、③ 本阶段不做、**B3 = C 缓做**（并行卡104/101 曾记录 A，以本次答复为准并注明）；ROADMAP 去“草案”定稿（标题/决策视图/拍板记录/§9 四件事/§11.6）；PROJECT_STATUS 刷新至 0.3.0 真实状态（升版与 v0.3.0 exe 重打均完成、B0/B1/B2 完成、Pico 首联、下一步卡序）；INDEX ROADMAP 行更新；CHANGELOG B3 口径改 C；TASKS 补 96/97/99/101/104/105 行；全量测试数字见卡105 复核记录 |
| 2026-11-29 | 卡109 B3 硬门禁规格（纯文档） | ✅（仅文档，0 代码改动） | 新建 `docs/B3_GATES.md`：H1 输出变化率（±30% / 60 s 冷却 / 同向 ≤3 次，严于卡47 的 ±50%+30 s）、H2 饱和自停（OUT 顶格 0.5% 且 `\|err\|` 不降 10%，N=max(60 s, 2τ)，含阶跃豁免与误报分级）、H3 急停（GUI/API/硬件三源，冻结+SP 安全值+H4 回退+留痕，解除权在人，不复位不猜 SP）、H4 回退链（写前原子快照、代数号、留 10 代、崩溃恢复、回退失败转 FROZEN）；含 §2 现状盘点（**真机侧四门禁一条都没落地**、无 ESTOP 包、固件无 OUT 斜坡/看门狗）、§8 与卡47/53 叠加不替代对照表、§9 故障注入矩阵（含时间回绕/设备重启/进程猝死/绕过直调 `POST /api/pid`）、§10 排卡建议、§11 边界自述；INDEX 二次开发表加行、ROADMAP §11.6 加引用。**B3 = C 决策未变、未实现任何代码、未动协议** |

> 实现与早期任务卡文件名的偏差：MCU 实际拆为 `pid_comm` / `pid_calc` / `pid_app`
> 三模块；打包由 `scripts/build.bat` / `build.sh` 的 PyInstaller 命令行参数完成
> （本项目不以 spec 作为构建入口），替代早期设想的 `tools/pack_release.py`。
> 接口契约与验收标准仍按本文件第 1–4 节执行。