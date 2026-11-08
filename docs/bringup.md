# 上板就绪手册：从烧写到"看到曲线"

> **状态声明：本文主体是验证方案，不是验证结果。**
> ESP32 真机首联第 1–4 步与第 8 步（NVS）已 PASS（§9.5），是当前主路线；
> 第 5–6 步在当前固件（`BOARD_SIM_PLANT=1`）不适用，第 7 步未测。H750 已做过一次 SWD 烧录和串口遥测检查，
> 但八步没有完整跑通，且修正后的固件尚未回烧（见 §0 与 §8.1）。
> 按本文跑通之后，请把实测数据回填到第 8 节的表里，再改口径。
> 在此之前，任何"已验证"的说法都要带上前提。

- 适用：`mcu/Src/main_example.c`、`mcu/Src/pid_nvm_stm32_example.c`
- 相关：[接线与网表](wiring.md)、[协议基准](PROTOCOL.md)、[开发指南](development.md)

---

## 0. 目标板盘点（先确认对面是谁，再发 PING）

> 2026-11-07 实测记录。**结论只代表当时插在机器上的设备，换线/换板必须重盘。**

### 0.1 盘点表

| 板子 | 主芯片 | USB 转串口/调试器 | VID:PID | 串口号 | 当前固件 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| H750 板 | STM32H750VBT6（Cortex-M7 r1p1） | WCH-Link 复合设备（CDC + CMSIS-DAP） | `1A86:8011` | `COM3`（历史） | 本仓库 SIM 固件，17.4 KB，已用 pyOCD 烧录；USART1 修正版未回烧 | **挂起**：探针当前未枚举，按卡 50 决策 MCU 端测试暂停 |
| ESP32 板 | ESP32 系列（具体型号待看丝印） | CH340G | `1A86:7523` | `COM5`（历史） | 本仓库 ESP-IDF 固件（`mcu/esp32/`），首联 1–4 + 第 8 步 NVS PASS | **主真机路线**：PING/PONG、参数 ACK、50 ms 遥测、NVS 均有实测；闭环 16+ 分钟 1/1600 |

### 0.2 判定证据（不是猜的）

- `COM5` 刷本仓库固件**之前**，原始字节解码出 `I (533) esp_image: segment 3: pa...`，这是 ESP-IDF 二级 bootloader 的镜像加载日志；STM32 固件不会打印这个字符串。
- 刷入 `mcu/esp32/` 固件后，`docs/esp32_report_20261107_210212.md` 记录：PONG `aa550202020160fc77777777`、PID_SET→ACK 四参一致、遥测 301 帧/15 s（固件 `t_ms` 间隔 50.00 ms）、NVS 写 42.50 后复位读回 42.50。**这条链路已证明对面是 ESP32 且认识本协议。**
- 刷固件前的全波特率扫描（9600–921600）收不到任何 `AA55` 帧，发 PING 后 `frames 0`；这正好说明“ESP-IDF 出厂固件不响应本协议”，不能反过来判 H750 的 RX 坏了。
- `COM3` 的 PnP 描述为 `WCH-Link`，MI_00 是 `USB 串行设备 (COM3)` / `WCH CMSIS-DAP`；OpenOCD 读到 `SWD DPIDR 0x6ba02477`、`Cortex-M7 r1p1`，证明 SWD 侧确实是 H750。
- 两个设备不是同一块板：`1A86:8011`（WCH-Link）与 `1A86:7523`（CH340G）是两个独立 USB 设备。

### 0.3 路线决定（2026-11-08 按实测收敛）

**主路线：ESP32（`mcu/esp32/`）。** 理由：

1. 这块 CH340G 板已经跑起本仓库固件，首联第 1–4 步 + 第 8 步 NVS 有实测（PONG / ACK / 50 ms 遥测 / NVS），闭环 16+ 分钟稳态误差约 1/1600；这是目前唯一真正可用的真机。
2. ESP32 开发板自带 USB 转串口，烧录只需 `esptool`，不依赖 WCH-Link 这类调试器；换机器/换线后复现成本最低。
3. H750 的 WCH-Link 当前不在设备列表，且卡 50 已按用户决策暂停 MCU 端测试；修好的 USART1 初始化还没机会回烧验证。

**备用路线：H750（`mcu/h7_board/`）。** 保留工程与全部取证，不废弃：

- SWD 链路曾实测可达（DPIDR `0x6ba02477`、Cortex-M7、17.4 KB 烧录）；
- 已修两处 USART1 初始化缺陷，SIM 重编 16948 B / 0 警告；
- 恢复条件：插回 WCH-Link（`1A86:8011`），回烧修正版后重跑 §3 第 1–3 步。恢复前 B-10 / P-05 仍标“挂起”，不写成已验证。

> 两块板是两条独立路线，不要把 ESP32 的固件烧到 H750，也不要把 H750 的 HAL 工程改造成 ESP32 工程。


### 0.4 排查纪律

- 发 PING 前先确认端口身份：用 `tools/probe_serial_identity.py` 抓原始字节，看到 `esp_image`/ESP-ROM 就说明插错板，立即停手。
- 打开串口时显式设置并记录 `DTR/RTS` 电平；ESP32 下载电路会用这两根线控制 EN/IO0，默认电平可能让芯片复位或进下载模式。
- 文档和脚本用 `VID:PID` 定位设备，不写死 `COM3`/`COM5`。

---

## 1. 先搞清楚：板子里跑的是哪一种 IO 模式

`main_example.c` 用一个编译宏把"没有硬件的联调"和"真接了硬件的运行"分开，
这个宏是 `PID_DEMO_SIMULATED_PLANT`：

| 模式 | 宏值 | OUT 去哪 | PV 从哪来 | 用来做什么 |
| --- | --- | --- | --- | --- |
| 仿真 | `1`（默认） | 只写内存变量 `g_sim_out` | 一阶惯性模型（K=0.45，T=8s） | 没有传感器/执行器时，联调上位机、跑通协议、看曲线形状 |
| 真实 IO | `0` | TIM3_CH1 PWM（CCR 0..1000） | ADC1 单次转换 → 线性标定 | 接真实被控对象 |

**怎么确认手上这块板烧的是哪一种**（烧完就能判，不用拆固件）：

1. 断开执行器，给一个 20% 的固定输出，观察遥测 PV：
   - 按 8 s 时间常数平滑爬向 9（0.45×20），且**没有噪声** → 还是仿真模式；
   - 跟着传感器噪声小幅跳动，或干脆不动 → 真实 IO 模式。
2. 用万用表测 PWM 引脚：仿真模式恒为低（没有启动 PWM），真实模式有 1 kHz 方波。
3. 都不确定时，看编译命令里有没有 `-DPID_DEMO_SIMULATED_PLANT=0`——这是唯一真相。

> 为什么非要写这一节：接上真实传感器却忘了把宏改成 0，现象是"曲线漂亮得不像话"，
> 用户会以为自己调出了一组完美参数，实际上调的是数学模型。这是本示例最容易踩的坑。

---

## 2. CubeMX 配置对照

`main_example.c` 里每个外设调用都标了它对应 CubeMX 的哪一项。这里给完整的配置表，
照着一张表配完，示例应该能直接编过。

### 2.1 时钟树

PWM 频率依赖定时器的内核时钟，三族的 APB 分频不同，同一个 ARR/PSC 得到的频率不一样。
下表按"常见开发板配置"给出 1 kHz 需要的 PSC：

| 项 | F103C8（F1，72 MHz） | F407（F4，168 MHz） | H743（H7，480 MHz）※ |
| --- | --- | --- | --- |
| 时钟源 | HSE 8 MHz 晶振 | HSE 8 MHz 晶振 | HSE 25 MHz + PLL3 |
| SYSCLK | 72 MHz（PLL ×9） | 168 MHz（PLLM=8/N=336/P=2） | 480 MHz |
| APB1 分频 | /2 → 36 MHz（上限） | /4 → 42 MHz（上限） | /4 → 120 MHz（上限） |
| TIM3 内核时钟 | 36×2 = **72 MHz** | 42×2 = **84 MHz** | 120×2 = **240 MHz** |
| 1 kHz 所需 PSC | **71** | **83** | **239** |
| ADC 时钟 | PCLK2/6 = 12 MHz（≤14 MHz 上限） | PCLK2/4 = 21 MHz（≤36 MHz 上限） | 按 H7 时钟树单独配 |

