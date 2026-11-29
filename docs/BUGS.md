# BUG 与已知问题清单

状态口径：**已修复**＝代码或文档里已改正，且给出**提交号 + 覆盖用例**（纯文档 / 长稳类用提交号 + 归档证据）；
只有文件行号或只有用例名算"单引证"，不关闭。**仍存在**＝当前代码里仍能复现，保留不划掉；
**待真机确认**＝依赖硬件决策或真机验证，主机侧无法闭环；**观察中**＝有数据 / 可复现路径但样本不足以定性，见「二·A」，不计开放缺陷。

清账记录：2026-11-07，card39「BUGS 清账：全部条目逐条核对与关闭」。做法是**先取证、
再判定、最后才动文档**：每条都落到当前代码的文件与行号、用例函数名，判完三态才落笔。
"仍存在"是本轮的正常结论之一，不为了清零而把残留问题写成已修复。

取证基线（本轮实测，2026-11-07）：

- PC 全量：`python -m pytest pc/tests -q`（`QT_QPA_PLATFORM=offscreen`）→
  **547 passed, 6 skipped, 52 subtests passed in 43.66s**（工作区同时挂着其它并行任务的未提交
  用例，数字含它们；清账开始时同一命令为 525 passed，差出的部分是并行任务新增的用例）
- 清单自洽守护：本轮新增 `pc/tests/test_bug_list_consistency.py`（5 项，已并入上面的全量计数），
  断言"同一条不跨表重复、开放项必标级别、已修复项必带引证、第五节统计与三张表对得上"
- MCU 主机：`pwsh -NoProfile -File mcu/test/run_host_test.ps1` → 全部 PASS
  （`mcu/test/run_host_test.ps1:23` 以 `-Wall -Wextra` 编译，输出零 warning）
- 引证口径：v0.1 之前的多轮修复在仓库里被压缩进提交 `6871a08`（v0.1 仓库收尾），
  `git log -S` 对早期文件一律指向它，无法再拆出单条修复提交。因此每条以
  **当前文件行号 + 用例名（本轮实跑通过）**为主要引证，提交号只作辅助。

复核记录：2026-11-07 19:56，card44「BUGS 清账执行（复核 + 补登）」。卡39 已于 19:15
完成清账（`docs/BUGS.md` 最后写入时间即该轮），故本卡按"复核 + 补充新增问题"走，
**不重做、不覆盖**卡39 的判定；只做三件事：逐条复核证据是否仍可查、把新出现的问题补登、
把与功能对照清单冲突的地方对齐。

复核取证（本轮实跑，2026-11-07）：

- PC 全量：`python -m pytest pc/tests -q` → 首轮 **566 passed + 1 failed**（19:37 复跑，
  失败项是本轮认定的 B-12 偶发断言，非实现缺陷）；改断言后同一条件（4 h 压测并行）复跑
  **567 passed, 6 skipped, 52 subtests passed in 64.09s**（`docs/soak/full-run4.log`）
- 引证用例定点复跑：`test_ui_defects.py` + `test_comm_disconnect.py` + `test_param_preset_ui.py`
  + `test_bug_list_consistency.py` → **67 passed in 2.82s**
- MCU 主机侧：`pwsh -NoProfile -File mcu/test/run_host_test.ps1` → **全部 PASS**（19:57）
- 产物：`dist/SerialPID-Tuner-v0.2.1.exe` 55,378,988 字节（52.8 MB），SHA-256
  `9d99294634d87864412a02e330d8389f5c35391111a474636d9fb4164e457d6b`，
  与 `docs/releases/v0.2.1.md` 一致（旧清单里记的 `962928d9…` 已被重建产物取代，见 P-04）
- 串口：19:56 `serial.tools.list_ports.comports()` → `[]`（清账时记录的 `COM5` 已不在，
  P-05 前置条件回到"需插板"，见 P-05）
- 与功能对照清单交叉核对（`docs/FEATURES.md`，卡40 产出）：
  清单里没有任何一条把 B-05 的"多曲线显隐 / 错误日志落盘"、B-07 的"命令级 ACK 超时"、
  B-01 的"IDLE 状态"写成已实现，**不存在"已实现却说未实现"的矛盾**；
  反过来发现清单漏了卡38 新增的 `tools/soak_test.py`（已补一行）。此项核对反过来也印证
  **卡65 当时**这三条仍是真缺口；其中 B-01 / B-05 已由卡69 补齐，B-07 仍是真缺口。

清账记录：2026-11-08，card65「BUGS 批量清账：关闭已修、核实存疑、登记新账」。本轮以
`docs/soak/card56-final3.log` 的 `845 passed / 6 skipped / 52 subtests passed`（exit 0）
为回归基线，逐条按**当前代码 + 提交号 + 覆盖用例**复核；关闭项必须双引证，没有代码改动的
B-01 / B-05 / B-07 在卡65 当时没有代码改动，明确保持开放（B-01 / B-05 后由卡69 关闭）。
B-21 与 B-20 **不同根因**（卡65 判定）；B-21 已由卡71 定性并修复，移入第一节。

## 一、已修复（附引证）

