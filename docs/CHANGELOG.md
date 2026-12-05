# 变更记录

本项目遵循语义化版本思路，格式参考 Keep a Changelog。

版本号的唯一来源是 `pc/serialpid/__init__.py` 的 `__version__`；本文件的最高版本、
`README.md` 的当前版本行与 `scripts/version_info.txt` 都由它派生，
`pc/tests/test_version_consistency.py` 负责在测试里守住这条。

## [0.3.1] - 2026-12-06（补丁版：CI 三平台实跑暴露的缺陷修复，功能面不变）

0.3.0 发布后 CI（`.github/workflows/ci.yml`）在 `f78e1d7` 上三平台全红，逐层剥开是
「收集期崩 → 真跑用例崩」两类问题。本版只修这些缺陷，不新增任何功能、不动协议、
不改 B3 = C 的拍板。

### Fixed

- **收集期 INTERNALERROR（三平台同因）**：`pc/requirements-dev.txt` 未声明 `requests`，
  而 `pc/tests/test_ai_tune_demo.py` 在收集阶段 `exec` `tools/ai_tune_demo.py`，后者顶层
  缺包即 `raise SystemExit(3)`，pytest 收到 `SystemExit` 直接 INTERNALERROR ——
  1096 条用例一条都跑不了，`出包` job 连带 skipped。`requirements-dev.txt` 锁
  `requests==2.32.3`，测试侧再加 `pytest.importorskip("requests")`，让依赖缺失表现为
  skip 而不是把无关用例一起拖红。
- **Windows 跨盘符崩报告**：`tools/soak_analyze.py` 用 `os.path.relpath` 求断点文件相对
  路径，CI 上 `tmp_path` 在 `C:`、checkout 在 `D:`，抛
  `ValueError: path is on mount 'C:', start on mount 'D:'`。改为捕获后退绝对路径。
- **10 MB 请求体读不到 413**：`MAX_BODY_DISCARD_BYTES` 为 8 MB，小于客户端实发的
  10 MB，服务端丢到上限就 `close`，客户端仍在 `sendall` 剩余部分 → macOS 上
  `BrokenPipeError`，413 根本没机会被读到。上限提到 16 MB。
- **50 路并发收不齐（accept 队列溢出）**：`_ApiHTTPServer` 沿用 socketserver 默认
  `request_queue_size = 5`，Linux runner 上 50 并发直接溢出，多余 SYN 走 1/3/7 s 重传，
  两个硬门槛用例只收到 42/50、47/50。listen backlog 放大到 128。
- **macOS 复位后 PV 收敛窗口太短**：`test_sim_engine.py` 等 PV 回到 20±0.3 只给 2 s，
  runner 节拍更快时 PV 会过冲到 18.5 后缓慢回稳。等待放宽到 8 s，**断言容差不变**
  （±0.3 不变，只给对象模型留收敛时间）。

### 验证

- 本地全量：1101 passed / 6 skipped / 52 subtests（295.60 s）。
- GitHub Actions run `47555902414`（`3cacbc9`）：11 job 全绿，含 `PC 测试（常规）`、
  `PC 测试（跨平台观测）ubuntu/macos`、`MCU 主机测试`、`ARM 交叉编译`、三平台 `出包`。
- 出包产物按既定口径**不挂 GitHub Release、不推 tag**：产物留在 Actions artifact
  与本机 `dist/`，发布报告见 `docs/releases/v0.3.1.md`。

## [0.3.0] - 2026-11-29（主线第一版：辨识→建议→比较，只读不下发）

本版是 0.3.0 主线的**第一版收口**，不是终点：B0/B1/B2 把「辨识 → 只读建议 →
建议历史与漂移 → 历史比较」串成完整链路。**全自动整定（B3）已拍板 C（缓做）**
（卡105 交互确认：等真机闭环先跑通——Pico 步骤 5/6/7、真机阶跃 CSV、IMC 真机
验证、独立安全层——再评估；此前并行卡104/101 曾记录 A，与本次答复不一致，
以 C 为准），且**本版发布时 B3 尚未实现**，因此本版不能写成「自适应控制已完成」。

### 本版定位（边界先写）

- **只读建议、绝不自动下发**：全链路没有任何写参数/写设备的路径，
  `writes_device` / `auto_apply` 恒为 false；参数下发仍只有人工在界面确认后的旧通道。
- 半自动口径：建议 + 人工确认。B3（全自动）已拍板 C 缓做（卡105 交互确认），
  解锁条件见 ROADMAP §11.6；解锁前不排卡、不写代码，本版不预支 B3 的能力声明。
- 升版只动版本号与文档，**不夹带功能修改**。

### Decision（路线图定稿与 B3 拍板，2026-11-29，卡105）

- **四方向拍板**：② 自适应/自整定闭环为本阶段主线；① 多对象复制、④ 分发**暂缓**；
  ③ 多回路**本阶段不做**。`docs/ROADMAP.md` 去“草案”定稿，可作为出卡依据。
- **B3 拍板 C（缓做）**：解锁条件 = Pico 步骤 5/6 外设实测 + 真机阶跃 CSV +
  IMC 真机验证 + 独立安全层（G3）；解锁前不排卡、不写代码。
  注：并行卡104/101 曾记录 A（做 B3 + 四项硬门禁），与 2026-11-29 卡105 交互确认
  的 C 不一致，**以 C 为准**，文档已统一并在拍板记录注明。

### Decision（B3 硬门禁规格，2026-11-29，卡109）

- 新增 `docs/B3_GATES.md`：把卡104 提及的四项硬门禁规格化为 **H1 输出变化率、
  H2 饱和检测与自停、H3 紧急停机、H4 回退链**，逐项写清触发条件、阈值、动作、
  告警字段、实现层（PC / 固件 / 模拟器）与故障注入验收；与卡47 §5、卡53 §9
  的关系为**叠加不替代**（H 层更严：±30% vs ±50%、冷却 60 s vs 30 s）。
- **纯文档，0 代码改动**：不实现门禁、不动协议（不加 `ESTOP` 包）、不改
  B3 = C 的决策；文件内自述"规格存在 ≠ 门禁存在——今天真机侧四道门禁一条都没落地"。
- 附现状盘点：固件无 OUT 斜坡、无饱和看门狗、无急停命令，唯一"急停"是写安全 SP。

### Added（主线建议链，B0/B1/B2）

- **B0 只读建议（卡88/91）**：Z-N 面板「AI 建议」页签 → `auto_tune_suggest.py`
  （整段辨识 → FOPDT/SOPDT → Z-N 三档 Kp/Ki/Kd + λ 灵敏度）→ `ApiBridge.suggest(refresh)`
  → `GET /api/suggest`；独立验收三面与真实辨识字段归一化（`643eb3a`）。
- **B1 建议历史 + 漂移叠加（卡92）**：`suggest_history.py` JSONL（只记可用报告，
  GET 与不可辨识不写盘）；`GET /api/suggest/history`；GUI「刷新历史」「漂移 + 建议
  叠加视图」（对象 K/τ/L 与三档 Kp 归一化曲线）。`fd6a6b4`。
- **B2 建议比较（卡98）**：`suggest_compare.py`（新鲜度 7 天半衰期 / 当前参数
  归一化距离 / 漂移一致性，阈值保守）；`GET /api/suggest/compare`；GUI「比较历史
  建议」对话框；结论只到“建议人工复核是否更新”，不选某次、不下发。`26ebef7`。

### Added（Pico 真机实证与会话工具，卡96/97）

- Pico 第三条真机路线落地：`mcu/pico/`（RP2040 + USB CDC，`VID:PID=2E8A:0005`）
  + `tools/pico_bringup.py`（`d256951`、`e6cc804`）；真机首联 **1–4 + NVM 跨复位
  PASS**（链路通路 60 帧 / PONG `fw_ver=0x02` / PID_ACK 四参一致 / 240 帧 12 s、
  `t_ms` 50.00 ms；NVM 写 37.25 → 复位 → 读回 37.25），证据
  `docs/telemetry/2026-11-18/pico-run1/`。**传感器/执行器/阶跃（步骤 5/6/7）尚未
  完成**，不把首联 PASS 扩写成整条路线 PASS。
- `tools/real_session.py` Pico 会话适配（卡97）：`--pico` 按 2E8A 自动挑唯一 CDC、
  名义波特率说明、`--budget-min` 逐段超时记 SKIP、`--skip-peripherals`、
  `--profile pico30`（SP 32→36）、`--check-plan`；TCP 干跑证据
  `docs/telemetry/2026-11-18/pico-dryrun-19098/` 与 `pico-budget-19100/`。

### Changed（长稳日常标准档 2 h → 30 分钟，2026-11-29，卡103）

- `tools/soak_test.py` 新增 `--preset 30min`（唯一档位）：30 min / 采样 10 s /
  调参 10 s / 阶跃 20 s / 断线重连 25 s / API GET 5 s·POST 60 s / 定时辨识 600 s；
  显式 CLI 参数仍优先。定位是 **B-09 已定案后的日常冒烟**，不是重新定罪。
- 修复命名档位门槛 bug：`mode == "soak"` 精确匹配导致 `--preset` 档既不连模拟器
  也不跑负载（只采样）；连接门槛改 `not args.baseline`、4 处负载门槛改
  `mode == "baseline" or self.win is None`。`pc/tests/test_soak_tool.py` +5 例（专项
  39 passed）。
- 30 分钟正档验收（`docs/soak/soak-30min-20261129-160147-verdict.md`）：**1800.9 s
  一次性跑完、`end_reason=target`**；RSS 分桶斜率 +18.6→+10.8→+2.5 MB/h 递减趋平
  （启动缓存期，与 2 h 档首 30 min 同型，按 B-09 定案不重复定罪）、句柄/线程为
  25 s 重连锯齿且基线不累积、渲染比 1.00、API 读 696 次 0 失败 P95 12.4 ms / 写
  5 失败全为断线窗口 409 P95 115.2 ms、辨识 2/2 成功（100%）、B-13 复算
  **clear**。`docs/SOAK_TEST.md` 档位表同步，2 h 档转历史档案。

### 版本与产物

- 版本三处对齐 **0.3.0**（`pc/serialpid/__init__.py` / `scripts/version_info.txt` /
  README），CHANGELOG 最高版本随升；`test_version_consistency.py` 守护。
- 本地重打包：`scripts/release.py --clean-tree`（干净 worktree 全量 + 自检 + 冒烟），
  产物、体积、SHA-256 与测试数见 `docs/releases/v0.3.0.md`。**不推 tag、不 push。**

## [0.2.4] - 2026-11-08（辨识与体验收口，不发布）

本版把卡61–69 的测试治理、瞬态自动辨识、闭环两步辨识（实验性）、IMC 模型基整定与
B-01 / B-05 两项体验缺口收进版本历史。按用户决策**不挂 GitHub Release、不推 tag**；
2026-11-18 18:07 从 HEAD `dbab4b6` 重打 `dist/SerialPID-Tuner-v0.2.4.exe`
（含卡77 与卡88 B0 只读建议链），代码与文档即版本。

### Decision（版本口径，2026-11-18，卡90）

