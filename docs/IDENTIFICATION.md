# 系统辨识：从遥测数据反推对象模型（0.2.3 · 卡 51 / 卡 62 / 卡 67）

> 调参工具回答"这组参数好不好"，辨识引擎回答"**你的对象本身是什么**"。
> 有了模型，换参数前可以先在模型上仿真预判；`docs/BUGS.md` 的 B-06（参数随工况漂移）
> 从"从未建模"变成"可以测量的一条曲线"；IMC / Lambda 等整定方法也有了输入。

代码：`pc/serialpid/ident/`（纯算法，**不依赖 Qt**，只依赖 numpy，**不引 scipy**）。
用例：`pc/tests/test_ident.py`（32 项）、`pc/tests/test_ident_two_stage.py`（14 项）。
真机导出：`docs/ident/`。

## 一、模型与参数

```
FOPDT:  y(s) = y0 + K · e^(-D s) / (τ1 s + 1)              · u(s)
SOPDT:  y(s) = y0 + K · e^(-D s) / ((τ1 s + 1)(τ2 s + 1))  · u(s)
```

- `u` 是**执行量偏差**（OUT − 阶跃前工作点），不是绝对 OUT。稳态偏移 = `K · Δu`；
  不扣工作点会让增益被基线常量污染（早期版本正是这样把 K=1 拟成 27）。
- `K`：稳态增益，PV 每单位 OUT 的偏移；`τ1/τ2`：两级惯性时间常数（s）；
  `D`：纯延迟（s）。离散化与 `serialpid.sim.plant` 同源（后向欧拉
  `a = min(1, dt/τ)`），辨识参数可以直接回灌模拟器。
- `τ_eff`：模型阶跃响应的 **63.2% 时刻**（含延迟）。两级 τ 在阶跃数据上可互换，
  逐项比 τ1/τ2 没有意义，验收与报告都看 `τ_eff`。

## 二、数据前提：阶跃段优先，闭环标实验性

| 数据形态 | `segment.source` | 处理 |
| --- | --- | --- |
| SP 阶跃（固件 `STEP_START`，PID 在环） | `sp_step` | 截取阶跃前基线段 + 阶跃后响应段；标闭环 |
| OUT 阶跃（手动 / 开环） | `out_step` | 同上，结果按开环可用 |
| 无阶跃的日常闭环数据 | `closed_loop` | 退化为整段，**只给低置信或不可辨识** |

阶跃段的截取规则：最早一次超过 `max(min_step, 3×噪声)` 的跳变作为阶跃点；
向前取 `max(10 拍, 15% 响应段长度)` 作为基线；稳态值取**末尾 10% 的中位数**
（整段中位数会把"还在爬"的过渡段算进去，Δy 偏小）。
末尾 10% 仍在移动 → 记"阶跃可能未完成"。

## 二·补、日常数据里的瞬态自动检测（卡 62）

卡 51 只会“你先告诉我阶跃在哪，我来拟合”。卡 62 补的是**输入数据自动供给**：
从任意一次日常导出里自己找 SP/OUT 瞬态，截出基线段 + 响应段，再逐个喂给同一个
拟合内核。拟合算法、三态判定、残差导出**一行没改**。

| 日常数据形态 | 检测信号 | 截窗 |
| --- | --- | --- |
| 有 SP、SP 有跳变 | SP | 跳变前 `baseline_s`（默认 10 s）+ 跳变后最长 `max_response_s`（默认 600 s） |
| 有 SP、SP 恒定 | SP → OUT | SP 检不出再按 OUT 找；OUT 也没有明确阶跃就按 `closed_loop` 整段处理，只给低置信/不可辨识 |
| 无 SP 列、OUT 有手动阶跃 | OUT | 同 SP 截窗，结果按开环 |

**检测不是“看到大跳就报”**。阈值取
`max(min_step, 4×1.4826×MAD(一阶差分), 1% 量程)`，并且要同时过四关：

1. 连续超过阈值一半的差分必须归成一次跳变，累计幅度过阈值、方向一致度 ≥ 80%；
2. 跳变前后各 `stable_s`（默认 2 s）窗口的中位数之差必须过阈值；
3. 跳变后窗口 std 不能超过 `max(2σ, 0.2×|Δ|)` —— 排毛刺、排慢漂移；
4. 再往后一个稳定窗的中位数必须仍在新电平附近 —— 排“跳上去又回来”。

相邻瞬态间隔小于 `min_gap_s`（默认 3 s）时只保留幅度大的那个；更远的多次阶跃
**分别截窗、分别辨识、分别报告**，不会把两次瞬态混成一次拟合。

截窗后先做充分性检查：窗口行数 < 30、响应段 < `min_rows`、响应时长
< `min_response_s`（默认 5 s）、或数据在最长观察窗前结束且末尾仍在动（`truncated`），
一律返回 `not_identifiable` 并写中文原因，**不拿半截响应硬拟合**。

闭环 SP 瞬态的每个结果都会追加：

> 闭环 SP 瞬态辨识，供趋势参考；精确开环辨识以专门阶跃测试为准。

### 二·补.1 库内数据现状（必须写明的勘误）

卡 62 卡面把 `123.csv` 当作“含一次真实 SP 阶跃”的正样本、`456.csv` 当负样本。
按仓库与整盘核对，这两份随手名**在库内不存在**；归档映射见
[`docs/telemetry/2026-11-07/README.md`](telemetry/2026-11-07/README.md)：

| 卡面名 | 归档文件 | 实测 |
| --- | --- | --- |
| `123.csv` | `Ki015_878s.csv`（14917 行，24.814–903.356 s） | **SP 恒 32.0，0 次变化** |
| `456.csv` | `Ki015_19.6min_20000frames.csv`（20000 行，392.050–1568.614 s） | **SP 恒 32.0，0 次变化** |

