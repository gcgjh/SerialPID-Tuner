# 异步断言写法（卡48）

测试里凡是要断言"过一会儿才会成立"的事实（线程退出、句柄回收、状态切换、
资源清零），都按这一页的三条规则写。它替换掉两种会把团队养成"重跑就好"的写法：
**固定 `sleep` 后即时断言**，和**扫全进程猜别人的东西**。

工具在 `pc/tests/async_wait.py`（`poll_until` / `wait_threads_dead` /
`describe_threads` / `thread_dump`）；失败时自动附线程栈的钩子在
`pc/tests/conftest.py` 的 `pytest_runtest_makereport`。

---

## 规则一：判据落在"你手上那个实例"，不要扫全进程

要判断"引擎线程退没退"，只能问你**自己起的那个对象**：手里握着它的
`Thread`，就看它的 `is_alive()`。扫 `threading.enumerate()` 再按名字过滤，
等于把别的用例同时起的同类线程、以及 ident 复用一起算进判据——这类失败读数
和"真泄漏"几乎无法区分（B-12 就是这么误报的：weakref 全死、句柄 362→362、
线程 44→44、内存 +0.12 MB，却有 4 条线程卡在 `sim/engine.py:201` 的 sleep 切片里）。

```python
# 反例：进程级、按名字
alive = [t for t in threading.enumerate() if t.is_alive() and t.name == "SimEngine"]
assert not alive, f"仿真线程残留：{[t.name for t in alive]}"

# 正例：实例级，只看本用例记下的那些线程对象
leftover = wait_threads_dead(engine_threads, timeout_s=3.0)
assert not leftover, describe_threads(leftover)
```

拿到实例句柄的位置很关键：`SimEngine.stop()` 先 `self._thread = None` 再
`join()`，**断开之后引擎就不认识自己的线程了**，所以要在触发停止（点"断开"）
之前把 `engine._thread` 记下来（见 `test_reconnect_resources.py::_one_cycle`）。
同理，别用 `weakref` 当句柄——对象一旦回收，`is_alive()` 就无从问起。

## 规则二：等待是有界轮询，不是一次性 `sleep`

`poll_until(谓词, timeout, pump=?)`：每 50 ms 查一次，条件成立立刻返回，
超时才失败。Qt 用例把 `pump` 传进去（推进事件循环），纯线程用例不用传。

```python
from async_wait import poll_until, wait_threads_dead

assert poll_until(lambda: not core.connected, 2.0)      # 界面/链路状态
assert wait_threads_dead([thread], timeout_s=2.0) == [] # 线程对象
```

`timeout` 的含义是"允许多久收敛"，**不是"等这么久再断言"**：

- 别为了哄绿把 `timeout` 往上调。窗口应当刚好覆盖调度抖动（本项目线程用例取
  2–3 s，`SimEngine` 的 sleep 切片 ≤10 ms、`stop()` 自己 join 1 s）。
- 如果轮询结果显示线程真要好几秒才退出，那是**产品问题**，转 BUGS 去查
  （`docs/BUGS.md`），不要放宽测试。
- 如果条件在窗口内稳定为假，就是真失败，让它红。

## 规则三：失败信息要带现场

- 线程类：`describe_threads(留下的那些)` 一行一条给出 `名字 ident alive 卡在文件:行 in 函数`。
- 兜底：任意用例失败，`conftest` 自动在失败段追加 `thread dump`（当时的线程
  列表与栈，已滤掉 pytest 自身帧、按线程数/行数截断）。它不改判定，只补现场。
- 不要写"偶发失败，重跑可能过"之类的注释当作解释——那等于把缺陷留在原地。

---

## 什么时候这算产品缺陷，而不是测试问题

下列任一成立就转 BUGS（写清现象、判据、取证方式），而不是改测试：