| 编号 | 现象 | 根因 | 处置与引证（提交 / 文件 / 用例） |
| --- | --- | --- | --- |
| F-01 | MCU `PONG.status` 与 PC 冻结枚举对不上 | 固件按位掩码实现，协议冻结口径为枚举（0 空闲 / 1 运行 / 2 阶跃中） | 改为枚举取值，NVM 故障改走 ERROR 帧上报、不再占状态位。引证：`mcu/Src/pid_app.c` `app_status()`；`mcu/test/app_host_test.c:124-126`「PONG 类型 0x02 / 载荷 2 字节 / status=RUNNING」本轮 PASS；入库提交 `6871a08` |
| F-02 | 阶跃事件相位语义与上位机不一致 | 固件 `STEP_EVENT.phase` 与 PC `StepPhase` 错位（开始 / 保持结束 / 中止） | 对齐为 0 空闲 / 1 运行中 / 2 完成，中止与手动停止回空闲。引证：`mcu/test/app_host_test.c:156-157`「EVENT 类型 0x32 / phase=RUNNING」与 `:177-179`「保持结束后回 STEP_EVENT(DONE) / 阶跃结束后退出开环」本轮 PASS；提交 `6871a08` |
| F-03 | fuzz 用例帧计数正确但 type/len/payload 错位 | 黄金向量按构造顺序记录，真帧被随机垃圾流插入后流内顺序已变 | 生成器改为由 PC `FrameDecoder` 回采流内 `(type, payload)` 作为真值表再生成头文件。引证：`tools/gen_protocol_vectors.py`（真值来源与 PC 解码器同源）+ `mcu/test/golden_vectors.h`；`mcu/test/host_test.c:110 test_parser` 本轮 PASS（含「ERROR 帧」用例）；提交 `6871a08` |
| F-04 | `pid_app.c` 编译告警：`app_send_type` 静态函数未使用 | 重构后遗留死代码 | 删除该函数，`-Wextra` 下零告警。引证：提交 `6871a08`；覆盖入口 `mcu/test/run_host_test.ps1:23` 的 `-Wall -Wextra` 编译 + `mcu/test/app_host_test.c` 全量主机断言，本轮输出零 warning、全 PASS。 |
| F-05 | 断流后接收线程不退出：TCP 对端关闭后 `read` 立即返回空字节，空闲超时分支只标记断开、通知上层却不跳出循环，线程忙等烧满一个核；串口路径退化为僵尸线程，每断一次泄漏一个；旧线程收尾还会关掉被重连覆盖的新传输，表现为"刚连上就断"且日志无因 | 超时分支把循环唯一出口堵死；线程回读共享 `self._transport` 造成生命周期错配；连接状态跨线程读写无锁 | 传输对象按参数传入线程、线程只操作本地引用；超时 / 读异常 / 写异常统一走"标记状态 → 通知上层 → 退出循环"；空读计数 + 20ms 节流兜底；收尾先做身份比较，仅当共享字段仍指向自己这份传输才关闭；连接状态加锁；空闲阈值对齐文档 1s；不做自动重连。引证：`pc/tests/test_comm_disconnect.py` 三用例 `test_idle_timeout_drops_and_thread_exits`(:73)、`test_reconnect_cycles_no_thread_growth`(:110)、`test_drop_then_reconnect_keeps_new_connection`(:130) 本轮 PASS；提交 `6871a08` 入库、`3cc77ee` 修正测试口径 |
| F-06 | 畸形帧让主界面静默停更（曲线冻结、无任何提示） | 槽函数直接按类型解包、无载荷长度预检；通信层异常保护只包住"投递信号"，真正解析在主线程事件循环、异常在保护圈外只进 stderr | 解析前按帧类型长度预检（`protocol.payload_error_reason`，数值与 PROTOCOL.md §4 / `PAYLOAD_FMT` 同源，不另抄表）；槽函数外层 try/except 兜底；状态栏常驻"解析异常 N"；ERROR 帧校验声明 msg_len 与载荷实际长度，不匹配按截断处理、不越界读。引证：`pc/tests/test_ui_defects.py` 的 `test_precheck_table_matches_protocol_formats`(:60)、`test_malformed_lengths_rejected`(:73)、`test_valid_payloads_pass_precheck`(:78)、`test_error_declared_len_mismatch_treated_as_truncated`(:88)、`test_malformed_frames_do_not_raise_and_are_logged`(:98)、`test_main_window_survives_malformed_and_unknown_storm`(:279) 本轮 PASS；提交 `6871a08` |
| F-07 | 增益 0–100、SP ±1000 写死在界面 | 参数范围被当作界面细节而非产品配置；旧配置文件未读取 | 新增 `config.py`：范围抽成 `config.json`（`%APPDATA%/SerialPID-Tuner/`，`SERIALPID_CONFIG` 可覆盖），界面按配置生成上下限；下发前数值有限性校验（NaN/Inf/float32）原样保留，防线未拆。引证：`pc/tests/test_ui_defects.py` 的 `test_missing_config_creates_defaults`(:133)、`test_editing_max_takes_effect_after_restart`(:143)、`test_invalid_range_falls_back_with_warning`(:155)、`test_corrupt_config_backs_up_and_falls_back`(:165)、`test_unknown_keys_ignored`(:181)、`test_env_override_for_config_path`(:190)、`test_param_panel_ranges_come_from_config`(:260) 本轮 PASS；提交 `6871a08` |
| F-08 | 未识别帧逐条刷日志，正常信息被顶掉 | 无聚合策略 | 新增 `frame_log.UnknownFrameLogger`：按类型计数，首次一行完整信息，之后每满 100 次或每满 5 秒汇总一行（1000 个未知帧约 10 行 < 15 行）。引证：`pc/tests/test_ui_defects.py` 的 `test_1000_unknown_frames_produce_less_than_15_lines`(:200)、`test_time_based_summary_at_least_every_5s`(:215)、`test_types_counted_separately`(:223)、`test_flush_and_reset`(:239) 本轮 PASS；提交 `6871a08` |
| F-09 | 阶跃分析样本列表长跑无界增长：`StepPanel._samples` 为普通 `List`，只 `append` 不清界；绘图队列（`deque(maxlen=20000)`）与遥测缓冲（`TelemetryBuffer` 20000）均有上限，唯独该分析列表独立于缓冲、无淘汰策略，长跑后样本数与分析遍历 / 内存成本持续上升 | 分析路径未复用定长缓冲，缺上限 | 改为 `deque(maxlen=20000)`（`step_panel.py` 常量 `MAX_SAMPLES`）。引证：`pc/tests/test_ui_defects.py::test_step_panel_samples_bounded`(:325) 本轮 PASS（超限淘汰最旧点、清空归零）；复核绘图队列 / 遥测缓冲 / 日志块数（2000）均已有界，未发现其它无界列表；提交 `6871a08` |
| F-10 | `docs/bringup.md` §3 第 2 步要求 PONG 载荷 `fw_ver=0x01`，与 `mcu/Inc/pid_app.h` 的 `PID_FW_VERSION=2`（0x02）不符；按手册核对会把自己正确的固件判成版本错 | 手册早于固件版本号上调，未同步 | 2026-11-07 改为 `fw_ver=0x02` 并加注核对来源。引证：`docs/bringup.md:146-148`（现写 `fw_ver=0x02` + "2026-11-07 核对修正"注记）、固件常量 `mcu/Inc/pid_app.h:39-40`（`PID_FW_VERSION 2u`）；提交 `0852c70`（`git log -S "fw_ver=0x02" -- docs/bringup.md`）；覆盖用例：`pc/tests/test_comm_loopback.py:42,86`（PONG 回包 `fw_ver=0x02`）、`pc/tests/test_fake_mcu_thin.py::test_sim_default_pong_matches_firmware_version`。同源的模拟器默认值不一致另记 B-08 |
| B-04 | `.gitignore` 与文档曾按「工作区保留 `SerialPID-Tuner.spec`」维护：忽略规则带着相关注释，五份文档把它写成与一键脚本等价的构建入口。实际该文件从未入库，打包完全由 `scripts/build.bat` / `build.sh` 的命令行参数驱动 | 文档给出了不存在的构建入口，`pyinstaller SerialPID-Tuner.spec` 首步即失败，读者容易误判「仓库漏文件」甚至自补一份 spec 造成二次污染 | 已修正：删除失效注释，改为按构建副产物忽略 `*.spec`；五份文档统一为「不以 spec 作为构建入口」。引证：`.gitignore:15-17`（`*.spec` + 说明注释）、`docs/RELEASE_CHECKLIST.md:95`、`docs/development.md:281-283`、`docs/TEST_REPORT.md:75,83-85,138-140`、`docs/CHANGELOG.md:179,185-192`、`docs/TASKS.md:134`；全库 md 已无"以 spec 为入口"表述。提交 `6871a08`（`git log -S "不以 spec 作为构建入口"`） |
| B-03 | `docs/ITERATION.md` 勾选状态滞后：通信层 / GUI / 模拟器等已完成项仍标未完成 | 路线图未随迭代同步，快速迭代后勾选落后于代码 | 本轮已就证同步 `docs/ITERATION.md:22-25`：缩放复位并入已完成项并注明「跟随最新 / 适应全部」，链路质量统计（card28）勾为完成，仍缺的「多曲线显隐 / 错误日志落盘 / 命令级 ACK 超时」保留未勾并指向 B-05、B-07。引证：`docs/ITERATION.md:22-25`（本次改动）+ `pc/serialpid/gui/plot_panel.py:214-215`（工具条按钮）+ `pc/serialpid/link_stats.py`；提交 `a09a5b2`（`git log -S "缩放复位并入已完成项" -- docs/ITERATION.md`）；覆盖用例 `pc/tests/test_plot_panel_ui.py::test_toolbar_has_single_follow_button_and_distinct_status`（工具条「跟随最新 / 适应全部」与自由模式切换）。 |
| B-12 | `test_fifty_reconnects_do_not_grow_resources` 在并发负载下偶发失败（报"仿真线程残留 4 条"） | 断言用**进程级** `threading.enumerate()` 判"没有 SimEngine 线程"，而引擎 `stop()` 是异步收尾：负载下 4 条刚收到停止信号的线程仍在 `sim/engine.py:201` 的 `time.sleep` 切片里，断言时刻正好落在它们退出前——线程栈已取证（卡44 dump 到 `docs/soak/full-run2.log`）。同时刻其余读数与"泄漏"完全矛盾：引擎 weakref 全死、句柄 362→362、线程 44→44、Python 内存 +0.12 MB、信号 receiver 数不变。**结论：产品无缺陷，坏的是测试判据** | **状态：测试判据修正，产品无缺陷**（卡48）。判据从"扫全进程的线程名"改为"本引擎自己的那条线程 `is_alive()`"：`_one_cycle` 在点「断开」**之前**握住 `engine._thread`（`stop()` 会先 `self._thread = None`，断开后引擎已不认识自己的线程，weakref 也问不了），断言用 `pc/tests/async_wait.py::wait_threads_dead` 每 50 ms 轮询一次、上限 3 s，失败信息带 `describe_threads`（名字 / ident / 卡在文件:行）。卡44 的临时 dump 插件已**转正**：`pc/tests/conftest.py::pytest_runtest_makereport` 在任意用例失败时自动追加 `thread dump`（当时线程列表与栈，滤掉 pytest 自身帧）。同批把 `pc/tests/test_comm_disconnect.py` 两处 0.5 s 固定窗口改成 2 s 轮询 + 线程栈（`test_reconnect_cycles_no_thread_growth` 也由按名字改为按线程对象比对），写法统一收在 `pc/tests/ASYNC_ASSERTIONS.md`。**未重跑掩盖**：4 h 压测并行下先复现 2 次失败再改断言（`docs/soak/full-run2.log`、`full-run4.log`）；改后本机全量**连续 10 次 593 passed / 6 skipped / 52 subtests、零失败**（Windows offscreen，在 HEAD 的干净工作树里跑，单次 94–102 s）。引证：提交 `bdd2386`（卡48 判据修正）；覆盖用例 `pc/tests/test_reconnect_resources.py::test_fifty_reconnects_do_not_grow_resources`、`pc/tests/test_comm_disconnect.py` 两处重连用例；`pc/tests/async_wait.py`、`pc/tests/conftest.py`、`pc/tests/ASYNC_ASSERTIONS.md`、`docs/soak/full-run2.log` |
| B-08 | `fw_ver` 三处口径曾不一致：模拟器默认与回环用例沿用 1.0 示例值 `0x10`，固件基线是 `PID_FW_VERSION=2u`（`0x02`），首联第 2 步会把模拟器判成"固件版本不对" | 模拟器/用例的示例值早于固件版本上调，未随 `PID_FW_VERSION` 同步 | **2026-11-08 已修复（卡55）**：`pc/serialpid/sim/engine.py:116` 默认改 `fw_version: int = 0x02`；`pc/tests/test_comm_loopback.py:42` 构造与 `:86` 断言同步改 `0x02`；新增守护用例 `pc/tests/test_fake_mcu_thin.py::test_sim_default_pong_matches_firmware_version` 断言默认 PONG 的 `fw_ver=0x02`。引证：提交 `b052e72`（卡55 固件/模拟器口径统一）；固件唯一真相 `mcu/Inc/pid_app.h:40`（`PID_FW_VERSION 2u`）；`docs/PROTOCOL.md` §6.1 版本表 `v0.2.0 -> 0x02`；`docs/bringup.md` 自测记录已回填"模拟器已按 0x02 对齐"。长期单一来源做法仍留在下轮优化，不在本卡展开 |
| B-11 | 离线模拟器不校验 PID 参数范围：`PID_SET` 收到 `Kp=1e9` 仍回 `PID_ACK(result=0)` 并写入 `engine.kp`，首联脚本离线演练第 3 步必 FAIL，容易被误读成固件问题 | 模拟器夹具未复刻固件量程；内置模拟器与 `tools/fake_mcu.py` 同源 | **2026-11-08 已修复（卡57）**：`SimEngine` 复刻固件 `PID_GAIN_ABS_MAX=1e4` / `PID_SP_ABS_MAX=1e5` / 阶跃幅值与保持时间上限，越界回显旧四值且 `result=1`（PID_SET）/ `ERROR(0x01)`（SP_SET），不再静默接受。引证：固件提交 `b052e72`、模拟器提交 `b59c42d`；固件侧 `mcu/test/app_host_test.c:240-244`（Kp 越界回 `PID_ACK_BAD_PARAM` 且四参全不生效）；`pc/serialpid/sim/engine.py::_param_in_range`；`pc/tests/test_sim_firmware_parity.py::test_sim_rejects_kp_1e9_with_old_values`、`test_firmware_and_simulator_reply_byte_identical` |
| B-22 | 全量串联时 `test_closed_loop_rolls_back_when_worse` 偶发 FAILED（单跑 PASS），失败点在"等待回滚完成 / 读取参数"的即时断言与后台回滚线程之间 | 异步收敛假红（B-12 同型）：主线程同步返回不等于桩 handler 已把回滚写入落完；不是回滚逻辑失效 | **2026-11-08 已修复（卡61）**：桩服务暴露 `rollback_done` 事件并等 `ready` 后才进 accept；回滚判定改 `async_wait.poll_until(timeout_s=3.0)`，失败带写入历史与线程现场；新增 `pc/tests/async_lint.py` 收集期警告与自测。引证：提交 `8609314`（`test(async): 回滚用例改有界轮询并加异步哨兵（卡61）`）；覆盖用例 `pc/tests/test_ai_tune_demo.py::test_closed_loop_rolls_back_when_worse`（:273 起断言）、`pc/tests/test_async_lint.py`；本轮单跑三次均 `1 passed`（10.70–10.79 s，`docs/soak/card65-b22-run1/2/3.log`）；定点连跑十次 **10/10 通过**（`docs/soak/card61-target-ten-summary.txt`）。**全量串联复跑证据（卡61 补）**：干净 worktree `8609314` 上 `853 passed / 6 skipped / 52 subtests`、152.44 s、退出码 0（`docs/soak/card61-recheck04.log`）；随后**连续十次全量 10/10 通过**，每次均 853 passed、退出码 0（`docs/soak/card61-ten-full-success.txt`）。按"测试判据修正，产品无缺陷"关闭 |
| B-01 | `PONG.status` 只有 RUNNING / STEPPING，协议冻结的 `PongStatus.IDLE=0` 无产生路径；上电即 RUNNING，停机后也回 RUNNING | 固件状态机缺“是否进入控制循环”的标志；模拟器与主机断言同源缺失 | **2026-11-08 已修复（卡69）**：`pid_app_t` 新增 `control_enabled` / `stopped`；`app_status()` 三态（阶跃中→2 / 未使能→0 / 其余→1）；`pid_app_tick()` 首拍自动使能（保留上电自运行），`pid_app_stop()` 置 `stopped=true` 后保持 IDLE，有效 `PID_SET` / `SP_SET` / `STEP_START` 才恢复 RUNNING；软复位回 PONG 为 IDLE、下一拍转 RUNNING。模拟器 `SimEngine` 同步 `_reset_state` / `tick` / 三处命令分支 / `_status()` / `describe()`，并新增与 `pid_app_stop()` 对齐的 `stop_control()`。引证：`mcu/Src/pid_app.c::app_status`、`mcu/Inc/pid_app.h`（B-01 注释块）、`pc/serialpid/sim/engine.py::_status`；覆盖用例 `mcu/test/app_host_test.c` 的「首拍前 IDLE」「PID_SET 后 RUNNING」「阶跃中 STEPPING」「stop 后 IDLE + tick 不自行恢复 + SP_SET 恢复 RUNNING」，本轮 `run_host_test.ps1` 两套全 PASS、零告警；`pc/tests/test_sim_engine.py::test_idle_status_before_first_tick_and_reset`、`test_sim_describe_shows_idle_state`，`pc/tests/test_sim_firmware_parity.py` 四组逐字节比对 23 passed。**真机 PONG.status 仍未 OBSERVED**（本机无串口，归 P-05），本条关闭的是“无产生路径”的代码缺陷，不是真机实测结论 |
| B-05 | 曲线显隐与事件日志落盘两项体验缺口 | `plot_panel` 只有「纵轴自动」一个复选框；`log_panel`「导出」只导遥测 CSV，事件只存在于 `QPlainTextEdit` | **2026-11-08 已修复（卡69）**：① `plot_panel` 新增 SP / PV / OUT / ERR 四曲线独立复选框，显隐写入 `config.json` 的 `plot_visibility` 并重启恢复；`err` 真曲线入环形队列第 5 列，导出仍走 `TelemetryBuffer` 全量样本（`csv_export.DEFAULT_FIELDS` 五列不变）；② `log_panel` 新增 2000 条事件环形缓冲与「导出日志」按钮，`export_log_to()` 输出 UTF-8 文本，文件头注明“仅含最近 N 条 / 本次导出 X 条”，每行 `[YYYY-MM-DD HH:MM:SS.mmm] LEVEL 消息`。引证：`pc/serialpid/gui/plot_panel.py`（`_on_curve_visibility_changed` / `_resolve_visibility` / `_persist_visibility`）、`pc/serialpid/config.py`（`plot_visibility` / `DEFAULT_PLOT_VISIBILITY` / `_coerce_visibility`）、`pc/serialpid/gui/log_panel.py`（`EVENT_LIMIT` / `export_log_to` / `_on_clear_log_clicked`）；覆盖用例 `pc/tests/test_plot_panel_ui.py` 4 例、`pc/tests/test_log_export.py` 5 例；本轮 PC 全量 950 passed / 6 skipped / 52 subtests（exit 0），MCU 主机两套全 PASS。**未做文件级滚动日志**（无 `RotatingFileHandler`），落盘是用户手动导出、按环形上限截断；如后续要自动长期留档，另立新卡 |
| B-07 | 命令级应答超时缺失：`comm.py` / `comm_qt.py` / `main_window.py` 只做 `PID_ACK` 编解码，没有针对命令的短生命周期等待；固件收下命令却不回 ACK 时，界面只能靠心跳判死（心跳默认关）或人工从曲线看出没动作。链路级看门狗只回答“链路是否活着”，回答不了“这一条命令有没有被回应” | 下发路径没有命令级等待器，ACK / 事件 / 遥测回显三种确认口径也未区分 | **2026-11-17 已修复（卡77，提交 `7c50d50`）**：`CommCore` 按命令登记短生命周期 `PendingCommand`：`PID_SET` 等 `PID_ACK`（接受/拒绝都算已回应）、`SP_SET` 等 SP 遥测回显（`1e-4` 容差）、`STEP_START` 只等 `StepPhase.RUNNING`；`STEP_STOP` 因幂等停止可能无事件而故意不登记。超时只删记录并回调 `on_ack_timeout`，**绝不自动重发**；默认 2 s、可配 0.5–10 s，写入 `comm.ack_timeout_s`。GUI 链路设置可运行期改档，参数/阶跃面板给三段式提示；API 504 与命令级超时统一为“已下发、结果未知”。离线劣化层新增 `drop_ack`，只吞 `PID_ACK` / `STEP_EVENT`、遥测照常，可稳定复现“设备不回确认”。引证：`pc/serialpid/comm.py`（`COMMAND_EXPECTATIONS` / `_register_pending` / `_matches` / `_note_response` / `_check_ack_timeouts`）、`pc/serialpid/sim/degradation.py`（`drop_ack` / `_ACK_TARGETS` / `ack_swallowed`）、`pc/serialpid/gui/link_settings.py`、`pc/serialpid/gui/param_panel.py::show_ack_timeout`、`pc/serialpid/gui/step_panel.py::show_ack_timeout`；覆盖用例 `pc/tests/test_command_ack.py` 11 例（超时只报一次、不重发、ACK/事件/SP 回显撤销、等待表不累积、吞 ACK 不动遥测、两面板文案、三种等待口径可区分）、`pc/tests/test_fault_ui.py::test_swallowed_ack_surfaces_command_timeout_in_gui`、`pc/tests/test_link_settings.py` 三项配置/运行期改档用例；PC 全量 **995 passed / 6 skipped / 52 subtests**（175.14 s，rc=0）。**未做真机 ACK 时序验证**（本机无串口，归 P-05） |
| B-24 | 2 h 标准长稳跑（卡73）收尾时留下一条假的"定时辨识失败"：`t=7202.9 s`（本轮 2 h 边界之后 2.9 s）报 `读取 /api/status 失败：<urlopen error [WinError 10061] 由于目标计算机积极拒绝>`，被计入辨识成功率（11/12） | `ApiPoller` 的辨识节拍与 `app.quit` 收尾在同一时刻触发：最后一轮辨识在主窗口拆除、API 端口已释放之后才发起 HTTP 请求，必然被拒；不是辨识引擎或 API 端点缺陷（同一轮其余 11 次辨识全部跑通，API 读 2880 次 0 失败） | **2026-11-08 已修复（卡73，长跑工具侧；`pc/serialpid/` 产品代码未改）**：新增 `ApiPoller.past_deadline()`，距本轮结束不足 60 s 不再起新动作（代价是最后一分钟少 12 次 GET）。引证：`tools/soak_test.py::ApiPoller.past_deadline` / `run()` 循环入口；覆盖用例 `pc/tests/test_soak_tool.py::test_poller_skips_actions_in_teardown_window`、`test_poller_without_deadline_never_blocks`；复核跑 `docs/soak/card73-teardown-guard-20261108.*`（118 s 收尾、边界辨识未再发起、34 行 API 事件 0 失败）；主跑证据 `docs/soak/soak-2h-20261108-1900.md`「归因 §5」 |
| B-21 | 多文件组合跑（`test_api_bridge + test_api_server + test_api_security + test_ai_tune_demo`，及加 `test_api_identify` 的五文件版）在 33–36% 处进程原生退出：`Fatal Python error: Aborted` / `Windows fatal exception: access violation`，faulthandler 栈固定落在 `socketserver.py write ← server.py::_send_raw ← _send_json ← _serve`，崩溃时正在跑的服务端用例每次不同 | 测试夹具把 `deleteLater()` 当成已经销毁：`QApplication.processEvents()` **不处理** DeferredDelete，`MainWindow` / `QDialog` 的 C++ 对象于是留到后续用例或 GC 才被直接析构；WER 原生记录落在 `pyside6.abi3.dll` `0xc0000005` offset `0x183ea`（同 bucket 反复出现）与 `ucrtbase.dll` `0xc0000409`，与 winsock / server 写路径无关。faulthandler 里那条 server 写线程栈是误导性现场，不是根因 | **2026-11-08 已修复（卡71，测试基础设施；不改任何端点语义，`server.py` 一行未改；提交 `7f91e0c`）**：新增 `pc/tests/qt_lifecycle.py::flush_deferred_deletes()`（`sendPostedEvents(None, QEvent.Type.DeferredDelete)` + `processEvents`）；`conftest.py::pytest_runtest_teardown` 在每个用例所有 fixture 收尾后统一 flush；`test_api_bridge` / `test_api_security` / `test_api_identify` 的 window 与 dialog fixture 全部改用该收口；新增回归 `pc/tests/test_qt_lifecycle.py::test_process_events_alone_leaves_deferred_delete_pending`，钉住“processEvents 不销毁 / flush 后销毁”。**复现率说明**：修复前本机新代码下四文件 3 次 200、五文件 2 次 214 已全绿，原组合当前状态本就不易复现；因此不声称“先红后绿对照”，只把十次连跑当哨兵。引证：`pc/tests/qt_lifecycle.py`、`pc/tests/conftest.py::pytest_runtest_teardown`、`pc/tests/test_qt_lifecycle.py`；修复后五文件组合连跑十次全绿（`docs/soak/card71-b21-sentinel-final-1..10.log`，每次 214 passed），安全+辨识 160 passed（`docs/soak/card71-b21-security-identify.log`）。WER 证据：`pyside6.abi3.dll` `0xc0000005` offset `0x183ea`、`ucrtbase.dll` `0xc0000409` offset `0xa527e`（2026-11-08 15:18–15:23，与卡65 崩溃日志同批）。**证据分级（不冒充完整栈）**：WER 只到“模块 + 偏移”，`.dmp` 未留存；自建 VEH 探针在四路并发下未再触发，`docs/soak/b21-native-stack.log` 只有 `=== VEH installed ===`，**没有拿到 AV 调用帧**；定性依据是 WER 模块/偏移 + `processEvents`/DeferredDelete 机制实验，不是完整原生调用栈。另修正一条哨兵假红：原 `625` 裸子串会把指标“过零次数 625”误判成硬编码 `0.625`，已把判据收窄到参数表 `ki` 行（`pc/tests/test_ai_tune_demo.py::test_closed_loop_rolls_back_when_worse`） |