四份真机归档 CSV 的 SP 全部恒定，全仓库搜不到卡面说的 `61.75 / 81.75 / 61.58 / 81.58`。
库内唯一带 SP 跳变的是 **TCP 离线模拟器** 的
`docs/soak/card55-bringup-report.md/bringup_telemetry_*.csv`（402 行，
SP 25 → 30 → 61.58 → 81.58，约 20 s），**不是真机**。

因此卡 62 的验收口径落在三处，而不是伪造一份 `123.csv`：

- **负样本**：`Ki015_19.6min_20000frames.csv`（原 456）与 `Ki015_878s.csv`（原 123）
  都必须检出 0 次瞬态；
- **功能正样本**：模拟器 telemetry（非真机）检出 2 次 SP 瞬态，第一次给
  `low_confidence` 等效模型，第二次因数据末尾只有 4.9 s 响应而明确
  `not_identifiable`；
- **数值考卷**：合成已知对象（`快速小惯性`，K=1 / τ_eff≈1.05 s）的 OUT 阶跃，
  自动截窗后的增益误差 <2%、τ_eff 误差 <10%、R²>0.98。

**真机正样本缺失**：当前库内没有“真机 SP 阶跃 + 足够长的响应段”数据；
这一项按事实登记为未完成，不用合成/模拟器数据冒充真机。

## 三、算法（不引 scipy）

1. **预处理**：中位间隔均匀化（偏差 >25% 才插值）；平滑窗口 `--smooth` 是**显式参数**
   （默认 5，`<=2` 不平滑）。带噪声数据不平滑会把噪声当动态、低估时间常数。
2. **粗网格**：τ 在 `[post_span/1000, post_span/2]` 上**对数均匀** 12 点；
   延迟显式覆盖 `0..min(200 拍, 30% 段长)` 9 档；SOPDT 另加 `τ2/τ1 ∈ {0.5,1,2,4,8}`。
3. **坐标下降 + 二维细扫**：延迟先在粗网格档位 ±1 格内逐拍细扫（粗网格 9 档的间隔可能
   几十拍，只靠 ±2 拍会漏掉真实延迟），再 ±2/±1 拍；τ1/τ2 在对数区间黄金分割；
   最后做 3 轮 τ1×τ2 的 log 空间 ±60% 联合细扫——两级 τ 可互换，单轴下降会卡在脊线上。
4. **增益与基线**：固定 τ/D 时 `(K, y0)` 有闭式最小二乘解（不停在稳态的残余暂态
   由基线吸收，不让增益背锅）。
5. **选型**：FOPDT 先拟合；AIC（参数个数带惩罚）更优才升 SOPDT，
   把"试了哪两档、各自 R²"写进结果的 `models_tried`。
6. **质量指标**：R²、RMSE、逐点残差；可导出 JSON / Markdown / 残差 CSV。

离散仿真是线性时不变卷积（numpy C 循环），一次辨识 2400 点 ~0.1 s，
慢对象 1.5 万点（抽稀到 900）~0.8 s。

## 四、三态结论（"宁可不说话，不说错话"）

| status | 含义 | 给不给数字 |
| --- | --- | --- |
| `ok` | 开环阶跃段、R² ≥ 0.85 | 给参数 + R² + 残差 |
| `low_confidence` | R² 0.45–0.85，或**闭环数据** | 给参数，但写明只能定性参考 |
| `not_identifiable` | 行数 < 30 / Δu ≈ 0 / Δy < 3σ / R² < 0.45 | **不给参数**，只给原因 |

闭环降级是硬规则：反馈下 u 与 y 互相解释，拟合优度再高也只算实验性。

## 四·补、闭环两步辨识（卡 67，实验性）

> 代码：`pc/serialpid/ident/two_stage.py`；用例：`pc/tests/test_ident_two_stage.py`
> （14 项）；三组对照：`docs/ident/closed-loop-c67.md`。
> **本能力不替换卡 51 / 卡 62 的直接法**：它是闭环日常数据上的补充，`validated`
> 仍然只留给显式开环（OUT）阶跃。

### 方法

1. **第一步 · 参考轨迹**：按 `mcu/Src/pid_calc.c::pid_update_dt` 的语义，用已知
   PID 参数从 `SP / PV` 重建控制器输出 `u_ref`（位置式/增量式、微分先行、
   可选一阶低通、积分分离、输出限幅、`i_clamp` 冻结积分）。把 `u_ref` 当输入
   喂现有 `identify_series`，得到第一步模型。
2. **第二步 · 闭环一致性细化**：以第一步模型为种子，在 `bound`（默认 ±50%）
   内用“候选对象 + 同一 PID”做闭环仿真，拿仿真 PV 与实测 PV 的残差细化
   增益、τ1、τ2。延迟固定为第一步的值——闭环下延迟与 τ 强相关，放开会漂到
   另一个等效解（原型里从 0 漂到 2 s，已验证）。
3. **为什么第一步单独没有收益**：PID 参数精确时 `u_ref` 与实测 `OUT` 逐点相等，
   第一步等价于直接法（用例 `test_stage1_is_audit_trace_not_second_estimator`
   锁住 `stage1.params == direct.params`）。第一步是审计轨迹，真正消掉反馈偏差的
   是第二步的闭环一致性。
4. **网格口径**：第二步在完整序列上跑闭环仿真（保留 t=0 起的隐藏状态），但
   RMSE / R² 只落在直接法同一 Segment 的同一批 `IdentConfig.fit_points` 抽稀下标
   （878 s → 892 点；模拟器 (a) → 863 点），不再拿 892 点与 15148 点直接比。

