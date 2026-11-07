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
python -m pytest tests/test_async_wait.py tests/test_comm_disconnect.py tests/test_reconnect_resources.py -q
```

`test_async_wait.py` 守的是工具本身：轮询会不会等、超时会不会失败、真卡住的线程
能不能被指到行、失败段有没有真的追加 `thread dump`。

## 实测记录（2026-11-08）

- 单次全量（Windows、offscreen、`python -m pytest pc/tests -q`）：**593 passed /
  6 skipped / 52 subtests**，耗时 94–102 s。
- **连续 10 次全量，10/10 零失败**（同一环境、同一份改动）。跑在 HEAD 的干净
  worktree 里，避开并行卡未提交的半成品代码——收集阶段被别人写坏的模块打断过一次，
  那是别的卡的问题，不属于本用例的偶发。
- 定点：`test_async_wait.py` 9 条、`test_comm_disconnect.py` 3 条、
  `test_reconnect_resources.py` 1 条（50 轮重连）连续通过，`[probe]` 行显示
  「未退出的引擎线程 0/50」。

