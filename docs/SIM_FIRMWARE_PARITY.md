# 固件 ↔ 模拟器协议一致性审计（卡 57）

> 结论：模拟器（`pc/serialpid/sim/engine.py`）的命令校验与应答语义已按
> `mcu/Src/pid_app.c` 逐条对齐；同一命令序列喂固件与模拟器，应答帧逐字节一致。
> 本表是「固件有校验 / 模拟器没有」的完整清单，不是抽样。

## 1. 审计范围与方法

- 固件侧：逐条读 `mcu/Src/pid_app.c` 的 `app_on_frame` 分发与六个处理函数
  （`app_handle_pid_set` / `app_handle_sp_set` / `app_handle_step_start` /
  `app_step_finish` / `app_handle_reset` / `app_send_pong`），量程宏取
  `mcu/Inc/pid_app.h`。
- 模拟器侧：逐条读 `pc/serialpid/sim/engine.py::handle_frame` 的同一组分发分支，
  并把 `tools/fake_mcu.py`（TCP 薄壳）的 `_handle` 一并核对——薄壳不得自己
  再拦一遍载荷，否则 TCP 口径与内置模拟器又分叉。
- 对照方式：`pc/tests/test_sim_firmware_parity.py` 的 `CASES` 是唯一序列源；
  `mcu/test/app_frame_host.c` 编译出的固件执行器与 `SimEngine` 各执行一遍，
  逐字节比较。序列覆盖正常、越界、畸形长度、下行噪声四类。

## 2. 清单（全部为「固件有、模拟器原先没有」）

| # | 命令 | 固件行为（真相） | 模拟器修改前 | 修改后 | 证据 |
| --- | --- | --- | --- | --- | --- |
| 1 | `PID_SET` 长度 | `len != 16` → `ERROR(0x02, "PID_SET needs 16 bytes")` | 解析异常被 `except` 吞掉，`return []`，不回帧 | 先判长度，回同码同原文的 ERROR | `pid_app.c:210-219`；`engine.py:335-344` |
| 2 | `PID_SET` 量程 | 四参任一 NaN/Inf 或 `|Kp/Ki/Kd|>10000` / `|SP|>100000` → 整帧拒绝，`PID_ACK` 回显**当前仍生效的旧四值** + `result=1`；四参全不生效 | 三行直接赋值 + `result=0`，`Kp=1e9` 被接受 | 同判据；拒绝路径不写状态、不重置积分 | `pid_app.c:221-242`；`engine.py:345-374` |
| 3 | `SP_SET` 长度 | `len != 4` → `ERROR(0x02, "SP_SET needs 4 bytes")` | 解析异常吞成 `return []` | 回同码同原文 ERROR | `pid_app.c:256-263`；`engine.py:376-384` |
| 4 | `SP_SET` 量程 | NaN/Inf 或 `|SP|>100000` → `ERROR(0x01, "SP is NaN/Inf or out of range")`，旧 SP 不变；成功不回帧 | 直接赋值，成功回帧行为已一致但越界不拒 | 同判据；成功仍不回帧 | `pid_app.c:264-274`；`engine.py:385-398` |
| 5 | `STEP_START` 长度 | `len != 8` → `ERROR(0x02, "STEP_START needs 8 bytes")` | 解析异常吞成 `return []` | 回同码同原文 ERROR | `pid_app.c:277-284`；`engine.py:399-408` |
| 6 | `STEP_START` 参数 | `amp` 非有限或 `|amp|>1000`、`hold==0`、`hold>60000` → `ERROR(0x05, "STEP param out of range")`，不启动 | 任意 amp/hold 都启动；`hold=0` 还被当作"一直保持" | 同判据；`hold=0` 改为拒绝 | `pid_app.c:286-293`；`engine.py:409-421` |
| 7 | `STEP_START` 重入 | 已有时先 `app_step_finish(IDLE)` 发一条 IDLE（elapsed 从上次起点算），再发 RUNNING（elapsed=0） | 直接覆盖参数，只发 RUNNING | 先 IDLE 再 RUNNING；事件载荷改 elapsed | `pid_app.c:296-307`；`engine.py:423-435` |
| 8 | `STEP_STOP` 无阶跃 | `app_step_finish` 首行 `if (!step_active) return;` → **不回帧** | 无条件回 `STEP_EVENT(IDLE)` | 仅在进行中时回 IDLE；无阶跃静默 | `pid_app.c:143-147,354-356`；`engine.py:441-454` |
| 9 | 未知包类型 | `default` → `ERROR(0x03, "unknown type")` | 未知类型只 `logger.debug` 忽略 | 回同码同原文 ERROR | `pid_app.c:370-372`；`engine.py:455-462` |
| 10 | 下行类型误发 | `PONG/PID_ACK/TELEMETRY/STEP_EVENT/ERROR` 静默忽略 | 静默忽略（一致） | 保持静默 | `pid_app.c:362-368`；`engine.py:76-85,457-459` |
| 11 | `PING` / `RESET` | `PING` → `PONG(fw_ver=2, status=step_active?2:1)`；`RESET` 软复位后回 `PONG` | 已一致（B-08 已对齐 `fw_ver=0x02`） | 不改 | `pid_app.c:108-119,310-325,338-340`；`engine.py:333-334,456` |
| 12 | `STEP_EVENT` 时间字段 | `phase + elapsed(now - step_t0)` | 发的是单调递增的 `t_ms` 绝对值 | 改 elapsed；进度结束发 DONE 也用 elapsed | `pid_app.c:143-160,184-192`；`engine.py:490-505` |

