# 卡 66 真机阶跃考卷 · 前置缺失登记（阻塞，未验收）

- 日期：2026-11-08
- 结论：**卡 66 尚未执行，不能给出真机阶跃 CSV，也不把任何模拟器数据冒充真机考卷。**
- 状态：阻塞（前置硬件/固件不成立），不是 PASS，也不是 FAIL。

## 1. 为什么现在做不了

### 1.1 COM5 上跑的不是本仓库固件

`tools/probe_serial_identity.py COM5` 实测（`docs/soak/card66-probe.log`）：

- 端口：`USB-SERIAL CH340`，`VID:PID=1A86:7523`，板子在线；
- 3 s 收到 318 B，内容是 `[00:00:02.500,000] <inf> blink_demo: tick 6` 一类日志；
- 判定：`TARGET_HINT unknown (no ESP-IDF log, no AA55 frame)`。

即：**板上跑的是 `blink_demo`，不是 SerialPID 的 `aa55` 遥测固件**，没有可采的 SP/PV/OUT 帧。

### 1.2 这块板正被另一路 Zephyr 构建使用

当时同机 `python.exe` 进程里有：

```
west build -b esp32s3_devkitc/esp32s3/procpu -d J:/Zephyr-deve/zephyr-build/test32 apps/blink_demo
```

说明 `blink_demo` 是另一条 Zephyr 任务链的产物，板子仍被那一路占用。未经用户明确同意，**不能直接烧掉别人的固件**；本卡也没有执行烧录。

### 1.3 即使烧回本仓库固件，默认 PV 仍是仿真对象

`mcu/esp32/main/board_esp32.c:42-44` 默认 `BOARD_SIM_PLANT=1`；`:116-117` 的仿真对象为
`K=0.45 / T=8 s`，PV 是 `s_sim_pv += (target - s_sim_pv) * (dt / tau)` 的模型输出，
OUT 只驱动 GPIO2 板载 LED。它能验证协议/采集/辨识链在设备遥测上跑通，但**不是物理对象**，
时间常数是 8 s 量级，不可能给出卡面要求的“τ 约百秒级（142 s 量级）”。

`BOARD_SIM_PLANT=0` 才读 GPIO34 / ADC1_CH6；但仓库文档已记录：

- `docs/bringup.md:634` 第 5 步（反馈 PV）“**未完成（当前固件不适用）**，真实 ADC 通道未接传感器测过”；
- `:635` 第 6 步（输出 OUT）“当前固件 OUT 只写 `g_sim_out`，没有 LEDC 波形”；
- `:636` 第 7 步（闭环阶跃）“未测”；
- `:643` “当前无硬件、无串口在线，做不了”；
- `:634-635` 的“无（未执行）”栏明确写着“**2026-11-08 用户确认无硬件**”。

因此“真实执行器 + 真实传感器”这一物理前提当前不具备；把仿真常数改成 142 s 再采一条曲线，
只是拿已知真值反向造数据，属于循环论证，**不做**。

### 1.4 库内没有现成的真机正样本

- `docs/telemetry/2026-11-07/Ki015_878s.csv`、`Ki015_19.6min_20000frames.csv`：SP 恒 32，0 次瞬态；
- 唯一带 SP 跳变的是 TCP 离线模拟器数据 `docs/soak/card55-bringup-report.md/bringup_telemetry_20261108_125301.csv`，非真机；
- 这与 `docs/IDENTIFICATION.md` §二·补.1 的“真机正样本缺失”登记一致。

## 2. 对卡 66 验收项的影响

| 验收项 | 现在能否判定 | 原因 |
| --- | --- | --- |
| 两次瞬态均检出、时刻/方向正确 | **不能** | 没有真机 SP 阶跃数据 |
| τ 百秒级、增益与 456 同量级 | **不能** | 板上是 `blink_demo`；本仓库默认对象 τ=8 s；真实 IO 未接 |
| 闭环局限标注 + 三方对照 | **不能** | 缺“真机”这一方；只有模拟器与 878 s 定性模型 |
| 原始 CSV 归档 | **不能** | 未采集；不生成空壳/伪造 CSV |
| 全量测试不回归 | 本段未改产品代码，未跑全量 | 见 §4 |

## 3. 已准备好的采集入口（等前置条件满足即可跑）

新增 `tools/card66_step_capture.py`，按卡面时序固定为：

```
SP0 基线（默认 60 s） → SP1 上阶跃（默认 300 s） → SP2 回阶跃（默认 300 s） → 尾基线（默认 60 s）
```

- 真机：`python tools/card66_step_capture.py --port COM5 --sp0 32 --sp1 40 --sp2 32 --baseline 60 --hold 600 --tail 60`
  （`--hold 600` 对应 τ≈142 s 的 4 个时间常数；若只按卡面 10 分钟，可先用 `--hold 300`，但响应可能截断）
- 输出：`docs/ident/card66_step_<时间>.csv`（`pc_time_s,t_ms,SP,PV,OUT,err`）+ 同名 JSON（SP 下发时刻/端口/行数）。
- 起始阶段会先下发 SP0，**丢弃“从旧 SP 拉到 SP0”的过渡**再采基线，避免把归一化误检成第三次阶跃。

离线自测（**非真机，不能算 66 验收**）：用 `tools/fake_mcu.py` 的 TCP 模拟器跑短时序
`--baseline 3 --hold 8 --tail 3`，采集 451 行；`tools/ident_demo.py` 检出 **2 次瞬态**，
方向为上/下、时刻与 SP 下发一致。该自测只证明采集脚本和 CSV 列名能被辨识链接住。

## 4. 恢复条件（按顺序）

1. 用户确认板子可归本卡使用（不再被 Zephyr 任务占用）；
2. 选一条路：
   - **真实 IO**：执行器接 GPIO2、传感器接 GPIO34，固件改 `BOARD_SIM_PLANT=0` 后烧录；
     烧录需用户按住 BOOT + 点 RST（本板 CH340 自动下载电路不工作）；
   - **设备级仿真**：烧回默认 `BOARD_SIM_PLANT=1` 固件，只验“设备遥测上的检测/辨识链”，
     报告必须标注“板载仿真对象，非物理对象”，且不声称满足 τ 百秒验收；
3. 跑 §3 采集，再跑
   `python tools/ident_demo.py <csv> --baseline-s 60 --max-response-s 900`；
4. 把结果写进 `docs/ident/card66-real-step.md`，补三方对照表；失败原因入 BUGS 或顺延说明。

在此之前，卡 66 保持**未完成/阻塞**，不写“已验收”。
