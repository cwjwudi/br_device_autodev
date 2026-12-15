# 阶段 12：cotrace 扩展 — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 12 cotrace`

## 1. 完成内容

1. 实现 `src/br_plc_toolchain/ext/cotrace.py`（通过 `ext/__init__.py` 自动加载，注册 `cotrace status`、`cotrace run`、`cotrace parse`）：
   - 移植 `COTRACE_STATUS_CODES`、`COTRACE_RECORDER_STATES`、`COTRACE_TRIGGER_CONDITIONS`、`AGENT_STATE_NAMES` 与 `CoTraceAgent` 结构体字段映射；
   - `cotrace status` 与 `cotrace run` 通过在线请求接口访问 `<agent>.Status.*`、`<agent>.Cfg.*`、`<agent>.Cmd.*`，其中 `run` 遵循与 `var write` 一致的安全策略和 `--execute` 预演语义，支持本地 `USER` 目录与 FTP 拉取 CSV；
   - `cotrace parse` 纯本地解析 `CoTraceDataSaveCsv` 输出并支持导出 JSONL。
2. 在 `pvi/dll.py` 中补充 PVI6/ANSL 错误码 `11033`（变量不存在）到 `VAR_NOT_FOUND` 的映射。
3. 新建 `tests/test_cotrace.py` 覆盖 CSV 解析统计与 JSONL 输出。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/ext/cotrace.py` | 新增 | 280 |
| `src/br_plc_toolchain/pvi/dll.py` | 修改（新增 `11033 -> VAR_NOT_FOUND`） | 128 |
| `tests/test_cotrace.py` | 新增 | 40 |
| `docs/plans/plan.md` | 修改（阶段 12 状态改为完成） | 1331 |
| `docs/plans/stage-12-cotrace.md` | 新增 | — |

## 3. 验收记录

- `.\plc-cli.cmd --help`：可见 `cotrace` 子命令。结论：PASS
- 临时重命名 `ext/cotrace.py` → `_cotrace.py.bak` 后：`--help` 中不再出现 `cotrace`，`--version` 退出码 0（可插拔验证通过），随后改回。结论：PASS
- 在 AS6 ARsim 上执行 `.\plc-cli.cmd cotrace status -p _AS\as6 --json`：返回清晰错误并提示部署 `src/br_plc_toolchain/ext/cotrace_agent/`，退出码 1；同步将 `11033` 映射为 `VAR_NOT_FOUND`。结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -q`
- 结果：50 个用例全部通过（`Ran 50 tests in 7.843s OK`）。

## 5. 偏差与发现

- PVI6 ANSL 访问不存在的嵌套变量（`gCoTraceAgent.Status`）时返回错误码 `11033`（而非 `4813`），已在 `pvi/dll.py` 将 `11033` 一并映射为 `VAR_NOT_FOUND`。

## 6. 清理检查

- `daemon stop`（PID 51432）与 `sim stop`（PID 14392）均已执行；外部进程未受影响。

## 7. 遗留问题

无。