※ H7 一行是按 H743 480 MHz 典型配置**推算**的，本机没有 H7 的 Cube 包，未对真实头文件核对、未上板。

配置位置：`Clock Configuration` 页。改完看右侧 "APB1 Timer clocks" 那一行的数值，
和上表对不上就说明分频选错了。

### 2.2 引脚复用

| 外设 | CubeMX 位置 | 典型引脚 | 备注 |
| --- | --- | --- | --- |
| USART1_TX | Connectivity > USART1 | PA9（F1/F4 默认） | 复用推挽，50 MHz 以上速度档 |
| USART1_RX | 同上 | PA10 | 浮空输入或上拉输入 |
| TIM3_CH1 | Timers > TIM3 > Channel1 | PA6（默认）/ PB4（部分型号重映射） | 复用推挽，**不要**配成普通 GPIO 输出 |
| ADC1_IN0 | Analog > ADC1 > IN0 | PA0 | **模拟模式**，不要上拉/下拉 |

要点：

- PA0 这类模拟输入脚在 CubeMX 里必须选 "Analog"，配成 GPIO 会带上拉或数字输入缓冲，
  读数会漂。
- F1 的 ADC 通道与引脚是固定的（IN0..IN9 → PA0..PA7 / PB0 / PB1），F4 可重映射的更多，
  以 CubeMX 的引脚图为准。
- 重映射过的 TIM3_CH1（PB4）在 F103 上默认是 JTAG 的 NJTRST，需要关 JTAG 或改用 SWD 才能当 GPIO 用。

### 2.3 NVIC 与优先级分组

| 中断 | CubeMX 位置 | 抢占优先级 | 为什么是这个值 |
| --- | --- | --- | --- |
| USART1 global | NVIC > USART1 global interrupt | **3** | 1 字节一中断，不能被控制节拍长时间压住，否则 ORE |
| TIM6（仅 `PID_EXAMPLE_USE_TIM6=1`） | NVIC > TIM6 DAC underrun | 2 | 时基优先于串口，1 ms 节拍不能丢 |
| DMA1/DMA2 通道（仅 DMA 接收方案） | NVIC > 对应 DMA 通道 | 4 | 只做搬运，低于串口本身 |
| SysTick | 由 HAL 固定 | 15 | 最低，不参与抢占 |

- **优先级分组统一用 4 位抢占 + 0 位子优先级**（`HAL_Init()` 里就是
  `NVIC_PRIORITYGROUP_4`）。CubeMX 的 "NVIC priority group" 不要改成别的，混用分组会让
  "抢占优先级" 的数值含义整体错位。
- 数值越小优先级越高。主循环里的控制与解析全部在 thread 模式，中断里只做入环。

### 2.4 DMA 接收（可选，只在改用 DMA+IDLE 方案时需要）

| 项 | F1 | F4 | H7 |
| --- | --- | --- | --- |
| USART1_RX 请求 | DMA1 Channel5 | DMA2 Stream2 / Stream5（Channel4） | 见 H7 的 DMAMUX 请求表 |
| 模式 | Normal（回调里重挂） | Normal | Normal |
| 半传输中断 | 关闭 | 关闭 | 关闭 |

> DMA 请求映射以参考手册的 "DMA request mapping" 表为准，上表是常见接法。
> 用 `HAL_UARTEx_ReceiveToIdle_DMA` 时必须每次回调重挂，否则只收到第一批数据——
> 这是"偶发丢包"最常见的来源，代码注释里有完整片段。

### 2.5 ADC 关键参数

| 参数 | 建议值 | 理由 |
| --- | --- | --- |
| Resolution | 12 bits | 与 `PID_EXAMPLE_ADC_FULL_SCALE=4095` 对应 |
| Scan Conversion | Disable | 单通道，不需要扫描 |
| Continuous Conversion | **Disable** | 示例用"每周期单次转换 + 轮询"，返回状态可判健康 |
| External Trigger | Software start | 由 `HAL_ADC_Start` 触发 |
| Data Alignment | Right | 原始值直接可用 |
| Sampling Time | 源阻抗 <10 kΩ：55.5 cycles；更高：239.5 cycles（F1）/ 144 cycles（F4） | 采样保持电容充电不足 → 读数偏低且随通道漂 |

转换时间估算：`T = (采样周期数 + 12.5) / ADC 时钟`。
F1 @12 MHz、239.5 cycles → 252/12 MHz ≈ **21 µs**；F4 @21 MHz、144 cycles → 156/21 MHz ≈ **7.4 µs**。
10 ms 控制周期下这点开销可以忽略。

**ADC 校准**：CubeMX 勾选 "Enable ADC calibration" 时会在 `MX_ADC1_Init()` 内部调用
`HAL_ADCEx_Calibration_Start`。示例代码**不自己调**，因为 F1 与 F4 的这个函数签名不同
（F4 多一个 `ADC_SINGLE_ENDED` 参数），写进跨族示例反而会制造新的编译错误。
若你的工程没勾校准，上电后第一次读数会偏几十个 LSB，记得在 init 里补一次。

---

## 3. 八步上板自测

顺序不能跳：前一步不通，后一步的现象一定是假的。每步都给了"失败时最可能的三个原因"。

> **2026-11-07 首联进度**：H750 实物已烧录并做过 SWD 检查，但八步**尚未完整执行**；证据见 §8.1。
> 自动核对脚本已就绪：`python tools/bringup_check.py --port COMx`，逐帧留痕 + 遥测 CSV + 报告，
> 用法与判定口径见 §8.2。`COMx` 按 §0 的 VID:PID 选，不要写死。
>
> **ESP32 路线**：`mcu/esp32/` 已移植完成并在真实板子上实测（第 1–4 步 + NVS 跨复位），
> 与 H750 并列、互不替代；证据与边界见 §9。ESP32 用另一个入口
> `python tools/esp32_bringup.py --port COM5`，不要拿它去判 H750。

**按目标板的适用范围**：

| 目标板 | 第 1–2 步 | 第 3–4 步 | 第 5–6 步 | 第 7 步 | 第 8 步 |
| --- | --- | --- | --- | --- | --- |
| H750 + SIM 固件 | 适用 | 适用 | **不适用**（PV/OUT 是数学模型，不接传感器/执行器） | **不适用**（闭环是仿真对象） | **不适用**（H750 内部 Flash 单扇区，本工程未挂 NVM） |
| H750 + REAL_IO 固件 | 适用 | 适用 | 适用（需接传感器/执行器） | 适用 | **不适用**（同上，NVM 三回调仍为 NULL） |
| ESP32 板（`mcu/esp32`，SIM 对象） | 实测 PASS（§9.5） | 实测 PASS（§9.5） | **不适用**（默认 `BOARD_SIM_PLANT=1`，PV/OUT 是仿真；改 0 走 LEDC+ADC1_CH6） | 未测（§9.6） | 适用，实测 PASS（NVS 跨复位，§9.5） |

> H750 的 NVM 硬约束见 §4.1：内部 Flash 只有 128 KB 单扇区，擦除会连代码一起擦，必须外挂 QSPI/W25Q 才能做第 8 步。


### 第 1 步 · UART 收发通路（不接传感器、不接执行器）

- **操作**：只接 USB-TTL（TX↔RX 交叉、GND 共地），上位机选对端口、115200 8N1，点"连接"。
- **预期**：状态栏显示已连接；能收到遥测帧；用串口工具手动发一帧 PING 能看到 PONG。
- **失败先查这三条**：
  1. TX/RX 没交叉，或 GND 没接（只接两根信号线是乱码/无数据的头号原因）；
  2. 端口选错（CH340 与板载 ST-Link 虚拟串口同时存在时最容易选错）；
  3. 固件里 `HAL_UART_Receive_IT` 没执行到（`PID_Example_Init` 之前就 HardFault，或中断没使能）。

