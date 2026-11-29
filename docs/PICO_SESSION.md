# Pico 真机会话（30 分钟）运行手册（卡97）

> 本页只写**已经能执行**的步骤与**还不能执行**的边界。
> 2026-11-18 卡97 状态：**PC 侧适配与干跑已交付；六段真机会话未执行**。
> 前置已在同日补齐：卡96 入库（`d256951`，`mcu/pico/` + UF2），真机首联
> **1–4 + NVM 跨复位抽查 PASS**（`docs/telemetry/2026-11-18/pico-run1/pico_report_20261118_194140.md`
> 与 `pico_nvm_readback_20261118.txt`）。
> 还差**主人在场**：阶跃/IMC 会写 SP/PID，第 8 步要人工断电，脚本不擅自动手。
> 注意：本仓库固件的 USB PID 是 **`2E8A:0005`**（`usb_descriptors.c::USB_PID`），
> 卡面写的 `2E8A:000A` 只是旧口径，不是实现值。

## 1. 载体与端口识别

| PID | 含义 | 能不能跑本协议 |
|---|---|---|
| `2E8A:0003` | BOOTSEL（UF2 拖拽态） | 不能，先烧固件再重启 |
| `2E8A:0005` | **本仓库 Pico 固件**（卡96 实现值；MicroPython 也可能复用此 PID） | 能；以 PONG 回来为准（`fw_ver=0x02`） |
| `2E8A:000A` | 旧卡面口径 | 不是实现值；看到它要核对描述符 |

- Pico 走 **USB CDC 虚拟串口**：`--baud 115200` 只是**名义值**，USB 链路没有真实波特率，
  不要拿波特率不对解释 PONG 丢失。
- `tools/real_session.py --pico` 会按 `VID=2E8A` 自动挑**唯一**的应用 CDC；
  看到 BOOTSEL、看到两个以上 Pico、或一个都没看到，脚本**拒绝猜**并打印原因。
- 插板/重插后 COM 号可能变，永远按 VID:PID 认，不按上一次的 COM 号认。

## 2. 开跑之前（缺一项就别开场）

1. 卡96 固件已烧进 Pico，首联 1–4 + NVM 跨复位已 PASS（`pico-run1`：通路 / PONG /
   ACK / 遥测节拍；NVM 写 37.25 → 复位 → 读回 37.25）；
2. 只插目标 Pico；其它 2E8A 设备拔掉；
3. **主人在场**：第 8 步要人工断电/上电，写 SP/PID 的段要人看着负载；
4. 负载安全：阶跃会写 SP，被控对象周围清空；无被控对象就按"开环演示"记，不当闭环 PASS。

## 3. 三条命令

```powershell
# 1) 只打印计划：不开端口、不发帧（插板前先看这一页）
python tools\real_session.py --pico --profile pico30 --budget-min 30 --skip-peripherals --check-plan

# 2) TCP 干跑（Pico 口径；CDC 端口不参与，报告会写明）
python tools\fake_mcu.py --port 19097        # 另开一个窗口
python tools\real_session.py --pico --tcp 127.0.0.1:19097 --profile pico30 `
    --rehearsal --skip-peripherals --out docs\telemetry\<date>\pico-dryrun-19097

# 3) 真机（主人在场；30 分钟硬预算）
python tools\real_session.py --pico --profile pico30 --budget-min 30 --skip-peripherals `
    --operator <姓名> --out docs\telemetry\<date>\pico-<HHMM>
```

`--profile pico30` 的口径：SP `32 → 36 → 32`（**不是**卡72 的 32→40）、
基线 20 s / 保持 90 s ×2 / 尾段 30 s、遥测 10 s、IMC 步 4 / 保持 60 s、预算 30 min。
显式传的 `--sp1` / `--hold` 等会覆盖 profile，不会被偷偷改掉。

## 4. 30 分钟怎么分（超时就跳，不追）

| 顺序 | 段 | 分钟 | 产出 / 判据 |
|---|---|---|---|
| 0 | 前置 | 2 | PONG + 3 s 遥测；记录原 SP、原 PID（不记录就标"原增益未知"） |
| 1 | 首联复核 + 5/6/8 | 3 | 步骤 2/3/4/7 PASS；5/6 标**待外设**；8 由人断电 10 s |
| 2 | 阶跃考卷 | 8 | `card72_step_*.csv/json`；无被控对象时只算开环演示 |
| 3 | IMC 验证 | 5 | 辨识 → IMC → 下发 → 录制；**只到 OBSERVED**，低置信默认不下发 |
| 4 | PONG IDLE | 3 | RESET 后 PONG 必须是 IDLE，再出现 RUNNING / STEPPING |
| — | 掉电恢复 | 5 | 人工断电 10 s 再上电，比对参数是否恢复（步骤 8） |
| — | 机动 | 4 | 前面超时的段用 `--only N` 补；补不了如实写 |