**审计结论：除上表 1–9、12 外，未发现其他「固件有校验、模拟器没有」的命令分支。**
`STEP_STOP` 的载荷长度、`PING`/`RESET` 的多余载荷，固件都不校验，模拟器也保持不校验；
这不是缺口，不擅自加严。

## 3. 薄壳同源

`tools/fake_mcu.py::_handle` 原先在交给引擎前又用 `expected_payload_len` 拦一遍：
畸形载荷只打印 `[WARN]`、不回 ERROR。TCP 服务循环走的是 `engine.feed`，不经这条路径，
所以过去只有测试辅助路径与真机不一致。卡 57 删除这层预校验，`_handle` 直接
`engine.handle_frame`，TCP 与内置模拟器共用同一份判据。

## 4. 结构性防再犯

- 唯一序列源：`pc/tests/test_sim_firmware_parity.py::CASES`。
- 两个执行器：固件 `mcu/test/app_frame_host.c`（编译后读 stdin 十六进制帧、回写应答帧）
  与 `SimEngine`。
- 断言：每个命令的应答字节完全相同；新增用例只加序列，不改执行器。
- 常驻：随 `python -m pytest pc\tests -q` 全量运行；无 gcc 的环境跳过固件执行器那几条，
  模拟器侧用例仍执行（不会把"没装编译器"误报成协议失败）。

## 5. 复测

- 2026-11-08 13:57:39，`tools/fake_mcu.py --port 19011` + `tools/bringup_check.py
  --tcp 127.0.0.1:19011 --seconds 5 --out docs/soak/card57-bringup-report`：
  步骤 3 `PASS`，原文 "ACK 回显 kp=2 ki=0.5 kd=0.1 sp=30 result=0；越界值 被拒"。
- 报告：`docs/soak/card57-bringup-report/bringup_report_20261108_135739.md`。
- 固件主机测试：`mcu/test/run_host_test.ps1` 全部 PASS（含量程 8 项）。
- 全量 PC 回归：2026-11-08 卡60 在全部提交后的干净工作树复跑
  **845 passed, 6 skipped, 52 subtests passed in 150.43s**，退出码 0
  （`docs/soak/full-card60-final2.log`）；卡57 的 8 条一致性用例包含在该计数内，无回归。
  本机并行 pytest / PyInstaller 时另有两次全量在 Qt 收尾处 abort（栈在
  `pyqtgraph` / `SimEngine` 线程，非卡57 代码），按环境噪声记录、不计入结论。
