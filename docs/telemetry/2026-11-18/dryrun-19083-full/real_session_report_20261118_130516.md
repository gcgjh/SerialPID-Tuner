# 真机会话整合执行包报告（卡72）

- 生成时间：2026-11-18 13:05:56
- 模式：**非真机（TCP 离线模拟器，仅验证脚本）**
- 链路：`tcp://127.0.0.1:19083`
- 操作人：卡83干跑
- 会话文件：`docs\telemetry\2026-11-18\dryrun-19083-full\real_session_20261118_130516.json`
- 前置：{"pong": true, "fw_ver": 2, "fw_major": 0, "fw_minor": 2, "status": 1, "sp": 25.0, "pv": 19.262588500976562, "out": 21.155107498168945, "frames": 59, "t_wall": "2026-11-18 13:05:19"}
- 原 PID：**未记录**（第 3 段覆盖后无法自动回滚）
- 收尾回写：SP=已恢复；PID=未回滚

> **非真机链路**：以下全部只能判 OBSERVED/SKIP，不能当物理 PASS，不能把模拟器数字贴进 §8.3 的 PASS 行。

## 五张历史卡验收表（一次回填）

| 历史卡 | 验收项 | 判定 | 实测证据 | 人工确认人 / 时间 |
| --- | --- | --- | --- | --- |
| 卡34/48/59 | 八步 1–8（5/6/8 向导、7 阶跃） | OBSERVED | 1 UART 回环=SKIP；2 心跳 PONG=OBSERVED；3 参数下发 ACK=OBSERVED；4 遥测节拍=OBSERVED；5 反馈 PV=SKIP；6 输出 OUT=SKIP；7 闭环阶跃=OBSERVED；8 掉电重启=SKIP | 卡83干跑 / 2026-11-18 13:05 |
| 卡66 | 真机阶跃考卷 32→40→32 | OBSERVED | 220 行；`card72_step_20261118_130516.csv` | 卡83干跑 / 2026-11-18 13:05 |
| 卡68 | IMC 参数真机验证（OBSERVED） | OBSERVED | 259 行；模型 low_confidence | 卡83干跑 / 2026-11-18 13:05 |
| 卡69 / B-01 | PONG.status 三态 | OBSERVED | IDLE → RUNNING → STEPPING → RUNNING | 卡83干跑 / 2026-11-18 13:05 |
| aada70a | H750 USART1 修正回烧（可选） | SKIP | 低优先级可选；WCH-Link 不在位，本会话默认不做 | 无（未执行） |

## 第 1 段：八步明细

| 步 | 判定 | 实测证据 | 差异 / 下一步 |
| --- | --- | --- | --- |
| 1 UART 回环 | SKIP | 未传 --loopback（TX-RX 未短接） | 需要时把 TX-RX 短接后用 --only 1 重跑 |
| 2 心跳 PONG | OBSERVED | fw_ver=0x02（v0.2）status=1（RUNNING（运行）） | 非真机链路：协议通路成立，但不能当物理 PASS |
| 3 参数下发 ACK | OBSERVED | ACK 回显 kp=2 ki=0.5 kd=0.1 sp=30 result=0；越界值 被拒 | 非真机链路：协议通路成立，但不能当物理 PASS |
| 4 遥测节拍 | OBSERVED | 60 帧 / 3s；固件 t_ms 间隔均值 50.15ms 抖动 1.0ms；PC 侧收帧间隔 50.3ms 抖动 10.6ms | 非真机链路：协议通路成立，但不能当物理 PASS |
| 5 反馈 PV | SKIP | 无传感器/无可改变被测量，未执行 | 接传感器后用 --only 1 重跑（卡59 已确认当前无硬件） |
| 6 输出 OUT | SKIP | 用户按 s 跳过（负载安全原因未驱动执行器） | 需要时用 --only 6 单独重走 |
| 7 闭环阶跃 | OBSERVED | 事件 [1, 2]；SP 30.00 → 峰值 50.00；RUNNING→DONE 5031ms（设定保持 5000ms）；PV 峰值 41.65 | 非真机链路：协议通路成立，但不能当物理 PASS |
| 8 掉电重启 | SKIP | TCP 离线模拟器不能断电，第 8 步不适用（模拟器状态在进程内存里，重启验证没有意义） | 接真机时用 --port COMx 重走 |

## 第 2/3/4 段明细

### 2 阶跃考卷

- 判定：OBSERVED
- 数据：`docs\telemetry\2026-11-18\dryrun-19083-full\card72_step_20261118_130516.csv`

### 3 IMC

- 判定：OBSERVED
- 数据：`docs\telemetry\2026-11-18\dryrun-19083-full\card72_step_20261118_130516.csv`
- 辨识：`{"status": "not_identifiable", "kind": null, "params": null, "r2": 0.306941, "rmse": 2.227312, "n": 222, "dt_s": 0.05, "smooth": 5, "segment": {"source": "out_step", "rows": 222, "duration_s": 11.05, "t_step_s": 0.0, "delta_u": null, "delta_y": null, "closed_loop": false, "baseline_end_s": null, "response_end_s": null, "truncated": false, "transient_index": null, "notes": []}, "models_tried": [{"kind": "FOPDT", "gain": 0.496421, "tau1_s": 1.0719, "tau2_s": 0.0, "delay_s": 0.15, "tau_eff_s": 1.15, "r2": 0.30694, "rmse": 2.22731, "aic": 361.55, "n": 222}, {"kind": "SOPDT", "gain": 0.501203, "tau1_s": 0.1596, "tau2_s": 1.0841, "delay_s": 0.05, "tau_eff_s": 1.2, "r2": 0.30723, "rmse": 2.22686, "aic": 363.46, "n": 222}], "notes": ["拟合前做了 5 拍滑动平均"], "reason": "拟合优度太低（R²=0.307 < 0.45），不硬给参数"}`
- IMC：`{"mode": "PID", "kp": 2.236326125643731, "ki": 0.01574877553270233, "kd": 0.0, "ti": 142.0, "td": 0.0, "lam": 284.0, "form": "simc", "source": "imc"}`
- 降级：True；辨识状态不可用，不给整定建议（status=not_identifiable）。请先补一次开环阶跃再重新辨识。
- 实测：`{"samples": 259, "sp_min": 25.0, "sp_max": 30.0, "pv_before": 18.3614, "pv_after": 20.3335, "pv_peak": 28.9228, "overshoot_pct": 0.0, "final": 20.3335, "delta": 1.9722}`

### 4 PONG

- 判定：OBSERVED
- 三态序列：`[{"name": "RESET", "status": 0, "raw": "0200"}, {"name": "PING-after-reset（首拍后）", "status": 1, "raw": ""}, {"name": "PING-after-step-start", "status": 2, "raw": ""}, {"name": "PING-after-step-stop", "status": 1, "raw": ""}]`
- 阶跃事件：`[[2027.943, 1]]`

## 收尾

- 原始帧：`real_session_frames_20261118_130516.jsonl`
- 遥测 CSV：`real_session_telemetry_20261118_130516.csv`
- 该报告可直接作为 `docs/bringup.md` §8.5 的会话记录；PASS 行才可贴进 §8.3，非真机/OBSERVED 不得贴成 PASS。
