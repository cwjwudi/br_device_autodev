# 阶段 09：daemon — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 09 daemon`

## 1. 完成内容

1. 实现 `src/br_plc_toolchain/daemon.py`：
   - 服务端 `DaemonServer`（可注入 `host_factory`）：`multiprocessing.connection.Listener(AF_PIPE)` + 32 字节随机 `authkey`、UTF-8 JSON `send_bytes/recv_bytes`（禁用 pickle）、每连接一线程、流式 `watch` 断连取消、空闲看门狗（`BR_PLC_DAEMON_IDLE`）、原子状态文件 `%LOCALAPPDATA%\br-plc\daemon-pvi<4|6>.json`、`PVI_TIMEOUT` 损坏自退。
   - 客户端：`ensure_daemon`（启动锁 + 分离拉起 + 指纹校验 + 自动重启）、`request`（断连重试一次）、`stream_watch`、`notify_invalidate`、`daemon_status`、`daemon_stop`。
2. 在 `cli.py` 中将在线命令默认切换为走 daemon（`BR_PLC_NO_DAEMON=1` 仍保留进程内调试模式），并接入 `daemon status` / `daemon stop`。
3. 新建 `tests/test_daemon.py`，使用真实命名管道与假 host 覆盖请求/响应、认证拒绝、流式客户端中途断开、指纹变化、空闲自动退出。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/daemon.py` | 新增 | 382（超出 300 预算：含完整服务端/客户端、启动锁、分离拉起、流式 watch 与可测试注入钩子） |
| `src/br_plc_toolchain/cli.py` | 修改（在线命令默认走 daemon，接入 `daemon status/stop`） | 486 |
| `tests/test_cli.py` | 修改（全局选项测试改用策略拒绝用例，不依赖桩命令） | 94 |
| `tests/test_daemon.py` | 新增 | 132 |
| `docs/plans/plan.md` | 修改（阶段 9 状态改为完成） | 1331 |
| `docs/plans/stage-09-daemon.md` | 新增 | — |

## 3. 验收记录

全部在未设置 `BR_PLC_NO_DAEMON` 下执行：
1. `python tests/e2e_local.py as6`：全套 9 项 PVI 用例通过（`ALL PASSED in 34.8s`）。结论：PASS
2. 第二次 `plc-cli var read gScaleTest.CycleCount` 耗时：`0.447s`（< 0.5 s）。结论：PASS
3. 并发 `var read gScaleTest.Input --watch --duration 4` + 后台 `var write gScaleTest.Input=77 --execute`：`watch_saw_77=True`。结论：PASS
4. `plc-cli var read gScaleTest.CycleCount --json | Out-String`：立即返回 JSON，无句柄继承卡死。结论：PASS
5. `daemon status` 看到 `family: 6, pid: 54832`，`daemon stop` 后 `daemons: []`。结论：PASS
6. `$env:BR_PLC_DAEMON_IDLE="10"` 启动后 PID `40580` 等待 12 s 自动退出，`daemons: []`。结论：PASS
7. 修改 `src/br_plc_toolchain/__init__.py` 的 mtime 后再次读取，daemon PID 由 `55364` 自动切换为 `30600`。结论：PASS
8. 结束时 `daemon stop` 与 `sim stop` 均成功。结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -q`
- 结果：44 个用例全部通过（`Ran 44 tests in 7.550s OK`）。

## 5. 偏差与发现

无。

## 6. 清理检查

- `daemon stop` 与 `sim stop -p _AS\as6` 均已执行，无残留 daemon 或测试 ARsim；阶段 0 外部进程未受影响。

## 7. 遗留问题

无。
