# 项目状态（30 秒版）

> 2026-11-08 · 版本 **0.2.3** · 分支 `master` · **不发布、不推 tag、不出安装页**

## 一句话

PC 上位机与内置模拟器可用；**ESP32 是当前唯一跑通的真机路线**，首联第 1–5 步 PASS、闭环稳态误差约
1/1600；STM32H750 工程保留但**挂起**（USART1 修正版未回烧，WCH-Link 不在位）。
0.2.3 做版本收口：B-09 长稳关案、API 生命周期收口、CHANGELOG / 版本三处对齐，并按用户决策
**不挂 GitHub Release**；`dist/` 只本地重打 v0.2.3 产物。

## 关键数字

| 项 | 值 |
| --- | --- |
| PC 回归 | **926 passed / 6 skipped / 52 subtests / 退出码 0**（卡68 复跑，164.24 s，**干净 worktree**：HEAD `ee5e479`（卡62）+ 仅卡68 的改动 → 无回归；本卡新增 IMC 算法 15 例 + IMC 面板 9 例，净增 24 例）。带并行在途改动的工作区同一时刻跑出 935 passed / **1 failed** / 160.71 s，那 1 例 `test_fake_mcu_thin::test_tcp_entry_returns_same_pong_bytes` 的字节差异落在 PONG 状态位，由在途 B-01（`sim/engine.py` 新增 IDLE）引起，**非卡68 引入**，干净树上不存在 |
| 版本来源 | `pc/serialpid/__init__.py` = `0.2.3`，三处已对齐（包 / `scripts/version_info.txt` / README） |
| 开放缺陷 | B 类 **5** 条、P 类 **5** 条；无高危、无中危（B-13/B-21/B-23 观察中，不计开放；B-21 与 B-20 非同源；B-22 已由卡61 修复） |
| 真机 | ESP32：PONG / PID_ACK / 50.00 ms 遥测 / NVS 跨复位全部实测；H750：仅 SWD 烧录与一次遥测，八步未完整跑通 |
| 长稳 | 4 h 档完成（0.9 MB/h、渲染比 1.07、坏帧 0）；8 h 档 2.47 h 后用户决策关机中止，满载后 0.96 MB/h、末 30 min 0.49 MB/h，B-09 三证同向判无罪 |

## 真机路线

- **主：ESP32（`mcu/esp32/`）**
  - 首联证据：`docs/esp32_report_20261107_210212.md`（1–5 PASS，3b 的 `Kp=1e9` 缺口已由卡57 修复，模拟器/固件量程对齐）。
  - 第 5/6/8 步的培训式入口：`tools/bringup_wizard.py`（逐条回车 + 自动留证 + 回填 §8.3，见 `docs/bringup.md` §8.4）。
    **真机三步仍未走过**：现场 `serial.tools.list_ports.comports()` 为 0，用户确认无传感器/执行器；
    目前只有 TCP 模拟器自测（报告标"非真机"，判 OBSERVED/SKIP，不给 PASS）。
  - 刷机：`esptool` 三段写入 + `--before=no-reset`；CH340 `VID:PID=1A86:7523`，不写死 COM 号。
- **备：H750（`mcu/h7_board/`）**
  - 已修两处 USART1 初始化（`USART1SEL=D2PCLK2`、检查 `HAL_UART_Receive_IT` 返回值），SIM 重编 16,948 B / 0 警告。
  - 恢复条件：插回 WCH-Link（`1A86:8011`），`pyocd flash -t stm32h750xx --erase sector` 回烧后重跑
    `docs/bringup.md` §3 第 1–3 步。

## 本版明确没做

- **不做 GitHub Release / 不推 tag / 不出分发页**：已只本地重打
  `dist/SerialPID-Tuner-v0.2.3.exe`（2026-11-08 14:28:52，55,473,151 B，SHA-256
  `0bb87911…f3840`，FileVersion/ProductVersion `0.2.3.0`），旧 v0.2.1 产物已清掉；
  `dist/` 被 `.gitignore` 忽略，产物不入库，报告见 `docs/releases/v0.2.3.md`。
- **8 h 档没有重跑**：按用户决策关机中止，B-09 用 2.47 h 中断样本 + 4 h 档 + 30 min 分代三证同向
  判无罪；**不得写成“8 h 通过”**。
- **AI 接入只在模拟器上跑通**：`tools/ai_tune_demo.py` 已对真实 API（8321）跑完
  「读 → 判 → 写 → 等 ACK → 观察 → 回滚 → 报告」两轮，回滚在工况突变注入下真实生效
  （`docs/ai_tune/`）；真机整定、`/api/step` 仍恒 `501`。
- **MCU 端测试暂停**：按用户决策不计入 PC 全量；卡55 固件量程与 `fw_ver` 修复已在 host_test 留档。

## 下一步（按优先级）

1. 若继续 H750：插回 WCH-Link，回烧修正版，重跑首联第 1–3 步。
2. 若继续 AI 通道：把 `docs/AI_API.md` 从“模拟器已验证”扩到真机验证记录，并补真机整定。
3. 修 B-07 / B-05 剩余体验项：命令级 ACK 超时、事件日志落盘与多曲线显隐；B-11 模拟器量程已由卡57 收口，不再列入。
4. 8 h 档不再续跑；如需新的长稳结论，另起一轮完整 8 h，不以本次中断样本冒充。
5. 若要"先辨识再整定"：在阶跃面板跑一次 SP 阶跃（`STEP_START`），用
   `python -m serialpid.ident` 出 FOPDT/SOPDT 模型，再按 IMC / Lambda 算初值。
   **卡68 已落地**：Z-N 面板第三个页签「模型基 · IMC」支持手填 / 一键带入最近辨识结果 /
   定性模型三种输入，λ 快中慢三档，带置信标注与延迟 ±50% 区间，并与同一模型的 Z-N
   建议并排对比；只到"建议"，不自动下发。模拟器实测见 `docs/IMC_TUNING.md`
   （真机未验证，现场无传感器/执行器）。
   日常闭环数据只会得到 `low_confidence` 或 `not_identifiable`，不要硬用。
   口径见 `docs/IDENTIFICATION.md`。

## 证据入口

- 首联与路线：`docs/bringup.md`（§0 盘点 / §8.1 / §9）
- 辨识：`docs/IDENTIFICATION.md`；真机导出 `docs/ident/`
- 缺陷：`docs/BUGS.md`；变更：`docs/CHANGELOG.md`
- 长稳：`docs/SOAK_TEST.md`、`docs/soak/soak-4h-20261107-1934.md`、
  `docs/soak/soak-8h-20261107-1934-interrupted.md`
- 案例：`docs/CASE_STUDY.md`；索引：`docs/INDEX.md`