## 二、仍存在（开放）

行号均按 2026-11-18 当前代码。**本节 3 条均保持开放**：B-02 待硬件选型、B-06 是模拟器口径说明、B-25 是固件 `STEP_EVENT` 时间戳口径违规（2026-11-29 卡107 真机实测登记）；B-01 与 B-05 已由卡69 关闭，B-07 已由卡77 关闭，均移入第一节。

| 编号 | 级别 | 现象 / 限制（当前代码形态） | 影响 | 计划 |
| --- | --- | --- | --- | --- |
| B-02 | 低 | 接线口径仍待硬件：`docs/wiring.md` 已存在并与 `user_guide.md` 互链，含 USB-TTL 交叉接线、GND 共地、3.3V TTL 电平三条要点（`wiring.md` 第 2 节给的是 USART1 通用映射 PA9=TX / PA10=RX，并写明"具体引脚以你的 CubeMX USART1 配置为准"）。**2026-11-18 复核无变化**：仍是通用映射，仓库里没有实物板号、传感器型号、执行器接口与 ADC 标定值；这不是代码缺陷，不能靠改源码关闭 | 换用非 USART1 或其它型号时需按实际引脚重核表内映射；传感器 / 执行器接口与标定值仍未定 | 硬件选型拍板后回填实物引脚、通道与标定值；解锁条件与 P-02 同一拍板 |
| B-06 | 低 | 模拟器口径已过时重写（不是删除）：离线模拟器**已是闭环**——`SimEngine`（协议会话 / PID / 阶跃状态机）+ `Plant`。已建模：对象增益 `gain`、两级惯性串联 `tau1_s` / `tau2_s`（`tau2_s<=0` 退化为一阶）、纯延迟 `delay_steps`（0–1000 拍，`MAX_DELAY_STEPS=1000`）、测量噪声 `noise_std`、测量量化 `quantum`、执行量饱和 0–100；PID 为固定周期位置式，含积分限幅（`pc/serialpid/sim/engine.py:55 INTEGRAL_LIMIT=50.0`，:290-295 积分夹取 + 输出钳位，微分在 `:292`）。`docs/simulation.md` §2 给 8 个场景预设（快速小惯性 / 慢速大惯性热对象 / 大延迟对象 / 带噪声传感器 / 大增益易振荡 / 执行器饱和 / 粗糙量化 / 纯延迟主导），每个对应一类真实对象。**仍未建模**：执行器动态（阀门死区 / 回差 / 速率限制）、对象参数随工况漂移（温升改变 τ 与 gain；2026-11-08 卡51 补记：漂移现在**可以测量**——用 `pc/serialpid/ident` 对不同时段/阶跃段分别辨识 gain/τ 再对比，口径见 `docs/IDENTIFICATION.md`，但模拟器本身仍不建模漂移）、环境扰动与多回路耦合、传感器动态与安装延迟、真实采样抖动与线缆干扰；微分项无滤波（`engine.py:292` 直接 `(err-last_err)/dt`），无微分先行、无设定值权重、无输出速率限制。**2026-11-18 卡85 复核**：未建模清单未变；`degradation.py` 新增的 `drop_ack` 属链路劣化，不是对象/执行器动态；行号已按当前代码更新（`engine.py:55` 的 `INTEGRAL_LIMIT=50.0`、积分/输出钳位 `290-295`、微分 `292`、`plant.py` 参数 `43-52`、输出钳位常量 `engine.py:53/295`） | **模拟器上调出来的 Kp / Ki / Kd 不能直接搬到真机**：它只是数学替身，模拟器上"刚好不振荡"的参数到真机上仍可能振荡或超调。模拟器是本轮的**离线闭环**结论，不是真机结论；原因已从"没闭环"变为"闭环但对象模型仍是简化体"（缺执行器动态 / 参数漂移 / 扰动 / 传感器动态 / 采样抖动） | v0.3 真机联调以实物曲线为准；引用模拟器结论时一律注明"离线闭环模拟"。下一步若要提精度，优先补执行器死区 / 速率限制与对象参数漂移，而不是加更多预设 |
| B-25 | 低 | **固件 `STEP_EVENT` 的 `RUNNING` 事件 `t_ms` 发的是全局 `now_ms`，违反协议**：`docs/PROTOCOL.md:142` 写「合法 → 回 `STEP_EVENT`（`phase=1 RUNNING`，`elapsed=0`）」，§4.2 末 `:145` 写「第二个字段是**从本次阶跃开始算的 elapsed 毫秒**，不是全局时间戳」。实锤（2026-11-29 卡107，Pico 真机 COM6 / `2E8A:0005` / `fw_ver=0x02`）：`STEP_START amp=6.0 hold=8000` 回 `RUNNING t_ms=512730`、`DONE t_ms=8000`；**`DONE` 符合规范**（elapsed=hold=8000，偏差 0），违规的是 `RUNNING`。根因 `mcu/Src/pid_app.c:329` 传 `app->now_ms`，而完成路径 `:176` 传的是 `elapsed`（正确）。**模拟器是对的一方**：`pc/serialpid/sim/engine.py:467` 发 `pack_step_event(StepPhase.RUNNING, 0)`，所以 PC 单测走模拟器抓不到这条，只有真机暴露 | 任何按规范按 elapsed 解析的第三方客户端会把 `RUNNING` 误读成"阶跃已跑了 512730 ms"；用固件 `t_ms` 差值算保持时长会得出负数（本次实测 −440140 ms）。`tools/bringup_check.py::step7_step` 用 **PC 侧收帧时间**算 duration，恰好绕开此坑，故此前从未暴露 | 固件 `mcu/Src/pid_app.c:329` 改传 `0u`（一行）；属于三层核心，卡107 的约束是"只做真机验证、核心不擅改"，故本轮**只登记不改**。改后须重编重烧并重跑本卡证据复验；同时确认 `DONE`/`IDLE` 保持 elapsed 口径不变 |



