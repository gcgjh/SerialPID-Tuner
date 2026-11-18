# 真机会话整合执行包报告（卡72）

- 生成时间：2026-11-18 19:18:22
- 模式：**非真机（TCP 全流程预演，固定短时；仅验证脚本与判定）｜载体：Pico（TCP 干跑：CDC 端口/名义波特率未参与，只验口径）**
- 链路：`tcp://127.0.0.1:19098`
- 载体：Pico（TCP 干跑：CDC 端口/名义波特率未参与，只验口径）
- 波特率：`115200` **名义值**（USB CDC 没有真实波特率，上位机设什么都通，不要用它判断链路质量）
- 时间预算：30 分钟（2026-11-18 19:17:20 起）；因预算跳过段：无
- 操作人：离线预演
- 会话文件：`docs\telemetry\2026-11-18\pico-dryrun-19098\real_session_20261118_191717.json`
- 前置：{"pong": true, "fw_ver": 2, "fw_major": 0, "fw_minor": 2, "status": 1, "sp": 25.0, "pv": 19.3100643157959, "out": 21.20070457458496, "frames": 60, "t_wall": "2026-11-18 19:17:20"}
- 原 PID：**未记录**（第 3 段覆盖后无法自动回滚）
- 收尾回写：SP=已恢复；PID=未回滚

> **非真机链路**：以下全部只能判 OBSERVED/SKIP，不能当物理 PASS，不能把模拟器数字贴进 §8.3 的 PASS 行。

## 预演覆盖表（模拟器能验什么 / 插板还要做什么）

| 项 | 本次预演 | 模拟器能预验 | 真机专属 |
| --- | --- | --- | --- |
| 0 前置 | OBSERVED | PONG、遥测、SP/PV/OUT 可读 | 真实端口、板号、固件版本 |
| 1 UART 回环 | SKIP | TCP 无 TX-RX 短接，不能预演 | USB-TTL TX/RX 交叉 + GND 共地，手工短接回环 |
| 2 心跳 PONG | OBSERVED | PING→PONG、CRC、fw_ver/status 字节 | 真实固件版本与中断收发路径 |
| 3 参数下发 ACK | OBSERVED | PID_SET→ACK 回显与越界拒绝 | 真实应用层量程、限幅与回写 |
| 4 遥测节拍 | OBSERVED | 20 Hz 帧序列、t_ms 单调、帧计数 | 真实调度抖动、ORE 与长任务阻塞 |
| 5 反馈 PV | SKIP | 无传感器/ADC，不能预演物理 PV | 接传感器，捏热敏/挡光/移动被测量，PV 方向正确、噪声 <1% FS |
| 6 输出 OUT | SKIP | 无 PWM/执行器，不能预演驱动侧 | 示波器/万用表测 PWM 1 kHz、50%±0.5%、3.3 V 与驱动侧 |
| 7 闭环阶跃 | OBSERVED | STEP 状态机、SP 叠加、指标计算与事件顺序 | 真实对象响应形态、超调/调节时间/稳态误差 |
| 8 掉电重启 | SKIP | 模拟器状态在进程内存，不能断电 | 写 NVM→等 5 s→断电→上电→读回 SP；不拿内存冒充 Flash |
| 2 阶跃考卷 | OBSERVED | SP 32→40→32、CSV 列名、时序与两次阶跃完整 | 真实对象阶跃响应；模拟器数字不能贴 §8.3 |
| 3 IMC 验证 | OBSERVED | 辨识→IMC→下发→录制→OBSERVED 全链路 | 真实对象模型与响应；卡 68 口径最高只到 OBSERVED |
| 4 PONG.status 三态 | OBSERVED | RESET/PING/STEP 的 PONG.status 字节序列 | 真实固件 RESET 后必须回 IDLE，不能拿 STEP_EVENT 冒充 |

> 本表是卡94 的预演账本：模拟器口径 PASS/OBSERVED 只证明命令序列、协议字节和判定逻辑走通，**不等于真机物理 PASS**。

## 五张历史卡验收表（一次回填）

