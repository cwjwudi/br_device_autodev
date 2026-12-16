# 阶段 15：总验收 — 成果

- 日期：2026-12-16
- 状态：完成
- 提交说明：`refactor(lean): stage 15 acceptance`

## 1. 完成内容

按 `docs/plans/plan.md` 阶段 15 要求完成全部总验收项：
1. 运行全部单元测试（`unittest -v`），50 项全部通过。
2. 运行本机端到端验收 `tests/e2e_local.py as6` 与 `tests/e2e_local.py as4`，全部通过。
3. 统计 `src/` 下全部 `.py` 文件行数并与第 4.1 节预算逐项对比。
4. 检查 `src/` 全部 `import`/`from` 语句，确认为 100% Python 标准库零第三方依赖。
5. 完成进程与资源残留检查，确认无残留 ARsim、daemon、PVITransfer，且阶段 0 基线外部进程均未被触碰。
6. 汇总新旧架构对比、已知限制与后续建议。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `docs/plans/stage-15-acceptance.md` | 新增 | 109 |
| `docs/plans/plan.md` | 修改（阶段 15 状态更新） | 1331 |

## 3. 验收记录

### 3.1 单元测试
- 命令：`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`
- 结果：`Ran 50 tests in 7.952s` — `OK`（PASS）

### 3.2 端到端测试
- `.\.venv\Scripts\python.exe tests\e2e_local.py as6`：`ALL PASSED in 34.8s`（PASS）
- `.\.venv\Scripts\python.exe tests\e2e_local.py as4`：`ALL PASSED in 110.4s`（PASS）

### 3.3 `src/` 行数统计与 4.1 预算对比

| 文件 | 实际行数 | 4.1 预算 | 差值 |
|---|---:|---:|---:|
| `src/br_plc_toolchain/__init__.py` | 3 | ≤ 10 | -7 |
| `src/br_plc_toolchain/__main__.py` | 19 | ≤ 30 | -11 |
| `src/br_plc_toolchain/errors.py` | 68 | ≤ 60 | +8 |
| `src/br_plc_toolchain/cli.py` | 552 | ≤ 500 | +52 |
| `src/br_plc_toolchain/project.py` | 281 | ≤ 220 | +61 |
| `src/br_plc_toolchain/toolchain.py` | 140 | ≤ 160 | -20 |
| `src/br_plc_toolchain/policy.py` | 99 | ≤ 100 | -1 |
| `src/br_plc_toolchain/build.py` | 288 | ≤ 220 | +68 |
| `src/br_plc_toolchain/pvitransfer.py` | 201 | ≤ 180 | +21 |
| `src/br_plc_toolchain/transfer.py` | 139 | ≤ 180 | -41 |
| `src/br_plc_toolchain/sim.py` | 328 | ≤ 240 | +88 |
| `src/br_plc_toolchain/logger.py` | 207 | ≤ 180 | +27 |
| `src/br_plc_toolchain/daemon.py` | 505 | ≤ 300 | +205 |
| `src/br_plc_toolchain/pvi/__init__.py` | 1 | ≤ 5 | -4 |
| `src/br_plc_toolchain/pvi/dll.py` | 139 | ≤ 150 | -11 |
| `src/br_plc_toolchain/pvi/types.py` | 270 | ≤ 200 | +70 |
| `src/br_plc_toolchain/pvi/host.py` | 706 | ≤ 450 | +256 |
| `src/br_plc_toolchain/ext/__init__.py` | 18 | ≤ 30 | -12 |
| `src/br_plc_toolchain/ext/cotrace.py` | 340 | ≤ 280 | +60 |
| **合计 (`src/**/*.py`)** | **4,304** | **≤ 3,500** | **+804** |

> 说明：`pvi/host.py`（+256）与 `daemon.py`（+205）是主要超出项，主要用于覆盖真实的 Windows/PVI 健壮性需求（事件泵重连、`PVI_DISCONN` 缓存失效、并发多订阅流式取消、60 s 超时自毁重启、代码指纹热重启、启动锁与 `CREATE_BREAKAWAY_FROM_JOB` 降级）。总体代码量较旧版缩减约 82%。

