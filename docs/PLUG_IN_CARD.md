# 插板执行卡（一页）

> 卡94 · 真机离线准备。**模拟器口径 PASS ≠ 真机 PASS**；预演只验证脚本、协议和判定，物理量仍以插板实测为准。

## 插板前 60 秒

- 只接 3.3 V TTL：TX/RX 交叉、GND 共地；不要直连 RS232/5 V。
- 端口按 VID:PID 认板子（CH340 常见 `1A86:7523`），不按上次 COM 号。
- 先记当前 SP 与原 PID 增益；第 3 段会覆盖 PID，没记就不能自动回滚。
- 第 3/6/7 步会写 PID/SP、驱动执行器：人手远离、周围无杂物、驱动供电正常。

## 固定命令

```bash
# 真机：一次跑五段（约 50–60 分钟）
python tools/real_session.py --port COMx

# 无板预演：先起模拟器，再全流程短时跑
python tools/fake_mcu.py --port 19094
python tools/real_session.py --tcp 127.0.0.1:19094 --rehearsal \
  --out docs/telemetry/<日期>/rehearsal-19094
```

## 顺序与判定

预计：0 前置 5 min → 1 八步 20 min → 2 阶跃考卷 10 min → 3 IMC 10 min → 4 PONG 5 min；总计 **50–60 min**。八步里 1–4/7 自动，5/6/8 要人动手。

| 步 | 谁做 | 模拟器能预验 | 真机才验 | 失败先查三条 |
| --- | --- | --- | --- | --- |
| 0 前置 | 自动 | PONG、遥测、SP/PV/OUT 可读 | 真实端口、板号、固件版本 | 1) 端口/波特率选错：按 VID:PID 认 CH340，不按旧 COM 号；2) 无 PONG：固件没跑或复位异常；先看板子是否在启动；3) 有 PONG 无遥测：第 4 步节拍或上报路径未跑起来 |
| 1 UART 回环 | 手动 | TCP 无 TX-RX 短接，不能预演 | USB-TTL TX/RX 交叉 + GND 共地，手工短接回环 | 1) TX/RX 没交叉或 GND 没共地（只接两根信号线）；2) 端口选错：CH340 与板载 ST-Link 虚拟串口同名时最容易错；3) 固件没执行到 HAL_UART_Receive_IT（初始化前 HardFault/中断未使能） |
| 2 心跳 PONG | 自动 | PING→PONG、CRC、fw_ver/status 字节 | 真实固件版本与中断收发路径 | 1) CRC 范围错（应覆盖 LEN+TYPE+PAYLOAD，不含帧头帧尾）；2) 在中断里解析/打印，字节被吃掉或帧拼不起来；3) USART1 中断被更高频中断压住，ORE 溢出表现为能发不能收 |
| 3 参数下发 ACK | 自动 | PID_SET→ACK 回显与越界拒绝 | 真实应用层量程、限幅与回写 | 1) 收不到 ACK：send_frame 忙/超时，或主循环没跑到 pid_app_poll；2) ACK 数值差一点：上位机 float32→float64 往返后不能用相等比较；3) 越界值没被拒：界面与固件量程判据不一致，两边要一起改 |
| 4 遥测节拍 | 自动 | 20 Hz 帧序列、t_ms 单调、帧计数 | 真实调度抖动、ORE 与长任务阻塞 | 1) 帧率明显偏低：主循环有 >50 ms 阻塞（HAL_Delay/长 printf/Flash 擦写）；2) 帧率忽高忽低：PID_CTRL_PERIOD_MS 被改，或 SysTick/TIM6 时基配错；3) 偶发缺帧：HAL_UART_Transmit 20 ms 超时失败，低波特率/长帧下改 DMA |
| 5 反馈 PV | 手动 | 无传感器/ADC，不能预演物理 PV | 接传感器，捏热敏/挡光/移动被测量，PV 方向正确、噪声 <1% FS | 1) PV 差固定倍数/偏移：PV_SCALE/PV_OFFSET 还是 0..4095→0..100 占位；2) PV 恒定或满量程：ADC 通道与引脚不对应，或引脚没设 Analog；3) 读数偏低且不稳：采样时间太短、源阻抗高，采样保持电容充不满 |
| 6 输出 OUT | 手动 | 无 PWM/执行器，不能预演驱动侧 | 示波器/万用表测 PWM 1 kHz、50%±0.5%、3.3 V 与驱动侧 | 1) ACK 有但引脚没波形：只调 MX_TIM3_Init，没调 HAL_TIM_PWM_Start；2) 占空比反了：驱动低有效，bsp_write_output 需要取反；3) 波形有但不动作：驱动供电缺失、功率地/逻辑地未共地、栅极没到阈值 |
| 7 闭环阶跃 | 自动 | STEP 状态机、SP 叠加、指标计算与事件顺序 | 真实对象响应形态、超调/调节时间/稳态误差 | 1) SP 不动：amplitude 被限幅，或上位机与固件阶跃字段不一致；2) PV 不动但 OUT 在变：第 5 步传感器或第 6 步执行器没接通；3) 指标区空着：PV 噪声太大/采样点太少，先看第 4 步帧率 |
| 8 掉电重启 | 手动 | 模拟器状态在进程内存，不能断电 | 写 NVM→等 5 s→断电→上电→读回 SP；不拿内存冒充 Flash | 1) io.nvm_load/io.nvm_save 仍是 NULL，示例默认没挂 NVM；2) 存放地址落在程序区或被链接脚本占用，擦写把代码擦了；3) CRC/魔数不过被当空 Flash，静默回默认参数（参数看起来丢了） |

