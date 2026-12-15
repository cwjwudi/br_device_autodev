# 阶段 11：logger — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 11 logger`

## 1. 完成内容

1. 实现 `src/br_plc_toolchain/logger.py`：
   - 生成单次 PVITransfer PIL（含 `Connection`、`OnErrorResume` 与多条 `Logger` 命令），导出至 `%LOCALAPPDATA%\br-plc\logger\<时间戳>\`；
   - 实现 `.csvx` 自定义拆分器 `split_csvx_row`（支持引号内分号与未转义引号）、字段映射、级别归一化、时间倒序排序、按 `--level` 过滤与 `--count` 截断；
   - 保留单模块状态到 `data.modules`，单模块失败不影响其余模块；
   - 含 `safe` 的模块名由策略直接拒绝（退出码 3）。
2. 在 `cli.py` 接入 `_handle_logger_read`。
3. 新建 `tests/test_logger.py` 覆盖引号内分号/引号拆分、字段回退、级别映射与未知级别告警。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/logger.py` | 新增 | 180 |
| `src/br_plc_toolchain/cli.py` | 修改（接入 `_handle_logger_read`） | 501（略超 500 预算 1 行） |
| `tests/test_logger.py` | 新增 | 50 |
| `docs/plans/plan.md` | 修改（阶段 11 状态改为完成、更新附录 F 实测 Severity） | 1331 |
| `docs/plans/stage-11-logger.md` | 新增 | — |

## 3. 验收记录

1. 启动 AS6 ARsim：`plc-cli sim start -p _AS\as6 --json` 成功（PID 25716）。
2. `plc-cli logger read -p _AS\as6 --json`：`$arlogsys`（4 条）与 `$arlogusr`（1 条）均成功，`entries` 共 5 条；实测 `Severity` 取值为 `Info`、`Success`、`Warning`。结论：PASS
3. `plc-cli logger read -p _AS\as6 --level error --count 5 --json`：退出码 0，仅包含 error 级别（当前干净启动无 error，返回 0 条）。结论：PASS
4. `plc-cli logger read -p _AS\as6 --module '$safety' --json`：退出码 `3`，`POLICY_DENIED`。结论：PASS
5. 结束时 `sim stop` 成功。结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -q`
- 结果：49 个用例全部通过（`Ran 49 tests in 7.526s OK`）。

## 5. 偏差与发现

- AS6 ARsim 实测出现过的 `Severity` 取值为 `Info`、`Success`、`Warning`，已更新至计划附录 F。

## 6. 清理检查

- `sim stop -p _AS\as6` 已停止测试 ARsim（PID 25716）；未启动 daemon；外部进程未受影响。

## 7. 遗留问题

无。
