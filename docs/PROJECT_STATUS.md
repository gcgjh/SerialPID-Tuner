# 项目状态（30 秒版）

> 2026-11-08 · 版本 **0.2.4** · 分支 `master` · **不发布、不推 tag、不出安装页**
>
> 2026-11-17 卡80 复核：串口仍为 **0**，ESP32 板未插回；`real_session.py` 干跑退出码 0，
> 真机五段仍待插板。0.3.0 路线图排序主人未在本次会话确认，**保持草案**。
>
> 下一阶段规划见 [ROADMAP.md](ROADMAP.md)（0.3.0 草案：四方向取舍、不做清单、前置条件；
> 排序权在主人，确认前不作为出卡依据）。

## 一句话

PC 上位机与内置模拟器可用；**ESP32 是当前唯一跑通的真机路线**，首联第 1–5 步 PASS、闭环稳态误差约
1/1600；STM32H750 工程保留但**挂起**（USART1 修正版未回烧，WCH-Link 不在位）。
0.2.4 做辨识与体验收口：瞬态自动辨识、IMC 模型基整定（闭环两步法标实验性）、
B-01 三态与 B-05 曲线显隐 / 事件日志导出进版；按用户决策**不挂 GitHub Release**，
`dist/` 只本地重打 v0.2.4 产物。

## 关键数字

| 项 | 值 |
| --- | --- |
| PC 回归 | v0.2.4 发布快照：**951 passed / 6 skipped / 52 subtests / 退出码 0**（176.19 s，`docs/releases/v0.2.4.md`；干净 worktree，构建时 HEAD `3adbffa`）。卡71 后当前工作区：**971 passed / 6 skipped / 52 subtests / 退出码 0**（161.46 s，`docs/soak/card71-b21-full.log`；含并行任务新增用例） |
| 版本来源 | `pc/serialpid/__init__.py` = `0.2.4`，三处已对齐（包 / `scripts/version_info.txt` / README）；FileVersion / ProductVersion `0.2.4.0` |
| 开放缺陷 | B 类 **3** 条（B-02、B-06、B-07）；P 类 **5** 条；已修复 **24** 条（均带提交号 / 覆盖用例）；严重度 低 3 / 中 0 / 高 0。B-13 / B-23 观察中，不计开放；B-21 已由卡71 修复（测试基础设施，Qt DeferredDelete 收口） |
| 辨识（稳定部分） | 整段辨识 + 瞬态自动检测 / 截窗 / 报告；真机 19.6 min → `not_identifiable`（R² 0.161），878 s → `low_confidence`（K=0.193 / τ_eff=186 s / R² 0.9254）；真机 SP 阶跃正样本**未取得** |
| 辨识（实验性） | 闭环两步辨识（卡67）：模拟器闭环 RMSE 降 95.7%，模拟器日常 R² 0.9849；真机 878 s 反而更差（R² 0.46–0.51，RMSE 降幅 −157%～−169%），仍 `low_confidence`；闭环永不进 `validated` |
| IMC | 算法与界面已落地（`simc` / `rivera`，λ 1/2/3τ），文献算例锁公式；真机定性模型 IMC 三档超调 0%、调节时间 577/1145/1586 s；**仅 PC 模拟器验证，真机未验证** |
| 真机 | ESP32：PONG / PID_ACK / 50.00 ms 遥测 / NVS 跨复位全部实测；B-01 的真机 PONG.status 仍 **OBSERVED 缺失**（P-05）；H750：仅 SWD 烧录与一次遥测，八步未完整跑通。**2026-11-17 卡80 复核：串口 0、CH340/WCH-Link 均不在 PnP，板子未插回** |
| 长稳 | 4 h 档完成（0.9 MB/h、渲染比 1.07、坏帧 0）；8 h 档 2.47 h 后用户决策关机中止，**不得写成“8 h 通过”** |

## 辨识能力（本版重点，按置信分级）

- **稳定能力**：FOPDT / SOPDT 整段辨识、瞬态自动检测与截窗、`docs/ident/` 报告导出。
  不可辨识时参数栏为「—」，不硬给数字；闭环结果固定加“供趋势参考”注记。
- **实验性能力**：闭环两步辨识。模拟器上有量化收益，真机 878 s 上是明确反例；
  仅在 `experimental` 标签下可用，**不能直接拿参数去整定真机**。
- **真机考卷结果：未取得，不是通过**。仓库内没有“真机 SP 阶跃 + 足够长响应”CSV，
  卡66 只落前置缺失登记与采集入口；`docs/soak/card66-dryrun*-transients.md` 的
  3 次瞬态来自 TCP 模拟器，报告已标“非真机”，不得引用为真机验证。
- 给非开发者的两句话：它从一段 CSV 里估算对象的增益、时间常数和延迟，并明确标出
  模型可不可信；不可信就不给参数。它把“对象是什么脾气”从老师傅的手感变成可复查的
  数字，同时避免拿一个好看的假模型去整定真机。

