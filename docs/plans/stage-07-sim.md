# 阶段 07：sim — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 07 sim`

## 1. 完成内容

1. 实现 `src/br_plc_toolchain/sim.py`：
   - `sim_start`：安全策略检查、RUC 存在性与仿真包校验、端口占用判定（仅替换自己启动的同 IP 实例，外部占用报 `SIM_IP_OCCUPIED`）、受控安装目录保护（`plc-cli-sim.json` 归属标记）、AS6 `OfflineCommissioning` / AS4 `CreateARsimStructure` 安装、`ar000loader.exe` 带 `CREATE_BREAKAWAY_FROM_JOB` 启动、端口就绪等待及超时日志尾部收集、双写记录与 `--foreground` 模式。
   - `sim_stop`：基于 `OpenProcess` + `QueryFullProcessImageNameW` 做进程镜像路径核对，`taskkill /T /F` 停止并等待端口关闭，删除记录。
   - `sim_status`：列举记录并检查 `alive`/`listening`，自动清理失效记录。
2. 在 `cli.py` 接入 `sim start`、`sim stop`、`sim status`。
3. 新建 `tests/test_sim.py` 覆盖镜像路径不匹配拒绝停止、匹配停止、无记录返回 ok、失效记录自动清理。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/sim.py` | 新增 | 276（超出 240 预算：含 Win32 镜像校验、RUC 检查、占用替换与日志尾部收集） |
| `src/br_plc_toolchain/cli.py` | 修改（接入 `sim` 三个子命令） | 368 |
| `tests/test_sim.py` | 新增 | 85 |
| `docs/plans/plan.md` | 修改（阶段 7 状态改为完成） | 1331 |
| `docs/plans/stage-07-sim.md` | 新增 | — |

## 3. 验收记录

1. 验收前本机 `ar000loader`：PID `6072`、`19008`、`33528`、`50064`。
2. `.\plc-cli.cmd sim start -p _AS\as6 --json`：`ok: true`，`pid: 39536`，`Test-NetConnection 127.0.0.2 -Port 11169` 返回 `True`。结论：PASS
3. `pvitransfer.probe('127.0.0.2')`：`{'cpu_type': '1A4000.00', 'ar_version': '6.7.8', 'plc_status': 'WarmStart', ...}`。结论：PASS
4. 再次执行 `.\plc-cli.cmd sim start -p _AS\as6 --json`：`ok: true`，自动替换旧实例，新 `pid: 27964`。结论：PASS
5. `.\plc-cli.cmd sim status --json`：返回 1 个实例（`127.0.0.2`，`pid: 27964`，`alive: true`，`listening: true`）。结论：PASS
6. `.\plc-cli.cmd sim stop -p _AS\as6 --json`：`stopped: true`，`listening: false`，端口连接验证为 `False`。结论：PASS
7. 验收后本机 `ar000loader`：仍为 `6072`、`19008`、`33528`、`50064`，PID 全部未变。结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -q`
- 结果：34 个用例全部通过（`Ran 34 tests in 5.649s OK`）。

## 5. 偏差与发现

- `CREATE_BREAKAWAY_FROM_JOB` 在本机环境下成功生效，无需退回；ARsim 启动后独立于当前 shell 存活。

## 6. 清理检查

- 本阶段启动的 AS6 ARsim 已通过 `plc-cli sim stop` 停止，端口关闭；阶段 0 记录的 4 个外部 `ar000loader` 全部存活且 PID 未变。

## 7. 遗留问题

无。