1. 实例级判据 + 有界轮询（≤3 s）仍然等不到线程退出；
2. `stop()` 返回 False（`SimEngine.stop` 内部 `join` 超时并打了 warning）成为常态；
3. 收敛之后句柄 / 线程 / 内存仍随轮次单调增长（不是抖动，是斜率）；
4. 只有放宽时限才能过——说明退出路径本身没有保证。

## 共享状态排查结论（卡48 第 4 步）

改这两个用例时顺带查了它们与相邻用例的共享状态，结论是**不需要新增每用例
独立夹具**，现状已经就位：

- **QApplication**：会话级唯一（`conftest.py::qt_application`，autouse，持有到
  会话结束）。各测试文件的 `QApplication.instance() or QApplication([])` 只是在
  没有会话夹具时（单独跑某文件）兜底，不会新建第二个 app。
- **MainWindow**：`test_reconnect_resources.py::win`、`test_comm_*` 都是每用例
  新建、用例内销毁；`_sim_engine` 是实例属性（`main_window.py:405`），不是模块级
  单例，断开后为 `None`。
- **配置路径**：`win` 夹具 monkeypatch `SERIALPID_CONFIG` 到 `tmp_path`，不碰
  开发者本机 `%APPDATA%`。
- **模块级单例 / 缓存**：`pc/serialpid` 下没有 `lru_cache`、`_INSTANCE`、
  全局可变缓存（grep 过），因此不存在"前一条用例污染后一条"的载体。
- **线程命名**：`SimEngine` 线程名固定为 `"SimEngine"`，这也是旧写法能"扫名字"
  的由来——改成实例级之后不再依赖名字，也就不会再被重名线程干扰。

## 自检

```powershell
cd pc
python -m pytest tests/test_async_wait.py tests/test_async_lint.py `
  tests/test_ai_tune_demo.py::test_closed_loop_rolls_back_when_worse `
  tests/test_comm_disconnect.py tests/test_reconnect_resources.py -q
```

`test_async_wait.py` 守的是工具本身：轮询会不会等、超时会不会失败、真卡住的线程
能不能被指到行、失败段有没有真的追加 `thread dump`。`test_async_lint.py` 守收集期
哨兵；回滚用例的定点跑法与全量十次记录见下一节。

## 实测记录（2026-11-08）

- 单次全量（Windows、offscreen、`python -m pytest pc/tests -q`）：**593 passed /
  6 skipped / 52 subtests**，耗时 94–102 s。
- **连续 10 次全量，10/10 零失败**（同一环境、同一份改动）。跑在 HEAD 的干净
  worktree 里，避开并行卡未提交的半成品代码——收集阶段被别人写坏的模块打断过一次，
  那是别的卡的问题，不属于本用例的偶发。
- 定点：`test_async_wait.py` 9 条、`test_comm_disconnect.py` 3 条、
  `test_reconnect_resources.py` 1 条（50 轮重连）连续通过，`[probe]` 行显示
  「未退出的引擎线程 0/50」。

## 哨兵扫描（卡61，2026-11-08）

第三例偶发（`test_closed_loop_rolls_back_when_worse`）与 P-03、B-12 同型：异步收敛 +
固定窗口 / 即时断言。改造它之后，按卡61 要求做了一次全库扫描，并把“提醒”固化到
收集期，而不是只写在这页文档里。

### 机制

- `pc/tests/async_lint.py`：AST 扫描两类形状——同一语句块内 `time.sleep()` 紧跟
  `assert`；`while True` 且循环体没有任何 `break`。
- `pc/tests/conftest.py::pytest_collection_finish`：收集完成后对本次收集到的
  `test_*.py` 逐个扫描，命中时用 `warnings.warn_explicit` 指到**真实文件与行号**。
  只警告、不改判定、不改退出码。
- 合法例外用 `# async-ok: <理由>` 标在 `time.sleep()` 同一行或紧邻的注释块里。
  “负向观察窗”（验证某件事在窗口内**不发生**）和“测量窗”（统计一段时间的 CPU /
  帧数）都属于这一类，不能自动改写成轮询。