## 二·A、观察中 / 第三方兼容（不计开放缺陷）

以下两条中 B-13 已由卡84 落地判据（**有判据、待真机**，不计开放缺陷）；B-23 已于 2026-11-17 由卡78 消除（第三方库兼容规避，不计产品缺陷，见本表末行）。
B-21 原为卡58 收口时补登的第三条（多文件组合跑的原生 abort）；卡65 判定其与 B-20 **不同根因**，卡71 抓到 WER 原生栈并定性为 Qt DeferredDelete 未 flush，已修复并移入第一节。B-22 已由卡61 修复（提交 `8609314`），同样移入第一节。

| 编号 | 级别 | 现象 / 证据 | 影响 | 下一步 |
| --- | --- | --- | --- | --- |
| B-13 | 低 | **有判据、待真机（2026-11-17，卡84）**：原"观察中"已收口为一条可执行判据，不再靠"OUT 触顶 + 误差不降"的口头描述。判据实现在 `tools/b13_analyze.py`（四等分四段，算 `mean\|err\|`、OUT 段首/段末/最小二乘斜率、上/下沿占比、积分限幅占比；常量 `SATURATION_FRACTION=0.90`、`ERR_STALL_RATIO=0.90`、`INTEGRAL_PIN_FRACTION=0.90`、`INTEGRAL_LIMIT=50.0`），结论枚举 `actuator_saturation` / `integral_clamp` / `near_top_stall` / `clear` / `insufficient_data`。模拟器实证（`tools/b13_saturation_probe.py` 造场景，预设 gain=30 / tau1=3s / tau2=8s，20 Hz×6000 拍）：真机基线（`docs/telemetry/2026-11-07/Ki015_19.6min_20000frames.csv`）→ `clear`；SP=700 瞬态顶格第 1 段 6%–12%、两段内收敛 → `clear`（假阳性对照）；SP=2500/2900/3000 → `integral_clamp`（OUT 81.72/94.84/98.11 已退饱和、\|err\| 28.36/34.92/36.56 不再下降、积分 100% 钉在 +50，后两档正是原"OUT 触顶"判据的盲区）；SP=3100/5000 → `actuator_saturation`（OUT 全程 100、\|err\| 80/1980）。数值与复现见 `docs/soak/b13-criterion-20261117.md`，原始 CSV/JSON 在 `docs/soak/b13-saturation-20261117-*.{csv,json,md}`，回归 `pc/tests/test_b13_criterion.py`（6 例） | 判据自身已验证有分辨力、不误报、补上"OUT 未触顶但积分先卡死"的盲区。但**模拟器 PID 与固件不等价**：`pc/serialpid/sim/engine.py` 只有 `integral` 硬钳位 ±50、无抗饱和；固件 `mcu/Src/pid_calc.c` 有 `i_clamp` 冻结积分（292–300 行）、`i_sep_err` 积分分离（272–276 行）与 `pid_track()` 反算（186–210 行）。所以"积分饱和"在模拟器上被证明可被识别，**不能**据此断言真机会饱和；真机遥测又不带 `integral` 列，`integral_clamp` 在真机只能靠"OUT 平台 + \|err\| 平台"间接识别 | 待真机：拿到长时真机数据（OUT 出现平台且 \|err\| 不再下降），按同一 `b13_analyze.py` 复算；若真机复现，才升级为缺陷并补 `docs/CASE_STUDY.md` 反例。模拟器补 `i_clamp` 与固件对齐属另一张卡，不在本行范围 |
| B-23 | 低 | **已消除（2026-11-17，卡78）**：跑 PC 测试时 stderr 反复出现 `Error calling Python override of QGraphicsWidget::sizeHint(): AttributeError: 'LabelItem' object has no attribute '_sizeHint'`（`pyqtgraph/graphicsItems/LabelItem.py:132`）。本机 pyqtgraph **0.14.0** 的 `LabelItem.sizeHint()` 读 `self._sizeHint`。上游 `__init__:27` 其实已先赋值，正常构造不会缺；历史告警出现在 pytest 汇总之后，最可能是 Qt 收尾阶段延迟析构、Python 属性已清掉仍回调 override；未做摘除 B-21 flush 的 A/B 对照，因此“已消除”指 stderr 已清零且加了兜底，不声称上游已修。上游 master 的 `LabelItem.py` 与 0.14.0 同结构，未发现更高补丁版或修复提交。证据：`docs/soak/card56-final1.log:15,22-26`（pytest 汇总后连续 4 次，测试仍 `845 passed`） | 非致命：只污染 stderr，测试与 GUI 均继续；风险是标签在早期布局里按 0 尺寸计算，极少数情况下文字被裁 | 不升 pyqtgraph（0.14.0 已是当前最高，master 未修；升级会牵动全部图形 API）。在 `plot_panel` 导入时给 0.14.x `LabelItem.sizeHint` 装缺属性兜底：`_sizeHint` 缺失返回 0 尺寸，存在时完全沿用上游。引证：提交 `1e8ba2f`；`pc/serialpid/gui/pyqtgraph_compat.py`、`pc/serialpid/gui/plot_panel.py` 导入处、`pc/tests/test_pyqtgraph_compat.py`；干净 worktree 全量 **974 passed / 6 skipped / 52 subtests**（`docs/soak/b23-full-clean2.log`，无 `LabelItem` / `_sizeHint` / `Error calling Python override`）；离屏 `MainWindow` 启动 exit 0（`docs/soak/b23-app-smoke-clean.log`）。属第三方库兼容规避，不计产品缺陷，不改业务逻辑 |