**硬约束**：每段开始前查剩余预算，`<= 0` 就把该段记 `SKIP（时间预算用尽）` 并跳下一段。
SKIP 不是 FAIL、也不是 PASS；报告头部会写"因预算跳过段：N"。
宁可少做一段，不许超时、不许用重试掩盖偶发失败。

## 5. 逐段怎么判

- **0 前置**：真机链路才可能 PASS；TCP 一律 OBSERVED。PONG 1.5 s 不来 → 查端口/固件，别查波特率。
- **1 首联**：`PING` → PONG、`PID_SET` → ACK 四参一致、遥测节拍稳定；
  非真机链路会话层会把所有 PASS 降级为 OBSERVED。
- **2 阶跃**：看 `SP` 实际上升/回落、CSV 行数与 `t_ms` 间隔；SP 没生效就是 FAIL，不要只看 PV 曲线好看。
- **3 IMC**：模型 `low_confidence` / `not_identifiable` 时默认不下发（要下发必须显式 `y`）；
  本段口径只到 **OBSERVED**。
- **4 PONG IDLE**：`RESET` 后先 IDLE，再 RUNNING、STEPPING；缺 IDLE 直接 FAIL（卡69 的 B-01 口径）。
- **8 掉电**：写入非默认参数 → 断电 10 s → 上电读回；不一致就是 FAIL，不许用"再写一次"绕过去。

## 6. 收尾与归档

```
docs/telemetry/<date>/pico-<HHMM>/
  card72_step_<stamp>.csv / .json      # 第 2 段原始阶跃
  real_session_frames_<stamp>.jsonl    # 原始帧
  real_session_telemetry_<stamp>.csv   # 遥测
  real_session_report_<stamp>.md       # 报告（载体/预算/逐段判定）
  real_session_<stamp>.json            # 会话状态（可 --only 续跑）
```

- 报告必写：载体、端口、名义波特率、预算与跳过段、每段实测数字；
- 回填 `docs/bringup.md` §0.1 主表与 §8.2 实测表；P-05 状态同步到 `docs/BUGS.md`；
- 有 FAIL 时收尾会出 `real_session_defects_<stamp>.md` 草稿，人工登记 BUGS，不自动改状态；
- **TCP 干跑数据不能贴进真机 PASS 行**，报告里的"非真机"标记不许删。

## 7. 步骤 5/6 外设登记（卡102，待外设 + 解锁条件）

八步自测里只有这两步依赖真实外设。本卡不硬凑：板级**已配好、未接物**，
登记如下，解锁条件写死，接上硬件之前不允许把这两步写成 PASS。

| 步 | 现状（固件侧已就绪） | 缺什么 | 解锁条件 | 验证动作 |
| --- | --- | --- | --- | --- |
| 5 传感器（PV） | ADC0 / **GPIO26** 已配 12 bit SAR，`BOARD_SIM_PLANT=0` 时线性映射 0–3.3 V → 0–100 %；当前板内固件 `BOARD_SIM_PLANT=1`（仿真植物 K=0.45 / T=8 s） | 真实传感器（热偶/变送器/电位器均可，输出 0–3.3 V） | 传感器接入 GPIO26，重编译 `BOARD_SIM_PLANT=0` 并重烧 UF2 | 三点标定（低/中/高端，RP2040 ADC 两端非线性），遥测 PV 与万用表读数比对 |
| 6 执行器（OUT） | PWM slice / **GPIO25** 已配 1 kHz / 10 bit（wrap 999、div 125），OUT 0–100 % → 占空比 0–100 % | 真实负载（LED/加热片/MOS 驱动均可） | 负载接 GPIO25（注意 3.3 V 逻辑、电流上限），不需重编译 | 示波器量频率=1 kHz、占空比随 SP 阶跃变化 |

- 为什么不是运行时开关：`BOARD_SIM_PLANT` 是**编译期宏**，不是协议指令。接传感器
  必须重编译 + UF2 重烧，这步照 §0.4 的 VID:PID 认口，别把 MicroPython 当本固件。
- 本卡结论：**5/6 登记"待外设"，不占 30 分钟会话预算**；会话用 `--skip-peripherals`
  跳过，报告里这两步写 `SKIP（待外设）` 而不是 PASS。
- ADC 标定换算只写注释（卡面口径，与 ESP32 移植一致），不写死系数。