- **维持 0.2.4，不升 0.2.5 / 0.3.0**：0.2.4 之后没有发布动作，卡76–89 属于收口、门禁、
  决策材料与长稳归档，不是新的用户可见版本；卡88 B0 只读建议链已入库（`dbab4b6`）但尚未验收。
  版本号是发布节奏，不按功能数量自动跳；B0 验收通过后，再按路线图开 0.3.0。
- **exe 已重打、不是旧快照**：2026-11-18 18:07 从 HEAD `dbab4b6` 重打
  `dist/SerialPID-Tuner-v0.2.4.exe`（SHA-256 `7d382d1b…8f6b`），已含卡77 的命令级
  ACK 与卡88 B0 只读建议链。旧包 `1e87…d90097f` 与 17:55 中间包 `8b00…fce1d9` 均作废。

### Added（长稳断点续跑，2026-11-18，卡93）

- `tools/soak_test.py`：每次采样后把已累计时长、分段边界、最后指标快照原子写
  `<csv>.soak-state.json`（tmp + flush + fsync + os.replace）；同命令再次启动自动
  收口上一段并从断点续跑，总时长为各段之和，`target=max(命令行, 状态)`。
- 主 CSV 单文件追加，末尾加 `segment` 列；续跑段每段独立 `<stem>-segNN.api.csv`。
  内存斜率 / 句柄 / 线程 / 渲染比只在段内计算，段间不拼基线；每段独立
  `--segment-warmup-s`（默认 60 s）跳冷启动。
- 报告固定写「**分段累计，不是连续 2 h**」，列每段起止、墙钟、判定窗口、结束原因；
  总时长只用于是否达标。`tools/soak_analyze.py --state` 可按段复算。
- 新增 8 例：原子写、Recorder 追加、两段/三段「中断→重启」累计 7200 s、
  不同内存基线不混、分段报告、`--state` 复算；专项 34 passed。干净 worktree
  @ `e2de7af` 全量 **1057 passed / 6 skipped / 52 subtests / rc=0**（194.09 s）。
- 边界：分段累计不能冒充连续 2 h；要回答“连续第 2 小时是否退化”仍需一次不中断的 2 h。

### Added（建议比较，2026-11-18，卡98 / B2）

- 新增 `pc/serialpid/suggest_compare.py`：只读比较建议历史与 `model_drift.jsonl`，
  输出新鲜度（7 天半衰期权重）、当前 Kp/Ki/Kd 到各次建议的归一化距离、建议模型
  变化与漂移曲线的一致性，以及 `latest` / `nearest` 两个索引。
- 一致性阈值保守：漂移 `<20%` 一律 `stable`；方向相反且两边都 ≥10%，或同向幅度差
  ≥50 个百分点，才写 `drift_detected`；漂移点不足写 `no_drift_data`，不猜。
- 结论只到“建议人工复核是否更新 / 继续积累 / 当前参数未知 / 无历史”，
  **不选择具体某一次、不写参数、不下发**；`auto_apply` / `writes_device` 恒 `false`。
- `GET /api/suggest/compare?limit=1–200&level=快/中/慢`（只读；空历史 200
  `available:false`、非法参数 400、无能力 runtime 501）；`ApiBridge.suggest_compare`
  从实时参数取当前值，取不到时回退最近一条历史快照并在 `current_source` 标明。
- GUI 建议页签新增「比较历史建议」+ `gui/suggest_compare_dialog.py`：表格（每次
  建议 / 新鲜度 / K / τ / L / 中档 Kp / 距当前）、对象模型趋势、一句结论；
  没有下发按钮。
- 新增 `test_suggest_compare.py` 13 例（新鲜度、归一化距离、空态、最新缺参不崩、漂移一致/反向/
  15% 不误报、无漂移数据、文本边界、API 只读/参数校验/501/405、GUI 不下发）。
  专项 13 passed；B0/B1 回归 44 passed；本轮工作区全量 **1096 passed / 6 skipped /
  52 subtests / rc=0**（337.31 s；含并行 Pico 测试）。

### Added（建议历史与叠加视图，2026-11-18，卡92 / B1）

- `pc/serialpid/suggest_history.py`：建议历史 JSONL（与 `model_drift.jsonl` 同目录、
  不同文件）。字段与漂移记录**同名对齐**（`recorded_at` / `status` /
  `model.{gain,tau1_s,tau2_s,delay_s,r2,rmse}`），另带 `suggestions.{快,中,慢}`、
  `current`、`comparison`、`window`；`tau1_s` 存 FOPDT 等效 τ（SOPDT 已降档），
  `tau2_s` 恒 0，`auto_apply` / `writes_device` 恒 false。
- 写入时机只有一条：用户在「建议 · 只读链」点「生成建议」（`ApiBridge.suggest(refresh=True)`）。
  `refresh=False`、`GET /api/suggest`、`GET /api/suggest/history` **都不写盘**；
  不可辨识的报告也不记（没有建议可记）。
- `GET /api/suggest/history?limit=10`（1–200）：摘要行 + `overlay`（`points` 与
  `normalized`，x 轴用序号，归一化以第一条为 1.0，缺失/零基准给 `null` 断线）。
- GUI：建议页签下方「刷新历史」「漂移 + 建议叠加视图」；`gui/suggest_drift.py`
  对话框内是"表格（最新在上）+ 两张曲线"（对象 K/τ/L、三档建议 Kp，均换算成
  "相对首次记录的倍数"），面板本身不加高处（避免顶高左栏最小高度）。
- 文档：`docs/IDENTIFICATION.md` §四·补.2 写清记了什么、在哪看、何时该重新辨识、
  何时该采纳新建议，以及本版不做"推荐采纳哪次"与自动下发。
- 测试：`test_suggest_history.py` 13 例（记录对齐、往返、坏行容忍、只记可用报告、
  叠加倍数、桥/API 只写一次、GUI 表格与曲线）；全量 **1070 passed / 6 skipped /
  52 subtests / rc=0**（210.91 s）。版本仍为 0.2.4，不推 tag、不 push。
### Added（工程门禁，2026-11-18，卡81）

- `scripts/check_close.py`：每卡收尾只读三检 = 工作区净度 / `dist` 产物新鲜度 /
  pytest `lastfailed` 缓存；`--scope docs` / `plan` 豁免新鲜度，默认软黄不阻塞，
  `--strict` 可升级为失败。不提交、不打包、不改时间戳。
- `scripts/check_artifact_freshness.py` 覆盖扩到 `api` / `ident` / `esp32` 产物；
  `pc/tests/test_check_close.py` 8 例锁住三检口径。提交 `89a9e0f`。
- 卡86 首战：`check_close` 对“4 项未提交 + exe 落后最新源码 30.2 min”真实遗留状态
  报 **2 项硬红**；4 项入库后用 `release.py --clean-tree` 从 HEAD `0b65146` 重打（`c5a0ffc`），
  卡88 收口后再从干净 HEAD `dbab4b6` 重打终包（`bca560f`），复跑 **PASS（硬红 0 / 软黄 0）**。
  抓取 → 修好 → 通过闭环成立，事实记入脚本 docstring，**不作永久豁免**。

### Added（真机会话预演加固，2026-11-18，卡94）

- `tools/real_session.py` 内置 `STEP_GUIDE` / `FAILURE_CHECKS`：每步固化
  “模拟器可预验 / 真机专属 / 失败先查三条”，FAIL 时打印并写入报告与缺陷草稿。
- 新增 `--rehearsal`：必须配 `--tcp`，固定短时 2/4/1/3/3 s、按提示语义自动回答、
  全五段跑；新增 `--card PATH`：生成一页 `docs/PLUG_IN_CARD.md`。
- 2026-11-18 18:31 `fake_mcu.py --port 19094` + `--rehearsal`：**退出码 0**，五段全走；
  段 1 的 1/5/6/8 SKIP、2/3/4/7 OBSERVED；段 2 220 行、段 3 260 样本、
  段 4 `IDLE→RUNNING→STEPPING→RUNNING`。证据 `docs/telemetry/2026-11-18/rehearsal-19094/`。
- 边界：模拟器口径 PASS/OBSERVED ≠ 真机 PASS；第 5/6/8 步及段 2/3/4 物理部分仍只能插板确认。
- 测试：`pc/tests/test_real_session.py` **17 passed**；干净 worktree @ `f3fc891` 全量
  **1049 passed / 6 skipped / 52 subtests / rc=0**（200.66 s）；末态 HEAD `32f1ffe`
  全量 **1070 passed / 6 skipped / 52 subtests / rc=0**（205.89 s）。首次全量 1 failed
  为并行负载下 `test_malformed_content_length_is_400[-5]` 连接中断，单跑 3/3 通过、
  无并行重跑全绿。

### Changed（exe 重打，2026-11-18，卡86）

- 旧 exe 停在 11-17 22:24，落后 `param_panel` / `messages` 等已提交源码 30.2 min；
  17:55 先从 HEAD `0b65146` 的干净 worktree 出中间包，避开卡88 未提交改动。
- 卡88 B0 入库（`dbab4b6`）后，最新源码 `zn_panel.py` 更新到 17:52:36，中间包再次落后；
  18:07 从干净 HEAD `dbab4b6` 重打终包，latest 源码到产物间隔 **15.0 min**。
- 终包：`dist/SerialPID-Tuner-v0.2.4.exe`，2026-11-18 18:07:37，55,558,746 B，
  SHA-256 `7d382d1b42a1ddd2e5e3034fb339280c5af9eafd69f9ed83281b8fe8afb98f6b`；
  稳定名副本同步，`dist/SHA256SUMS.txt` 同步。构建前全量 **1034 passed / 6 skipped /
  52 subtests**（173.96 s），冒烟 **3 s 存活**；FileVersion / ProductVersion `0.2.4.0`。
  提交 `bca560f`。

### Changed（长稳收尾 + B-13 判据，2026-11-18，卡84）

- 2 h 标准档实际只到 **1.54 h**（`t_s` 0.9→5561.2 s），23:22:25 由 `shutdown.exe`
  发起关机、23:42:34 停机，无 `end` 事件：**关机截断，不是崩溃、不是 2 h 通过**。
  新增 `tools/soak_analyze.py` 只读分析；句柄 / 线程 / 渲染 / API / 辨识逐项归因，
  渲染 10 min 分箱 p50 1.09→1.86 ms（1.28×）留作待排查项。
- B-13 新增判据文档与 8 场景矩阵（`docs/soak/b13-criterion-20261117.md`），
  `BUGS.md` 改为“**有判据、待真机**”；模拟器无 `i_clamp`，不与 `mcu/Src/pid_calc.c` 等价。

### Changed（路线图决策材料，2026-11-18，卡82）

- `docs/ROADMAP.md` 顶部新增“主人决策视图”：四方向各三行（价值 / 依赖·风险·工作量 /
  推荐立场）+ 推荐排序（②只读 B0 → ①缓 → ④缓 → ③不做）+ 选中后第一张卡；
  主人未拍板前保持草案、不出正式卡。

### Added（未发布，2026-11-17，卡77）

- **命令级确认超时（B-07）**：`PID_SET` 等 `PID_ACK`、`SP_SET` 等 SP 遥测回显、
  `STEP_START` 只等 `StepPhase.RUNNING` 事件；默认 2 s（0.5–10 s 可配，写入
  `comm.ack_timeout_s`），超时只报“已下发但未收到确认”，**不自动重发**；`STEP_STOP`
  因幂等停止可能无事件而不登记。参数 / 阶跃面板给三段式提示，API 504 同口径。