### 第 2 步 · 心跳：PONG 能回来

- **操作**：用串口工具发黄金向量 PING 帧（10 字节）：
  `AA 55 00 01 C0 70 77 77 77 77`
- **预期**：立刻收到 PONG，载荷两字节 `fw_ver=0x02`（v0.2，见第 5 节与 `mcu/Inc/pid_app.h`
  的 `PID_FW_VERSION=2`）、`status=1`。
  > 2026-11-07 核对修正：本节原写 `fw_ver=0x01`，与固件常量不符（手册错误，已改）。
- **注意**：当前 PC 上位机**不发** PING（协议里定义了、固件实现了 PONG，但 PC 侧没有发送点，
  属通信可靠性那一轮的缺口）。所以这一步必须用串口工具或脚本手动发，不要指望点"连接"就能看到。
- **失败先查这三条**：
  1. CRC 范围写错（应为 `LEN+TYPE+PAYLOAD`，不含帧头帧尾）→ 固件 CRC 不过直接丢帧；
  2. 在中断里做了解析或打印（违反"中断只入环"的约定）→ 丢字节，帧拼不起来；
  3. USART1 中断被更高频中断长期压住 → ORE 溢出，表现为"能发不能收"。

### 第 3 步 · 参数下发：ACK 回显一致

- **操作**：发 PID_SET（Kp=2.0，Ki=0.5，Kd=0.1，SP=30.0），黄金向量：
  `AA 55 10 10 00 00 00 40 00 00 00 3F CD CC CC 3D 00 00 F0 41 AA 29 77 77 77 77`
- **预期**：收到 PID_ACK，四个 float 与下发值逐位一致，`result=0`。
  再发一个越界值（Kp=1e9），预期 `result=1` 且收到 ERROR 帧。
- **失败先查这三条**：
  1. 一直收不到 ACK：`send_frame` 返回 false（发送忙/超时），或主循环被长任务拖住没跑到 `pid_app_poll`；
  2. ACK 数值与下发值差一点：上位机做了 float32→float64 的往返转换，比较时要用近似而不是相等；
  3. 越界值没被拒：界面/固件的量程判据不一致，改完记得两边一起改。

### 第 4 步 · 遥测节拍：稳定 20 Hz

- **操作**：连上后不操作，观察 10 秒；用上位机的帧计数或示波器测帧间隔。
- **预期**：50 ms 一帧（20 Hz），10 秒约 200 帧；`t_ms` 单调递增，1 秒误差 <5%；
  帧间隔抖动主要来自主循环调度，应在 ±2 ms 内。
- **失败先查这三条**：
  1. 帧率明显偏低：主循环里有 >50 ms 的阻塞任务（`HAL_Delay`、长 `printf`、Flash 擦写）；
  2. 帧率忽高忽低：控制周期宏 `PID_CTRL_PERIOD_MS` 被改过，或时基源（SysTick / TIM6）配错；
  3. 偶发缺帧：`HAL_UART_Transmit` 20 ms 超时在低波特率/长帧下失败，改用 DMA 发送。

### 第 5 步 · 反馈通路：PV 跟随实际

- **操作**：`PID_DEMO_SIMULATED_PLANT=0` 重新编译烧录；接上传感器，用手改变被测量
  （捏热敏、挡光、移动位置），观察 PV。
- **预期**：PV 跟着动作走，方向正确、量程覆盖工作区间；静止时噪声幅度小于满量程 1%；
  超量程或断线时 PV 停止更新（返回 NaN，应用层保持上次输出）而不是跳到 0。
- **失败先查这三条**：
  1. PV 与真实值差一个固定倍数/偏移：`PID_EXAMPLE_PV_SCALE` / `PID_EXAMPLE_PV_OFFSET`
     还是占位标定（默认把 0..4095 直接映射成 0..100），必须换成你的传感器标定；
  2. PV 恒定或恒定满量程：ADC 通道号与引脚不对应（IN0 配到了 PA1 之类），或引脚没选 Analog 模式；
  3. 读数偏低且不稳：采样时间太短，源阻抗高，采样保持电容充不满。

### 第 6 步 · 输出通路：OUT 真的驱动了执行器

- **操作**：给固定 50% 输出（通过 PID_SET 把 SP 设到当前 PV 附近，或直接下发阶跃），
  示波器/万用表测 PWM 引脚与驱动侧。
- **预期**：PWM 引脚 1 kHz 方波、占空比 50%±0.5%、高电平 3.3 V；
  驱动侧电压/电流符合执行器规格；0% 时完全关断，100% 时完全导通。
- **失败先查这三条**：
  1. 参数下发有 ACK 但引脚没波形：只调了 `MX_TIM3_Init`、没调 `HAL_TIM_PWM_Start`
     （示例里这句在真实 IO 分支，最容易在改代码时被删掉）；
  2. 占空比反了（0% 给满、100% 给零）：驱动低有效，需要在 `bsp_write_output` 里取反；
  3. 波形有但驱动不动作：驱动供电缺失、功率地与逻辑地未共地、或 MOS 栅极没驱动到阈值。

### 第 7 步 · 闭环阶跃：响应形态可解释

- **操作**：发 STEP_START（amplitude=20，hold_ms=5000），观察曲线、STEP_EVENT 与指标区。
- **预期**：SP 阶跃 +20；PV 有可见上升并趋于稳定；STEP_EVENT 依次 phase 0→1→2；
  指标区给出超调量、调节时间、稳态误差；参数不合理时曲线会振荡（这是正常现象，不是 bug）。
- **失败先查这三条**：
  1. SP 不动：`amplitude` 被限幅，或上位机版本与固件协议的阶跃字段不一致；
  2. PV 不动但 OUT 在变：还在第 5 步的传感器问题，或执行器没接；
  3. 指标区空着：PV 噪声太大或采样点太少，调节时间算不出来（先看第 4 步的帧率）。

### 第 8 步 · 掉电重启：参数还在

- **操作**：按第 4 节完整做一遍（写入 → 等 5 秒 → 断电 → 上电 → 读回）。
- **预期**：重启后不重新下发参数，遥测里的 SP 就是断电前保存的值；没有 ERROR 帧。
- **失败先查这三条**：
  1. `io.nvm_load` / `io.nvm_save` 还是 `NULL`（示例默认不挂，必须手动挂上）；
  2. 存放地址落在程序区或被链接脚本占用，擦写时把代码擦了（表现为重启直接不启动）；
  3. CRC/魔数校验不过，被当成"空 Flash"，静默回默认参数（不报错，但参数"丢了"）。

---

## 4. NVM 掉电保存的验证方案

目标不是"代码看起来对"，而是**能拿出证据说明参数真的写进了 Flash 并在掉电后读回来了**。

### 4.1 前提

- `PID_Example_Init` 里挂上两个实现：
  ```c
  io.nvm_load = pid_nvm_load_impl;
  io.nvm_save = pid_nvm_save_impl;
  ```
- 确认存放地址没被程序占用：看链接脚本与 `.map` 文件，`PID_NVM_ADDR` 所在页/扇区
  必须整块留空（F103C8 默认 `0x0801FC00`，F407 默认 `0x080E0000`，H743 默认 `0x081E0000`）。
- 记下 `PID_NVM_ADDR` 的实际值——后面所有验证都以它为准。

### 4.2 写入侧：怎么触发、怎么确认写进去了

1. 连上位机，改一个可辨识的参数：把 **SP 设成 50.0**（默认是 28，两者容易区分）。
2. 停手，**等满 5 秒**（`PID_NVM_SAVE_DELAY_MS`，应用层防抖，不是写完立刻落盘）。
3. 观察：这 5 秒内不应出现 ERROR 帧（出现 `0x04` 说明擦写失败）。