## 二·B、HTTP API 安全验收（卡53，2026-11-08）

按卡片口径分三类：**崩溃类立即修**、**语义类修复**、**加固类记录**。七面攻击套件见
`pc/tests/test_api_security.py`（74 例，随全量回归常驻），安全模型见 `docs/AI_API.md` §9。

| 编号 | 分类 | 现象（修前实测） | 根因 | 处置与引证 |
| --- | --- | --- | --- | --- |
| B-15 | 崩溃类（已修） | `POST /api/pid` 带 400 位整数的合法 JSON（`{"kp": 999…9}`）→ **500 `{"error":"internal","message":"OverflowError: int too large to convert to float"}`**。同时把异常文本回给了调用方 | `_parse_number` 直接 `float(raw)`，`int→float` 溢出抛 `OverflowError`，`_validate_fields` 只捕 `ValueError`，漏到 `_serve` 的兜底 `except Exception` | 在 `_parse_number` 里捕 `OverflowError` 改抛 `ValueError`（调用方输入问题永远不许变成 500）。引证：提交 `0427271`（卡53 API 套件）；`pc/serialpid/api/server.py::_parse_number`；`pc/tests/test_api_security.py::test_range_injection_rejected[400digit-int]`（400 且 `runtime.writes == []`） |
| B-16 | 崩溃/可用类（已修） | 真发 10 MB body：服务端在**读取之前**判超限并 `close`，客户端侧只看到 `ConnectionAbortedError(WinError 10053)`，读不到 413，无法判断是"请求太大"还是"服务挂了" | `_read_body` 抛 `ValueError` → 直接 413 + 关连接，超量数据还留在内核缓冲里 → RST | 新增 `_BodyTooLarge` + `_discard_body()`：先有界（≤8 MiB、单块 64 KiB、2 s 超时）读掉超量部分再回 413。同时把"`Content-Length` 非法"从 413 改判 400 `bad_request`（413 只留给真的超限）。引证：提交 `0427271`；`server.py::_discard_body`；`test_api_security.py::test_ten_megabyte_body_returns_readable_413`、`test_malformed_content_length_is_400` |
| B-17 | 语义类（已修） | `POST /api/pid` 完全不看 `Content-Type`：`text/plain` 体 + 合法 JSON 也 200 并真下发。token 默认空 ⇒ 本机任意网页可用"简单请求"（无预检）跨站写入 PID 参数 | 只解析 body、不校验媒体类型；响应也没有任何 CORS 头，浏览器侧没有任何拦截点 | 加关卡：POST 带 body 且带 `Content-Type` 时只认 `application/json`（带 charset 允许），否则 `400 unsupported_media_type`；**缺头仍放行**（兼容极简客户端）。响应补 `X-Content-Type-Options: nosniff`。引证：提交 `0427271`；`server.py::_serve` 的 mime 分支；`test_api_security.py::test_non_json_content_type_is_rejected`（400 且零下发）、`test_content_type_with_charset_is_accepted`、`test_missing_content_type_is_tolerated` |
| B-18 | 语义类（已修） | `500` 响应体是 `f"{type(exc).__name__}: {exc}"`：实测把 `FileNotFoundError: C:\Users\shehu\.serialpid\config.json` 原样回给调用方——异常类名 + 绝对路径，正是卡片第 7 面禁止的内容 | 兜底分支把异常文本直接拼进响应体 | 改成固定文案 `INTERNAL_ERROR_BODY`（不含类名 / 文本 / 路径 / 栈），异常仍由 `_LOG.exception` 落日志；响应序列化失败（如运行时混进 NaN）也回落同一段 500，不再无声断连。引证：提交 `0427271`；`server.py::INTERNAL_ERROR_BODY`、`_send_json`；`test_api_security.py::test_500_body_does_not_leak_internals`（同时断言日志里仍有异常）、`test_500_body_is_identical_across_different_failures`、`test_nan_in_runtime_status_is_readable_500` |
| B-19 | 加固类（记录，未改行为） | ① `http_api.token` 配错（非字符串或 >128 字符）时 `load_config` **置空并只给 warning**，等于静默关掉鉴权；② 服务端无法识别"自动调参运行中"，写端点不会返回 `409`，人机/多客户端互斥全靠使用者自觉；③ 无速率限制、无 per-client 身份与审计日志；④ 支持 `chunked` 传输（明确 400，不挂连接） | 单用户桌面工具的定位：token 是"防手滑"不是身份体系；引入租约/会话会把复杂度抬到多租户服务的量级，且租约误用会造成 API 永久 409 | 不改代码，改为**写死语义 + 用例钉住**：`docs/AI_API.md` §9.3（token 局限，含"启动后核对 `token_required`"的运维动作）、§9.4（并发与互斥：单写锁、人机不串账、后写生效、不做 409 的理由）、§9.1（不做的五项加固项）。引证：`test_api_security.py::test_fifty_concurrent_writes_all_get_definitive_answers`、`test_ui_ack_does_not_settle_api_request`、`test_ui_write_after_api_write_is_the_effective_one`、`test_token_compare_is_constant_time` |