- **吞 ACK 故障注入**：内置模拟器故障面板新增第四根滑杆，只吞 `PID_ACK` /
  `STEP_EVENT`、遥测照常，用来离线复现“设备不回确认”。提交 `7c50d50`；
  `pc/tests/test_command_ack.py` 11 例 + GUI 端到端；PC 全量 995 passed / 6 skipped /
  52 subtests（rc=0）。

### Changed（文档终清，2026-11-18，卡85）

- `docs/BUGS.md` 三态终核：开放 B 类保持 **2**（B-02 待硬件、B-06 模拟器边界），不把
  无变化项强行关闭；P 类合计仍 **5**，其中 **P-04 从“待真机”分离为“待干净 PC 环境”**
  （本机 v0.2.4 exe 已冒烟，但当时包早于卡77；卡86 已于 18:07 重打，冒烟仅 3 s；
  干净 Windows / 杀软 / 长驻未验），P-01/P-02/P-03/P-05 仍待真机；
  已修复 **26**。B-06 的 `engine.py` / `plant.py` 行号按当前代码更新。
- `docs/PROJECT_STATUS.md` 同步：卡85 首跑 **995 passed / 6 skipped / 52 subtests / rc=0**
  （2026-11-18，194.77 s）；卡81 的 `test_check_close.py` 8 例入库后，卡90 在干净
  HEAD `0b65146` 复跑 **1003 passed / 6 skipped / 52 subtests / rc=0**（179.46 s；
  工作区 177.24 s 同结果，已提交用例，作为当前基线）。
  版本 0.2.4，P-05 仍 0 串口；v0.2.4 exe 在卡85 复核时为 `1e87…d90097f`，
  卡86 于 18:07 终包为 `7d38…8f6b`（17:55 中间包 `8b00…fce1d9` 已作废）。产品代码未改，仅文档口径。

### Changed（补丁重打包，2026-11-17，卡76）

- 产物按 HEAD 重打：`master` @ `8d90b8a`、2026-11-17 22:24:19、55,530,705 B、
  SHA-256 `1e87cdaaa0c26934b16fde5bf3fa15c668f16203e87e261bfd40f63a7d90097f`
  （`dist/SHA256SUMS.txt` 已同步，报告见 `docs/releases/v0.2.4.md`）。旧包（11-08 18:00）
  早于 `331e4b6`，缺 `/api/model/identify` 的 NaN→null 兜底，本次产物与源码对齐；
  B-21 的修复本身是测试基础设施收口（`7f91e0c` 只改 `pc/tests` 与文档），
  **旧产物不存在 B-21 的行为缺口**——重打的理由是产品代码已变，不是"补 B-21"。

### Added（稳定能力）

- **瞬态自动检测与截窗（卡62）**：`pc/serialpid/ident/transients.py` 从日常遥测里
  自动找 SP（无 SP 时退回 OUT）阶跃，按“滑动差分 + 稳定窗确认”四关过滤毛刺，
  逐个截出基线段 / 响应段后交给既有辨识引擎；`tools/ident_demo.py` 一键出 Markdown。
  连续两次瞬态分别截窗、分别辨识，不混成一次拟合；截断或基线不足一律
  `not_identifiable`。闭环 SP 结果固定加“供趋势参考”注记。
  真机两份归档数据（`Ki015_878s.csv`、`Ki015_19.6min_20000frames.csv`）SP 恒 32，
  均检出 **0** 次瞬态（负样本符合预期）；功能正样本目前只有 TCP 模拟器 telemetry，
  **真机 SP 阶跃正样本仍未取得**（见 Known Issues）。
  勘误：卡面写的 `123.csv` / `456.csv` 库内不存在，实际对应
  `Ki015_878s.csv` / `Ki015_19.6min_20000frames.csv`，已在 `docs/IDENTIFICATION.md` 列表。
- **IMC / λ 模型基整定（卡68）**：新模块 `pc/serialpid/imc_tuning.py`，按 FOPDT
  解析式给 `simc`（默认，Skogestad）与 `rivera` 两种形式，λ 取 1 / 2 / 3 倍 τ；
  文献算例在单测里锁死（A：Kp=10/3、Ti=10；B：Kp=4.2、Ti=10.5、Td=10/21）。
  真机定性模型（K=0.193 / τ=142 s / L=45 s）上 IMC 快 / 中 / 慢三档超调均为 0%，
  调节时间 577 / 1145 / 1586 s；Z-N 开环 Kp=19.62、超调 5.85%、330 s。
  延迟 ±50% 时 Kp 从 2.4005 变到 2.0932，面板固定显示区间而不是单值。
  Z-N 面板新增第三页签「模型基 · IMC」，支持手填 / 一键带入最近辨识结果 /
  定性模型，只到“建议”，不自动下发；`not_identifiable` 时拒绝给数字。
  **验证范围是 PC 模拟器闭环，不是真机**（现场无传感器 / 执行器）。
- **四曲线显隐与事件日志导出（B-05，卡69）**：`plot_panel` 增加 SP / PV / OUT / ERR
  四个独立复选框，显隐写入 `config.json` 的 `plot_visibility` 并重启恢复；
  `log_panel` 增加 2000 条事件环形缓冲与「导出日志」，行格式
  `[YYYY-MM-DD HH:MM:SS.mmm] LEVEL 消息`，文件头注明“仅含最近 N 条 / 本次导出 X 条”。
  导出遥测 CSV 仍是全量五列，不受显隐影响。**未做文件级滚动日志**（无
  `RotatingFileHandler`），落盘是用户手动导出、按环形上限截断。
- **PONG.status 三态产生路径（B-01，卡69）**：固件 `app_status()` 补 IDLE：
  阶跃中 2 / 未使能 0 / 其余 1；`pid_app_tick()` 首拍自动使能（保留上电自运行），
  `pid_app_stop()` 后保持 IDLE，有效 `PID_SET` / `SP_SET` / `STEP_START` 才恢复
  RUNNING；模拟器 `SimEngine` 同步 `stop_control()` 与三处命令分支，主机断言同步。
  **关闭的是“无产生路径”的代码缺陷；真机 PONG.status 仍未 OBSERVED（归 P-05）**。
- **异步断言哨兵（卡61）**：`pc/tests/async_lint.py` 在 pytest 收集期扫描
  `time.sleep(...)` 后立刻断言、无上限 `while True` 等写法并打印处置提示；
  `ASYNC_ASSERTIONS.md` 记录全库 30 处 `time.sleep` / 3 处 `while True` 的逐条处置。
  这是测试基础设施，不改变产品行为；全量连续十次 10/10 通过（每次 853 passed）。

### Added（实验性能力，默认不参与自动决策）

- **闭环两步辨识（卡67，`experimental`）**：`pc/serialpid/ident/two_stage.py` 先用
  已知 PID 参数从 SP/PV 重建参考输入，再以第一步模型为种子做闭环一致性细化；
  `tools/ident_two_stage.py` 出对照报告，三级标签判据成文（`validated` /
  `experimental` / `low_confidence` / `not_identifiable`），闭环数据**永不**进入
  `validated`。
  模拟器闭环（有 SP 阶跃）：两步法 R² 0.99997、RMSE 0.0146，直接法 RMSE 0.3377，
  降幅 **95.7%**；模拟器日常（SP 恒 32、仅初始偏差）：直接法 `not_identifiable`
  （R² 0.281），两步法 R² 0.9849、降幅 **85.5%**。
  **真机 878 s 上反而更差**：两步法 R² 0.46–0.51、RMSE 降幅 −157%～−169%，
  仍判 `low_confidence`；原因是低激励（SP 恒定、PV 方差 0.234）与 Kp/Kd 无书面记录。
  门槛未放松，**日常闭环数据不要直接拿两步法参数去整定**。

### Fixed

- **B-01（卡69）**：`PONG.status` 的 `IDLE=0` 从“协议里的死值”变成可达状态
  （首拍前 / 显式 `pid_app_stop()` / 软复位回 PONG），固件、模拟器、主机断言三处同步；
  真机实测仍随 P-05。
- **B-05（卡69）**：补齐多曲线显隐（四曲线独立开关 + 配置持久化）与事件日志落盘
  （2000 条环形缓冲 + 手动导出）；自动滚动文件日志不在本版范围。
- **B-22（卡61）**：回滚用例改桩事件就绪 + 3 s 有界轮询，失败附写入历史与线程栈；
  定点连跑 10/10、全量连续十次 10/10。属“测试判据修正，产品无缺陷”。

本版发布时快照为开放 B 3 / 待真机 P 5 / 已修复 23；经卡77 关闭 B-07、卡78 消除 B-23，
2026-11-18 卡85 终核后的当前口径是 **开放 B 2 / 待真机 4 + PC 环境 1 / 已修复 26**，
以 `docs/BUGS.md` 第五节为准（历史发布报告 `docs/releases/v0.2.4.md` 保留发布时快照，不回写）。

### Known Issues

- **真机 SP 阶跃考卷仍未取得**（卡66）：仓库内没有“真机 SP 阶跃 + 足够长响应”的
  CSV，只落了前置缺失登记与采集入口；`docs/soak/card66-dryrun*-transients.md` 的
  3 次瞬态来自 TCP 模拟器，**不是真机**，不得引用为真机验证。
- **闭环两步法只到实验性**：模拟器上有量化收益，真机日常 878 s 反例明确；
  低激励、PID 记录缺失时不给可用参数，`low_confidence` 门槛不放松。
- **B-02** 待硬件选型：实物引脚 / 传感器 / 执行器接口与标定值未定。
- **B-06** 模拟器口径：已闭环，但未建模执行器死区 / 回差 / 速率限制、参数漂移、
  环境扰动与传感器动态；模拟器参数不能直接搬到真机。
- **P-01–P-05**：P-01 / P-02 / P-03 / P-05 仍待真机（含 B-01 的真机 PONG.status
  OBSERVED、首联八步 0/8）；**P-04 不依赖真机，转“待干净 PC 环境”**（v0.2.4 exe 已于
  11-18 18:07 重打并冒烟 3 s，含卡77 与卡88 B0；干净 Windows / 杀软 / 长驻未验）。
- **B-23** 已消除（2026-11-17，卡78）：pyqtgraph 0.14.0 `LabelItem.sizeHint`
  第三方告警已加兼容兜底，stderr 清零；不计产品缺陷。
- **2 h 标准档未跑满**：卡84 只到 1.54 h，23:22 关机截断，不是 2 h 通过；
- **8 h 长稳没有重跑**：按用户决策关机中止，不得写成“8 h 通过”。

### 辨识能力是什么（给非开发者的两句话）

它从一段 CSV 里估算被控对象的增益、时间常数和延迟，并在结论末尾明确标出这个模型
可不可信；不可信就不给参数。它有用，是因为它把“对象是什么脾气”从老师傅的手感变成
可复查的数字，同时避免拿一个好看的假模型去整定真机。

## [0.2.3] - 2026-11-08（版本收口，不发布）

本版把 0.2.2 之后的 AI 通道收口、系统辨识与模型漂移、API 安全验收、8 h 长稳中断定论与 API 生命周期修复收进版本历史。
按用户决策**不挂 GitHub Release、不推 tag**；只本地刷新 `dist/` 产物，代码与文档即版本。