**直接确认（有调试器时最可靠）**：

| 检查 | 方法 | 预期 |
| --- | --- | --- |
| 魔数 | ST-Link/OpenOCD 读 `PID_NVM_ADDR` 起 4 字节 | `0x50494431`（ASCII "PID1"） |
| 参数 | 读第 4..19 字节（4 个 float） | `kp/ki/kd/sp`，其中 SP 应为 50.0 |
| 模式 | 读第 20..23 字节（u32） | 与界面上选的 `pid_mode_t` 一致 |
| CRC | 读第 24..25 字节，与"第 0..23 字节"算出的 CRC16-Modbus 比对 | 一致；第 26..27 为保留字节 |

### 4.3 读回侧：掉电后怎么验证

**直接法**：断电（拔 USB 或断 3.3 V），等 2 秒，重新上电。用调试器读同一地址——内容应保持不变。

**间接法（没有调试器时，用遥测证明）**：

1. 保存 SP=50 后断电；
2. 上电，连上位机，**不要下发任何参数**；
3. 看遥测帧里的 `SP` 字段：等于 50 → `nvm_load` 生效；等于 28 → 没读回来。

间接法比直接法弱一点：它证明"读回了某个值"，不证明 CRC 真的被校验过。
所以还要做 4.4 的负向验证。

### 4.4 负向验证：坏数据必须被拒绝

1. 用调试器把 Flash 里 `crc` 字段改成任意错误值（或把 `magic` 改掉）；
2. 断电重启；
3. 预期：**不报 ERROR、不带着坏参数跑**，SP 回到默认 28。

这一条比正向验证更重要：正向只证明"能存"，负向才证明"存坏了不会跑飞"。

### 4.5 常见失败

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 每次重启都回默认参数 | `nvm_load` 未挂 / 地址读了别处 | 挂上回调、核对 `PID_NVM_ADDR` |
| 保存后立刻重启就丢 | 没等满 5 s 防抖 | 等满再断电 |
| 重启后板子不启动 | 擦写区域与程序区重叠 | 改地址 + 改链接脚本，把该页/扇区排除 |
| 偶发 `ERROR 0x04` | Flash 擦写期间被中断打断（读-改-写序列被高优先级中断插入） | 擦写临界区里关中断或提高优先级；不要在中断里触发保存 |
| H7 上写不进去 | flashword 32 字节对齐要求未满足 | 确认地址 `& 0x1F == 0`，结构不超过 32 字节 |

---

## 5. 固件版本号规则（与仓库 tag 的对应）

`PONG.fw_ver` 是一个 u8，**高 4 位主版本、低 4 位次版本**，补丁号不进这个字段：

```
fw_ver = ((major & 0x0F) << 4) | (minor & 0x0F)
```

| 仓库 tag | `fw_ver` | 说明 |
| --- | --- | --- |
| `v0.1.0` | `0x01` | 上一版 |
| `v0.2.0` | `0x02` | 当前基线（固件 `PID_FW_VERSION=2`） |
| `v1.0.0` | `0x10` | 协议冻结、对外可用 |
| `v1.2.3` | `0x12` | 补丁号 3 不进 `fw_ver`，只在 CHANGELOG/关于对话框体现 |

规则：

- 主版本变化 = 协议**不兼容**变化（帧布局、字段顺序、CRC 范围）；次版本 = 向后兼容的新增。
- 次版本最多到 15、主版本最多到 15。**超过就要改协议字段**（u8 → u16），不能悄悄溢出。
- 固件侧唯一真相是 `mcu/Inc/pid_app.h` 的 `PID_FW_VERSION`；发布时它必须与 tag、CHANGELOG
  最高版本三处一致（同步义务见 [PROTOCOL.md](PROTOCOL.md) §6.3；发布清单
  `docs/RELEASE_CHECKLIST.md` §1 管的是 PC 侧四处口径，固件这一项要一并核对）。
- PC 侧按 4+4 解出主次版本，主版本不一致时弹告警但不阻断连接——这是"能连上但可能对不上"的
  设计取舍，不要改成直接拒绝。

完整编码定义见 [PROTOCOL.md](PROTOCOL.md) §6。

---

## 6. 故障排查树

六类问题，每类三层：**先查**（30 秒内能做完的物理检查）→ **再查**（配置与固件状态）
→ **最后查**（代码与协议）。按顺序走，不要跳层。

### 6.1 完全无数据

| 层 | 查什么 | 判据 |
| --- | --- | --- |
| 先查 | 供电、GND、TX/RX 是否交叉、转换器指示灯 | 转换器 TX 灯在闪 → 链路有动作 |
| 再查 | 端口号、波特率、固件是否使能 USART1 中断 | 换端口/换线能通 → 线或端口问题 |
| 最后查 | `HAL_UART_Receive_IT` 是否真的执行、有没有 HardFault | 断点停在 init 之后 → 中断已挂 |

### 6.2 数据乱码

| 层 | 查什么 | 判据 |
| --- | --- | --- |
| 先查 | 波特率是否两边一致、是否直连了 RS232/5 V 器件 | 换 3.3 V 转换器后正常 → 电平问题 |
| 再查 | 时钟源（HSI 还是 HSE）、是否高温/长时间运行后才乱 | 换外部晶振后消失 → 时钟偏差 |
| 最后查 | 帧内字节序、CRC 范围、`LEN` 上限 250 是否被越过 | 偶发乱码但 CRC 偶尔能过 → 协议实现问题 |

### 6.3 参数下发不生效

| 层 | 查什么 | 判据 |
| --- | --- | --- |
| 先查 | 有没有收到 ACK、`result` 是 0 还是 1 | `result=1` → 被越界拒绝，不是没生效 |
| 再查 | 参数是否被 NVM 覆盖（重启回旧值） | 重启后回旧值 → NVM 问题，见第 4 节 |
| 最后查 | 下发值是否被应用层限幅、`dt`/模式是否匹配 | 直接改代码里的默认值能生效 → 分发路径问题 |

### 6.4 复位后丢参数

| 层 | 查什么 | 判据 |
| --- | --- | --- |
| 先查 | 是否等满 5 s 防抖再断电 | 等满后不丢 → 时序问题 |
| 再查 | `nvm_load/save` 是否挂上、地址是否被程序占用 | 调试器读到魔数 → 写入侧正常，读回侧问题 |
| 最后查 | CRC 计算范围、结构体对齐/`reserved` 填充 | CRC 对不上 → 结构布局变了 |

### 6.5 曲线抖动大

| 层 | 查什么 | 判据 |
| --- | --- | --- |
| 先查 | 传感器供电与地线、探头是否靠近功率回路 | 断开执行器后噪声消失 → 干扰耦合 |
| 再查 | ADC 采样时间、遥测帧率是否稳定 | 帧率不稳 → 主循环阻塞（先修节拍） |
| 最后查 | 微分项是否用了 `d_on_pv`、微分低通 `d_lpf_tau` 是否太小 | 关掉 D 后平稳 → 微分放大噪声 |

### 6.6 阶跃无响应

| 层 | 查什么 | 判据 |
| --- | --- | --- |
| 先查 | 执行器是否通电、PWM 引脚是否有波形 | 有波形但不动作 → 驱动侧问题 |
| 再查 | `HAL_TIM_PWM_Start` 是否执行、`OUT` 是否在遥测里变化 | OUT 变但无波形 → 少了 Start |
| 最后查 | 阶跃偏移是否真的叠加到输出、SP 是否被限幅 | OUT 不变 → 应用层阶跃逻辑/协议字段 |

---

## 7. 测量建议：把"我觉得有输出"变成"我看到波形"

### 7.1 UART（测 MCU 的 TX 引脚）

