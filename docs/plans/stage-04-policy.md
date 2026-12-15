# 阶段 04：安全策略 — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 04 policy`

## 1. 完成内容

1. 实现 `src/br_plc_toolchain/policy.py`（99 行，纯函数，无网络访问）：
   - `check_write(target, full_name)`：角色权限 + 不可配置内置禁写名单（`*safety*`、`*safeio*`、`*physicalio*`、`*iomap*`、`iomodule:*`）+ 黑名单/白名单（大小写不敏感 fnmatch 与 `.`/`[` 前缀匹配）。
   - `check_restart(target)`、`check_download_role(target)`、`check_download(target, package_info, probe)`（返回 warnings）。
   - `check_sim(target, project, config, ruc_path=...)`：arsim 角色、127.0.0.0/8、AS4 `SimulationIPAddress` 一致性与 RUC 新于 `Hardware.hw` 检查。
   - `check_logger_module(name)`：禁止含 `safe` 的模块名。
2. 在 `cli.py` 中为 `var write`、`plc restart`、`transfer`、`sim start`、`sim stop`、`logger read` 接入策略检查与预演框架。
3. 新建 `tests/test_policy.py`，表格驱动覆盖 4.6 每一行与所有附加规则。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/policy.py` | 新增 | 99 |
| `src/br_plc_toolchain/cli.py` | 修改（接入策略检查） | 346 |
| `tests/test_policy.py` | 新增 | 125 |
| `docs/plans/plan.md` | 修改（阶段 4 状态改为完成） | 1331 |
| `docs/plans/stage-04-policy.md` | 新增 | — |

## 3. 验收记录

- `.\plc-cli.cmd var write x=1 --ip 192.0.2.10 --json`：
  - 输出：`{"ok": false, "command": "var write", "error": {"code": "POLICY_DENIED", "message": "Write denied for target 'ip:192.0.2.10' with role 'unknown'"}}`
  - 退出码：`3`，耗时 `310 ms`（未访问网络、未拉起 daemon）。结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -v`
- 结果：24 个用例全部通过（`Ran 24 tests in 0.147s OK`）。

## 5. 偏差与发现

无。

## 6. 清理检查

- 本阶段未启动任何 ARsim、daemon 或 PVITransfer；外部进程未受影响。

## 7. 遗留问题

无。