### 收口（B-09 长稳定论，卡54）

- **B-09 关案：未发现缓慢内存泄漏。** 三份证据同向：
  - 30 min tracemalloc 分代：满载后 1300–1800 s 斜率 **+2.6 MB/h**，Top20 中 **87.6%**
    是 `TelemetryBuffer(maxlen=20000)` 的容量填充（约 4.52 MB）；
  - 4 h 档：3.98 h、1711 采样，RSS 105.0 → 114.1 MB，满载后 **0.9 MB/h**，坏帧 0；
  - 8 h 中断样本：2.47 h、1078 采样，满载后 **0.96 MB/h**，末 30 min **0.49 MB/h**，
    句柄 316→307、线程 41→35，坏帧 0、`errors=0`；末事件是 `step-stop`，无正常 `end`。
- 8 h 档按用户决策关机中止，**不是异常**：CSV 完整可解析、无 `.errors.log`；
  归档为 `docs/soak/soak-8h-20261107-1934.csv`，报告
  `docs/soak/soak-8h-20261107-1934-interrupted.md` 明确标注“用户决策中止，非异常”。
- 限制：8 h 档未跑完，本版**不声称“8 h 通过”**；RSS 含分配器 / Qt 缓存，判泄漏以
  分代对比为准。

### 修复（API 生命周期，卡54 验收卡46–50）

- `pc/serialpid/api/server.py`：`_ApiHTTPServer` 对活动连接记账，`server_close()` 对残留
  keep-alive 连接主动 `shutdown` + `close`，避免 handler 线程在解释器退出/GC 阶段被强拆
  （Windows + Qt 下表现为 `Fatal Python error: Aborted`）。
- `pc/serialpid/gui/api_bridge.py`：`start()` 重启 UI / job 定时器并立即快照参数，
  `stop()` 停掉两个定时器；API 关闭后不再每 500 ms 读界面、窗口销毁后不留 QTimer 回调。
- `pc/tests/test_api_bridge.py`：fixture 末尾 `deleteLater()` + `processEvents()`，
  不等 GC 收 QObject。
- `GET /api/model` 的 `limit` 改为严格校验：`0` / 负数 / 非整数 / 超过 100 一律 `400`
  （`/api/telemetry` 等仍按既有口径超限静默夹取，行为不变）。

### 卡55 增量（并入 0.2.3）

以下为卡55 的固件量程与 `fw_ver` 口径修复，随 0.2.3 一并收口；本版不单独为它发版。

### 修复（固件参数防线，卡55）

- `mcu/Src/pid_app.c` 的 `PID_SET` 不再只查 NaN/Inf：新增绝对量程校验
  `PID_GAIN_ABS_MAX=10000`（Kp/Ki/Kd）、`PID_SP_ABS_MAX=100000`（SP），越界或非有限时
  回 `PID_ACK(result=1)`，**四个参数一个都不生效**，回显板内旧值。边界值接受，负增益放行。
- `SP_SET` 同一量程：越界回 `ERROR(0x01 PID_ERR_PARAM)`，旧 SP 继续运行。
- 上电恢复的 Flash/NVS 快照同样复核量程；历史越界快照按无效处理，回落默认值。
- `mcu/Inc/pid_app.h` 新增上述两个宏，注释写明取值依据（PC 默认范围放大两个数量级）。
- **固件核心已变更（ESP32 与 H750 共用 `pid_app.c`）：建议重烧固件**；本次不依赖真机验证，
  host_test 已覆盖。
- `mcu/test/app_host_test.c` 新增量程用例：Kp/Ki/Kd/SP 越界各一、边界值接受、多参越界全不生效、
  `SP_SET` 越界回 ERROR、越界 NVM 快照丢弃。

### 修复（fw_ver 口径统一，B-08，卡55）

- `pc/serialpid/sim/engine.py` 默认 `fw_version` 由 `0x10` 改为 `0x02`，与固件
  `mcu/Inc/pid_app.h` 的 `PID_FW_VERSION=2u` 对齐。
- `pc/tests/test_comm_loopback.py` 的构造与断言同步改 `0x02`；新增守护用例
  `pc/tests/test_fake_mcu_thin.py::test_sim_default_pong_matches_firmware_version`。
- `docs/PROTOCOL.md` §4.3 补 `PID_SET` / `SP_SET` 量程规则与拒绝语义；`docs/BUGS.md` B-08 关闭。
- `docs/bringup.md` 离线自测记录回填：模拟器第 2 步版本对照已对齐；第 3 步仍是模拟器缺口（B-11），
  不要读成固件问题。

### 新增（卡51 · 系统辨识：从遥测反推对象模型）

> **本版状态：库 + CLI + 用例全部落盘，仿真自验证五组全过，真机数据给出明确结论。**
> 纯 numpy、不依赖 Qt、不引 scipy；没有 GUI 入口，按任务卡只交付算法包与命令行。

- 新包 `pc/serialpid/ident/`（六个源文件）：FOPDT / SOPDT 模型族与离散仿真；
  CSV / 数组两种数据入口（表头别名、`t_ms` 自动换算、非均匀采样 >25% 才重采样）；
  阶跃段自动截取（SP / OUT 两候选取幅度大者，基线取阶跃前、稳态取末 10% 中位数）；
  辨识主流程（对数网格 + 坐标下降 + 二维细扫，增益与基线联合最小二乘，
  AIC 选型）；三态结论（`ok` / `low_confidence` / `not_identifiable`）；
  导出 `-ident.json` / `-ident.md` / `-residuals.csv`（`t_s,pv,model,resid`）。
- `python -m serialpid.ident <csv>`：`--model`、`--smooth`、`--min-step`、
  `--step-signal`、`--max-delay-steps`、`--no-closed-loop`、`--out`；
  退出码 `0` 可用/低置信、`2` 不可辨识、`3` 数据或配置错误。
- 自验证五组（真值取自 `serialpid.sim.plant`）：无噪声三组 τ_eff 偏差 ≤1.3%
  （要求 <2%），带噪声/粗糙量化 ≤2.3%（要求 <10%），五组增益偏差 ≤0.25%，
  R² ≥ 0.9987；大延迟组延迟误差 0.1 s。
- 真机 `Ki015_19.6min_20000frames.csv`（卡51 的 456.csv）：SP 恒 32、闭环无阶跃，
  PV 仅动 0.6 度而 OUT 爬 8 个单位，K 与 ambient 数学上不可分 →
  明确返回 `not_identifiable`（R²=0.162），**不给伪参数**；同对象 878 s 段
  （PV 跟随 1.2 度）给实验性 `K=0.193`、`τ1=142 s`、`D≈45 s`、`τ_eff=186 s`、
  R²=0.925，状态强制 `low_confidence`（闭环）。
- `docs/IDENTIFICATION.md`：模型定义、算法、三态阈值、五组考卷、真机对照、
  已知限制（闭环偏差 / τ 与 D 相关 / 两级 τ 可互换 / 噪声低估 τ / K-ambient 不可分 /
  饱和段不可辨）与验收对照表。
- `pc/tests/test_ident.py`（21 项）：五组真值边界、SOPDT 升档与强制两档、
  平滑窗口生效、阶跃段边界、四类不可辨识、闭环降级、残差/JSON/CSV 导出、
  配置校验、CSV 别名与缺列、**包内源码不含 scipy import**、真机两份数据（文件缺失则 skip）。

### 新增（卡52 · 定时模型辨识与漂移跟踪）

- `tools/model_tracker.py`：定时截取遥测 → 调卡51 辨识引擎 → 记录模型参数随时间的
  变化 → 生成漂移图与人话报告；支持 `--once` / `--loop`，配置见
  `docs/model_tracker.example.json`。
- **只读边界写死在结构里**：对 API 只发 `GET`（`/api/status`、`/api/telemetry`），
  没有任何 POST / 下发参数路径；辨识数值全部来自卡51 引擎，本工具不重算、不二次加工。
- 文档 `docs/MODEL_TRACKING.md`：模型漂移曲线、重整定判据、LLM 只负责把数值转成
  人话且输出标“AI 生成，仅供参考”；LLM 不可用时降级为纯数值报告。
- `pc/tests/test_model_tracker.py`（17 项）钉住只读边界、字段映射、降级路径与配置校验。

### 新增（卡46/53 · 本地 HTTP API 与安全验收）

- `pc/serialpid/api/server.py`：内嵌 HTTP 服务，默认绑 `127.0.0.1:8321`（被占用向后顺延，
  最多 20 次），token 非空时所有 `/api/*` 校验 `X-Token`。端点以实现为准：
  `GET /api/status|telemetry|telemetry/csv|frames`、`POST /api/pid|sp`、
  `POST /api/step`（恒 `501`）；写端点返回的是**设备 ACK 回显**，不是乐观答复。
- 请求体上限 64 KiB；POST 带 `Content-Type` 时只认 `application/json`；`limit` 严格校验，
  `/api/model` 越界回 `400`；错误响应固定文案，不含类名 / 路径 / 栈。
- `pc/tests/test_api_security.py`（74 例，随全量常驻）：量程注入（含 `Kp=1e9`、NaN/Inf、
  400 位整数）、畸形 / 空 / 10 MB body、token 边界、50 并发写、ACK 超时 `409/504`、
  绑定边界、信息泄露七面。卡53 由此修复 B-15–B-18，B-19 按“加固类记录”写死语义。
- `docs/AI_API.md` §9 补安全模型：威胁模型、各端点信任边界、token 局限、人机 / 多客户端
  互斥（单写锁、后写生效、不做 409 的理由）。自动调参演示 `tools/ai_tune_demo.py`
  走同一 API（0.2.2 已记），两轮报告在 `docs/ai_tune/`。

### 新增（测试治理，卡48 · 异步断言规范）

- `pc/tests/ASYNC_ASSERTIONS.md` 转正：判据落**自己持有的实例**、有界轮询不固定 `sleep`、
  失败自动附线程栈；工具 `pc/tests/async_wait.py` + `conftest.py` 钩子。
- 并发 / 重连 / 线程退出类用例按此改写，消除“重跑就好”的假红；B-12 的误报口径一并修正。

### 新增（测试治理，卡61 · 第三例偶发与异步哨兵）

- `test_ai_tune_demo.py::test_closed_loop_rolls_back_when_worse`：桩服务加就绪信号与
  `rollback_done` 事件，回滚完成判定改 `async_wait.poll_until`（3 s 有界），失败信息
  附写入历史、桩侧参数与线程栈；去掉“固定窗口 + 即时看计数”的赌调度写法。
- 新增 `pc/tests/async_lint.py` + `conftest.py::pytest_collection_finish`：收集期 AST
  扫描 `time.sleep()` 后直接 `assert`、无 `break` 的 `while True`，以文件行号告警，
  只提醒不改判定；合法负向观察窗 / 测量窗用 `# async-ok: <理由>` 放行。
- 新增 `pc/tests/test_async_lint.py` 8 条守扫描器判据。全库哨兵评估清单与逐条处置
  写入 `pc/tests/ASYNC_ASSERTIONS.md`；同时把 `test_comm_disconnect.py` 的
  “重连后 sleep 0.2 s 即时断言”改为有界负向观察窗。