| 项 | 值 |
| --- | --- |
| 位宽 | 115200 → 8.68 µs/bit |
| 单字节 | 10 bit（起始+8 数据+停止）→ 86.8 µs |
| PING 帧（10 字节） | ≈ 0.87 ms |
| TELEMETRY 帧（30 字节） | ≈ 2.6 ms |
| 遥测帧间隔 | 50 ms（20 Hz），占空比约 5% |

**正常波形**：空闲为稳定的 3.3 V 高电平；每个字节以一个下降沿（起始位）开始，
8 个数据位 LSB 先出，最后一位停止位回到高。连续多帧之间有明显的高电平间隙。

**异常长什么样**：

- 空闲电平在 1.5 V 左右浮动 → 没共地或对方在驱动，两个输出顶上了；
- 位宽忽宽忽窄、帧长对不上 → 波特率不匹配（先量 1 个位的时间，反推波特率）；
- 每帧最后一两个字节变形 → 采样点漂移，累计误差接近 5%，多半是 HSI 时钟偏差；
- 有起始位但数据位全是 0 → TX 被配成了开漏且没有上拉。

### 7.2 PWM（测 TIM3_CH1 引脚）

| 项 | 值 |
| --- | --- |
| 频率 | 1 kHz（周期 1 ms） |
| 占空比 | CCR/1000；50% 给定 → 高电平 500 µs |
| 电平 | 3.3 V（若不是，先查引脚是否真配成复用推挽） |

**正常波形**：干净的 1 kHz 方波，上升沿 <100 ns（示波器带宽足够时），
占空比随下发值线性变化，0% 恒定低、100% 恒定高。

**异常**：

- 频率是 1 kHz 的一半或两倍 → PSC/ARR 与实际定时器时钟不符（回 2.1 核对 APB 分频）；
- 有波形但幅度只有 1 V 左右 → 引脚被外部负载拉低，或配成了开漏；
- 边沿有振铃 → 探头地线太长（用弹簧地针），不是电路问题。

### 7.3 控制节拍（测一个空闲 GPIO 翻转）

控制周期本身没有引脚可测，最实用的办法是**在控制分支里翻转一个空闲 IO**：

```c
/* 调试用：在 pid_app_tick 之后加一行，用示波器看控制周期是否稳定 */
HAL_GPIO_TogglePin(GPIOA, GPIO_PIN_8);   /* 记得在 CubeMX 里把 PA8 配成输出 */
```

**正常**：周期 10 ms 的方波，抖动（相邻周期差）<0.2 ms。
**异常**：周期忽长忽短 → 主循环里混进了阻塞任务；周期整体偏长 → 时基源在丢 tick。

> 这段代码只在排查时加，别带进发布版本——一个翻转也要占中断/主循环时间。

### 7.4 ADC（万用表对照）

1. 万用表测 ADC 输入引脚的实际电压 `V`；
2. 换算期望值：`PV_期望 = V × (4095 / 3.3) × PID_EXAMPLE_PV_SCALE + PID_EXAMPLE_PV_OFFSET`；
3. 对比遥测里的 PV。

偏差 >2% 时按顺序查：VREF 实际值（多数板子是 3.3 V 但实测可能 3.28）、采样时间、
输入阻抗分压比。**不要用"改 SCALE 凑数"掩盖硬件问题**——那会把量程一起改坏。

### 7.5 探头与接地

- 示波器地夹必须接**板子的 GND**，不要接在功率回路的地上（会引入开关噪声甚至打火）。
- 测 3.3 V 逻辑信号用 ×10 探头，带宽限制开 20 MHz 足够，避免把开关噪声当信号。
- 测 PWM 与驱动侧时，先接探头地、再接触测点；拆的时候反过来。
- 逻辑分析仪采样率至少 10× 波特率（115200 → ≥2 MS/s），否则解不出位宽。

---

## 8. 未验证项清单（诚实边界）

下表是本文所有结论的适用范围。**表中"未验证"的项，在真机上跑通之前不得对外说"已验证"**。

| 项 | 当前状态 | 验证方式 | 前置条件 |
| --- | --- | --- | --- |
| 核心三模块（`pid_comm`/`pid_calc`/`pid_app`） | 主机测试 + ARM 编译通过 | 已有 host test | 无 |
| `main_example.c` 仿真分支 | 桩 F1/F4/H7 + 真实 F1/F4 HAL 编译零告警 | `scripts/verify_mcu_build.ps1` | 无 |
| `main_example.c` 真实 IO 分支（PWM/ADC） | **仅编译通过**，从未运行 | 本文第 3 节第 5–6 步 | 实物板 + 传感器 + 执行器 |
| UART 中断接收（含 ORE 恢复） | **仅编译通过** | 第 1–2 步，可人为制造 ORE（主循环加 20 ms 阻塞） | 实物板 |
| 1 ms 时基（SysTick / TIM6） | **仅编译通过** | 第 7.3 节测周期抖动 | 实物板 + 示波器 |
| NVM 擦写与掉电保持 | **仅编译通过** | 第 4 节完整流程 | 实物板 + 调试器（推荐） |
| H7 全族（含 NVM 的 flashword 分支） | **桩验证**，未对真实 H7 头文件核对、未上板 | 需装 `STM32Cube_FW_H7` 后跑脚本 + 上板 | H7 板 + Cube H7 包 |
| ADC 标定与量程 | 未验证 | 第 7.4 节万用表对照 | 实物板 + 已知输入源 |
| 中断优先级配置是否合理 | 未验证 | 第 7.3 节观察 ORE 与节拍抖动 | 实物板 |

### 8.1 首联实测进度（2026-11-07）：ESP32 1–5 步 PASS，H750 挂起

结论：**ESP32 真机第 1–4 步与第 8 步（NVS）实测 PASS；第 5–6 步当前固件为仿真对象，不适用；第 7 步未测。H750 八步在实物上仍未完整执行，按卡 50 暂停。**
本轮先把“串口对面到底是谁”查清（见 §0），避免继续把 ESP32 的串口当成 H750 复测。

| 时间 | 事件 | 实测证据 |
| --- | --- | --- |
| 19:45 | `COM5` 抓到 ESP-IDF 启动日志 | `I (533) esp_image: segment 3: pa...`，2266 B ASCII；发 PING 后 `frames 0` |
| 19:45 | `COM5` 全波特率扫描 | 9600–921600 全部 0 B，无 `AA55`（刷本仓库固件前） |
| 19:45 | H750 SWD 链路 | WCH-Link `1A86:8011`，OpenOCD `DPIDR 0x6ba02477`、`Cortex-M7 r1p1` |
| 19:47 | H750 烧录 | pyOCD `Erased 131072 bytes, programmed 17408 bytes`，读回 `VTOR=0x08000000`、`0x080000D4=0x0800055D` |
| 19:50 | H750 串口复测 | 板上固件 `rx_frames=0`、RX 环 `head=0/tail=0`，主循环未进入（PC 落在 UART 初始化区） |
| 19:55 | H750 代码修正 | `board.c` 显式钉 `USART1SEL=D2PCLK2`；`main_example.c` 检查 `HAL_UART_Receive_IT` 返回值；SIM 重编 16948 B / 0 警告 |
| 20:47–21:02 | ESP32 刷入本仓库固件 | 首联 1–4 + 第 8 步 NVS PASS：PONG `aa550202020160fc77777777`、PID_ACK 四参一致、遥测 50.00 ms、NVS 42.50 复位读回 |
| 23:34 | ESP32 闭环长跑 | 4 h 压测结束（退出码 0），8 h 档接续；闭环 16+ 分钟稳态误差约 1/1600 |
| 00:00 | H750 复测条件 | WCH-Link 与 CH340 均被拔掉，`list_ports=[]`，H750 无法再烧录/复测 |

**ESP32 当前状态**：主真机路线，固件与首联证据在 `mcu/esp32/`、`docs/esp32_report_*.md`；
八步中的第 1–4 步与第 8 步（NVS）可判 PASS，第 5–6 步在当前 `BOARD_SIM_PLANT=1` 固件下不适用，
第 7 步（真实闭环阶跃）未测。逐项关账见 §8.3。