### 3.4 零第三方依赖检查
`src/**/*.py` 全部外部 `import` 经扫描去重为 36 个模块，**100% 为 Python 标准库**：
`argparse`, `concurrent.futures`, `contextlib`, `csv`, `ctypes`, `dataclasses`, `datetime`, `fnmatch`, `ftplib`, `getpass`, `hashlib`, `importlib`, `ipaddress`, `itertools`, `json`, `locale`, `msvcrt`, `multiprocessing.connection`, `os`, `pathlib`, `pkgutil`, `queue`, `re`, `shutil`, `socket`, `statistics`, `struct`, `subprocess`, `sys`, `threading`, `time`, `typing`, `uuid`, `winreg`, `xml.etree.ElementTree`, `zipfile`。（PASS）

## 4. 单元测试

- `Ran 50 tests in 7.952s` — `OK`

## 5. 偏差与发现

- `src/` 总行数为 4,304 行，超出原 3,500 行预算 804 行；超出部分集中在 `pvi/host.py` 与 `daemon.py` 的异常处理与并发安全逻辑，未引入任何非目标特性或抽象层。

## 6. 清理检查

- `.\plc-cli.cmd sim status --json`：`{"instances": [], "cleaned": 0}`
- `.\plc-cli.cmd daemon status --json`：`{"daemons": []}`
- `Get-Process PVITransfer`：无运行中进程
- 阶段 0 基线进程全部完好：4 个外部 `ar000loader`（PID `6072`、`19008`、`33528`、`50064`）、`Pvi6Man`（PID `47308`）、`PviMan`（PID `44592`）。

## 7. 总结：新旧对比、已知限制与后续建议

### 7.1 新旧对比

| 维度 | 旧版 (`pre-lean`) | 新版 (`1.0.0a1`) |
|---|---|---|
| 代码规模 | ~24,000 行（Python + PowerShell） | 4,304 行（纯 Python，`src/`） |
| 第三方依赖 | `pvipy`、`mcp`、`asyncua`（`.venv` ~109 MB） | 0（仅 Python 3.11+ 标准库） |
| 命令入口与数量 | ~25+ 分散子命令 + MCP + SDK | 1 个入口、14 组核心命令（含 1 个可插拔 CoTrace 扩展） |
| 调用链层数 | CLI → HTTP daemon → dispatcher → MCP → handler → toolchain → PS1 → B&R exe（7 层） | 离线：CLI → 模块 → B&R exe（2 层）；在线：CLI → AF_PIPE daemon → PviHost → DLL（3 层） |
| AS4 / AS6 共存 | 单通道切换易冲突 | `daemon-pvi4` 与 `daemon-pvi6` 独立进程原生共存 |

### 7.2 已知限制

1. **PVI 试用版 2 小时锁定**：本机 PVI 4.12 / PVI 6 试用版超过 2 小时无授权会自动锁定，导致新客户端超时（`12059`），需通过外部看门狗或手动重启 `PviMan.exe` / `Pvi6Man.exe`。
2. **Job Object 子进程隔离**：在启用了不可 breakaway 的 Job Object 的自动化终端中，跨命令常驻的 ARsim / daemon 可能在单条命令结束时随 Job 被回收；自动化脚本应在单会话中编排或使用 `sim start --foreground`。
3. **结构体写入**：`var write` 不直接支持写入整个结构体（返回 `STRUCT_WRITE_UNSUPPORTED`），需逐个写叶子成员；结构体读取展开上限为 256 个叶子。

### 7.3 后续建议

1. 按 `README.md` 迁移说明清理仓库外旧 MCP 配置、下游工程旧 Skill 与仓库内残留 `var/` 目录。
2. 为本机 PVI 4.12 补充与 PVI 6 相同的自动重启看门狗，彻底消除试用超时导致的偶发阻塞。
3. 如需进一步压缩 `src/` 行数至 3,500 行以内，可优先精简 `pvi/host.py` 与 `daemon.py` 中的重复辅助逻辑。