### 八步之后加跑三段（同一命令自动执行）

| 段 | 谁做 | 模拟器能预验 | 真机才验 | 失败先查三条 |
| --- | --- | --- | --- | --- |
| 2 阶跃考卷 | 自动 | SP 32→40→32、CSV 列名、时序与两次阶跃完整 | 真实对象阶跃响应；模拟器数字不能贴 §8.3 | 1) 阶跃不下发：STEP_START 字段/长度与固件协议不一致；2) CSV 空或列缺：链路断开、out 目录不可写或采集提前退出；3) 两次阶跃不完整：hold/tail 太短，先加 --hold 覆盖对象时间常数 |
| 3 IMC 验证 | 自动 | 辨识→IMC→下发→录制→OBSERVED 全链路 | 真实对象模型与响应；卡 68 口径最高只到 OBSERVED | 1) 辨识 not_identifiable：hold 没覆盖对象时间常数，回第 2 段加 --hold；2) 下发无 ACK：PID_SET 被拒/量程不符，先看 ERROR 帧；3) 响应无变化：SP 被限幅或对象未接通，先回第 5/6 步 |
| 4 PONG.status 三态 | 自动 | RESET/PING/STEP 的 PONG.status 字节序列 | 真实固件 RESET 后必须回 IDLE，不能拿 STEP_EVENT 冒充 | 1) RESET 后仍回 RUNNING：固件还是 B-01 之前版本，需重烧；2) 三态缺 STEPPING：STEP_START 未执行或事件在 1 s 内被漏采；3) PONG 完全不应答：链路/固件没跑，先回第 2 步 |

## 判定口径

- 真机五段：每段 PASS/OBSERVED/SKIP 分开记；**PASS+SKIP 不能合成整体 PASS**。
- 第 5/6/8 步、段 2/3/4 的物理部分为真机专属；TCP 预演只出 OBSERVED/SKIP。
- 任一段 FAIL 不带走整场；脚本继续下一段，另出 `real_session_defects_*.md`，人工登记 BUGS。
- 第 3 段 IMC 最高只到 OBSERVED；低置信模型默认不下发，必须人显式回答 `y`。
- 收尾会回写 SP；原 PID 只有插板前记了三个数才自动回滚。

## 失败时先看哪里

- 完整三层排查树见 `docs/bringup.md` §6；本卡每一步的“失败先查三条”已写进脚本，FAIL 时会打印并进报告。
- 第 1–4 步先保链路/心跳/ACK/节拍；第 5–8 步才谈传感器、执行器、闭环和 NVM。前一步不通，后一步的现象一定是假的。