**H750 当前状态**：修正后的固件尚未烧回；需要把 WCH-Link（`1A86:8011`）插回，
用 `pyocd flash -t stm32h750xx --erase sector` 烧录后重跑 §3 第 1–3 步。

**不要**再用“上次的 COM 号”假设板子身份：先跑 `tools/probe_serial_identity.py`，
看到 `TARGET_HINT ESP32` 与 `TARGET_HINT SerialPID frame stream` 是两种完全不同的结论。


**历史取证（更早一次，零串口）**：当时原计划使用的 `COM3` 不存在，卡 34 的前置条件
"CH340 已在位"当次不成立。下表保留那次"零串口"的原始记录，仅作环境对照。


当次取证（同一时刻、同一台 Windows 本机、Python 3.13 + pyserial）：

| 检查 | 手段 | 实测结果 |
| --- | --- | --- |
| 串口枚举 | `serial.tools.list_ports.comports()` | `[]`（0 个设备） |
| 打开 COM3 | `serial.Serial("COM3", 115200)` | `SerialException: could not open port 'COM3': FileNotFoundError(2, '系统找不到指定的文件。')` |
| 即插即用 | `Get-PnpDevice -PresentOnly`，筛 Ports 类与 `VID_1A86` | 无 Ports 类设备；无 `VID_1A86`（CH340）节点 |
| 注册表端口映射 | `HKLM:\HARDWARE\DEVICEMAP\SERIALCOMM` | 键不存在 |
| WMI 串口 | `Get-CimInstance Win32_SerialPort` | 无输出 |

**恢复条件**（缺一不可）：WCH-Link（`1A86:8011`）插回，设备管理器出现 `WCH CMSIS-DAP` 与
`USB 串行设备 (COMx)`；开发板已烧录本轮修正后的固件；TX/RX 交叉、GND 共地。满足后执行 §8.2 的命令，
八步结果以脚本报告为准。若改用 CH340 板，先确认 CH340 的 TX→PA10、RX→PA9、GND 共地，并且板子独立供电。

**本轮唯一能落地的一条验收：拔板后的界面提示准确**。在真实的"零串口"机器上直接调用生产路径
`serialpid.port_scan.scan_ports()`：`status=empty`、`summary=未发现串口设备`、提示"请检查 USB 线与
驱动是否正常，或改用「内置模拟器」离线体验"，无假 `COM1`；GUI 侧该说明项置灰、`_serial_target()`
为空（`test_serial_empty_state_has_no_fake_com1` 通过）；脚本对不存在的 `COM3` 返回退出码 2 并提示
先确认 CH340 枚举。以上均有本轮实测输出，其余八步无实测。

### 8.2 一条命令跑完八步（`tools/bringup_check.py`）

```bash
# 正常首联：第 2–7 步自动核对，遥测统计 60 s
python tools/bringup_check.py --port COMx --seconds 60

# 第 1 步 UART 回环：先把 TX-RX 短接（做完拔掉短接再跑上面的完整流程）
python tools/bringup_check.py --port COMx --loopback

# 第 8 步拆两半（中间人工断电）
python tools/bringup_check.py --port COMx --nvm-write    # 下发 SP=50，等 5 s 防抖
# 断电 → 等 2 s → 上电
python tools/bringup_check.py --port COMx --nvm-verify   # 只读遥测，不下发任何帧
```

判定口径与产物：

| 项 | 规则 |
| --- | --- |
| 退出码 | 0 = 自动项全 PASS；1 = 有 FAIL；2 = 无串口 / 连不上（环境问题，不判固件死刑） |
| 帧留痕 | `docs/bringup_frames_<时间>.jsonl`，每帧方向 + 原始字节，可逐字节 diff |
| 遥测 CSV | `docs/bringup_telemetry_<时间>.csv`，固定六列 `pc_time_s,t_ms,sp,pv,out,err`，可作回归基线 |
| 报告 | `docs/bringup_report_<时间>.md`，每步"结论 / 实测值 / 差异 / 证据" |
| 第 4 步 | 以固件 `t_ms` 差分判 50 ms ±2.5 ms、抖动 ≤5 ms；PC 侧收帧间隔另列，只作参考（USB 串口批量上报会放大抖动） |
| 第 5–6 步 | 标记 `OBSERVED`（数值已记录）；`OBSERVED` 只是“需人工/仪器确认”，不是判定。仿真固件（`BOARD_SIM_PLANT=1`）下 PV/OUT 是模型输出，应直接按 N/A，不能判 PASS/FAIL |
| 第 8 步 | 必须人工断电；`--nvm-verify` 不发送任何帧，只读上电后遥测的 SP |

脚本自身已用离线模拟器（`tools/fake_mcu.py --port 19011` + `--tcp 127.0.0.1:19011`）跑过一遍，
只证明脚本能跑通，**不证明固件**：本次自测第 2 步 WARN（模拟器 PONG `fw_ver=0x10`，与固件
`PID_FW_VERSION=2` 不一致，见 BUGS B-08）、第 3 步 FAIL（模拟器未拒绝 `Kp=1e9`，属模拟器缺口）、
第 4 步 PASS（10 s 199 帧，`t_ms` 间隔均值 50.13 ms、抖动 1.0 ms）、第 7 步 PASS
（RUNNING→DONE 5033 ms，设定保持 5000 ms）。报告里模式列会写明"非真机（TCP 离线模拟器）"。

> 2026-11-08（卡55）回填：模拟器默认 `fw_ver` 已从 `0x10` 对齐到固件基线 `0x02`，第 2 步版本对照
> 重跑应 PASS；第 3 步仍是**模拟器夹具缺口**（`SimEngine` 未加量程校验，见 BUGS B-11），会继续 FAIL，
> 不要读成固件参数防线的问题——固件侧 `pid_app.c` 已在同卡补上 `PID_GAIN_ABS_MAX / PID_SP_ABS_MAX`。


### 8.3 八步关账表（卡 59 回填，2026-11-08）

> **前置勘误**：卡 59 把 12:42 / 12:53 报告的步骤 5/6 当成真机 OBSERVED。该报告首行写明
> **“非真机（TCP 离线模拟器，仅验证脚本）”**，其中 PV `29.253..31.739`、OUT `50.22..55.96`
> 是模拟对象输出，不是物理量，不能据此判 PASS/FAIL。真机 ESP32 报告（2026-11-07 20:47–21:02）
> 只覆盖第 1–4 步与第 8 步 NVS，没有第 5–7 步的物理证据。
>
> 2026-11-08 用户确认：**手头无传感器/执行器，当前机器上也没有任何串口在线**。因此第 5/6 步
> 不做“看模拟数据猜方向”的伪判定，按“当前固件不适用 + 无硬件未完成”登记；第 8 步按已有的真机
> NVS 证据判 PASS（不是本轮新测）。