- 全量连续十次 **10/10 零失败**：每次 `853 passed / 6 skipped / 52 subtests`、退出码 0，
  152–160 s；定点回滚用例另连跑 10 次通过。证据 `docs/soak/card61-ten-full-success.txt`。

### 修复（工程收尾，卡55 / 历史沿革）

- NVM 调试日志改留本机 `docs/bringup/*.log`，`gitignore` 明确不入库，避免含本机路径的
  现场日志被误提交；H750 USART1 初始化修复见 0.2.2 段，本版只复核“未回烧、不写成已验证”。

### 新增（卡58 · 模型辨识报告与 API）

- 新增模型报告对话框 `pc/serialpid/gui/model_report.py`：一键把当前遥测窗口交给卡51
  引擎，展示模型族、K / τ / D、R² 与“不可辨识”原因；不可辨识时不摆候选参数。
- `POST /api/model/identify` 与 `GET /api/model` 的 `identify` 字段：纯计算、只读缓存，
  不下发任何设备参数；空缓冲区 `409`，窗口越界 `400`，闭环数据仍强制 `low_confidence`。

### 新增（卡64 · 轻量性能基线哨兵）

- `tools/bench.py`：30 秒级只测四项——曲线 `render_now`（20000 点单帧）、
  `SimEngine.feed` 通信帧处理（1000 帧）、标准数据集辨识（492 点，耗时 + 增益误差 /
  R²）、`/api/status` P95（100 次/轮 × 3 轮）；每项取中位数，输出单个 JSON。
- `tools/bench-baseline.json` 入库并带环境标注；跨机器只比比例（render 3× 且
  不低于 3 ms 原预算，其余 1.5×），不拿本机绝对值互判。
- `--compare` 超阈值退出码 1，可直接挂本地 / 固定规格 runner；基线缺失提前退出 2。
  基线更新必须单独提交并写明“为什么变快”，拒绝用抬基线掩盖退化。
- CI 新增 `pc-bench` job：只跑 `--out` 上传趋势文件，不做硬比较（托管 runner 抖动）。
- 新增 `pc/tests/test_bench_tool.py` 12 条；注入 10 ms 单帧慢化后 `--compare` 必报红。
  口径与边界见 `docs/BENCH.md`。

### 修复（卡56/57 · 深层 JSON DoS 与模拟器量程）

- **B-20（卡56）**：进 `json.loads` 前用 `safe_json_loads` 逐字节扫嵌套深度，超过 64 层
  直接 `400 json_nesting_too_deep`，不再让 Python 3.13.3 的 C 解析器 abort 进程；
  字符串字面量内的括号不计深，恰好 64 层放行。安全套件补深层/边界/数组/字符串四组用例。
- **B-11（卡57）**：`SimEngine` 复刻固件量程（Kp/Ki/Kd 1e4、SP 1e5、阶跃幅值与保持时间），
  越界回旧四值且 `result=1`，与固件 ACK 逐字节一致；首联第 3 步不再因模拟器误判。
- **仿真线程收口（卡60 收口）**：窗口 `closeEvent` 只停 API 与通信线程，仿真引擎线程会活到
  进程退出；补 `_stop_sim_engine()`，关闭窗口即停引擎。
- `docs/PROTOCOL.md` §4.4 补 `STEP_START` 参数合法性对照（长度≠8 → `ERROR(0x70) code=0x02`；
  幅值/保持时间越界 → `ERROR(0x05)`；`STEP_STOP` 无阶跃静默），并新增
  `docs/SIM_FIRMWARE_PARITY.md` 逐条审计固件与模拟器的量程 / 长度 / 错误码差异。

### 清理核验

- F-04（`app_send_type` 死函数）在当前 `mcu/Src/*.c`、`mcu/Inc/*.h` 中已不存在，18 个 static
  函数均有引用；本卡无删除动作，只复核 `-Wall -Wextra` 零告警。

### Known Issues（0.2.3）

- **真机八步 5/6/7 未完成（卡59）**：当前 ESP32 固件 `BOARD_SIM_PLANT=1`，PV/OUT 是仿真
  对象；真实 ADC 通道与 LEDC 输出未接传感器 / 执行器，步骤 5、6 标“不适用”，步骤 7
  （闭环阶跃）未做。步骤 8 掉电 NVS 读回已 PASS，八步自测未整体关账。
- **8 h 档未跑完**：本版只用 2.47 h 中断样本 + 4 h 档 + 30 min tracemalloc 分代三证同向
- **8 h 档未跑完**：本版只用 2.47 h 中断样本 + 4 h 档 + 30 min tracemalloc 分代三证同向
  判 B-09 无罪，**不声称“8 h 通过”**；8 h 档按用户决策关机中止，报告已标注“非异常”。
- **AI 真机整定未做**：`/api/step` 仍恒 `501`；`docs/AI_API.md` 的结论来自内置模拟器 +
  真实 API（8321）两轮演示，不能直接搬到真机。
- **H750 挂起**：USART1 修正版未回烧，WCH-Link 不在位；P-05 仍标挂起，不写成已验证。
- **macOS zip 中文文件名**（发布工程遗留）：v0.2.1 的 macOS 包未带 UTF-8 文件名标志，
  解压可能乱码；本版不发布，无新包。
- **pyqtgraph 0.14.0 `LabelItem._sizeHint`**：全量测试 stderr 会反复出现
  `AttributeError: 'LabelItem' object has no attribute '_sizeHint'`（`LabelItem.py:132`），
  不影响用例结果；已记录，升级/降级排下一批，不在本卡改第三方包。
- **本版不挂 Release**：只本地重打 `dist/` 的 v0.2.3 产物；GitHub Release / tag / 分发页均不做。

### 测试（0.2.3）

- 全量 PC 回归见 `docs/TEST_REPORT.md`；本版收口实跑 **845 passed / 6 skipped / 52 subtests**，
  退出码 0。卡53 的 HTTP API 安全套件 74 例、卡56 的深层 JSON 边界、卡57 的固件一致性、卡58 的 API 辨识、\n  卡51 的辨识 21 例、卡52 的模型跟踪 17 例、
  卡55 的 fw_ver 守护 1 例随全量常驻；卡46/47 的并发残留已由 API 生命周期修复收口，
  不再需要 `--deselect`。
- MCU 主机测试按用户决策暂停，未计入；卡55 的固件量程用例已在 `mcu/test/after-host.log` 留档。

## [0.2.2] - 2026-11-08（版本收口，不发布）

本版把 0.2.1 之后的真机路线、长稳压测与 AI 接入规范收进版本历史。按用户决策
**不做 Release、不推 tag、不打分发页**；本机也未出 0.2.2 安装包，代码即版本。

### 新增（ESP32 真机支持，卡45）

- `mcu/esp32/`：独立 ESP-IDF 工程，把纯 C11 的三层核心（`pid_comm` / `pid_calc` / `pid_app`）
  原样编进 ESP32，未改核心代码。板级六回调完整：UART0 收发、`esp_timer` 时基、NVS 参数快照、
  `esp_restart` 复位，PV/OUT 默认走仿真对象，`BOARD_SIM_PLANT=0` 可切 LEDC PWM + ADC。
- 控制节拍用 FreeRTOS 任务 + `vTaskDelayUntil`（10 ms 控制 / 50 ms 遥测），接收走 UART 事件任务、
  只入环不阻塞；与 STM32 的中断逐字节模型差异写进 `docs/bringup.md` §9.3。
- 烧录链：`esptool` 三段写入（bootloader / partition-table / app），CH340 板免调试器；
  README 记录 `--before=no-reset` 的实测用法，避免自动下载电路失效时“烧录成功但串口静默”。
- 真机首联证据：`docs/esp32_report_20261107_210212.md` 记录第 1–5 步 PASS——
  PONG `aa550202020160fc77777777`、PID_SET→ACK 四参一致、遥测 301 帧/15 s（固件 `t_ms` 间隔 50.00 ms）、
  NVS 写 42.50 后复位读回 42.50；闭环运行 16+ 分钟稳态误差约 1/1600。
- 原始帧证据：`docs/esp32_frames_20261107_*.jsonl` 与对应 `esp32_report_*.md`。

### 修复（H750 USART1 初始化，卡34/41）

- `mcu/h7_board/Core/Src/board.c`：`MX_USART1_UART_Init()` 显式
  `__HAL_RCC_USART1_CONFIG(RCC_USART1CLKSOURCE_D2PCLK2)`，并把 `gState / RxState` 复位。
  H7 的 `RCC_D2CCIP2R.USART1SEL` 是 3 位，残留 6/7 保留值时 HAL `UART_SetConfig` 返回
  `HAL_ERROR`，固件会死在 `Error_Handler()`，现象是 UART 完全不工作。
- `mcu/Src/main_example.c`：启动接收改为 `HAL_UART_AbortReceive_IT()` →
  检查 `HAL_UART_Receive_IT()` 返回值；失败直接 `Error_Handler()`，不再静默丢弃 `HAL_BUSY`。
- 改后 SIM 重编 16,948 B / 12.93%，RAM 17,520 B，`warnings=0`；**尚未回烧**（WCH-Link 不在位）。

### 新增（长稳压测，卡38）

真实墙钟长稳压测：不再用"几分钟加速跑"推长时间行为。

### 新增（卡38）

- `tools/soak_test.py`：小时级挂机压测。走真实界面路径（点连接、下发 PID/SP、触发阶跃、
  周期断线重连），20 Hz 遥测 + 帧日志与曲线队列全程满载；默认每 10 s 采样一次，
  记录工作集内存 / 句柄 / 线程 / 单帧渲染耗时 / 心跳 RTT / 帧计数器，边跑边写 CSV。
- 判定口径内置且可单测：内存按最小二乘斜率（≤5 MB/h 且首尾差 ≤20 MB）、句柄 ≤5、
  线程 ≤2、渲染前后半均值比 ≤1.2；短于 10 分钟只出"跑通校验"、前 60 s 预热不计入判定。
- 任何回调异常都写 `<csv>.errors.log` 并计数，不中断长跑、也不被重试掩盖；
  Windows 下用 `SetThreadExecutionState` 阻止睡眠，配置隔离到输出目录。
- `scripts/soak_night.ps1`：顺序跑 4 h + 8 h 两档（并行会互相污染指标）。
- `docs/SOAK_TEST.md`：工具、口径、实测与限制；`PRESSURE_TEST.md` 顶部加范围说明，
  明确"加速等效 ≠ 真实长跑"。

### 测试（卡38）

- 新增 `pc/tests/test_soak_tool.py`：CSV 表头与格式、斜率拟合、四类判定、短跑与预热窗口、
  异常计数、报告字段、时长解析优先级、非 Windows 的睡眠空操作。

### 新增（卡47 · AI 自动调参演示与接入规范）

> **本版状态：已落盘并在内置模拟器上跑通真实闭环。** 端点契约以
> `pc/serialpid/api/server.py` 实现为准（本文档按实现逐字段复核）；演示脚本已对
> 真实 API 跑通「读 → 判 → 写 → 等 ACK → 观察 → 回滚 → 报告」，产物在 `docs/ai_tune/`。
> 真机参数整定仍需人工确认。