| 历史卡 | 验收项 | 判定 | 实测证据 | 人工确认人 / 时间 |
| --- | --- | --- | --- | --- |
| 卡34/48/59 | 八步 1–8（5/6/8 向导、7 阶跃） | OBSERVED | 1 UART 回环=SKIP；2 心跳 PONG=OBSERVED；3 参数下发 ACK=OBSERVED；4 遥测节拍=OBSERVED；5 反馈 PV=SKIP；6 输出 OUT=SKIP；7 闭环阶跃=OBSERVED；8 掉电重启=SKIP | 离线预演 / 2026-11-18 19:18 |
| 卡66 | 真机阶跃考卷 32→40→32 | OBSERVED | 220 行；`card72_step_20261118_191717.csv` | 离线预演 / 2026-11-18 19:18 |
| 卡68 | IMC 参数真机验证（OBSERVED） | OBSERVED | 259 行；模型 low_confidence | 离线预演 / 2026-11-18 19:18 |
| 卡69 / B-01 | PONG.status 三态 | OBSERVED | IDLE → RUNNING → STEPPING → RUNNING | 离线预演 / 2026-11-18 19:18 |
| aada70a | H750 USART1 修正回烧（可选） | SKIP | 低优先级可选；WCH-Link 不在位，本会话默认不做 | 无（未执行） |

## 第 1 段：八步明细

| 步 | 判定 | 实测证据 | 差异 / 下一步 |
| --- | --- | --- | --- |
| 1 UART 回环 | SKIP | 未传 --loopback（TX-RX 未短接） | 需要时把 TX-RX 短接后用 --only 1 重跑 |
| 2 心跳 PONG | OBSERVED | fw_ver=0x02（v0.2）status=1（RUNNING（运行）） | 非真机链路：协议通路成立，但不能当物理 PASS |
| 3 参数下发 ACK | OBSERVED | ACK 回显 kp=2 ki=0.5 kd=0.1 sp=30 result=0；越界值 被拒 | 非真机链路：协议通路成立，但不能当物理 PASS |
| 4 遥测节拍 | OBSERVED | 60 帧 / 3s；固件 t_ms 间隔均值 50.17ms 抖动 1.0ms；PC 侧收帧间隔 50.3ms 抖动 11.0ms | 非真机链路：协议通路成立，但不能当物理 PASS |
| 5 反馈 PV | SKIP | 无传感器/无可改变被测量，未执行 | 接传感器后用 --only 1 重跑（卡59 已确认当前无硬件） |
| 6 输出 OUT | SKIP | Pico 裸板无执行器/负载，按 --skip-peripherals 标「待外设」 | 接执行器后重跑 --only 1；不要用 GPIO 空转冒充 OUT 验证 |
| 7 闭环阶跃 | OBSERVED | 事件 [1, 2]；SP 30.00 → 峰值 50.00；RUNNING→DONE 5035ms（设定保持 5000ms）；PV 峰值 41.65 | 非真机链路：协议通路成立，但不能当物理 PASS |
| 8 掉电重启 | SKIP | TCP 离线模拟器不能断电，第 8 步不适用（模拟器状态在进程内存里，重启验证没有意义） | 接真机时用 --port COMx 重走 |

## 失败分支预案（脚本内置，每步先查三条）

| 步 | 先查 1 | 先查 2 | 先查 3 |
| --- | --- | --- | --- |
| 0 前置 | 端口/波特率选错：按 VID:PID 认 CH340，不按旧 COM 号 | 无 PONG：固件没跑或复位异常；先看板子是否在启动 | 有 PONG 无遥测：第 4 步节拍或上报路径未跑起来 |
| 1 UART 回环 | TX/RX 没交叉或 GND 没共地（只接两根信号线） | 端口选错：CH340 与板载 ST-Link 虚拟串口同名时最容易错 | 固件没执行到 HAL_UART_Receive_IT（初始化前 HardFault/中断未使能） |
| 2 心跳 PONG | CRC 范围错（应覆盖 LEN+TYPE+PAYLOAD，不含帧头帧尾） | 在中断里解析/打印，字节被吃掉或帧拼不起来 | USART1 中断被更高频中断压住，ORE 溢出表现为能发不能收 |
| 3 参数下发 ACK | 收不到 ACK：send_frame 忙/超时，或主循环没跑到 pid_app_poll | ACK 数值差一点：上位机 float32→float64 往返后不能用相等比较 | 越界值没被拒：界面与固件量程判据不一致，两边要一起改 |
| 4 遥测节拍 | 帧率明显偏低：主循环有 >50 ms 阻塞（HAL_Delay/长 printf/Flash 擦写） | 帧率忽高忽低：PID_CTRL_PERIOD_MS 被改，或 SysTick/TIM6 时基配错 | 偶发缺帧：HAL_UART_Transmit 20 ms 超时失败，低波特率/长帧下改 DMA |
| 5 反馈 PV | PV 差固定倍数/偏移：PV_SCALE/PV_OFFSET 还是 0..4095→0..100 占位 | PV 恒定或满量程：ADC 通道与引脚不对应，或引脚没设 Analog | 读数偏低且不稳：采样时间太短、源阻抗高，采样保持电容充不满 |
| 6 输出 OUT | ACK 有但引脚没波形：只调 MX_TIM3_Init，没调 HAL_TIM_PWM_Start | 占空比反了：驱动低有效，bsp_write_output 需要取反 | 波形有但不动作：驱动供电缺失、功率地/逻辑地未共地、栅极没到阈值 |
| 7 闭环阶跃 | SP 不动：amplitude 被限幅，或上位机与固件阶跃字段不一致 | PV 不动但 OUT 在变：第 5 步传感器或第 6 步执行器没接通 | 指标区空着：PV 噪声太大/采样点太少，先看第 4 步帧率 |
| 8 掉电重启 | io.nvm_load/io.nvm_save 仍是 NULL，示例默认没挂 NVM | 存放地址落在程序区或被链接脚本占用，擦写把代码擦了 | CRC/魔数不过被当空 Flash，静默回默认参数（参数看起来丢了） |
| 2 阶跃考卷 | 阶跃不下发：STEP_START 字段/长度与固件协议不一致 | CSV 空或列缺：链路断开、out 目录不可写或采集提前退出 | 两次阶跃不完整：hold/tail 太短，先加 --hold 覆盖对象时间常数 |
| 3 IMC 验证 | 辨识 not_identifiable：hold 没覆盖对象时间常数，回第 2 段加 --hold | 下发无 ACK：PID_SET 被拒/量程不符，先看 ERROR 帧 | 响应无变化：SP 被限幅或对象未接通，先回第 5/6 步 |
| 4 PONG.status 三态 | RESET 后仍回 RUNNING：固件还是 B-01 之前版本，需重烧 | 三态缺 STEPPING：STEP_START 未执行或事件在 1 s 内被漏采 | PONG 完全不应答：链路/固件没跑，先回第 2 步 |