### 三级标签（判据成文，不混语义）

| grade | 判据（全部满足） | 允许的说法 |
| --- | --- | --- |
| `validated` | 直接法 `ok` + `segment.source=out_step` + 非闭环 + 两步 R²≥0.97 + 直接 R²≥0.97 + 增益差 ≤20% | 验证级；**闭环数据永不进入** |
| `experimental` | 闭环数据；两步 R²≥0.85 且 RMSE 比直接法降 ≥2%（直接法不可辨识时以两步 R²≥0.85 放行，并在 `reason` 写明） | 实验性可用；**不是开环精度**，不能直接算 Kp/Ki |
| `low_confidence` | 闭环数据；两步 R² 0.45–0.85，或 RMSE 降幅 <2%，或检测到 PID 参数变化嫌疑 | 只作趋势参考 |
| `not_identifiable` | 行数不足 / 两步 R²<0.45 | 不硬给参数 |

`low_confidence` 的门槛没有因为本卡放松：878 s 真机日常仍是 `low_confidence`。

### 三组对照（同一引擎、同一网格）

| 组 | 数据 | 直接法 | 两步法 | 结论 |
| --- | --- | --- | --- | --- |
| (a) 模拟器闭环真值 | SP 32→40 @300 s，1800 点，真值 K=1 / τ1=12 / τ2=45 / τ_eff≈57 s | SOPDT K=1.0835、τ_eff=58.0 s、R²=0.9863、RMSE=0.3377 | SOPDT K=0.9973、τ_eff=56.0 s、R²=0.99997、RMSE=0.0146 | **降 95.7%**；`experimental` |
| (a2) 模拟器日常无 SP 阶跃 | SP 恒 32，PV 从 20 起步，2400 点 | `not_identifiable`（R²=0.281）；无参数 | FOPDT K=1.2487、τ_eff=71.0 s、R²=0.9849、RMSE=0.1860 | 降 85.5%；`experimental`；初始偏差本身就是闭环激励 |
| (b) 真机 878 s（原 `123.csv`） | `docs/telemetry/2026-11-07/Ki015_878s.csv`，SP 恒 32，PV 方差 0.234 | FOPDT K=0.1933 / τ1=142.0 s / D=45.4 s / R²=0.9254 / RMSE=0.0640 | PID 假设 2.0/0.15/0.1：K=0.0967、τ1=102.0 s、R²=0.4636、RMSE=0.1720；假设 3.15/0.148/0.01：K=0.0967、τ1=107.9 s、R²=0.5111、RMSE=0.1642 | **未改善、降幅为负**；仍 `low_confidence`，不升级 |
| (c) 真机阶跃（卡 66） | 库内无数据 | — | — | **未完成**；不拿 TCP 模拟器数据冒充真机 |

(a) 的鲁棒性矩阵（同结构、delay 拍数 × noise）六组全部 `experimental`，降幅
38.6–95.7%；带噪声/延迟时 K 仍落在 0.997–1.041，τ_eff 56–69 s。用例见
`test_two_stage_with_noise_and_delay_still_improves`。

### 什么时候能信它

1. **PID 参数准确**：第一步必须用现场真实参数（`/api/status` 或人工记录）。
   878 s 这轮只记录了 Ki=0.15，Kp/Kd 无书面记录；报告中的 2.0/0.15/0.1 是
   `docs/bringup.md` 首联值假设，3.15/0.148/0.01 是“u_ref 与实测 OUT 匹配”
   扫描的敏感性值，**都不能当仓库结论引用**。
2. **有可辨识激励**：SP 有变化，或像 (a2) 一样有足够大的初始偏差；恒 SP、
   PV 方差接近噪声时两步法会把扰动当动态（878 s 的反例）。
3. **两步法自洽**：R²≥0.85 且相对直接法 RMSE 降 ≥2%，才给 `experimental`；
   只看 R² 不看降幅会把“换了个等效解”当改善。
4. **窗口内 PID 没变**：`detect_pid_changes()` 用 `u_ref` 与实测 OUT 的滑窗
   残差持续跳变检测参数/工作点变化；检出后 `closed_loop_identify` 会强制
   降回 `low_confidence`。`split_series_at_changes()` 可按变化点切窗，当前
   **不自动分段**，需要调用方切窗后逐段重跑。
5. **用途边界**：`experimental` 可用于看趋势、做仿真预判、判断“对象大概多重”，
   **不能**直接拿去算 Kp/Ki，也不能替代卡 66 的真机阶跃考卷。

### 与开环辨识的关系

- 开环 OUT 阶跃仍是最高等级：`validated` 只从 `out_step` 产生；
- 闭环 SP 阶跃是“闭环等效对象”，最多 `experimental`；
- 无阶跃日常数据：直接法 `low_confidence`；两步法在激励足够时可到
  `experimental`，激励不足时仍是 `low_confidence`。

## 四·补.1、报告解读指南（拿到一份报告先看什么）