| B-20 | 崩溃类（已修，卡56） | 全量 pytest 跑到 `test_deeply_nested_body_is_400_not_500` 时进程 **`Fatal Python error: Aborted`**（审查方环境连续三次；faulthandler 栈在 `_send_raw → socket write`，测试线程等响应）；常量级请求（嵌套几千层 `[[[[…]]]]`）即可打死整个上位机 | Python 3.13.3 的 json C 解析器（`_json`）对超深嵌套不抛 `RecursionError`，直接 C 层 abort；64 KiB body 上限拦不住几百字节的 payload | 已加 `safe_json_loads` 深度预检（`JSON_MAX_NESTING=64`，字符串字面量内括号不计深）并补边界用例，提交 `2e15da4`；卡60 复跑全量 845 passed、无 abort。引证：`server.py::safe_json_loads`、`_json_exceeds_nesting_limit`；`test_api_security.py::test_deeply_nested_body_is_400_not_500`、`test_nesting_exactly_limit_is_accepted`、`test_nesting_one_over_limit_is_rejected` |

> 卡53 未改产品行为（除 B-15/B-16/B-17/B-18 四处修复）；`/api/step` 仍 501，没有新增写端点。
> B-20 由卡56 修复后计入“已修复”统计（见第五节）。

## 三、待真机 / 待环境确认（开放，主机侧无法闭环）