## 第 2/3/4 段明细

### 2 阶跃考卷

- 判定：OBSERVED
- 数据：`docs\telemetry\2026-11-18\pico-dryrun-19098\card72_step_20261118_191717.csv`

### 3 IMC

- 判定：OBSERVED
- 数据：`docs\telemetry\2026-11-18\pico-dryrun-19098\card72_step_20261118_191717.csv`
- 辨识：`{"status": "not_identifiable", "kind": null, "params": null, "r2": 0.025912, "rmse": 1.650024, "n": 222, "dt_s": 0.05, "smooth": 5, "segment": {"source": "out_step", "rows": 222, "duration_s": 11.05, "t_step_s": 0.0, "delta_u": null, "delta_y": null, "closed_loop": false, "baseline_end_s": null, "response_end_s": null, "truncated": false, "transient_index": null, "notes": []}, "models_tried": [{"kind": "FOPDT", "gain": 0.031016, "tau1_s": 0.088, "tau2_s": 0.0, "delay_s": 0.2, "tau_eff_s": 0.25, "r2": 0.00175, "rmse": 1.67036, "aic": 233.79, "n": 222}, {"kind": "SOPDT", "gain": 65.207235, "tau1_s": 22.7328, "tau2_s": 181.8624, "delay_s": 3.3, "tau_eff_s": 209.3, "r2": 0.02591, "rmse": 1.65002, "aic": 230.35, "n": 222}], "notes": ["拟合前做了 5 拍滑动平均"], "reason": "拟合优度太低（R²=0.026 < 0.45），不硬给参数"}`
- IMC：`{"mode": "PID", "kp": 2.236326125643731, "ki": 0.01574877553270233, "kd": 0.0, "ti": 142.0, "td": 0.0, "lam": 284.0, "form": "simc", "source": "imc"}`
- 降级：True；辨识状态不可用，不给整定建议（status=not_identifiable）。请先补一次开环阶跃再重新辨识。
- 实测：`{"samples": 259, "sp_min": 25.0, "sp_max": 29.0, "pv_before": 18.3259, "pv_after": 19.7611, "pv_peak": 28.9231, "overshoot_pct": 0.0, "final": 19.7611, "delta": 1.4352}`

### 4 PONG

- 判定：OBSERVED
- 三态序列：`[{"name": "RESET", "status": 0, "raw": "0200"}, {"name": "PING-after-reset（首拍后）", "status": 1, "raw": ""}, {"name": "PING-after-step-start", "status": 2, "raw": ""}, {"name": "PING-after-step-stop", "status": 1, "raw": ""}]`
- 阶跃事件：`[[24374.452, 1]]`

## 收尾

- 原始帧：`real_session_frames_20261118_191717.jsonl`
- 遥测 CSV：`real_session_telemetry_20261118_191717.csv`
- 该报告可直接作为 `docs/bringup.md` §8.5 的会话记录；PASS 行才可贴进 §8.3，非真机/OBSERVED 不得贴成 PASS。
