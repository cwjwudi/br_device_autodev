# 阶段 02：CLI 骨架 — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 02 cli-skeleton`

## 1. 完成内容

1. 新建 `src/br_plc_toolchain/__init__.py`、`__main__.py`、`errors.py`、`cli.py`、`ext/__init__.py`。
2. 用 `argparse` 实现 4.3 全部命令与选项，通过共享父解析器（`default=argparse.SUPPRESS`）支持全局选项出现在任意位置；子命令全部先以 `PlcError("NOT_IMPLEMENTED")` 桩实现。
3. 实现 4.4 JSON 信封格式、文本渲染（含 `var read`、`logger read`、`build` 专用格式）、错误码到退出码映射、UTF-8 标准流重设及 `--version`。
4. 实现 `ext/__init__.py` 自动加载逻辑（`pkgutil.iter_modules` 调用 `register(subparsers, common_parents)`）。
5. 重写 `plc-cli.cmd`，按 `%BR_PLC_PYTHON%` → `.venv\Scripts\python.exe` → `py -3` → `python` 顺序选择解释器，并原样透传退出码。
6. 新建 `tests/test_cli.py`，覆盖参数解析、全局选项位置、错误码/退出码映射、JSON 信封、`VAR=VALUE` 切分与文本渲染。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/__init__.py` | 新增 | 3 |
| `src/br_plc_toolchain/__main__.py` | 新增 | 18 |
| `src/br_plc_toolchain/errors.py` | 新增 | 60 |
| `src/br_plc_toolchain/cli.py` | 新增 | 271 |
| `src/br_plc_toolchain/ext/__init__.py` | 新增 | 18 |
| `plc-cli.cmd` | 修改 | 31 |
| `tests/test_cli.py` | 新增 | 94 |
| `docs/plans/plan.md` | 修改（阶段 2 状态改为完成） | 1331 |
| `docs/plans/stage-02-cli-skeleton.md` | 新增 | — |

## 3. 验收记录

- `.\plc-cli.cmd --help` 与 `.\plc-cli.cmd var read --help`：正常输出命令表与选项，退出码 0。结论：PASS
- `.\plc-cli.cmd var read x --json`：输出 `{"ok": false, "command": "var read", "error": {"code": "NOT_IMPLEMENTED", "message": "Command 'var read' is not implemented yet"}}`，`$LASTEXITCODE = 1`。结论：PASS
- `.\plc-cli.cmd bogus`：输出 `error[USAGE]: ...`，`$LASTEXITCODE = 2`。结论：PASS
- `.\plc-cli.cmd --json var read x` 与 `.\plc-cli.cmd var read x --json`：输出完全一致，退出码均为 1。结论：PASS
- `$env:BR_PLC_PYTHON="py"; .\plc-cli.cmd --version`：使用系统 Python 3.12 输出 `version: 1.0.0a1` 等信息，退出码 0。结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -v`
- 结果：9 个用例全部通过（`Ran 9 tests in 0.025s OK`）。

## 5. 偏差与发现

- `plc-cli.cmd` 初版在 `if (...)` 括号块内读取 `%ERRORLEVEL%` 导致退出码被提前展开为 0；改为 `goto` 分支后退出码透传正常。

## 6. 清理检查

- 本阶段未启动任何 ARsim、daemon 或 PVITransfer；阶段 0 记录的外部进程未受影响。

## 7. 遗留问题

无。