- `tools/ai_tune_demo.py`：外部 AI 调参的最小可信样本。约三百行、只依赖标准库 + requests，
  跑通「读 `/api/telemetry` → 算指标 → 按规则决策 → `POST /api/pid` 拿 ACK → 观察期复算 →
  变差自动回滚 → Markdown 报告」的全闭环。决策只动 Ki 且保守（同号偏差加一档、振荡降一档），
  安全约束在代码里真实生效：单次 ±50%、30 s 冷却（状态落盘跨进程有效）、恶化 10% 回滚、
  恶化 3× 触发紧急停止恢复 SP、观察期 <10 s 或 <10 个采样不下结论；`504` 改成查询
  `/api/status` 而不是重发。**结论分四档**，前后差异落在 ±10% 噪声带时报"变化未超出阈值"，
  不冒充"改善"（这是真机实跑踩出来的：`|err|` 12.90 → 12.94 被判成了改善）。
- `docs/AI_API.md`：外部接入规范——七个端点与**真实响应形状**（`/api/telemetry` 是
  `{ok,limit,count,samples}` 而不是裸数组）、错误码机器码表（`invalid_param` /
  `not_connected` / `ack_timeout` / `internal` 等）、curl 与 Python 两套示例、
  自动调参安全规范五条、遥测数据契约（`err = sp − pv`、`t_ms` 32 位回绕）、
  已知限制（模拟器积分上限 50 导致小步长测不出改善、只绑回环、`/api/step` 恒 501）。
- `pc/tests/test_ai_tune_demo.py`（12 项）：指标与过零、决策升/降 Ki、幅度与冷却拒绝、
  桩服务上的闭环改善、**噪声带不冒充改善**、**变差真回滚**、**恶化超限真恢复 SP**、
  未连接 409 路径、token 401 路径、短观察期拒绝、`--dry-run` 零写入。
- 2026-11-08 实跑记录（内置模拟器，端口 8321）：
  `docs/ai_tune/tune-20261108-011004.md`（Ki 0.025→0.03125，前后差异 <1%，判噪声带）；
  `docs/ai_tune/tune-20261108-011424.md`（观察期内注入工况突变 `ambient`，
  `|err|` 12.48 → 15.05（+20.5%），**自动回滚写入真实生效**，`/api/status` 复核回参数）。

### 文档（卡44 · BUGS 清账复核）

- `docs/BUGS.md`：复核卡39 清账后的每一条（引证按现文件行号校正、P-04 产物哈希更新为现盘值
  `9d992946…`、P-05 记录 `COM5` 已不在），**补登三条开放项**：B-09（长压测资源漂移，待卡38
  4 h/8 h 定罪）、B-10（真机目标板 H750 / ESP32 双线，卡41/45 已收敛为 ESP32 主 / H750 挂起）、B-11（模拟器不校验
  `PID_SET` 范围，已直连复现 `Kp=1e9` 被接受并回 ACK）；第五节统计与优先级按 9 条开放项重排。
- `docs/FEATURES.md`：补卡38 新增的 `tools/soak_test.py` 一行，避免新的工具在对照清单里"隐形"；
  交叉核对未发现"已实现却仍写未实现"的矛盾条目。
- `pc/tests/test_reconnect_resources.py`：把"进程级没有仿真线程"收紧为"只盯本次自起的
  线程 + 3 s 收敛窗口"（B-12）。原断言在 4 h 压测并行时会撞上线程退出前的一瞬，而同一时刻
  句柄/线程/内存/信号计数全部正常；改后全量 567 passed。

### 长稳压测实测（卡38 / 卡42 定罪）

- 4 h 档（19:34–23:34，1711 个采样点）：RSS 105.0 → 114.1 MB，斜率 0.9 MB/h；单帧渲染后半/前半
  1.07，未爬升；收帧 74,261、坏帧 0、脚本异常 0；句柄 315→303、线程 38→34 的漂移发生在启动期，
  按 `docs/SOAK_TEST.md` §3.4 归因为 Qt 线程池/缓冲填充，不是持续泄漏。
- 8 h 档 23:34 接续，2026-11-08 02:05 因用户决策关机中止（2.47 h 有效样本）；B-09 已在
  0.2.3 关案，三份证据与限制见 `docs/soak/soak-8h-20261107-1934-interrupted.md`，本版收口时不预判。
- 基线（10 min / 3 min）、70 s 冒烟与分代对比、4 h 报告全部落在 `docs/soak/`，口径与限制见
  `docs/SOAK_TEST.md`。

### 文档与版本收口（卡41 / 卡50）

- `docs/bringup.md` 新增 §0 目标板盘点（H750 / ESP32 的 VID:PID、串口、固件、状态）、
  §9.6 两条路线并列状态，并把 §8.1 改成“ESP32 1–5 步 PASS / H750 挂起”。
- `mcu/h7_board/README.md` §7 修正“PA10 未收到字节就查接线”的旧归因：PING 失败当时测的是
  ESP32 的 CH340，不是 H750。
- 新增 `docs/CASE_STUDY.md` 与 `docs/INDEX.md` 入口；`docs/TASKS.md` / `ITERATION.md` /
  `FEATURES.md` / `TEST_REPORT.md` / `PRESSURE_TEST.md` 同步卡38/44 的实测与口径。
- 新增 `docs/PROJECT_STATUS.md`：当前版本、测试数、真机状态、开放缺陷、暂停项一页看完。
- 版本号 `0.2.1` → `0.2.2`，三处单一来源同步：`pc/serialpid/__init__.py`、
  `scripts/version_info.txt`（由 `tools/make_version_info.py` 生成）、`README.md` 当前版本行。

### Known Issues（0.2.2）

- **B-11（低，开放）**：离线模拟器不校验 `PID_SET` 量程，`Kp=1e9` 会被接受并回 ACK；
  固件核心只拒 NaN/Inf。两条硬件路线同源，修复不属本版范围。
- **B-09（低，0.2.3 已关案）**：4 h 档归因为启动期收敛；8 h 档因用户决策关机中止，
  2.47 h 有效样本满载后 0.96 MB/h、末 30 min 0.49 MB/h，三份证据同向判无罪；
  8 h 未跑完，本版不声称“8 h 通过”。
- **macOS zip 中文文件名**（发布工程遗留）：v0.2.1 的 macOS 包未带 UTF-8 文件名标志，
  解压可能乱码；本版不发布，无新包。
- **AI 接入只在模拟器上验证过**：端点与演示脚本已按 `api/server.py` 实现复核，并在内置
  模拟器 + 真实 API（8321）跑通一轮（含工况突变下的真回滚，见 `docs/ai_tune/`）；
  真机整定未做，`/api/step` 仍恒 `501`，模拟器结论不能搬真机。
- **H750 挂起**：USART1 修正版未回烧，WCH-Link 不在位；恢复前 P-05 仍标挂起，不写成已验证。
- **本版未出包**：按用户决策不做 Release，`dist/` 仍是 v0.2.1 产物；0.2.2 以源码为准。

### 测试（0.2.2）

- 全量 PC 回归见 `docs/TEST_REPORT.md`；本版收口时实跑 **593 passed / 6 skipped / 52 subtests**，
  MCU 主机测试按用户决策暂停，未计入。卡46/47 落地后本机复跑
  **632 passed / 6 skipped / 1 deselected / 52 subtests**（`--deselect` 剔除的是卡46
  一条跨用例状态残留的偶发并发用例，单跑可通过，详见 TEST_REPORT 第 11 节）。

## [0.2.1] - 2026-11-07（本版收录卡32/33/35 收口）

第 33 张卡「帧日志对话框收尾与通信证据链」：把"看一眼帧流"升级成能滚动浏览、
能离线重演、能让仿真链路主动犯错再自证的一整套。

### 功能索引（0.2.1 用户可感知）

| 功能 | 一句话 | 详见 |
| --- | --- | --- |
| 内置模拟器 | 通道选「内置模拟器」即连，不用另开进程 | 手册第 4 章 |
| 8 个场景预设 | 从快速小惯性到纯延迟主导，先认对象再谈参数 | 手册 4.1 |
| 7 项对象参数实时生效 | 改增益 / 时间常数 / 延迟 / 噪声 / 量化 / 周期，曲线立刻变 | 手册 4.3 |
| 故障注入 | 下行丢帧 / 坏帧 / 定时断线，用来演练"链路坏了界面说什么" | 手册 4.7 |
| 链路设置对话框 | 心跳开关与间隔、判死次数、统计清零，改完即生效并写配置 | 手册 6.2 |
| 主动心跳 | 每 1 s PING，连续 3 次无应答且无帧才判死 | 手册 6.2 |
| 链路质量灯 | 帧率 / RTT / 约丢 / 坏帧占比，绿黄红三级 | 手册 6.1 |
| 断线原因分类 | 八类原因各给"现象 + 下一步"两行 | 手册 6.2 |
| 断线自动重连 | 默认关闭，开启后 1/2/5/10 s 递进、最多 7 次 | 手册 6.3 |
| 帧日志与回放 | 2000 帧缓冲，导出文本 / JSONL，0.5×–10× 重演 | 手册 6.4 |
| 端口三态诊断 | 有设备 / 无设备 / 枚举失败分开说，可粘贴诊断文本 | 手册第 5 章 |
| 启动八项自检 | 全通过不打扰，警告 / 失败才出三段式横幅 | 手册「五分钟上手」 |
| 参数预设管理 | 保存 / 加载 / 删除 / 重命名；加载只填界面、不自动下发 | 手册 4.4、第 6 章 |
| 阶跃测试与响应指标 | 超调 / 峰值时间 / 上升时间 / 调节时间 / 稳态误差 | 手册第 8 章 |
| Z-N 辅助整定 | 闭环临界振荡法、开环反应曲线法，纯 PC 计算 | 手册第 9 章 |
| CSV 曲线导出 | UTF-8 带 BOM、六位小数，Excel 直开 | 手册第 10 章 |
| 帮助 / 关于 / 首启向导 | F1 帮助与手册同源，关于框可复制诊断，向导只弹一次 | 手册「五分钟上手」、第 6 章 |
| 批量扫参 | Kp / Ki 网格一次跑完并标振荡临界点 | 手册 4.8、7 |
| H750 真机工程与首联脚本 | 可编译 / 烧录的 HAL 工程 + 八步自动核对 | README「功能」、`docs/bringup.md` |

### 新增（卡33）

- **帧日志对话框五列列表**（`gui/frame_log_dialog.py` 重写）：`QTableView` + 自定义
  `QAbstractTableModel` 五列「时刻 / 方向 / 类型 / 长度 / 载荷摘要」，虚拟化绘制
  （8000 帧刷新 < 0.5 s，滚动不卡）；载荷摘要按前 8 字节出十六进制并标总长
  （`64 00 00 00 00 00 E0 41 …（共 20B）`），悬停给完整 `describe()`；发送 / 接收
  两色区分。列表下方保留一块 96 px 高的消息区，专门给导出结果与坏行提示。
- **回放菜单入口**（`工具 → 回放帧记录…`）：选一个 JSONL 就直接按原时序驱动界面。
  与「帧日志 / 回放…」的区别是不先摊开列表，适合别人发来一份帧流时立刻看现场；
  回放前先断开实时连接，整个重演只读，不会把历史 rx 帧当成命令再下发。
