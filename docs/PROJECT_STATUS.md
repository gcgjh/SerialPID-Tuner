# 项目状态（30 秒版）

> 2026-11-08 · 版本 **0.2.2** · 分支 `master` · **不发布、不推 tag、不出包**

## 一句话

PC 上位机与内置模拟器可用；**ESP32 是当前唯一跑通的真机路线**，首联第 1–5 步 PASS、闭环稳态误差约
1/1600；STM32H750 工程保留但**挂起**（USART1 修正版未回烧，WCH-Link 不在位）。
0.2.2 只做版本收口：提交、CHANGELOG、版本号三处对齐，不做 Release。

## 关键数字

| 项 | 值 |
| --- | --- |
| PC 回归 | **593 passed / 6 skipped / 52 subtests**（100.89 s，`docs/soak/pytest-022.log`） |
| 版本来源 | `pc/serialpid/__init__.py` = `0.2.2`，三处已对齐（包 / `scripts/version_info.txt` / README） |
| 开放缺陷 | B 类 **8** 条、P 类 **5** 条；无高危 |
| 真机 | ESP32：PONG / PID_ACK / 50.00 ms 遥测 / NVS 跨复位全部实测；H750：仅 SWD 烧录与一次遥测，八步未完整跑通 |
| 长稳 | 4 h 档已完成（斜率 0.9 MB/h、渲染比 1.07、坏帧 0）；8 h 档 23:34 起跑，约 07:35 结束 |

## 真机路线

- **主：ESP32（`mcu/esp32/`）**
  - 首联证据：`docs/esp32_report_20261107_210212.md`（1–5 PASS，3b 记录 `Kp=1e9` 被接受的已知缺口）。
  - 刷机：`esptool` 三段写入 + `--before=no-reset`；CH340 `VID:PID=1A86:7523`，不写死 COM 号。
- **备：H750（`mcu/h7_board/`）**
  - 已修两处 USART1 初始化（`USART1SEL=D2PCLK2`、检查 `HAL_UART_Receive_IT` 返回值），SIM 重编 16,948 B / 0 警告。
  - 恢复条件：插回 WCH-Link（`1A86:8011`），`pyocd flash -t stm32h750xx --erase sector` 回烧后重跑
    `docs/bringup.md` §3 第 1–3 步。

## 本版明确没做

- **不做 Release / 不推 tag / 不出安装包**：`dist/` 仍是 v0.2.1 产物，0.2.2 以源码为准。
- **MCU 端测试暂停**：卡 46 量程校验、卡 48 真机收官顺延；B-11 不在本版修。
- **AI 接入服务未验收**：`docs/AI_API.md` 是冻结的规范；`pc/serialpid/api/` 与
  `gui/api_bridge.py` 是未提交草稿，未过服务端用例；`tools/ai_tune_demo.py` 只能对桩/自建服务跑，
  不能当“上位机已可连接”的说明书。
- **8 h 长稳未收尾**：半截 CSV 不进版本历史；B-09 定罪等它跑完。

## 下一步（按优先级）

1. 等 8 h 长稳结束，读 `docs/soak/soak-8h-*.md` 给 B-09 定罪（启动期收敛 vs 真泄漏）。
2. 若继续 H750：插回 WCH-Link，回烧修正版，重跑首联第 1–3 步。
3. 若继续 AI 通道：给 `pc/serialpid/api/server.py` 与 `gui/api_bridge.py` 补服务端/接线用例，
   跑通后再把 `docs/AI_API.md` 从“规范”转“可用”。
4. 修 B-11：在 `pid_app` 的 `PID_SET` 入口加量程校验（两条硬件路线同源）。

## 证据入口

- 首联与路线：`docs/bringup.md`（§0 盘点 / §8.1 / §9）
- 缺陷：`docs/BUGS.md`；变更：`docs/CHANGELOG.md`
- 长稳：`docs/SOAK_TEST.md`、`docs/soak/soak-4h-20261107-1934.md`
- 案例：`docs/CASE_STUDY.md`；索引：`docs/INDEX.md`
