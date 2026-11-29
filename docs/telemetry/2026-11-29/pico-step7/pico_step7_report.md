# Pico 步骤 7 阶跃真机执行报告（卡 107）

- 时间：2026-11-29 16:13–16:20（约 7 分钟，30 分钟预算内）
- 载体：Pico（RP2040 / Cortex-M0+），USB CDC
- 端口：`COM6`，`VID:PID=2E8A:0005`，SER `343639353909264F`
- 固件：本仓库 `mcu/pico/`（卡96 `d256951` + `e6cc804`），`fw_ver=0x02`
- 板级：`BOARD_SIM_PLANT=1` → **PV 是一阶惯性仿真（K=0.45 / T=8 s），不是真实被控量**
- 操作人：shehu

> **判定口径**：本报告全部是**开环演示**。PV 由仿真植物产生，OUT 只写到 PWM 寄存器
> （GPIO25 未接负载、未上示波器）。7a/7b PASS 只证明"协议阶跃路径 + 事件时序 + 遥测
> 归档在真机成立"，**不能**当物理闭环证据引用到 ESP32 / H750 路线。

## 1. 前置（实测）

| 项 | 值 |
| --- | --- |
| 串口枚举 | 1 个设备：`COM6`，`2E8A:0005`，SER `343639353909264F` |
| PONG | `fw_ver=0x02`（v0.2）、`status=1`（RUNNING） |
| 稳态基线 | SP=30.000、PV=30.002、OUT=66.665（仿真对象已收敛，K·OUT≈PV） |
| 原 PID | 未主动记录（本轮未下发 PID_SET，故未被覆盖） |

## 2. 7a：SP 阶跃考卷（32 → 36 → 32）

命令：

```powershell
python tools\real_session.py --pico --profile pico30 --budget-min 30 `
    --skip-peripherals --only 2 --operator shehu `
    --out docs\telemetry\2026-11-29\pico-step7
```

时序：基线 20 s / 保持 90 s ×2 / 尾 30 s。**判定 PASS**。

| 段 | 帧数 | PV 区间 | OUT 区间 |
| --- | --- | --- | --- |
| baseline（SP→32） | 400 | 30.02 – 32.13 | 70.70 – 72.33 |
| hold1（SP 32→36） | 1801 | 32.17 – 36.26 | 79.49 – 82.44 |
| hold2（SP 36→32） | 1801 | 31.74 – 35.96 | 68.67 – 71.93 |
| tail | 601 | 32.00 – 32.00 | 71.11 – 71.11 |

- SP 三次下发均在遥测里生效（`sp_ok=true`），无 SP 未生效情况。
- CSV 行数 **4603**，`pc_time_s,t_ms,SP,PV,OUT,err` 六列。
- 收尾：SP 已回写 30.0。

**文案与实测的差异（如实记录）**：脚本标题行打印"SP 32 → 40 → 32"，那是
`real_session.py` 的固定文案；`--profile pico30` 实际生效的是 **32 → 36 → 32**
（见 `card72_step_*.json` 的 `sp_sequence: [32, 36, 32]`）。以 JSON 与 CSV 为准。

产物：
- `card72_step_20261129_161353.csv`（354,560 B / 4603 行）
- `card72_step_20261129_161353.json`
- `real_session_report_20261129_161353.md` / `real_session_frames_*.jsonl` / `real_session_telemetry_*.csv`

## 3. 7b：`STEP_START` 输出阶跃（u = OUT）

`STEP_START` 的语义是**输出阶跃**：`app->step_base = app->out`，`amp` 加到 OUT 上，
期间 PID 状态冻结（`pid_app.c:203-217`）。这才是标准开环辨识考题。

参数：`amp=+6.0 %`、`hold_ms=8000`。**判定 PASS**。

| 项 | 实测 |
| --- | --- |
| 事件序列 | `RUNNING` → `DONE`（无 IDLE/ABORT 混入） |
| 保持时长 | `DONE.t_ms = 8000 ms`，设定 8000 ms，**偏差 0 ms**；PC 侧跨度 7943 ms |
| OUT | 66.64 → 72.67，阶跃 **+6.00**（精确等于 amp） |
| PV | 30.01 → 31.70，上升 1.69（仿真对象响应） |
| 样本 | 163 行 CSV |
| 收尾 | 发 `STEP_STOP`，OUT 无扰回闭环基线（`pid_track` 反算积分） |

产物：`pico_step_event_20261129_161927.csv` / `pico_step_event_20261129_161927.json`

## 4. 7c：发现缺陷 B-25（`STEP_EVENT` 时间戳口径违规）

首跑把 `phase=2` 误映射成"DONE=3"、按 `t_ms` 差值算时长，得出 `fw_dur = −440140 ms`。
逐条核对后确认**不是采集错，是固件与协议不符**：

| 事实 | 证据 |
| --- | --- |
| `PROTOCOL.md:142` 要求 `RUNNING` 回 `elapsed=0` | 规范原文 |
| `PROTOCOL.md:145` 要求第二字段是"从本次阶跃开始的 elapsed，**不是全局时间戳**" | 规范原文 |
| 固件 `pid_app.c:329` 发 `app->now_ms`（全局） | 实测 `RUNNING t_ms=512730` |
| 固件 `pid_app.c:176` 发 `elapsed`（相对，正确） | 实测 `DONE t_ms=8000` |
| 模拟器 `engine.py:467` 发 `0`（守规范） | 代码原文 |

**结论**：`DONE` 是对的，**违规的是 `RUNNING`**。模拟器是对的，PC 单测因走模拟器所以
从未暴露；`bringup_check.step7_step` 用 PC 侧收帧时间算 duration，也绕开了这个坑。

处置：按卡面"三层核心不擅改"的硬约束，**只登记不改**（`docs/BUGS.md` B-25，级别低）。
修复建议：`pid_app.c:329` 改传 `0u`，一行；改后需重编重烧并重跑本节复验。

## 5. 未做（如实）

| 项 | 状态 |
| --- | --- |
| 步骤 5 传感器 | 待外设：GPIO26/ADC0 已配未接传感器，`BOARD_SIM_PLANT` 是编译期宏 |
| 步骤 6 执行器 | 待外设：GPIO25/PWM 已配未接负载，未上示波器测 1 kHz / 占空比 |
| 步骤 8 掉电恢复 | 未执行（本轮不需人工断电；NVM 跨复位已于卡96 抽查 PASS） |
| IMC 真机闭环 | 未执行（会话 `--only 2`，第 3 段 SKIP） |
| PONG 三态 | 未执行（会话 `--only 2`，第 4 段 SKIP） |
| 真实对象闭环阶跃 | 无被控对象，做不了 |

## 6. 与 ESP32 路线的对照

| 维度 | ESP32 | Pico（本卡） |
| --- | --- | --- |
| SP 阶跃 CSV | 无 | **4603 行真机** |
| `STEP_START` 事件时序 | 仅模拟器 | **RUNNING→DONE，保持偏差 0 ms** |
| 真实对象 | 无（仿真） | 无（仿真） |
| 结论 | 第 7 步仍未测 | 第 7 步**开环 PASS**，物理闭环仍缺 |
