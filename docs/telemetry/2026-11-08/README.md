# 2026-11-08 会话归档 · 卡72 离线干跑

> **本目录没有真机数据。** 这里全部是 `tools/fake_mcu.py` 的 TCP 模拟器输出，
> 只证明 `tools/real_session.py` 的五段流程、断点状态、CSV/报告落盘能跑通。
> 按 `docs/bringup.md` §8.3 / §8.5 的口径，模拟器数据**只能判 OBSERVED/SKIP，
> 不能判 PASS，也不能贴进 §8.3 的 PASS 行**。

## 为什么只有离线数据

- 本机 `serial.tools.list_ports.comports()` 返回 **0 个串口**；
- 用户确认当前**无传感器、无执行器**；
- 因此卡 72 的真机段（插板跑五段、五张历史卡验收表回填、真机 OBSERVED）
  在本轮**未执行**，只能如实登记。恢复条件见 `docs/bringup.md` §8.5。

## 这次跑的是什么

```powershell
python tools/fake_mcu.py --port 19024
python tools/real_session.py --tcp 127.0.0.1:19024 `
  --out docs\telemetry\2026-11-08\dryrun-19024 `
  --baseline 2 --hold 4 --tail 1 --telemetry 3 --imc-hold 3 `
  --answers answers.txt
```

- 退出码 **0**（五段没有 FAIL；第 5/6/8 步按 SKIP，不驱动执行器）。
- 前置：PONG `fw_ver=0x02`、`status=1`；SP=25.00 / PV≈19.31 / OUT≈21.20。
- 第 2 段：SP 32 → 40 → 32，**220 行**，产物列名 `pc_time_s,t_ms,SP,PV,OUT,err`。
- 第 3 段：短窗口数据 `not_identifiable`，按卡面降级到定性模型
  （K=0.193 / τ=142 s / L=45 s，`low_confidence`）；下发后只判 **OBSERVED**。
- 第 4 段：PONG.status 三态序列 `IDLE → RUNNING → STEPPING → RUNNING`；
  非真机链路只判 OBSERVED。

## 文件

| 文件 | 内容 |
| --- | --- |
| `real_session_report_*.md` | 五张历史卡回填表 + 八步明细 + 2/3/4 段明细（**开头标“非真机”**） |
| `real_session_frames_*.jsonl` | 全段原始收发帧 `{t,dir,type,raw}` |
| `real_session_telemetry_*.csv` | 全段遥测六列 |
| `real_session_steps_*.jsonl` | 每步判定、回答、统计 |
| `card72_step_*.csv` | 第 2 段阶跃考卷原始数据 |
| `card72_step_*.json` | 阶跃考卷元数据（SP 序列、事件时刻、行数） |
| `real_session_*.json` | 会话状态（可给 `--only` 断点续跑用） |

## 插板后怎么用

真机补跑命令、回答顺序、回填口径都在 `docs/bringup.md` §8.5。
补跑后把真机报告的 PASS 行贴进 §8.3，OBSERVED/SKIP 留在 §8.5 会话记录里；
本目录的模拟器数字不要复制过去。