| 步 | 判定 | 实测证据 | 人工确认人 / 时间 |
| --- | --- | --- | --- |
| 1 链路通路 | PASS | ESP32 真机：3 s 收到 68 帧遥测；无外接 USB-TTL，以“遥测到达”为判据（§9.5） | 无（脚本自动，2026-11-07） |
| 2 心跳 PONG | PASS | 真机 PONG 原始 `aa550202020160fc77777777`，`fw_ver=0x02`、`status=1`（§9.5） | 无（脚本自动，2026-11-07） |
| 3 参数下发 ACK | PASS | 真机 ACK 回显 `kp=2 ki=0.5 kd=0.1 sp=30 result=0`，四参逐字节一致（§9.5） | 无（脚本自动，2026-11-07） |
| 3b 越界拒绝（协议 §5） | KNOWN-GAP | `Kp=1e9` 被接受；核心 `pid_app.c` 只判 finite，不判量程（见 §9.5 缺口） | 无（脚本自动，2026-11-07） |
| 4 遥测节拍 | PASS | 真机 20 s 404 帧；固件 `t_ms` 间隔均值 50.00 ms、抖动 0.0 ms（§9.5） | 无（脚本自动，2026-11-07） |
| 5 反馈 PV（方向/量程/噪声） | **未完成（当前固件不适用）** | 当前 ESP32 固件 `BOARD_SIM_PLANT=1`，PV 是 K=0.45/T=8 s 的仿真对象；12:42/12:53 的 PV 数据来自 TCP 模拟器。真实 ADC 通道（`BOARD_SIM_PLANT=0`）未接传感器测过（§9.6） | 无（未执行；2026-11-08 用户确认无硬件） |
| 6 输出 OUT（占空比/频率/方向） | **未完成（当前固件不适用）** | 当前固件 OUT 只写 `g_sim_out`，没有 LEDC 波形；未上示波器/万用表，也未接执行器。真实 LEDC 分支未实测（§9.6） | 无（未执行；2026-11-08 用户确认无硬件） |
| 7 闭环阶跃 | 未测 | ESP32 真机跑过 16+ 分钟闭环稳态（仿真对象），但没有发 STEP_START 做阶跃验收；§9.6 明确“第 7 步未测” | 无（未执行） |
| 8 掉电重启参数保持 | PASS | 真机 SP 30.00 → 写 42.50 → 软复位（复位后首帧 `t_ms=59`）→ 读回 42.50（§9.5） | 无（脚本自动，2026-11-07） |

**关账结论**：ESP32 第 1、2、3、4、8 步 PASS（5 项）；第 5、6 步在当前仿真固件下不适用、真实 IO 未完成；第 7 步未测。**八步尚未整体关账**。

**剩余未完成项与原因**：

1. 第 5/6 步真实 IO：需要把 ESP32 固件改为 `BOARD_SIM_PLANT=0`（LEDC/GPIO2 + ADC1_CH6/GPIO34）并接传感器与执行器；或改走 H750 REAL_IO。当前无硬件、无串口在线，做不了。
2. 第 7 步真实闭环阶跃：需要上述真实 IO 通路先成立，再发 STEP_START；仿真对象下的曲线不能当物理闭环证据。
3. H750 路线：第 1–4 步仍未在修正版固件上复测，WCH-Link 不在位；第 5–6 步适用但未测，第 8 步按 §4.1 不适用。
4. 卡 59 要求的“人工确认人/时间”字段已并入上表；未执行的项明确写“无”，没有补造人名或时间。

**已确认的编译期事实**（可以放心引用）：

- 真实 IO 分支在 `-Wall -Wextra` 下零告警，且对 **真实 F1/F4 HAL 头文件**编过，
  说明 `HAL_ADC_Start/PollForConversion/GetValue/Stop`、`TIM_CHANNEL_1`、
  `__HAL_TIM_SET_COMPARE`、`MX_ADC1_Init` 的签名与用法没有漂移。
- 这一轮把"真实 IO 半边代码"拉进编译验证时，立刻发现交叉验证用的 HAL 配置里
  **没开 ADC 模块**（`HAL_ADC_MODULE_ENABLED` 缺失），也就是说这半边代码以前从未被编译过。
  这条已修，但它同时说明：**"示例编过了"不等于"示例里所有分支都编过了"**。

---

## 9. ESP32 路线（ESP-IDF 移植，与 H750 并列）

`mcu/esp32/` 把同一份三层核心（`pid_comm.c` / `pid_calc.c` / `pid_app.c`）编进 ESP-IDF 工程，
在真实 ESP32-D0WD-V3 板上跑通了协议。**两条硬件路线并存**：H750 是主线（§3 八步口径），
ESP32 是第二条路线，用本文给出的 ESP32 入口单独核对。两层代码**一行都没改**。

### 9.1 工程与构建

```
mcu/esp32/
├─ CMakeLists.txt                  include($ENV{IDF_PATH}/tools/cmake/project.cmake) + project(...)
├─ sdkconfig.defaults              esp32 / 4 MB flash / FREERTOS_HZ=1000 / 日志压到 ERROR / 240 MHz
├─ build.ps1                       纯 ASCII 构建+烧录封装（build|flash|monitor|clean|erase）
├─ components/serialpid_core/      用绝对路径把 ../../../Src/pid_*.c 编成组件，PUBLIC ../../../Inc
└─ main/{main.c,board_esp32.c,board_esp32.h}
```

几处必须记住的工程约束：

- **`sdkconfig.defaults` 里 `CONFIG_FREERTOS_HZ=1000`**。默认 100 Hz 的 tick 是 10 ms，会把 10 ms 控制周期
  量化成整 tick，"抖动"永远量成 0 或 10，看不出真实值。1 kHz tick 下抖动才有意义。
- **`CONFIG_LOG_DEFAULT_LEVEL_ERROR=y`**。UART0 被协议独占，任何 INFO 行夹进二进制帧都会让上位机
  解帧失败（解析器能重同步，但没有必要制造噪声）。
- **组件名是 v6.0.1 的口径**：`esp_driver_uart` / `esp_driver_ledc` / `esp_driver_gpio` / `esp_adc` /
  `nvs_flash` / `esp_timer`（`esp_timer` 不在默认依赖里，必须显式 REQUIRES）。
- **仓库路径含中文，ESP-IDF v6.0.1 在 Windows 上直接编不过**。已实测三条死路：
  `picolibc.specs` 路径被拆成非法字节、`pid_*.c.obj` 的 `can't create ...: No such file or directory`、
  以及 `ccache fs::filesystem Illegal byte sequence`；`subst X:` 与 `mklink /J` 都会被 CMake 的
  REAL_PATH 还原回中文路径，照样失败。**唯一可行做法是 `build.ps1` 用 robocopy 把
  `mcu/Src`、`mcu/Inc`、`mcu/esp32` 镜像到纯 ASCII 工作区 `C:\SerialPID-esp32`，
  在那里跑 `idf.py -C ... --no-ccache build`，再把 `sdkconfig` 与 bin/elf/map 拷回 `mcu/esp32/build/`**。

编译结果（2026-11-07，xtensa-gcc 15.2.0 / IDF v6.0.1）：组件带 `-Wall -Wextra
-Werror=implicit-function-declaration`，全量编译 **0 条 warning**；`serialpid_tuner_fw.bin`
**195120 B（0x2fa30）**，app 分区 1 MB 剩 **81%**。

### 9.2 板级六回调对照（`pid_app_io_t`）

| 回调 | STM32 示例（`mcu/Src/main_example.c`） | ESP32（`mcu/esp32/main/board_esp32.c`） |
| --- | --- | --- |
| `write_output` | TIM3_CH4 / PB1 / 1 kHz PWM 占空比 | LEDC / GPIO2 / 1 kHz / 10 bit，输出夹 0–100% 后换算 duty |
| `read_pv` | ADC1_IN10 / PC0 | ADC1_CH6 / GPIO34 / 12 dB + `adc_cali` line_fitting；校准失败退回裸码线性映射，NaN 哨兵让应用层保持上次输出 |
| `send_frame` | `HAL_UART_Transmit` | `uart_write_bytes` + `uart_wait_tx_done(20 ms)` |
| `nvm_load` / `nvm_save` | 板上留 NULL（H750 单扇区问题见 §4.1） | NVS namespace `pids` / key `params`，整块 `pid_nvm_t` blob，save 后 `nvs_commit` |
| `system_reset` | NULL | `esp_restart()` |

**NVM 口径与 STM32 完全一致，且由核心算，不由板级算**：`pid_nvm_t` 28 B
（`magic=0x50494431` + kp/ki/kd/sp 四个 f32 + `mode` u32 + `crc` u16 + `reserved` u16），
CRC = `pid_crc16_modbus((const uint8_t*)n, offsetof(pid_nvm_t, crc))`（即前 16 字节），
校验在 `pid_app.c` 的 `nvm_valid()` 里（magic + crc + 四参 finite）。ESP32 侧只负责"把这 28 B 存进去/取出来"，
换存储介质不改协议口径。NVS 初始化遇到 `ESP_ERR_NVS_NO_FREE_PAGES` / `NEW_VERSION_FOUND`
先 `nvs_flash_erase` 再 init。