这一节不讲算法，只回答四个问题：**能不能信 → 数字怎么读 → 什么时候别信 →
参数怎么接到 IMC**。面向界面操作的版本见
[`user_guide.md` §9.3–9.5](user_guide.md#93-让工具认识你的对象辨识报告)；
字段契约与 curl 示例见 [`AI_API.md` §0 与 §3.1](AI_API.md#0-10-分钟接入从零到第一次成功调用)。

### 1. 先认两套标签：`status` 和 `grade` 不是一回事

- **直接法**（`identify()` / `POST /api/model/identify` / 界面「立即辨识」）给的是
  `status`：`ok / low_confidence / not_identifiable`；
- **卡 67 闭环两步法**（`closed_loop_identify()`）给的是 `grade`：
  `validated / experimental / low_confidence / not_identifiable`。

两套都遵守"宁可不说话，不说错话"，但门槛不同。看到报告先确认自己读的是哪一个：

| 标签 | 属于 | 含义（判据） | 允许的说法 |
| --- | --- | --- | --- |
| `validated` | 两步法 | 直接法 `ok` + `segment.source=out_step` + 非闭环 + 两步 R²≥0.97 + 直接 R²≥0.97 + 增益差 ≤20% | **验证级**；只有显式开环 OUT 阶跃能进 |
| `experimental` | 两步法 | 闭环数据；两步 R²≥0.85 且 RMSE 比直接法降 ≥2%（直接法不可辨识时以两步 R²≥0.85 放行） | 实验性可用；**不是开环精度**，不能直接算 Kp/Ki |
| `low_confidence` | 两套都有 | 直接法：开环 R² 0.45–0.85，或数据来自闭环；两步法：闭环 R² 0.45–0.85 / 降幅 <2% / 检出 PID 变化嫌疑 | 只作趋势参考，别当整定依据 |
| `ok` | 直接法 | 开环阶跃段、R²≥0.85 | 有参数，可做初值；仍需现场复核 |
| `not_identifiable` | 两套都有 | 行数 <30 / Δu≈0 / Δy<3σ / R²<0.45（两步法另看 R²<0.45） | **没有模型**，参数栏必须是空 |

> 闭环数据**永不**进入 `validated`；R² 再高也只是"闭环等效对象"。这是 0.2.4 的硬规则，
> 不是保守口号。

### 2. R² / RMSE 怎么读

| 字段 | 怎么读 | 容易读错的地方 |
| --- | --- | --- |
| `confidence.r2` | 拟合解释了 PV 多少方差；越接近 1 越好 | **闭环里 R² 高只说明 PID 自洽**，不证明对象模型对；不能跨数据集比较 |
| `confidence.rmse` | 残差均方根，单位就是 PV 的单位（°C） | 只能和**同一段、同一窗口、同一次抽稀**的 RMSE 比；878 s 与 19.6 min 的 RMSE 不可直接比 |
| `confidence.n` | 参与拟合的点数（可能抽稀过） | 不等于 `window.rows`；n<30 直接判不可辨识 |
| `confidence.dt_s` | 拟合网格的时间间隔（s） | 采样抖动大时先看 `window.duration_s / rows`，别假设均匀 |
| `residual.points` / `max_abs` | 残差点数与最大绝对残差 | `max_abs` 比 RMSE 更能暴露个别坏段；但它是绝对值，不是误差百分比 |
| `window` / `segment` | 窗口覆盖范围与真正喂给模型的段 | `segment.rows` 可能远小于 `window.rows`；别拿整窗的样本数解释拟合 |
| `segment.delta_u` / `delta_y` | 阶跃幅度 / 响应幅度 | `null` 表示没有阶跃前基线或数值非有限，**不是 0**；这时 Δu 不能用来判断"激励够不够" |
| `reason` / `notes` | 为什么给/不给参数、平滑与截断说明 | 先读 `reason` 再看参数；`notes` 里的"闭环数据/仅供参考"不是装饰 |
| `writes_device` | 该端点是否碰设备 | 恒为 `false`；它只计算，不写 PID/SP |

一句话判读顺序：**`status/grade` → `reason` → `confidence` → `segment` → `params`**。
反过来先看 K 的数值，很容易把 `low_confidence` 当成可用模型。

### 3. 什么时候别信（按出现频率排序）

1. **闭环、没有阶跃**：SP 恒定、PV 被 PID 压在设定值附近，u 与 y 互相解释。直接法
   一般 `not_identifiable` 或 `low_confidence`；两步法最多 `experimental`。
   真机 878 s 的负例就是这种：两步法 RMSE 反而变差（0.0640 → 0.1720，PV 单位），
   仍判 `low_confidence`，**没有**因为换了方法就升级。
2. **PID 参数不准或中途改过**：两步法第一步要用现场真实 Kp/Ki/Kd。878 s 这轮只记录了
   Ki=0.15，报告里的 2.0/0.15/0.1 与 3.15/0.148/0.01 都是假设/敏感性值，不能当结论。
3. **阶跃被截断**：`segment.truncated=true`，或响应还没进入稳态带就结束；只能看趋势，
   不拿 τ / K 算整定。
4. **执行器饱和**：OUT 顶到 0/100 时对象输入不再线性；先把工况拉回线性区再辨识。
5. **低激励 / 强噪声**：SP 微调 <0.5、慢漂移、单点毛刺会被"宁漏不误"的瞬态检测过滤；
   平滑窗口太大又会抹平前沿。报告里的 `smooth` 要一起看。
6. **R² 很漂亮但来自闭环**：不要用"R²=0.99"说服自己；闭环拟合优度高，可能只是
   控制器把 PV 拉回设定值的副作用。
7. **`not_identifiable` 里的 R²**：R² 仍会给（诊断用），但参数一定是 `null`；
   不要从 `models_tried` 里挑一个 R² 最高的参数自己拼一份"模型"。

### 4. 参数怎么接到 IMC 整定

先记住映射（字段名与 `params` 对齐）：

| 模型 | K（增益） | τ（时间常数） | L（纯延迟） |
| --- | --- | --- | --- |
| FOPDT | `params.gain` | `params.tau1_s` | `params.delay_s` |
| SOPDT | `params.gain` | `tau1_s + tau2_s`（或报告里的 `τ_eff`） | `params.delay_s` |

**按置信等级决定"能不能直接填"**：

- `validated` / 直接法 `ok`：可以填进 IMC 页签做**初值**；仍要在现场打一次小阶跃复核，
  不能因为标签好看就跳过验证。
- `experimental`：只能当"候选模型"——用它算出的 Kp 要有安全上限，λ 取 **≥2τ**
  （宁慢勿超调），并且必须保留原参数做 A/B；**不要**拿它直接算 Ki。
- `low_confidence`：只做定性判断（"对象偏重/偏快""增益大概在哪个数量级"）。
  界面会把状态原样搬进 IMC 页签并标"仅供参考"；要真正下发，先补一次开环阶跃。
- `not_identifiable`：**一个数字都不要填**。界面「用最近辨识结果」会直接拒绝，
  这是正确行为，不是 bug。

**界面四步**（与 `user_guide.md` §9.4 的操作一致）：

1. 打开「对象模型」→ 选窗口 →「立即辨识」；
2. 读 `status` 与 `reason`，确认不是"闭环只给低置信"；
3. 打开 Z-N 面板的「模型基 · IMC」页签 →「用最近辨识结果」；
4. 选 λ 档（默认 2×τ）→ 看结果表 → 手动「下发」，等设备 ACK 回显后再打阶跃验证。

**一个可追溯的实例**（真机 878 s，`Ki015_878s.csv`，**低置信**，只作数量级参考）：
K=0.193、τ1=142 s、D=45.4 s、R²=0.9254。把它填进 IMC 后，λ=2τ 的一组在模拟器上是
Kp≈2.24 / Ki≈0.016 / Kd=0（超调 0%，调节时间约 1145 s）；这组数字**来自 PC 模拟器，
不是真机实测**，不能当性能指标。完整公式、Rivera 形式与模拟器对照见
[`IMC_TUNING.md`](IMC_TUNING.md)，面向操作的版本见
[`user_guide.md` §9.4](user_guide.md#94-两种整定法怎么选z-n-imc)。

> 最后一条边界：**报告是"对象是什么"，不是"PID 该设多少"**。从 K/τ/L 到 Kp/Ki/Kd
> 还要经过 IMC（或 Z-N）这一步；`experimental` / `low_confidence` 的报告只能把这一步
> 的参数标成"待验证"，不能直接写进设备。

## 四·补.2、建议历史与叠加视图的读法（卡92 / B1）

B0 只读链让"一次建议"成为可能；真实调参是**多次、跨时间**的，所以每次建议都会留一条
历史。这一节讲：记了什么、在哪看、什么时候该重新辨识、什么时候该采纳新建议。

### 1. 记了什么（以及故意没记什么）

| 时机 | 会不会记 |
| --- | --- |
| 「建议 · 只读链」点「生成建议（辨识 → IMC）」，且辨识可用 | **记一条** |
| 同一按钮但辨识不可辨识（`not_identifiable`） | 不记（没有建议可记，硬记只会把趋势图变成噪声） |
| `GET /api/suggest`（只读缓存） | 不记（GET 有副作用就等于轮询也在改历史） |
| `GET /api/suggest/history`、GUI「刷新历史」 | 不记（纯读盘） |

落在 `%APPDATA%/SerialPID-Tuner/suggest_history.jsonl`（`SERIALPID_SUGGEST_HISTORY`
可覆盖），与 `model_drift.jsonl` **同目录、不同文件**：漂移由定时辨识器写、建议由用户
动作写，生命周期不同，但字段刻意对齐（`recorded_at` / `status` / `model.gain` /
`model.tau1_s` / `model.tau2_s` / `model.delay_s` / `model.r2` / `model.rmse`），以后要
合并视图不必重构格式。

一条记录里还有：`suggestions.{快,中,慢}`（每档 `kp/ki/kd/ti/td/lam_s`）、`current`
（生成那一刻的 Kp/Ki/Kd）、`comparison`（建议/当前的倍数）、`level` / `form`、`window`
（数据窗口）与 `usable_for_tuning`。`tau1_s` 存的是 **FOPDT 等效 τ**（SOPDT 已按
τ1+τ2 降档），`tau2_s` 恒为 0，`model.note` 里写明了这一点；`auto_apply` /
`writes_device` 恒 `false`。

### 2. 在哪看

- GUI：Z-N 面板第 4 页「建议 · 只读链」下方表格（时间 / 置信 / K / τ / L / R² / 中档
  Kp，最新在上，最多 8 行）；第一次切到这页会自动读一次，之后点「刷新历史」。
- 叠加视图：点「漂移 + 建议叠加视图」→ 上图是对象 K/τ/L、下图是三档建议 Kp，**全部
  归一化成"相对第一条记录的倍数"**。这样不同量纲（K≈2、τ≈60 s、L≈20 s）才画得进
  同一张图；基准缺失或为 0 的点断开，不补 1.0 假装没变。只有 1 条记录时视图会明说
  "看不出趋势"。
- API：`GET /api/suggest/history?limit=10`（`limit` 1–200，默认 10），返回
  `history`（摘要行）与 `overlay`（`points` + `normalized`，x 轴用序号——同一秒内生成
  两次建议也算两个点）。只读，永不触发辨识或下发。
- 建议比较：`GET /api/suggest/compare`，或建议页签的「比较历史建议」按钮；见
  §四·补.3。

### 3. 什么时候该重新辨识

按"对象变了没有"判断，别按时间：

- 工况换了（负载、设定值台阶、阀门/加热器更换、环境温度跨档）——先辨识，再谈建议；
- 漂移记录出现新点、且 K 或 τ 相对上次变化 **超过约 20%**（这个阈值是经验值，不是
  库里的判据；`docs/soak` 的漂移报告能直接给倍数）；
- 上次建议没采纳、现场又调过参数——下次建议的"与当前参数对比"会整体变，必须重跑；
- 数据窗口里**没有可用的阶跃/瞬态**：这时生成建议只会得到低置信或不可辨识，先补一段
  带瞬态的数据（`tools/` 的瞬态扫描会告诉你有没有）。

### 4. 什么时候该采纳新建议

三条同时满足才考虑采纳，缺一条就只当参考：

1. **置信够**：`status=ok`、`usable_for_tuning=true`（低置信在报告里已标"只作方向
   参考"，界面状态行也会变黄）；
2. **方向自洽**：K 上升时建议 Kp 应当下降（IMC 里 Kp 与 K 近似反比）。若 K 与建议 Kp
   同向变化，先怀疑窗口选错、辨识进了坏点，而不是对象真的变"好调"了；
3. **变化量值得动手**：新建议与当前参数的倍数差异足够大（个位数百分比就别动，只会
   引入一次无谓的 ACK 往返和重新验证成本）。

采纳后仍按 §4 的规矩：**手动下发 → 等 ACK → 打一次小阶跃复核**。历史只负责让你看见
"对象漂了 → 建议跟着变了"，不负责替你决定。

### 5. 这一版没做（写在文档里，不藏在代码外）

- B2 只加**只读比较**（新鲜度 / 漂移一致性 / 当前距离），仍不推荐"该采纳哪一次"；
- 不自动下发（红线不变，`auto_apply` 恒 `false`）；
- 不做多对象 / 多回路的建议管理；
- 建议历史只接遥测缓冲那条生成路径（CSV 文件入口尚未接）。

## 四·补.3、建议比较的读法（卡98 / B2）

B1 把每次建议记下来并画出来；B2 只回答"哪次新、哪次离当前近、模型漂移与建议
是否一致"，**不替你选**。入口：建议页签「比较历史建议」按钮，或
`GET /api/suggest/compare?limit=10&level=中`。

### 1. 三个数怎么算

| 维度 | 口径 | 怎么读 |
| --- | --- | --- |
| 新鲜度 | `0.5^(age_hours/168)`，7 天减半 | 权重只用于排序；不是"自动采纳"分数 |
| 距离 | Kp/Ki/Kd 每个分量除以 `max(|当前|,|建议|)`，再取均方根 | 0=一致，越大差越多；避免 Ki 被 Kp 量级压掉 |
| 漂移一致性 | 建议时间窗内取 `model_drift` 首末点，比 K/τ/L 的相对变化 | 漂移 <20% 写 `stable`，不判失配 |

### 2. 保守阈值（宁可漏报，不误报）

- 漂移幅度 `<20%`：一律 `stable`，写"未检测到明显漂移"，不标旧建议失配；
- 方向相反：两边都至少 10% 变化，才标 `drift_detected`；
- 同向但幅度差 ≥50 个百分点：才标"幅度不一致"；
- 建议时间窗内没有漂移点：`no_drift_data`，明说"不猜旧建议是否失配"；
- 只有 1 条建议：`collect_more`，不硬编趋势。

### 3. 结论只到"人工复核"

报告给出 `latest`（最新一次）、`nearest`（历史上离当前最近的一次）、
`latest_distance`（最近一次差距）与 `consistency`（漂移状态），结论只允许：

- `manual_review`：建议人工复核是否更新，是否采纳由你决定；
- `collect_more`：只有 1 条，先积累；
- `current_unknown`：当前参数未知，只给趋势；
- `no_data`：还没有历史。

没有"应该更新"、没有"自动采纳"、没有下发按钮；`writes_device` / `auto_apply`
恒 `false`。

## 五、自验证：模拟器真值 = 考卷答案

五组参数直接取自 `serialpid.sim.plant`（快对象 / 慢对象 / 大延迟 / 带噪声 / 粗糙量化），
每组 6τ 稳定 + 10τ 响应，`u: 20 → 50`。辨识值与真值对照：

| 场景 | 真值 K / τ1 / τ2 / D | 辨识模型 | 辨识 K | τ_eff 真值→辨识 | 偏差 | 增益偏差 | R² |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 快速小惯性 | 1.0 / 0.3 / 0.8 / 0.0 s | SOPDT | 1.0017 | 1.05 → 1.05 | +0.0% | +0.2% | 1.0000 |
| 慢速大惯性 | 1.0 / 12.0 / 45.0 / 0.0 s | SOPDT | 1.0024 | 58.50 → 57.75 | -1.3% | +0.2% | 1.0000 |
| 大延迟 | 1.0 / 2.0 / 5.0 / 0.5 s | SOPDT | 1.0006 | 7.70 → 7.80 | +1.3% | +0.1% | 1.0000 |
| 带噪声 | 1.0 / 1.2 / 3.0 / 0.0 s | SOPDT | 0.9977 | 4.30 → 4.20 | -2.3% | -0.2% | 0.9987 |
| 粗糙量化 | 1.0 / 1.2 / 3.0 / 0.0 s | SOPDT | 0.9982 | 4.30 → 4.20 | -2.3% | -0.2% | 0.9994 |

- 无噪声三组 τ 偏差 **≤1.3%**（卡片要求 <2%），带噪声/量化两组 **≤2.3%**（要求 <10%）；
- 五组增益偏差 **≤0.25%**；大延迟组延迟辨识 0.4 s（真值 0.5 s，一格 0.05 s 内）；
- 用例还覆盖：SOPDT 升档（12/45 s 双惯性，AIC 选 SOPDT）、强制 FOPDT/SOPDT、
  平滑窗口生效、阶跃段边界、数据不足 / 平输入 / 响应太小三种不可辨识、闭环降级、
  残差与 JSON/CSV 导出、**源码不含 scipy import**、真机两份数据。

## 六、真机数据（卡 51 的 456.csv = 卡 49 归档的 19.6 分钟数据）

数据：`docs/telemetry/2026-11-07/Ki015_19.6min_20000frames.csv`（20000 帧 / 1176 s，
SP 恒 32，PV 31.69–32.29，OUT 7.82–15.96）。**这是闭环数据，没有阶跃**。

```
$ python -m serialpid.ident docs/telemetry/2026-11-07/Ki015_19.6min_20000frames.csv --smooth 15
不可辨识：闭环数据没有阶跃激励，PV 被 PID 压在设定值附近，OUT 与 PV 的相关性只反映
闭环（R²=0.162）；开环增益/时间常数不可信，不硬给参数
```

- 为什么不是"偷懒"：19.6 分钟的亮点正是 **|err| 0.052**——PID 把 PV 牢牢压在 32，
  整段 PV 只动了 0.6 度，而 OUT 爬了 8 个单位。开环增益 `K` 与 `ambient` 在数学上
  不可分（全程没有 `u≈0` 的段，`PV = ambient + K·u` 两个未知量只有一个方程）；
  闭环反馈又让 u 与 y 互相解释。硬拟合会得到 `K=0.021 / D=128 s` 这种一戳就破的数，
  所以按卡片要求返回 `not_identifiable`，**不给伪参数**。
  导出：`docs/ident/Ki015_19.6min_20000frames-ident.{json,md}`。

同一对象、更松的一段（`Ki015_878s.csv`，878 s，PV 31.19–32.39 跟随 1.2 度）可以给出
**实验性**结果（`docs/ident/Ki015_878s-ident.*`，含残差 CSV）：

| 项 | 值 |
| --- | --- |
| 模型 | FOPDT（AIC 判 SOPDT 不必要：R² 0.9254 → 0.9255） |
| K | **0.193** PV/OUT |
| τ1 | **142 s** |
| D | 45.4 s（闭环下延迟与 τ 强相关，别单独引用） |
| τ_eff | 186 s |
| R² / RMSE | 0.9254 / 0.064 |
| 状态 | `low_confidence`（闭环） |

物理对照：这是慢热对象（分钟级热惯性），K<1、τ_eff 约 3 分钟，与"OUT 长时间爬升、
PV 缓慢跟随"的现场表现一致；但闭环偏差仍在，**不能直接拿去算 Kp/Ki**。

## 七、用法

```bash
# 命令行（退出码：0 可用/低置信，2 不可辨识，3 数据错误）
python -m serialpid.ident telemetry.csv --smooth 5 --model auto \
       --out docs/ident                 # 导出 -ident.json / -ident.md / -residuals.csv

python -m serialpid.ident telemetry.csv --no-closed-loop   # 没阶跃就不辨识

# 卡 62：自动找瞬态 → 逐个截窗 → 辨识 → Markdown（退出码 0/2/3 同上）
python tools/ident_demo.py telemetry.csv --out docs/ident/telemetry-transients.md
python tools/ident_demo.py telemetry.csv --signal out --min-step 1.0 --json
```

```python
from serialpid.ident import load_csv, identify

series = load_csv("telemetry.csv")
result = identify(series, smooth=5, model="auto")
print(result.summary())
if result.status != "not_identifiable":
    print(result.params, result.r2)          # K / tau1 / tau2 / delay / R²
    result.residuals                          # 逐点残差（numpy）
```

`IdentConfig` 可调：`model(auto/fopdt/sopdt)`、`smooth`、`min_step`、`max_delay_steps`、
`step_signal(auto/sp/out)`、`allow_closed_loop`、`fit_points`。

卡 67 闭环两步法（实验性；需要已知 PID 参数）：

```python
from serialpid.ident import closed_loop_identify

result = closed_loop_identify(
    series,
    {"kp": 2.0, "ki": 0.15, "kd": 0.1},   # 现场真实参数，不要用文档假设
    bound=0.5,
)
print(result.grade, result.summary())
print(result.pid_changes)                 # 中途 PID 变化点；有则先切窗
```


## 八、已知限制（写在代码与结果里，不藏在文档外）

1. **闭环偏差**：SP 阶跃 / 日常数据都在 PID 环内，u 与 y 相关；结果最高只给低置信。
2. **延迟与 τ 强相关**：阶跃数据上"大延迟 + 小 τ"与"小延迟 + 大 τ"残差接近，
   `D` 只在同时有噪声和多次阶跃时才可信；本次大延迟组的 D 误差 0.1 s。
3. **两级 τ 可互换**：SOPDT 的 τ1/τ2 顺序不唯一（代码按小→大输出），评价看 `τ_eff`。
4. **噪声低估 τ**：平滑窗口不足会低估 τ（噪声被当动态）；窗口过大又会抹平阶跃前沿、
   让 D 偏大。卡片要求的"窗口必须可配"就是这个原因。
5. **K 与 ambient 不可分**：没有 `u≈0` 的稳态段时，只能辨识 `K` 相对工作点的增量，
   绝对增益需要一次已知环境温度的静置段。
6. **执行器饱和段不能辨识**：OUT 顶到 0/100 时对象输入不再线性；先把工况拉回线性区。
7. **瞬态检测阈值是“宁漏不误”**：默认 `min_step=0.5`、4σ、1% 量程；小于 0.5 的
   SP 微调、慢漂移、单点毛刺都会被过滤。需要抓更小阶跃时显式 `--min-step`，但会
   增加把噪声当瞬态的风险。
8. **闭环瞬态只给等效模型**：SP 阶跃时 PID 在环，自动截窗得到的是“闭环等效对象”，
   K 与 τ 都不能直接当开环参数；报告固定带局限标注。
9. **响应截断不判**：数据导出在阶跃后不久就结束，或 600 s 最长窗内仍未进入稳态带，
   分别标 `truncated` / “达到最长观察窗”，不给参数或只给趋势参考。
10. **两步法依赖 PID 参数**：Kp/Ki/Kd 记录缺失或中途变更时，第一步的 `u_ref`
    就错；本卡能检测“中途变化”（`detect_pid_changes`）并强制降级，但**不自动
    分段**，需要按变化点切窗重跑。878 s 这轮 Kp/Kd 无书面记录，报告中的参数
    是假设/敏感性值，不是结论。
11. **低激励不能靠算法救**：SP 恒定、PV 方差接近噪声时（878 s：PV 方差 0.234），
    两步法仍可能比直接法差；这是闭环辨识理论里“参考信号持续激励”的前提，
    不靠放开 `bound` 或放松 `low_confidence` 门槛解决。
12. **网格陷阱**：直接法自报的 RMSE 是 `fit_points` 抽稀网格上的值；两步法在完整
    序列上仿真（保留 t=0 起的隐藏状态），但残差只落在直接法同一 Segment 的同一批
    抽稀下标，否则 892 点与 15148 点的 RMSE 不可比。报告已按同网格重算。

## 九、验收对照（卡 51 §五 + 卡 62 §五）

| 验收项 | 证据 |
| --- | --- |
| 模拟器五组参数自验证全过 | §五 表 + `tests/test_ident.py::test_simulator_truth_within_bounds`（5 参数化用例） |
| 真机 456.csv 结果合理 | §六：闭环无阶跃 → 明确 `not_identifiable` + 物理解释；同对象 878 s 段给实验性 K=0.193 / τ_eff=186 s |
| 阶跃段截取正确 | `test_step_segment_from_sp_step` / `test_step_segment_none_when_flat` |
| 不可辨识返回明确状态 | 数据不足 / Δu≈0 / Δy<3σ / R²<0.45 四类，均返回 `not_identifiable` 且无 params |
| 拟合优度与残差可导出 | `--out` 三件套：`-ident.json` / `-ident.md` / `-residuals.csv`（t_s/pv/model/resid） |
| 不依赖 scipy | `test_no_scipy_dependency` 扫描包内源码；依赖只有 numpy |
| 全量测试不回归 | 见 `docs/TEST_REPORT.md` 第 12 节 |

### 卡 62 追加验收

| 验收项 | 证据 |
| --- | --- |
| 任意真机 CSV 一键出报告 | `tools/ident_demo.py`；`docs/ident/Ki015_878s-transients.md` / `docs/ident/Ki015_19.6min-transients.md` |
| 恒 SP 负样本不硬找阶跃 | `test_real_456_has_no_transient` / `test_real_878_has_no_sp_transient`：两份真机 CSV 均 0 次 |
| 合成已知对象误差在界内 | `test_open_loop_known_transient_matches_truth`：增益 <2%、τ_eff <10%、R²>0.98 |
| 毛刺 / 慢漂移不误报 | `test_glitch_is_not_a_transient` / `test_slow_drift_is_not_a_transient` |
| 多瞬态各自报告、不混拟合 | `test_multiple_transients_are_separate` + 模拟器 telemetry 2 次瞬态报告 |
| 响应截断 → 不可辨识 | `test_truncated_response_is_not_identifiable`：`truncated=True`、无 params |
| 报告带闭环局限 | `test_demo_report_contains_closed_loop_limit`；每份 Markdown 首部固定标注 |
| 拟合核心未改 | 卡 51 五组真值用例仍全过；`fit.py` 仅放宽基线分支到“任何带 step_index 的段” |
| 真机 SP 阶跃正样本 | **未完成**：库内无真机 SP 阶跃数据（`123.csv` 不存在，归档 878 s SP 恒 32） |

### 卡 67 追加验收

| 验收项 | 证据 |
| --- | --- |
| 两步法实现（控制器重建 + 拟合） | `pc/serialpid/ident/two_stage.py`；`reconstruct_controller_output` 与 `pid_update_dt` 同源；`test_reconstructed_output_matches_simulated_pid` 逐点 maxdiff <1e-9 |
| 模拟器闭环误差显著小于直接法 | §四·补 (a)：RMSE 0.3377 → 0.0146，降 95.7%；`test_two_stage_beats_direct_on_simulated_closed_loop` 断言 <0.5× 直接法、降幅 >50%、K 误差 <0.05、τ_eff 误差 <3 s |
| 三组对照报告齐 | `docs/ident/closed-loop-c67.md` / `.json`：模拟器真值、模拟器日常无阶跃、真机 878 s；卡 66 真机阶跃如实登记 **未完成** |
| 三级标签语义不变、判据成文 | §四·补表 + `_grade()`；`test_closed_loop_is_not_self_validated` 锁“闭环不 validated”；`low_confidence` 门槛未放松（878 s 仍低置信） |
| 参数变化检测 | `detect_pid_changes` / `split_series_at_changes` + `test_pid_change_is_detected_and_split`；检出后强制降级，但**不自动分段**（限制 §八.10） |
| RMSE 同网格 | 直接法在 `fit_points` 抽稀网格上；两步法在完整序列上仿真、只落到直接法同一 Segment 的同一批抽稀下标；878 s 两边同为 892 点，模拟器 (a) 同为 863 点 |
| 标注实验性 | 模块 docstring、报告首部、`ClosedLoopResult.notes` 与文档均写明“不是开环精度” |
| 全量测试不回归 | `python -m pytest tests -q`（`pc` 目录）：951 passed / 6 skipped / 52 subtests；本卡新增 14 项全过 |