- **断开时的导出提示**：任何断线（含故障注入强制断线）都会在现象 / 下一步之后
  多一行"帧日志可从「工具 → 帧日志 / 回放」导出（JSONL 能直接发给别人），或
  「工具 → 回放帧记录」重演；当前缓冲 N 帧还没保存"——断开的这一刻最该留住的是证据。
- **仿真面板故障注入折叠区**（`gui/fault_panel.py`）：丢帧率（设备→上位机，
  0–50%）、坏帧率（CRC 损坏，0–30%）、N 秒后强制断线（0–60 s，0 = 不断）三根滑杆，
  **默认全零**且默认折叠；默认零时劣化层整体直通（不丢字节、不起后台线程）。
  只注入下行：上行命令也丢会让"参数没生效"与"链路坏了"分不清。
- **倍速与单步**：0.5× / 1× / 2× / 4× / 10×（卡面点名的 0.5 / 1 / 4 都在），
  另有暂停 / 继续与逐帧步进，进度按 `已放 / 已结束` 给出。

### 变更

- **帧日志 JSONL 每行含七键**：`t`（相对时间戳 ms）、`dir`（`rx`/`tx`）、`dir_label`
  （`接收`/`发送`）、`type`、`name`、`len`、`payload`（十六进制）。仍不含端口号、
  文件路径与序列号——这份文件可以原样发给别人。
- **方向别名折叠**：读回时 `up→tx`、`down→rx`（另含 `in/recv/下行/out/send/上行`），
  所以 `sim/recorder.py` 录的 `dir=up/down` + 整帧 `raw` 也能被界面直接打开；
  写出的文件仍统一 `rx/tx` + `dir_label`，两套文件都读得进来，用户不必记哪个格式属于哪个工具。
- **坏行双路径**：`load_jsonl()` 保持严格（抛 `ValueError` 带行号，用来判断"这份文件
  能不能完整回放"）；界面读外部文件改走 `load_jsonl_lenient()`——坏行跳过、条数与
  行号都进三段式提示，其余帧照常回放。
- **大文件导出前先问体积**：估算 UTF-8 体积超过 256 KB 时弹确认框，取消不落半份文件。

### 测试

- 新增 `test_frame_log_dialog.py`（13）、`test_fault_panel.py`（7）、`test_fault_ui.py`（8），
  `test_frame_trace.py` 扩 5 项；覆盖五列可读值、8000 帧刷新 < 0.5 s、大文件确认、
  畸形文件跳过并计数、recorder 格式可回放、30% 坏帧出现计数与中文提示、2 s 强制断线、
  回放驱动曲线且 `tx_frames == 0`。全量 `525 passed / 6 skipped / 52 subtests`。

### 文档

- `docs/user_guide.md`：新增「故障注入（仿真链路）」「回放别人发来的帧记录」两节，说明
  两个回放入口的分工（进程内驱动界面 vs TCP 重发服务）。
- `docs/CHANGELOG.md`：本条；同时修正 0.2.1 条目里帧日志字段、倍速档位与坏行口径
  三处与实现不一致的描述。

### 基线段（卡26/28/30，随 v0.2.1 一并入库）

本版把 v0.2.0 之后仍滞留工作区的成果一次性入库：内置模拟器引擎与故障注入、
端口三态诊断与启动自检、主动心跳与链路质量 / 帧日志回放（card28）、
帮助 / 关于 / 首启向导与统一三段式文案（card30）、六张标准截图与文档索引。
v0.2.0 的发布报告只覆盖当时**已提交**的 171 项用例；v0.2.1 的报告基于干净
worktree 的全量 `525 passed / 6 skipped / 52 subtests`，与仓库内容一致。

第六轮「通信可靠性」（card28）：主动心跳、链路质量统计、ERROR 码中文化、断线原因分类、
可选自动重连、帧级日志导出与回放。全量 `447 passed / 6 skipped / 52 subtests`
（其中 card28 新增 74 项：`test_link_stats.py` / `test_frame_trace.py` /
`test_heartbeat.py` / `test_link_ui.py`）。

### 新增

- **主动心跳**：PC 每 1.0 s 发 `PING`，用 `PONG` 到达算往返时延（FIFO 结账，避免把刚发的
  PING 当基准把 RTT 算成 0）。判死条件是"连续 3 次无 PONG **且**同窗口没有任何帧"——
  "固件忙到没回 PONG 但仍在发遥测"只降级为质量提示，不判死。心跳间隔 / 次数 /
  兜底窗口 / 帧日志容量可在 `config.json` 的 `comm` 段配置；`heartbeat_interval_s = 0`
  退回到纯空闲断流判定，库默认仍是关闭（不干扰纯逻辑测试）。
- **链路质量统计**（`link_stats.py`）：收 / 发 / 坏帧 / 约丢帧计数、窗口帧率、字节速率、
  RTT 均值 · 最大 · 抖动、心跳欠账、会话时长，按 坏帧 > 丢帧 > 坏帧存在 > 丢帧 >
  心跳欠账 > 抖动 > 帧率跌落 的优先级判 绿 / 黄 / 红。丢帧按设备 u32 时间戳间隔推算：
  差值 ≥ 2³¹ 判为设备复位（只挪基准、不计丢帧），计数器回绕按模运算继续。
- **状态栏质量指示**（`gui/link_status.py`）：一个灯 + 帧率 / RTT / 约丢三个数字，1 Hz 刷新；
  悬停给出完整统计与口径（"约丢"是推断值不是精确计数），坏帧计数仍在右侧。
- **ERROR 码中文化**（`protocol.py`）：`ERROR_CATALOG` 与固件 `pid_err_code_t` 逐项对齐
  （`0x00`–`0x06`），日志输出"数字 + 含义 + 固件原话 + 建议动作"；表外码显示
  "未定义的错误码 0xNN"并保留原话，不做猜测。
- **断线原因分类**（`comm.py`）：八类原因常量（`timeout` / `heartbeat-timeout` /
  `peer-closed` / `device-removed` / `driver-error` / `write-error` / `read-error` /
  `closed`），每类配"现象 + 下一步"两段中文；串口异常按关键字归类（拒绝访问 / 拔出 →
  `device-removed`，ClearComm / 句柄 → `driver-error`）。旧 `timeout` 串保持不变。
- **可选自动重连**：默认关闭；开启后按 1 / 2 / 5 / 10 s、之后每分钟重试，最多 7 次，
  状态栏显示"第 N 次，X s 后"，成功 / 失败 / 放弃都写日志。默认关的理由：静默重连会把
  "设备掉线"伪装成"一直连不上"，调试时最需要看见的就是掉线。
- **帧级日志与回放**（`frame_trace.py` + `gui/frame_log_dialog.py`）：2000 帧环形缓冲
  （超出丢最旧并计入"已滚出"）；导出文本（给人看）与 JSONL（一行一帧：
  `t/dir/dir_label/type/name/len/payload`，不含端口号与路径）；读回时严格模式坏行
  **抛 ValueError 带行号**，界面读外部文件走宽容模式（跳过坏行并计数提示，card33）；
  回放只放 rx 帧，支持 0.5× / 1× / 2× / 4× / 10× 倍速、暂停与单步，基准取第一条帧。

### 变更

- `TcpTransport.read` 区分"对端 FIN"与"读超时"：新增 `PeerClosed`。此前 `recv()` 返回空字节
  与超时一样返回 `b""`，"对端程序正常退出"会被误报成"链路超时"；其它 `OSError` 统一包成
  `OSError("TCP 读失败: …")` 交由通信层归类。
- 日志里的 `ERROR code=N msg=…` 改为中文可读行（含义 / 固件原话 / 建议）。
- `PONG` 不再每秒刷一行日志（心跳 1 Hz 下会淹没现场）：只记"第一次通"与"状态变化"。

### 文档

- `docs/PROTOCOL.md`：§3 第 7 条更新为心跳判活（复用已冻结的 `0x01/0x02`，帧格式不变）；
  §4.1 补心跳间隔 / 判死条件 / 兜底口径与 RTT 结账规则；新增 §4.2 ERROR 码表。
- `docs/user_guide.md`：新增"看链路质量""心跳与掉线提示""断线自动重连为什么默认关"
  "帧日志与回放"四节，界面分区表补状态栏与「工具」菜单。
- `docs/BUGS.md`：B-05 的"链路质量统计"、B-07 的"链路级看门狗"标记为已补齐；
  命令级 `PID_ACK` 应答超时仍保留观察。

### 体验与文档（card30）

- **六张标准截图**：`tools/make_screenshots.py` 一条命令离屏重生成 `docs/images/` 下六个固定文件名
  （主界面 / 模拟器 / 端口诊断 / 自检横幅 / 阶跃指标 / 状态栏）；脚本显式加载系统中文字体，避免方块。
  另有 `tools/make_wiring_diagram.py` 生成 USB-TTL 接线示意图。README 顶部放前两张，其余按章节引用。
- **内置帮助**（`gui/help_dialog.py`）：F1 打开，三节「五分钟上手 / 界面速查 / 常见问题」
  直接从 `docs/user_guide.md` 抽取渲染，不另写一份；手册缺失时退回内置精简文案；手册大图按窗口宽度缩放。
- **关于框**（`gui/about_dialog.py`）：程序版本（单一来源 `__version__`）、Python / 操作系统、
  PySide6 / pyqtgraph / pyserial / numpy 版本、MIT 许可证，以及「复制诊断信息」到剪贴板。
- **首启三屏向导**（`gui/onboarding.py`）：仅在无配置文件时出现（通道 → 连接 → 看到曲线），
  可跳过；跳过 / 走完 / 直接关窗都写 `ui.onboarding_done`，不会第二次连弹。
- **错误提示三段式**（`messages.py`）：连接失败、坏帧（原"解析异常"）、自检失败、端口为空
  统一为「现象 / 原因 / 下一步」；状态栏只显示"坏帧 N"，完整解释放悬停与日志；CSV / 帧日志
  导出失败、阶跃分析失败同样照此改写，去掉内部编号与术语。
- 文档：手册新增「五分钟上手」「术语表」与逐章配图，`docs/wiring.md` 增接线示意，
  新建 `docs/INDEX.md` 串起协议 / 开发 / 接线 / 压测 / 发布。
- 测试：新增 `test_messages.py` / `test_help_dialog.py` / `test_about_dialog.py` /
  `test_onboarding.py` / `test_screenshots.py` 共 34 例；全量 `447 passed / 6 skipped / 52 subtests`。

### 新增（预设 / 设置 / 工具链 / 真机）

- **8 个场景预设**（`sim/presets.py`）：从面板里的 5 个整体搬到核心层，并补齐
  「执行器饱和」「粗糙量化」「纯延迟主导」；原「接近临界振荡」改名「大增益易振荡」。
  每个预设是一整套对象参数（7 键全量替换，切预设会重置对象状态），并配一句
  "对应什么真实对象 / 会看到什么"的悬停说明。面板在下拉里自动回显匹配的预设，
  手改后显示「自定义」。
- **链路设置对话框**（`gui/link_settings.py`，`工具 → 链路设置…`）：勾选开启心跳、
  设间隔（0.2–60 s，默认 1.0 s）与判死次数（1–10 次，默认 3），「统计清零」把
  收发 / 坏帧 / 约丢计数归零；改动立即生效并写入 `config.json`，重启后保留。
  关心跳时间隔控件置灰但保留数值，重新勾选不用重填。
