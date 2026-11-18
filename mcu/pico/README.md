# Pico 移植：SerialPID 协议的第三条真机路线

让 `pid_comm / pid_calc / pid_app` 三层核心（**一行未改**）跑在原版
Raspberry Pi Pico（RP2040）上，用 USB CDC 虚拟串口跑协议。

- 目标芯片：RP2040，Cortex-M0+ @ 133 MHz，无 FPU（软浮点）
- SDK：pico-sdk 2.3.0（`S:\pico_sdk\pico-sdk`）
- TinyUSB：0.18.0（SDK 子模块）
- USB：VID:PID `2E8A:0005`，Windows 枚举为 `USB 串行设备 (COMx)`
- 固件版本：`PID_FW_VERSION=2`，PONG 回 `fw_ver=0x02`

## 1. 目录结构

```
mcu/pico/
├─ CMakeLists.txt          # pico-sdk 工程；直接编 ../Src 三层核心，不复制
├─ pico_sdk_import.cmake
├─ main.c                  # 10 ms 主循环：tud_task → 收字节 → poll → tick
├─ board_pico.c / .h       # 六回调：USB CDC / PWM / ADC / Flash / 复位
├─ usb_descriptors.c       # 单 CDC，IAD，64 B 端点
├─ tusb_config.h           # CDC RX/TX 1024 B，EP 64 B
├─ build.ps1               # ASCII 工作区构建 + UF2 拖拽烧录
└─ README.md
```

核心源码通过 CMake 的 `../Src/pid_comm.c`、`pid_calc.c`、`pid_app.c`
直接编译，头文件路径指 `../Inc`。**没有第二份核心副本**。

## 2. 板级六回调

| `pid_app_io_t` | Pico 实现 |
| --- | --- |
| `write_output(float)` | PWM slice GPIO25，1 kHz / 10 bit（wrap=999，div=125） |
| `read_pv()` | 默认一阶惯性仿真 `K=0.45 / T=8 s`；`BOARD_SIM_PLANT=0` 时读 GPIO26 / ADC0，12 bit 线性映射 0..3.3 V → 0..100 |
| `send_frame()` | `tud_cdc_n_connected(0)` 为真才写；`tud_cdc_n_write` + `tud_cdc_n_write_flush` |
| `nvm_load/save()` | 2 MB Flash 末尾 4 KB 扇区；16 × 256 B 记录日志，magic + CRC16-Modbus 校验，只有写满 16 条才擦扇区 |
| `system_reset()` | `watchdog_reboot(0, 0, 10)`，10 ms 后整片复位，USB 重新枚举 |

接收路径严格放在 `tud_task()` 之后：`tud_cdc_n_available()` 有多少读多少，
每段交给 `pid_app_on_rx_block()`。TinyUSB 是协作式轮询，主循环每圈必须
`tud_task()`，不靠中断逐字节。

## 3. 时基与节拍

- `board_pico_now_ms()` = `time_us_32() / 1000`，32 位回绕交给核心的无符号减法。
- 主循环用 `next_ctrl_ms += 10` 对齐 10 ms 控制拍；单圈严重超时则直接对齐到
  下一拍，不补跑。
- 50 ms 遥测、5 s 延迟保存全部由 `pid_app_tick()` 内部决定，板级不另设计时器。
- 交付固件无 `printf`，避免软浮点下格式化被 nano.specs 裁剪。

## 4. 构建

仓库路径含中文，`build.ps1` 会把 `mcu/Src`、`mcu/Inc`、`mcu/pico` 镜像到
纯 ASCII 工作区 `C:\SerialPID-pico` 再编译，成品拷回 `mcu/pico/build/`。

```powershell
# 编译（首次会顺带从 SDK 源码构建 picotool；约 1–2 分钟）
.\mcu\pico\build.ps1 build

# 清理镜像与产物
.\mcu\pico\build.ps1 clean
```

编译选项：`-mcpu=cortex-m0plus -mthumb -mfloat-abi=soft`，
`-Wall -Wextra -Werror`，零告警。产物：

- `build/serialpid_pico.uf2`
- `build/serialpid_pico.elf`
- `build/serialpid_pico.bin`
- `build/serialpid_pico.elf.map`

## 5. 烧录

**首次**：按住 BOOTSEL 再插 USB，出现 `RPI-RP2` 盘后：

```powershell
.\mcu\pico\build.ps1 flash
```

脚本按 `FileSystemLabel == RPI-RP2` 找盘，不依赖固定盘符。

**后续**：固件实现了 1200 baud touch。上位机以 1200 打开再关闭 COM 口，
`tud_cdc_line_coding_cb` 收到 `bit_rate == 1200` 后调 `reset_usb_boot(0, 0)`，
板子自动进 BOOTSEL，再执行 `flash` 即可。实测本机 Pico 从
MicroPython `machine.bootloader()` 和 1200 baud touch 两条路都能进 UF2 模式。

## 6. 首联

```powershell
python tools\pico_bringup.py --port COM6 --seconds 12
```

脚本复用 `bringup_check` 的 PING/PID_SET/遥测判据；第 1 步按 Pico 裸板口径
改为“收到遥测即链路通”（无外接 USB-TTL 探针，做不了 TX-RX 短接回环）。

2026-11-18 实测（COM6 / `2E8A:0005` / SER `343639353909264F`）：

| 步 | 结论 | 实测 |
| --- | --- | --- |
| 1 链路通路 | PASS | 3 s 收 60 帧遥测 |
| 2 PING→PONG | PASS | `fw_ver=0x02`、`status=1` |
| 3 PID_SET→ACK | PASS | kp=2 ki=0.5 kd=0.1 sp=30、`result=0` |
| 3b 越界拒绝 | PASS | `Kp=1e9` 被拒（核心已做量程校验） |
| 4 遥测 50 ms | PASS | 12 s 240 帧；固件 `t_ms` 均值 50.00 ms、抖动 0.0 ms |

产物在 `docs/telemetry/2026-11-18/pico-run1/`：帧 JSONL、遥测 CSV、报告 MD
（最新报告 `pico_report_20261118_194140.md`）。PC 侧收帧间隔抖动较大是
Windows USB CDC 批量上报造成的，不是固件节拍；判据只看固件 `t_ms`。

另做了一次 NVM 跨复位抽查：SP 42.5 → `SP_SET 37.25` → 等 6.5 s → `RESET`
→ 重开 COM6，首帧 `t_ms=5551`、SP=37.25，读回 PASS。记录见
`pico_nvm_readback_20261118.txt`。这次抽查也确认 `watchdog_reboot(0,0,0)`
的 `load=0` 不会触发复位，已改为 `watchdog_reboot(0,0,10)` 并重烧。


## 7. 已做 / 未做

已做：编译零告警、UF2 烧录、CDC 枚举、PING/PONG、PID_SET ACK、50 ms 遥测、
三层核心零改动、PC 全量回归。

未做：第 5/6 步（无外接传感器/执行器，标“待外设”）、第 7 步阶跃、
ADC 实测标定、PWM 示波器波形。NVM 日志已实现，并在本轮 PID_SET 的
5 s 延迟保存中实测未扰动遥测节拍；跨复位读回另做了文本抽查（见第 6 节），
但没有像首联那样落 CSV。
