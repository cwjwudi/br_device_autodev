# 阶段 10：transfer — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 10 transfer`

## 1. 完成内容

1. 实现 `src/br_plc_toolchain/transfer.py`：
   - `parse_project_information` / `read_ruc_info`：按附录 D 解析 RUC 包内 `ProjectInformation.xml`；
   - `run_transfer`：先做角色策略检查（在网络探测之前拒绝 `unknown`/`production` 等目标），再探测目标、调用 `policy.check_download`；不加 `--execute` 返回预演结果与比较详情；加 `--execute` 时运行 RUC 目录下的 `Transfer.pil`（带 `-Conn` 覆盖连接），下载完成后通知 daemon `invalidate` 并再次探测目标。
2. 在 `cli.py` 接入 `_handle_transfer`。
3. 新建 `tests/test_transfer.py`，使用阶段 5 导出的 `ProjectInformation-as6.xml` 与 `ProjectInformation-as4.xml` 覆盖 4.6 下载规则矩阵。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/transfer.py` | 新增 | 132 |
| `src/br_plc_toolchain/cli.py` | 修改（接入 `_handle_transfer`） | 495 |
| `tests/test_transfer.py` | 新增 | 66 |
| `docs/plans/plan.md` | 修改（阶段 10 状态改为完成） | 1331 |
| `docs/plans/stage-10-transfer.md` | 新增 | — |

## 3. 验收记录

1. 启动 AS6 ARsim：`plc-cli sim start -p _AS\as6 --json` 成功（PID 44732）。
2. `plc-cli transfer -p _AS\as6 --json`：`ok: true`，`executed: false`，返回 `package_info`、`probe` 及 arsim CPU 差异告警。结论：PASS
3. `plc-cli transfer -p _AS\as6 --execute --json`：`ok: true`，`executed: true`，下载前后探测均成功；随后 `plc-cli var read gScaleTest.CycleCount -p _AS\as6 --json` 返回 `176`（daemon 自动重连）。结论：PASS
4. `plc-cli transfer -p _AS\as6 --ip 192.0.2.10 --json`：退出码 `3`，错误码 `POLICY_DENIED`（未发起探测）。结论：PASS
5. 结束时 `daemon stop` 与 `sim stop` 均成功。结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -v`
- 结果：46 个用例全部通过（`Ran 46 tests in 7.393s OK`）。

## 5. 偏差与发现

无。

## 6. 清理检查

- `daemon stop`（PID 14924）与 `sim stop`（PID 44732）均已执行；无残留进程。

## 7. 遗留问题

无。