### 9.3 接收模型与 STM32 的差异（以及为什么必须同核）

| | STM32 示例 | ESP32 |
| --- | --- | --- |
| 收字节 | `HAL_UART_RxCpltCallback` 里**逐字节** `pid_app_on_rx_byte` 再重挂 | UART driver 事件队列 → `UART_DATA` 后按 128 B 一次 `uart_read_bytes`，整段喂 `pid_app_on_rx_block` |
| 溢出 | `HAL_UART_ErrorCallback` 清 ORE + Abort + 重挂 | `UART_FIFO_OVF` / `UART_BUFFER_FULL` → `uart_flush_input` + `xQueueReset` |

**接收任务与控制任务都钉在 core 1**，不是随手绑核：`pid_rb_t` 是无锁 SPSC 环，
注释写明"head 只由中断写、tail 只由主循环写"。两个任务分到不同核就会同时碰 head，
这条假设失效——那时必须给环加临界区。README 里也留了这条提醒。

### 9.4 节拍实测（`vTaskDelayUntil`）

- 控制任务：`xTaskCreatePinnedToCore` prio 10 / 栈 6144 / core 1，`vTaskDelayUntil(&last_wake, 10 ticks)`。
- 测量方法：`BOARD_JITTER_LOG=1` 的临时构建，控制环每 5 s 打一行
  `CTRL jitter: max interval N ms over M ticks (target 10 ms)` 到 UART0；`tools/esp32_jitter.py` 抽这些行。
- **实测（2026-11-07 20:5x，2000 圈 / 20.8 s）：max interval 恒为 10 ms，中位数 10 ms，超目标 0 ms。**
  采样原始值见 `docs/esp32_jitter.txt`。在 1 ms tick 分辨率下没有可观测超时，本轮**不需要**为抖动做双核隔离。
- 遥测 50 ms 节拍用固件自己的 `t_ms` 差分判（PC 侧收帧间隔只作参考，Windows 串口批量上报会放大到
  ~850 ms 抖动，那是上位机采样节奏，不是固件节拍）：
  **均值 50.00 ms、抖动 0.0 ms，20 s 收 403–409 帧 / 15 s 收 301–313 帧**，多轮一致。
- 测量版仍是"临时构建"，交付固件 `BOARD_JITTER_LOG=0` 完全静默（协议口上只有二进制帧）。

### 9.5 首联实测（2026-11-07，ESP32-D0WD-V3 / COM5）

烧录：`esptool --chip esp32 -p COM5 -b 460800 --before=no-reset --after=hard-reset write-flash
--flash-mode dio --flash-freq 40m --flash-size 4MB 0x1000 bootloader.bin 0x8000 partition-table.bin
0x10000 serialpid_tuner_fw.bin`，三段均 `Hash of data verified`，MAC `c8:85:41:e2:82:98`。

> 这块板 DTR/RTS 自动下载电路失效：`idf.py flash`（默认 `--before=default-reset`）实测报
> `Failed to connect to ESP32: No serial data received`；**必须人工按住 BOOT + 点按 RST，并用 `--before=no-reset`**。

| 步 | 结论 | 实测值 |
| --- | --- | --- |
| 1 链路通路（ESP32 口径） | PASS | 3 s 内收到 68 帧遥测。开发板无外接 USB-TTL 探针，物理 TX-RX 短接回环做不了，故以"遥测到达"作为链路判据 |
| 2 心跳 PONG | PASS | `fw_ver=0x02`（v0.2）、`status=1` |
| 3 参数下发 ACK | PASS | 回显 kp=2 ki=0.5 kd=0.1 sp=30、`result=0`，与下发逐字节一致 |
| 3b 越界拒绝（协议 §5） | **KNOWN-GAP** | `Kp=1e9` 被接受（result=0）。见下方缺口说明 |
| 4 遥测节拍 | PASS | 20 s 404 帧；固件 `t_ms` 间隔均值 50.00 ms、抖动 0.0 ms |
| 第 8 步 / NVS 参数快照 | PASS | SP 30.00 → SP_SET 42.50 → 软复位（复位后首帧 `t_ms=59`）→ 读回 42.50 |

复现命令（产物落到 `docs/`）：

```bash
python tools/esp32_bringup.py --port COM5 --seconds 20 --nvs
```

产物：`docs/esp32_frames_<时间>.jsonl`（逐帧原始字节）、`docs/esp32_telemetry_<时间>.csv`
（`pc_time_s,t_ms,sp,pv,out,err`）、`docs/esp32_report_<时间>.md`（每步结论/实测值/差异/证据）。
退出码口径与 §8.2 一致：0 = 全 PASS，1 = 有 FAIL，2 = 端口打不开。`--nvs` 会复位一次板子，不加则只跑第 1–4 步。

**第 8 步（NVS）怎么证明是"真的读了 NVS"**：协议没有「读回当前参数」的指令，但遥测帧带 SP，所以写一个辨识度高的
SP、等过核心的 5 s 延迟保存窗口、软复位（0x71 RESET → `bsp_system_reset` → `esp_restart`），
再看复位后首帧遥测的 SP。同时要求**复位后首帧 `t_ms` 归零**——只比 SP 不比 `t_ms` 的话，
复位没生效时 SP 还是旧值，会给出假 PASS。脚本里这两条是绑在一起的。

**缺口（同一份核心，两条路线都受影响）**：`docs/PROTOCOL.md` 的 0x11 要求越界时回 `result=1`（越界拒绝），
但 `mcu/Src/pid_app.c` 的 `app_handle_pid_set` 只做 `pid_float_is_finite` 校验，不校验量程，
`pid_set_gains` 也只判 finite。卡 45 的约束是"不改三层核心代码"，所以本轮**如实标缺口、没有偷偷放过**：
ESP32 入口把它拆成独立的 3b 行，状态 `KNOWN-GAP`，不算 FAIL 也不掩成 PASS。修它在核心层一次性修，
两条路线会一起修好。

### 9.6 两条路线的并列状态

| 维度 | H750 路线 | ESP32 路线 |
| --- | --- | --- |
| 代码位置 | `mcu/Src/main_example.c` + `mcu/h7_board/` | `mcu/esp32/`（新建，核心三层未动） |
| 编译 | F1/F4 真实 HAL + H7 桩，`-Wall -Wextra` 零告警 | xtensa-gcc 15.2.0 实编，0 条 warning |
| 烧录 | pyOCD 已烧过（`programmed 17408 bytes`，§8.1） | esptool 三段写入 + Hash verified |
| 1–2 步（链路 / PONG） | **未在实物上完成**（§8.1） | 实测 PASS |
| 3–4 步（ACK / 50 ms 遥测） | 未实测 | 实测 PASS（50.00 ms、抖动 0.0 ms） |
| 5–6 步（PV / OUT） | 适用（需传感器/执行器），未实测 | **不适用**：默认 `BOARD_SIM_PLANT=1` 是仿真对象；改 0 才走 LEDC+ADC |
| 第 7 步（阶跃响应） | 适用，未实测 | 未测（仿真对象下可跑，但本轮没排进验收） |
| 第 8 步 / NVM | **不适用**：H750 内部 Flash 单扇区（§4.1） | 适用，实测跨复位 PASS（NVS） |
| 结论 | **备用路线，挂起**：USART1 修正版未回烧，WCH-Link 当前不在位；恢复前不写成已验证 | **主真机路线**：首联 1–4 + 第 8 步 NVS 已 PASS；5–6 不适用、7 未测，闭环 16+ 分钟 1/1600 |

ESP32 端尚未验证的部分，说清楚：真实 ADC 通道（`BOARD_SIM_PLANT=0`）没接传感器测过；
LEDC 实际波形没上示波器；第 7 步阶跃没在 ESP32 上跑；Wi-Fi/蓝牙未启用（本工程只用 UART0 协议口）。