## 真机路线

- **主：ESP32（`mcu/esp32/`）**
  - 首联证据：`docs/esp32_report_20261107_210212.md`（1–5 PASS，3b 的 `Kp=1e9` 缺口已由卡57 修复，模拟器/固件量程对齐）。
  - 第 5/6/8 步的培训式入口：`tools/bringup_wizard.py`（逐条回车 + 自动留证 + 回填 §8.3，见 `docs/bringup.md` §8.4）。
    **真机三步仍未走过**：2026-11-17 卡80 复核 `serial.tools.list_ports.comports()` 为 0，PnP 无 CH340/WCH-Link；
    用户确认无传感器/执行器。目前只有 TCP 模拟器自测（`tools/real_session.py` 2026-11-17 干跑退出码 0，
    报告标“非真机”，判 OBSERVED/SKIP，不给 PASS）。
  - 刷机：`esptool` 三段写入 + `--before=no-reset`；CH340 `VID:PID=1A86:7523`，不写死 COM 号。
- **备：H750（`mcu/h7_board/`）**
  - 已修两处 USART1 初始化（`USART1SEL=D2PCLK2`、检查 `HAL_UART_Receive_IT` 返回值），SIM 重编 16,948 B / 0 警告。
  - 恢复条件：插回 WCH-Link（`1A86:8011`），`pyocd flash -t stm32h750xx --erase sector` 回烧后重跑
    `docs/bringup.md` §3 第 1–3 步。

## 本版明确没做 / 暂停项

- **不做 GitHub Release / 不推 tag / 不出分发页**：只本地重打
  `dist/SerialPID-Tuner-v0.2.4.exe`（2026-11-08 18:00:38，53.0 MB，SHA-256
  `fca9510cdbe694efa8fc78022915daeb6431e1a981aa6d72e36e035e087811c8`），
  稳定名副本 `dist/SerialPID-Tuner.exe` 同一次构建；`dist/` 被 `.gitignore` 忽略，
  产物不入库，报告见 `docs/releases/v0.2.4.md`。
- **真机 SP 阶跃考卷没取得**：卡66 只落前置缺失登记与采集入口；不拿模拟器 / TCP 数据冒充真机。
- **闭环两步法不默认启用**：只在 `experimental` 标签下、由人手动跑；日常低激励数据不升级。
- **8 h 档没有重跑**：按用户决策关机中止，B-09 用 2.47 h 中断样本 + 4 h 档 + 30 min 分代三证同向
  判无罪；不得写成“8 h 通过”。
- **AI 接入只在模拟器上跑通**：`tools/ai_tune_demo.py` 对真实 API（8321）跑过两轮；真机整定、
  `/api/step` 仍恒 `501`。
- **MCU 端测试暂停**：按用户决策不计入 PC 全量；固件 host_test 与 ESP32 构建在卡55 / 69 留档。
- **H750 挂起**：WCH-Link 不在位，USART1 修正版未回烧。

## 下一步（按优先级）

1. **拿到真机 SP 阶跃 CSV**（卡66 的采集入口）：先把“真机开环模型”这张考卷做完，
   再决定两步法是否值得从实验性升级；没有这份数据，所有真机辨识结论都只能写“未确认”。
2. **真机前置**：插回 ESP32 板或 H750 的 WCH-Link，推进 P-05 / P-01；B-01 的真机
   PONG.status 只有在这一步才能从“代码已修”变成“实测 OBSERVED”。
3. **B-07** 命令级 ACK 超时：心跳只覆盖链路死活，固件收命令不回 ACK 时界面不会单独报
   “应答超时”；建议落在 `main_window` 下发路径的一次性定时器。
4. **B-02** 待硬件选型：实物引脚 / 传感器 / 执行器接口与标定值未定，拍板后回填 `docs/wiring.md`。
5. 8 h 档不再续跑；如需新的长稳结论，另起一轮完整 8 h，不以本次中断样本冒充。

## 证据入口

- 发布报告：`docs/releases/v0.2.4.md`（产物哈希、鲜度、冒烟、自检）
- 首联与路线：`docs/bringup.md`（§0 盘点 / §8.1 / §9）
- 辨识：`docs/IDENTIFICATION.md`；瞬态报告 `docs/ident/*-transients.md`；两步法 `docs/ident/closed-loop-c67.md`
- IMC：`docs/IMC_TUNING.md`；界面说明 `docs/user_guide.md` §9.4
- 缺陷：`docs/BUGS.md`（当前 3 / 5 / 23）；变更：`docs/CHANGELOG.md`
- 长稳：`docs/SOAK_TEST.md`、`docs/soak/soak-4h-20261107-1934.md`、
  `docs/soak/soak-8h-20261107-1934-interrupted.md`
- 案例：`docs/CASE_STUDY.md`（§4.2 辨识演进）；索引：`docs/INDEX.md`