| 编号 | 事项 | 现状（2026-11-18 终核） | 阻塞条件 |
| --- | --- | --- | --- |
| P-01 | MCU 真机编译、烧录、上电联调 | 三核心模块主机 gcc 编译通过；HAL 集成示例与 NVM 示例已在最小桩环境下编译验证（`scripts/verify_mcu_build.ps1`：F1/F4/H7 分支 + 真实 HAL 头交叉核对，15 项零告警）；H7 可烧录工程已入库（`mcu/h7_board`，提交 `8ba2c29`）。H750 的真机编译、烧录与上电联调仍未执行；ESP32 路线另有首联 1–5 PASS，但**不把 ESP32 结果记到 H750 名下**。2026-11-18 复核仍无板 / 调试器 | 需要锁定芯片型号并具备开发板 / 调试器；H750 另需 WCH-Link 回烧 |
| P-02 | 硬件选型：芯片型号、晶振、串口引脚、执行器（PWM / 继电器 / 半桥）、传感器接口 | 示例中以预留接口、仿真对象、PWM 占位实现；`docs/wiring.md` 给的是 USART1 通用映射；2026-11-18 复核无硬件方案落盘 | 待硬件方案拍板 |
| P-03 | 电气与时序实测：UART 中断接收、ORE 溢出恢复、长时运行稳定性、遥测周期抖动 | 仅在主机离线测试覆盖解析与算法逻辑；无示波器 / 逻辑分析仪实测数据；ESP32 的 50 ms 遥测只能算单点首联证据，不能替代本项 | 真机上电后测量 |
| P-04 | PyInstaller 单文件产物实跑（**PC 侧，不依赖真机**） | 2026-11-18 按现盘复核：`dist/SerialPID-Tuner-v0.2.4.exe` 55,530,705 字节（53.0 MB），SHA-256 `1E87CDAAA0C26934B16FDE5BF3FA15C668F16203E87E261BFD40F63A7D90097F`，FileVersion 0.2.4.0，LastWriteTime 2026-11-17 22:24:19；稳定名 `SerialPID-Tuner.exe` 同字节数同时间；`docs/releases/v0.2.4.md` 记录一致；启动冒烟 3 s 存活、打包自检 8 通过。**本机已验**；干净 Windows 首次运行、杀毒误报、长时驻留仍未验证 | **已从“待真机”分离**：转待干净 PC 环境（干净 Windows / 新建 VM）复测首启、杀软与 ≥4 h 驻留；不再等板子 |
| P-05 | 上板首联（card34）前置条件 | 2026-11-07 文档记录当次本机零串口（`comports()` 为空、`COM3` 打开报 `FileNotFoundError`、PnP 无 Ports 类也无 `VID_1A86`），八步 0/8 执行，不得记为已验证。清账时（19:15 前后）曾核对到 `COM5`（USB-SERIAL CH340，VID:PID=1A86:7523），但 **19:56 复核 `serial.tools.list_ports.comports()` 又是空的**：该设备已不在（拔线或换口），前置条件回到"需先把板子插上"。八步仍未执行，0/8 状态不变。自动核对工具 `tools/bringup_check.py` 已就绪（离线模拟器干跑通过，非真机；该次干跑同时暴露 B-11 与 B-08）。2026-11-18 13:08 卡85 复核仍 **0** 串口、PnP 无 present CH340 / CP210 / FTDI / USB-SERIAL / WCH-Link；**17:44:29 卡89 复核仍 0**（pyserial `comports()` 与 PnP present-only 均 0；PnP 仅剩 CH340 `COM5/COM12/COM13` 等 `Unknown` 幽灵项） | 插上目标板后用 `COMx` 按 `docs/bringup.md` §8.2 执行八步并回填实测表；插板前无法闭环。**2026-11-18 卡97 复核**：`serial.tools.list_ports.comports()` 首次枚举到 **`COM6` = `VID:PID=2E8A:0005`（本仓库 Pico 固件实现值）**，不是 ESP32/H750。同日卡96 入库（`d256951`：`mcu/pico/` + UF2）并用 `tools/pico_bringup.py` 真机跑通**首联 1–4 + NVM 跨复位 PASS**（链路通路 60 帧 / PONG `fw_ver=0x02` / PID_ACK 四参一致 / 240 帧 12 s、`t_ms` 50.00 ms；NVM 写 SP 37.25 → 复位 → 读回 37.25，见 `pico_nvm_readback_20261118.txt`），证据 `docs/telemetry/2026-11-18/pico-run1/pico_report_20261118_194140.md`。卡97 交付 PC 侧适配（`--pico` 按 2E8A 自动挑唯一 CDC、名义波特率、`--budget-min` 逐段超时记 SKIP、`--skip-peripherals` 标「待外设」、`--profile pico30` SP 32→36、`--check-plan` 只打印计划）与 TCP 干跑（`docs/telemetry/2026-11-18/pico-dryrun-19098/`、`pico-budget-19100/`）。**P-05 仍未闭合**：Pico 的八步 5/6/8、卡66阶跃考卷、卡68 IMC、B-01 PONG IDLE 六段会话未执行（需主人在场，第 8 步人工断电），脚本未擅自开端口写入。差的是 30 分钟会话本身，不是固件或端口。见 `docs/PICO_SESSION.md` |

> **2026-11-08 补记**：ESP32 路线已单独闭环——`docs/esp32_report_20261107_210212.md` 记录首联
> 第 1–5 步 PASS（PONG / PID_ACK / 50 ms 遥测 / NVS 跨复位），闭环 16+ 分钟 1/1600。H750 的
> P-05 仍挂起：WCH-Link 不在位，修正版未回烧，不得把 ESP32 的结果记到 H750 名下。
>
> **2026-11-17 复核（卡 80）**：`serial.tools.list_ports.comports()` 仍为 **0**；PnP 查询
> 没有 CH340（`VID:PID=1A86:7523`）也没有 WCH-Link（`1A86:8011`）。ESP32 板未插回，
> H750 的 Link 也不在位；P-05 继续阻塞，八步 5/6/8、阶跃考卷、IMC 真机、B-01 真机
> PONG.status 均保持“未执行”。`tools/real_session.py` 已用 TCP 模拟器干跑通过（退出码 0），
> 但模拟器数据不能计入本条的验收。
>
> **2026-11-18 复核（卡 83）**：**2026-11-18 13:06:40** 用项目 venv（pyserial 3.5）只读
> `serial.tools.list_ports.comports()`，返回 **0**，无 CH340（`1A86:7523`）、无 COM 号；
> 截至该时刻 ESP32 板未插回，H750 的 WCH-Link 也未枚举到。P-05 保持 **BLOCKED**，
> 会话清单保持“就绪待执行”，真机五段未跑，等主人在场后按 `docs/bringup.md` §8.5 跑一小时；
> 八步 5/6/8、阶跃考卷、IMC 真机、B-01 真机 PONG.status 均保持“未执行”。
> 同日 `tools/real_session.py` 用 `tools/fake_mcu.py --port 19083` 五段干跑，**退出码 0**，
> 报告 `docs/telemetry/2026-11-18/dryrun-19083-full/real_session_report_20261118_130516.md`；
> 第 2 段 220 行、第 3 段 259 样本、第 4 段 `IDLE → RUNNING → STEPPING → RUNNING`；
> 报告首行标“非真机”，只能判 OBSERVED/SKIP，不能计入本条的验收。
> 全量回归（干净 HEAD `f3251d7` 工作树，`QT_QPA_PLATFORM=offscreen pytest -q`）：
> **989 passed / 6 skipped / 52 subtests passed**，167.08 s，rc=0。卡 77 记的 995 passed
> 含未跟踪的 `pc/tests/test_b13_criterion.py` 6 例；干净树不含，差 6 属预期，不是回归。
> `tools/real_session.py` 自 `a0bafc2`（2026-11-08）后无提交改动，本次干跑确认仍可用。
>
> **2026-11-18 13:08 终核（卡 85）**：再次只读枚举 `serial.tools.list_ports.comports()`
> 仍为 **0**，PnP 无 CH340（`1A86:7523`）/ CP210 / FTDI / USB-SERIAL / WCH-Link
> （`1A86:8011`）；ESP32 板未插回，P-05 保持 **BLOCKED**。逐条终核结论：
> **B-02、B-06 保持开放**（B-02 待硬件拍板，B-06 是模拟器边界说明，均非主机侧可修）；
> **P-01 / P-02 / P-03 / P-05 仍只能待真机**；**P-04 不依赖真机，转“待干净 PC 环境”**
> （本机 v0.2.4 exe 已实跑冒烟，干净机 / 杀软 / 长时驻留未验）。本轮 PC 全量
> **995 passed / 6 skipped / 52 subtests / rc=0**（194.77 s，offscreen）；并行卡随后新增 8 例，
> 同一命令 **1003 passed / 6 skipped / 52 subtests / rc=0**（187.16 s），1003 含未跟踪用例、
> 不作为版本基线。
>
> **2026-11-18 17:44:29 复核（卡 89）**：项目 venv（pyserial 3.5）只读
> `serial.tools.list_ports.comports()` 返回 **0**；`Get-PnpDevice -Class Ports -PresentOnly`
> 也是 **0**。设备管理器里仍有 CH340（`1A86:7523`）的 `COM5/COM12/COM13` 等 `Unknown`
> 幽灵项，但不是 present 设备，不能当作插板成功。P-05 保持 **BLOCKED**；
> `tools/real_session.py` 五段会话就绪，覆盖八步 5/6/8、卡66阶跃考卷、卡68 IMC、
> 卡69/B-01 PONG 三态，等主人在场后按 `docs/bringup.md` §8.5 跑一小时。
> 本次没有打开任何 COM、没有发帧、没有烧录；干跑数据仍不能计入真机验收。


## 四、已过时 / 被取代（处置与去向）

本轮**没有整条删除**：两条旧表述被新现实取代，按"就地改写、编号保留"处理，去向写在这里，
避免读者在 CHANGELOG 与清单之间找不到对应关系。另有 **B-09** 长稳三证同向后按“关案”
处理，编号保留、不再计入开放缺陷。

