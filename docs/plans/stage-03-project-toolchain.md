# 阶段 03：工程与工具链 — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 03 project-toolchain`

## 1. 完成内容

1. 实现 `src/br_plc_toolchain/project.py`：工程向上查找与 `.apj` 解析、AS4/AS6 家族判断、`Physical.pkg` 配置列表、`LastUser.set` 当前配置、`Cpu.pkg` CPU 目录查找、AS4 `Hardware.hw` `SimulationIPAddress` 解析、`br-auto-dev.json` 加载与旧字段兼容、目标解析及 RUC 包路径生成。
2. 实现 `src/br_plc_toolchain/toolchain.py`：AS4/AS6 与 PVI4/PVI6 自动发现（注册表 App Paths + 默认安装目录）与环境变量覆盖（`BR_PLC_AS4_BIN`、`BR_PLC_AS6_BIN`、`BR_PLC_PVI4_BIN`、`BR_PLC_PVI6_BIN`）。
3. 接入 `cli.py` 的 `--version`，输出 AS4 与 AS6 两个家族的完整工具链发现结果。
4. 在本地忽略目录下创建 `_AS/as6/br-auto-dev.json`（`127.0.0.2`）和 `_AS/as4/br-auto-dev.json`（`config: "cp1586"`，`127.0.0.3`）。
5. 新增 `tests/test_project.py` 和 `tests/test_toolchain.py`。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/project.py` | 新增 | 220 |
| `src/br_plc_toolchain/toolchain.py` | 新增 | 114 |
| `src/br_plc_toolchain/cli.py` | 修改（`--version` 接入工具链发现） | 273 |
| `tests/test_project.py` | 新增 | 132 |
| `tests/test_toolchain.py` | 新增 | 55 |
| `docs/plans/plan.md` | 修改（阶段 3 状态改为完成） | 1331 |
| `docs/plans/stage-03-project-toolchain.md` | 新增 | — |

## 3. 验收记录

- `.\plc-cli.cmd --version --json`：AS4 与 AS6 的 `build_exe`、`pvi_bin`、`pvi_dll`、`pvitransfer_exe` 全部非 null，路径与 4.10 实测表一致。结论：PASS
- `project.py` 解析两个真实测试工程：
  - `_AS/as6`: `AS6 ['Config1'] Config1 PC arsim@127.0.0.2 arsim`
  - `_AS/as4`: `AS4 ['Config1', 'Config2', 'cp1586', 'PC3100'] cp1586 5APC3100_KBU2_000 arsim@127.0.0.3 arsim`
  - 结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -v`
- 结果：17 个用例全部通过（`Ran 17 tests in 0.229s OK`）。

## 5. 偏差与发现

无。

## 6. 清理检查

- 本阶段未启动任何 ARsim、daemon 或 PVITransfer；外部进程未受影响。

## 7. 遗留问题

无。