- **批量扫参**（`tools/sweep_params.py`）：给定 Kp / Ki 网格跑闭环阶跃，输出 CSV +
  同名 `*_summary.md`，每个 Ki 一行并标出"从哪个 Kp 开始振荡"；走 `SimEngine`
  同一套 PID / 对象 / 组帧逻辑，不另写仿真。默认 Kp 1..100 取 20 点、Ki 0..2 取 5 点，
  可用 `--preset 大延迟对象` 或直接给 `--tau1/--tau2/--delay`。
- **独立 TCP 回放服务**（`tools/replay_frames.py`）：把录好的 JSONL 按原始时序从
  socket 重发（`--speed` 缩放、`--loop` 循环），界面按普通 TCP 连 `127.0.0.1:9100`
  就能看现场；只播下行帧，避免把历史命令再灌回设备。
- **真机首联自动核对**（`tools/bringup_check.py`）：把 `docs/bringup.md` 第 3 节八步
  落成一条命令（`--port COM3 --seconds 60`、`--loopback`、`--nvm-write` / `--nvm-verify`），
  原始帧、时间戳与遥测样本全部落盘，报告里的每个结论都能回溯。
- **STM32H750VBT6 可烧录 HAL 工程**（`mcu/h7_board/`）：HAL 驱动 + CMSIS + 启动文件 +
  128 KB Flash 链接脚本，`build.ps1` 编译、`flash.ps1` 烧录；PWM / ADC 真实 IO 分支
  仅编译通过，未在实物上运行（见 `docs/bringup.md` 的未验证清单）。
- **界面自动走查**（`tools/walkthrough_35.py`）：把 F1 帮助、首启向导、关于框与主窗口
  四条路径按用户操作顺序离屏跑一遍，每步留图并写 `report.json`；证明"按键真弹窗、
  向导真能翻"，但不能替代真机窗口的人工点验。
- **文档同步**：新增 `docs/FEATURES.md` 功能—文档对照清单；手册新增第 4 章
  「内置模拟器调参实战」（选预设 → 看曲线 → 改参数 → 打阶跃 → 读指标 → 注入故障 →
  恢复直通），原 4–12 章顺延为 5–13 章；README 快速开始补"零硬件三步"并补齐功能列表。

## [0.2.0] - 2026-11-07

第四、五轮的仿真 / 端口诊断 / 启动自检接入，以及本轮的发布工程收口。
PC 测试基线 `281 passed`（含长稳档），MCU 双测试器与 ARM 交叉编译零告警。

### 新增

- **内置仿真设备面板**：`sim/plant.py`（一阶惯性植物）、`sim/engine.py`（协议会话、
  命令分发、阶跃状态机）、`gui/sim_panel.py`（7 参数 / 5 预设、默认折叠；0.2.1 起
  预设增至 8 个）。进程内即可闭环演示，不必再另起 `tools/fake_mcu.py` 的 TCP 模拟器。
- **串口端口诊断**：`port_scan.py` 提供三态枚举结果（有设备 / 无设备 / 枚举失败），
  带超时保护（驱动卡死时有上限），可生成一段能直接粘贴给开发者的诊断文本；界面端口
  下拉不再塞假 `COM1` 占位。
- **启动自检**：`selftest.py` 八项检查（Python 版本、pyserial、串口平台后端、Qt 平台
  插件、配置目录可写、日志目录可写、图标资源、协议帧往返），三态报告
  （pass / warn / fail）+ JSON 与文本日志落盘 + 无控制台 exe 的
  `--selftest --out <文件>` 出口；主窗口启动横幅只在失败 / 警告时显示，不占常态高度。
- **发布工程**（本轮）：
  - `__version__` 作为版本单一来源，`tools/make_version_info.py` 从它生成
    `scripts/version_info.txt`，打包脚本在打包前重新生成；
  - GitHub Actions 五档：PC 常规测试、PC 长稳档（允许失败但可见）、MCU 主机测试、
    ARM 交叉编译（`-Wall -Wextra` 零告警）、出包 + 产物新鲜度；
  - `scripts/check_artifact_freshness.py`：dist/ 里的 exe 早于任一实现源码即判失败
    （测试 / 桩 / 文档不计入，避免误报）；
  - `scripts/release.py`：测试 → 自检 → 打包 → 校验 → 冒烟 → 报告，一条命令串完，
    报告归档到 `docs/releases/v<版本>.md`（含 commit、测试结果、产物哈希）。

### 变更

- 打包依赖锁定版本：PyInstaller 6.22.3 / Pillow 12.0.0 / pytest 9.2.0；
  打包脚本改为 `pip install -r pc/requirements-dev.txt`，不再裸装。
- 产物名带版本号：`dist/SerialPID-Tuner-v0.2.0.exe`，同时保留稳定名副本
  `dist/SerialPID-Tuner.exe` 供文档引用。
- 版本号三处不一致（版本资源 1.0.0.0 / 本文件 0.1.0 / README v0.1）收敛为 `0.2.0`。

### 修复与文档一致性（card5 二轮复核，2026-11-05）

- 阶跃分析样本列表改为定长队列（上限 20000，与遥测缓冲 / 绘图队列一致），
  消除长跑无界增长；补对应回归用例。
- 文档—代码口径对齐：打包链路改为按 `scripts/build.bat` / `build.sh` 的
  PyInstaller 命令行参数记录（本项目不以 spec 作为构建入口）；断流超时统一为
  1.0s；撤回无实现支撑的 500ms 应答超时表述；修正失效的 `app_config.h` 引用为
  `pid_app.h` 配置宏。
- 功能列表删除未兑现承诺：链路质量统计、帧日志回放、曲线标注阶跃时刻
  （缺口见 `BUGS.md` B-05 / B-07）。

### 文档清理（card6 清除虚构的 spec 入口，2026-11-07）

- 五份文档（`TASKS.md` / `TEST_REPORT.md` / `development.md` / `BUGS.md` / 本文）
  共 8 处把不存在的 `SerialPID-Tuner.spec` 描述成构建入口、实测对象或工作区保留
  文件，现全部改写为「打包由 `scripts/build.bat` / `build.sh` 命令行参数完成，
  不以 spec 作为构建入口」；`TEST_REPORT.md` 的打包命令示例改为直接调用一键脚本。
- `.gitignore` 删除「spec 保留入库、故不忽略」的失效注释，改为按构建副产物忽略
  `*.spec`：PyInstaller 命令行构建会在工作目录自动生成同名 spec，不入库。

### 第三轮修复与接入（card11–card15，2026-11-07）

- 绘图时间轴：32 位毫秒回绕按 `2^32` 补偿继续；会话中途复位判为新会话重开；
  连接建立 / 检测到复位 / 手动清空统一走 `restart_timeline()`。长稳中
  「回绕」「复位重连」两条由预期失败转为正式通过。
- CSV 导出收敛为唯一实现：界面按钮改调 `csv_export` 正式模块，精度统一为
  六位小数；同一批样本界面导出与模块导出字节级一致。历史四位小数文件对比时
  需注意精度差异。
- 预设管理接入参数面板：保存 / 加载 / 删除 / 重命名；加载只填界面、不自动下发。
- HAL 集成示例与 NVM 示例纳入编译验证：最小桩环境 + 真实 HAL 头交叉核对，
  `scripts/verify_mcu_build.ps1` 共 15 项零告警；接线文档补充 HAL 符号清单。

### 计划中（原 v0.3，现已在 0.2.1 交付）

- 通信可靠性：主动心跳、链路质量统计、ERROR 码中文映射、断线原因分类（card28）——
  已随 0.2.1 入库，见本文件 0.2.1「新增」。
- 仿真生态：故障注入、录制回放、批量扫参（card27）——故障注入与录制回放已随 0.2.1
  入库，批量扫参见 0.2.1「新增（预设 / 设置 / 工具链 / 真机）」。
- 用户可见面：截图素材、内置帮助、关于对话框（card30）——已随 0.2.1 入库。
- 仍未完成：真机联调（烧录、上板自测序列回填、故障排查树）与长稳报告，保留给 v0.3。

## [0.1.0] - 2026-11-05

首个离线闭环验收版本：PC 上位机全链路跑通，MCU 协议层 / 算法层 / 应用层通过
主机侧离线测试，协议基准冻结。

### 新增

- **协议层**：帧头 `0xAA 0x55`、帧尾 `0x77×4`、CRC16-Modbus、小端 float32；
  11 类包类型冻结定义；粘包 / 拆包 / 坏 CRC / 坏帧尾 / 超长帧重同步。
- **PC 通信**：Serial / TCP 双传输抽象、通信线程、断流检测、线程安全发送队列、
  Qt 信号适配。
- **PC 上位机**：SP/PV/OUT 实时曲线、参数下发 + ACK 回显、阶跃命令与指标展示、
  Z-N 辅助整定面板、日志与 CSV 导出、深色主题、PID 预设 JSON 管理。
- **离线模拟器**：`tools/fake_mcu.py`，TCP 一阶惯性植物 + 简易 PID，响应心跳 /
  参数下发 / 设定值 / 阶跃 / 复位。
- **MCU 固件**：
  - `pid_comm`：CRC、小端读写、512 字节环形缓冲、解析状态机、组帧与便捷封装；
  - `pid_calc`：位置式 / 增量式 PID、微分先行、抗积分饱和、积分分离、NaN/Inf 守卫、
    无扰切换；
  - `pid_app`：帧分发、10ms 控制节拍、50ms 遥测、阶跃辨识、参数延迟落 Flash、
    IO 回调注入；
  - `main_example.c` HAL 接线示例（UART 中断 / 1ms 时基 / PWM 占位 / 可选仿真植物）；
  - `pid_nvm_stm32_example.c` Flash 保存示例（F1 / F4 / H7 分支）。
- **MCU 主机测试**：CRC 标准向量、11 组解析用例（含 4096 字节 fuzz 混杂流）、
  5 组组帧真值比对、PID 限幅 / 有限性 / 闭环方向检查；应用层 mock IO 冒烟测试。
- **工程化**：PyInstaller 打包脚本（Windows `.bat` / Linux `.sh`）、版本资源、
  图标生成脚本、协议向量生成脚本。

### 修复（验收阶段对齐）

- 修正 MCU `PONG.status`：由位掩码改为与 PC 冻结枚举一致的取值
  （0 空闲 / 1 运行 / 2 阶跃中）；NVM 故障改走 ERROR 帧上报，不再占用状态位。
- 修正 `STEP_EVENT.phase` 语义：开始→运行中(1)、保持结束→完成(2)、中止 / 手动
  停止→空闲(0)，与 PC `StepPhase` 对齐。
- 修正黄金向量 fuzz 用例帧序：真值帧改为由 PC 解码器按流内顺序回采，
  不再按构造顺序记录，避免随机插入后顺序错位。
- 移除 `pid_app.c` 未使用的静态函数，消除 `-Wextra` 告警。

### 已知限制

- 未接实物板卡：MCU 固件未经真机编译 / 烧录 / 联调；芯片型号、传感器、执行器
  与引脚分配待硬件确认。详见 [`BUGS.md`](BUGS.md)。