| 编号 | 原描述（已过时） | 被什么取代 | 去向 |
| --- | --- | --- | --- |
| B-05（部分） | "尚未接入 GUI 的有：曲线缩放复位、多曲线显隐切换、错误日志落盘"，且把"链路质量统计"列为缺口 | 缩放复位已由 `plot_panel.py:214-215`「跟随最新 / 适应全部」实现；链路质量统计已由 card28（`link_stats.py` + 状态栏质量灯）实现 | 已写入第二节 B-05 的"已补齐"清单，并在 `docs/ITERATION.md` 的勾选同步（B-03）里体现；B-05 编号保留，只剩显隐与日志两项 |
| B-06（整条） | "离线模拟器是简化一阶惯性植物 + 简易 PID，非线性、滞后、噪声、饱和均未建模" | 已过时：card27 起模拟器是闭环 `SimEngine` + 可配置 `Plant`（两级惯性 / 纯延迟 / 噪声 / 量化 / 饱和 / 积分限幅，8 场景预设），见 `docs/simulation.md` §2 | 本文件第二节 B-06 已按新现实重写；**"模拟器调参结果不能直接用于真机"这条提醒保留**，改为"仍未建模项"清单 + 适用边界声明 |
| B-10 | 真机目标板双线并存（H750 主路线 / ESP32 未收敛） | 2026-11-08 卡50 定案：ESP32 为当前唯一可用真机路线（首联 1–5 PASS、闭环 16+ 分钟 1/1600）；H750 工程保留但挂起，USART1 修正版未回烧 | 已回填 `docs/bringup.md` §0/§9；P-01/P-02 的 H750 部分标“挂起”；不再计入开放缺陷 |
| B-09（整条） | “长稳压测是否存在缓慢内存泄漏”待 4 h / 8 h 定罪 | 2026-11-08 卡54 定论：三份证据同向——30 min tracemalloc 分代（满载后 +2.6 MB/h，Top20 中 87.6% 是 `TelemetryBuffer(maxlen=20000)`）、4 h 档（0.9 MB/h、坏帧 0）、8 h 中断样本（2.47 h，满载后 0.96 MB/h、末 30 min 0.49 MB/h、`errors=0`；用户决策关机中止，非异常） | 报告 `docs/soak/soak-8h-20261107-1934-interrupted.md`；8 h CSV 归档并标“用户决策中止，非异常”；提交 `644173c`（归档）/`2f9551e`（关案）；本条判定**无罪**、不再计入开放缺陷 |

## 五、开放缺陷统计与优先级（card44 复核）

统计口径：只数判定为"仍存在"的 B 类与"待真机确认"的 P 类；已修复 **26 条**（一、已修复 21：
F-01–F-10 共 10、B-01、B-03、B-04、B-05、B-07、B-08、B-11、B-12、B-21、B-22、B-24 共 11；二·B 已修 4：B-15–B-18；再加 B-20 收口），
全部带提交号与覆盖用例 / 证据，可复查。其中 **B-12、B-22 是"测试判据修正，产品无缺陷"**（卡48 判据改实例级 + 有界轮询；卡61 回滚用例改有界轮询 + 异步哨兵），**B-21 是"测试基础设施修正，产品无缺陷"**（卡71 Qt DeferredDelete 收口），**B-24 是"长跑工具收尾竞态，产品无缺陷"**（卡73 `ApiPoller.past_deadline`），列在已修复里只为编号留痕，不计产品缺陷。
card44 复核后开放项曾为 9 条；此后 card50 收敛 B-10、card55 关闭 B-08、card54 关案 B-09、
card57 关闭 B-11、card56 关闭 B-20，card69 关闭 B-01 / B-05，card77 关闭 B-07，逐项减少到 **2 条**（B-02、B-06）；
2026-11-29 卡107 真机执行 Pico 步骤 7 时新增 **B-25**（固件 `STEP_EVENT` 的 `RUNNING` 事件发全局时间戳，违反 `PROTOCOL.md` 的 elapsed 口径），**只登记不改**（三层核心不擅改），当前 **3 条**。
另有 **B-13 一条（有判据、待真机，2026-11-17 卡84）**（见「二·A」，不计入本表）；**B-23 已由卡78 消除**（第三方兼容规避，不计产品缺陷）。
card53 的安全验收把 B-15–B-18 四条例为**已修复**（崩溃类 1 + 可用类 1 + 语义类 2），
B-19 是"加固类记录"（只写死语义、未改行为），两者都不改变开放 B 类的数量。

| 项 | 数量 | 说明 |
| --- | --- | --- |
| 开放缺陷（B 类） | 3 | B-02、B-06、**B-25**（2026-11-29 卡107 真机新增，只登记不改）（B-01 / B-05 已由卡69 修复，B-07 已由卡77 修复；B-08/B-11/B-20/B-21/B-22 已修复；B-09 已关案；B-10 已收敛） |
| 待真机确认（P 类，含 PC 环境 1 项） | 5 | P-01 / P-02 / P-03 / P-05 为真机或硬件拍板（4）；**P-04 为 PC 侧干净环境（1）**，已从真机依赖分离。5 条合计未变，不把 P-04 写成“已关闭” |
| 已修复 | 26 | 一、已修复 21（F-01–F-10、B-01、B-03、B-04、B-05、B-07、B-08、B-11、B-12、B-21、B-22、B-24）+ 二·B 已修 4（B-15–B-18）+ B-20 = 26；每条均有提交号 + 覆盖用例 / 归档证据 |
| 严重度分布 | 低 3 / 中 0 / 高 0 | 中的 B-08 / B-21 均已修复，B-09 关案、B-20 修复；开放项 B-02 / B-06 / B-25 全部为低 |

发布报告统计由 `scripts/release.py::_bug_stats()` 直接解析本节三张表（二、B- / 三、P- / 一、+ 二·B 已修），
卡71 后生成值自动为 **开放 2 / 待真机 5 / 已修复 26**（卡73 追加 B-24、卡77 追加 B-07）；`docs/releases/v0.2.4.md` 的 3 / 5 / 25 与
`docs/releases/v0.2.3.md:22` 的 6 / 18 都是各自发布时快照，不回写历史报告，下次发布按 26 生成。

**建议下一批（v0.3 前）的修复顺序**，依据是"会不会把人带错 × 是否阻塞真机结论"：

1. **B-08（已修复，卡55）**——模拟器与回环用例已统一到 `0x02`，首联第 2 步不再误判版本。
2. **B-10（已收敛，卡50）**——目标板已定为 ESP32 主 / H750 挂起，P-01 / P-02 / P-03 的
   ESP32 口径已有实测；H750 恢复前仍标“挂起”，不再作为 v0.2.2 的阻塞项。
3. **P-05 / P-01**（阻塞项）——19:56 复核本机无串口，前置回到"先插板"；八步 0/8 是
   **所有真机结论的前置**；它不修，B-01 的真机 OBSERVED / P-03 永远只能写"未确认"。
4. **B-11（已修复，卡57）**——离线演练第 3 步曾必 FAIL，会被人误读成固件问题；模拟器已复刻固件量程，改动只在
   `SimEngine` 的 `PID_SET` 分支 + 一句文档，性价比最高（固件侧量程已由卡55 补齐）。
5. **B-07（已修复，卡77）**——命令级等待器已落地：`PID_SET` / `SP_SET` / `STEP_START` 分别等 ACK / 遥测回显 / RUNNING 事件，超时只提示、不自动重发；`drop_ack` 可离线复现“设备不回确认”；真机时序验证仍随 P-05。
6. **B-05（已修复，卡69）**——曲线显隐（四曲线独立开关 + `plot_visibility` 持久化）与事件日志落盘（2000 条环形缓冲 + 「导出日志」）已补齐；自动滚动文件日志仍不做。
7. **B-01（已修复，卡69）**——IDLE 三态产生路径已补齐（首拍前 / 显式 stop / 软复位回 PONG），固件 + 模拟器 + 主机断言同步；真机 PONG.status 的 OBSERVED 仍随 P-05。
8. **B-02 / B-06**（低）——B-02 等硬件选型拍板（受 B-10 影响）；B-06 已是口径说明，
   随发布前复核即可，不需要单独排期。

## 复现与定位

- PC 侧：`cd pc; python -m pytest tests/ -q`（GUI 用例加 `QT_QPA_PLATFORM=offscreen`）
- MCU 主机侧：`pwsh mcu/test/run_host_test.ps1`
- 协议对照基准：[`PROTOCOL.md`](PROTOCOL.md)；测试口径见 [`TEST_REPORT.md`](TEST_REPORT.md)