- `pc/tests/test_async_lint.py` 守扫描器本身：命中、不命中、行内/块注释放行、
  `while True` 有/无 `break`、只扫 `test_*.py`；最后一条守“仓库现状零未标注命中”。
  传导机制已用临时探针实测：写一条 `time.sleep(0.01); assert True` 的用例，pytest
  的 warnings summary 会指到 `tests/test_async_lint_probe.py:5` 并打印处置提示
  （1 passed, 1 warning），探针随后删除。

### 扫描结果与逐条处置

`time.sleep` 共 30 处（不含文档字符串与扫描器自测里的样例文本）：

| 位置 | 用途 | 处置 |
| --- | --- | --- |
| `test_comm_disconnect.py`（原 169 行） | 重连后固定 0.2 s 再断言“新连接还在” | **已改造**：`poll_until(lambda: not core.connected, 0.2)` 做有界负向观察；旧线程真关连接会立即红，不再赌调度 |
| `test_link_settings.py:202` | 心跳关闭时验证一帧都不发 | 合法负向观察窗，`# async-ok` 标注 |
| `test_sim_persist_manual.py:140` | 手动模式验证 PV 不自己走 | 合法负向观察窗，`# async-ok` 标注 |
| `test_sim_engine.py:357` | 统计 0.5 s 内空闲 CPU 时间 | 合法测量窗，`# async-ok` 标注 |
| `test_async_wait.py:30` | 工作线程延迟置位，制造异步条件 | 合法：它就是在被测的“过一会儿才成立” |
| `test_long_run.py:194,201` | 预热门 / 收敛窗口后取资源快照 | 合法：测量窗，不是“等某个状态” |
| `test_port_scan.py:98` | 模拟慢枚举（0.6 s 后才返回） | 合法：桩的阻塞行为 |
| `test_api_security.py:117,126` | 模拟慢 ACK（制造 504） | 合法：桩的延迟 |
| 其余 21 处（`api_bridge` / `api_security:682` / `comm_disconnect:97,156` / `comm_loopback:73,79` / `fake_mcu_thin:117` / `fault_ui:42,52` / `heartbeat:140,148,235` / `integration_fake_mcu:37,68` / `link_settings:71,278` / `reconnect_resources:67` / `sim_engine:52` / `sim_record_replay:51` / `sim_ui:52`） | 全部位于有 deadline 的轮询 helper、事件循环 pump、端口就绪重试或采样稳定窗内；sleep 后没有紧邻 assert | 合法保留，不改 |

`while True` 共 3 处：`async_wait.py:53`（`poll_until` 内部，deadline 控制）、
`test_comm_loopback.py:32`（收到 EOF `break`）、`test_sim_fault_injection.py:63`
（读到空数据 `break`）。均不是无上限循环；扫描器对 `test_*.py` 的命中为 0。

> 说明：上表是人工评估后的结论。哨兵只负责把形状摆到眼前；判断“这是合法的观察窗，
> 还是又一个固定窗口断言”必须读用例意图，脚本不自动改测试。

### 实测（卡61）

- 改造后的回滚用例定点连跑 **10/10 通过**，每次 10.69–10.75 s
  （`docs/soak/card61-target-ten-summary.txt`）。
- 改造后的整文件 `test_ai_tune_demo.py` 12 passed / 42.93 s；哨兵自测 + 断流用例
  11 passed / 1.98 s。
- 全量回归：**853 passed / 6 skipped / 52 subtests / 152.44 s，退出码 0**
  （`docs/soak/card61-recheck04.log`）；跑在干净 worktree 的 `8609314` 上，
  避开并行卡未提交的半成品。
- **连续十次全量 10/10 通过**，每次均为 `853 passed / 6 skipped / 52 subtests`、
  退出码 0，耗时 152.44–159.68 s；逐次日志与时间表见
  `docs/soak/card61-ten-full-success.txt`。


