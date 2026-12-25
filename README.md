# plc-cli

B&R Automation Studio（AS4 / AS6）与 PVI 的零依赖 Windows 自动化命令行工具，覆盖构建、ARsim 仿真、下载、在线变量读写/订阅、日志读取与 CoTrace 录制。

## 环境要求

- **操作系统**：Windows（x64）
- **Python**：3.11+（64 位），运行时零第三方依赖，仅使用标准库
  - `plc-cli.cmd` 会自动校验 64 位与 `>= 3.11`，并跳过 Microsoft Store（`WindowsApps`）stub。
  - 查找顺序：`.data\python.txt`（可选手动配置）→ 系统全局 Python（`PATH` / `py` 启动器）→ 仓库根目录 `.venv`。优先取 `PATH` 中第一个合格的 `python.exe`，不会先搜索当前目录。
  - 如需显式指定某个虚拟环境或 Python 路径，可手动创建 `.data\python.txt`，写入 `python.exe` 路径或 venv 目录路径（支持 `#` 注释）。
- **B&R 工具链**：已安装 Automation Studio 6 + PVI 6，和/或 Automation Studio 4.12 + PVI 4.12
  - 首次运行时通过 Windows 注册表（`Uninstall` / `App Paths`）与常见默认目录自动发现，并缓存到 `.data\toolchain.json`。
  - 若路径失效或缓存损坏会自动重新扫描，也可手动编辑 `.data\toolchain.json` 覆盖工具链路径。

检查环境与自动发现的工具链：

```powershell
.\plc-cli.cmd --version
```

## 快速开始

以测试工程 `_AS\as6` 为例：

```powershell
# 1. 构建仿真配置并生成 RUC 包
.\plc-cli.cmd build -p _AS\as6 --sim --ruc

# 2. 安装并启动 ARsim
.\plc-cli.cmd sim start -p _AS\as6

# 3. 查看控制器状态与变量
.\plc-cli.cmd plc info -p _AS\as6
.\plc-cli.cmd var read gScaleTest -p _AS\as6

# 4. 预演并写入变量（带 --execute 才真正执行）
.\plc-cli.cmd var write gScaleTest.Enable=true gScaleTest.Input=50 -p _AS\as6
.\plc-cli.cmd var write gScaleTest.Enable=true gScaleTest.Input=50 --execute -p _AS\as6

# 5. 订阅变化中的变量（建议总是指定 --duration）
.\plc-cli.cmd var read gScaleTest.CycleCount --watch --interval 100 --duration 3 -p _AS\as6

# 6. 停止 ARsim 与后台 daemon
.\plc-cli.cmd sim stop -p _AS\as6
.\plc-cli.cmd daemon stop
```

## 命令总表

**全局选项**（可出现在命令行任意位置）：

| 选项 | 说明 |
|---|---|
| `-p, --project PATH` | 工程目录或 `.apj` 文件（默认从当前目录向上查找） |
| `--config NAME` | AS 配置名 |
| `-t, --target NAME` | `br-auto-dev.json` 中的目标名 |
| `--ip ADDR` | 临时目标 IP（覆盖 `-t`；`127.x` 视为 `arsim`，其余视为 `unknown`） |
| `--pvi {4,6}` | 无工程时指定 PVI 家族（默认优先已安装的 PVI6） |
| `--json` | 输出结构化 JSON |
| `--timeout SECONDS` | 覆盖命令默认超时 |
| `-h, --help` | 显示帮助 |
| `--version` | 显示版本、Python 路径和工具链发现结果 |

**子命令：**

| 命令 | 说明 | 默认超时 |
|---|---|---|
| `build [--rebuild] [--ruc] [--sim] [--wait-lock S]` | 调用 `BR.AS.Build.exe` 构建工程（带全局锁、AS6 511 自动补救） | 900 s |
| `sim start [--foreground]` | 用 RUC 包安装并启动 ARsim，等待 `<ip>:11169` 就绪 | 180 s |
| `sim stop` | 停止由 `plc-cli` 启动且匹配目标 IP 的 ARsim | 30 s |
| `sim status` | 列出 `plc-cli` 记录的 ARsim 实例并清理失效记录 | 10 s |
| `transfer [--execute] [--package ZIP]` | 检查 RUC 包与目标兼容性；加 `--execute` 执行下载并刷新 daemon 连接 | 300 s |
| `plc info` | 读取控制器型号、AR 版本、运行状态和任务列表 | 30 s |
| `plc restart warm\|cold [--execute]` | 预演或执行温/冷重启，并等待恢复 | 120 s |
| `var list [TASK] [--filter GLOB]` | 列出全局变量或指定任务的变量名 | 30 s |
| `var read VAR... [--watch] [--interval MS] [--duration S] [--count N]` | 批量读变量（结构体自动展开叶子）或进入 PLC 事件订阅 | 30 s（watch 不限） |
| `var write VAR=VALUE... [--execute]` | 预检类型/可写性/策略；加 `--execute` 逐个写入并回读校验 | 30 s |
| `logger read [--module NAME]... [--level info\|warning\|error] [--count N] [--redact-paths\|--no-redact-paths]` | 导出并合并 `$arlogsys`、`$arlogusr` 等日志（默认脱敏本机路径，拒绝含 `safe` 的模块） | 120 s |
| `daemon status` | 列出运行中的 PVI daemon（家族、PID、目标、订阅数） | 10 s |
| `daemon stop [--pvi {4,6}]` | 停止全部或指定家族的 daemon | 15 s |
| `cotrace status\|run\|parse ...` | CoTrace 高速录波扩展命令（自动从 `ext/` 加载） | — |

`var write`、`plc restart`、`transfer`、`cotrace run` 均遵循统一的 `--execute` 语义：不加 `--execute` 仅执行检查与预演（`executed: false`），加 `--execute` 才真正写入或变更控制器状态。

## `br-auto-dev.json` 配置

在 `.apj` 所在目录放置可选的 `br-auto-dev.json`：

```json
{
  "config": "Config1",
  "target": "arsim",
  "targets": {
    "arsim": {"ip": "127.0.0.2", "role": "arsim"},
    "bench": {
      "ip": "192.168.0.10",
      "role": "test",
      "allow_write": true,
      "allow_download": true,
      "write_blacklist": ["Safety*"],
      "write_whitelist": []
    }
  },
  "write_blacklist": [],
  "write_whitelist": []
}
```

配置名按 `--config` → `br-auto-dev.json` 的 `config` → `LastUser.set` → 唯一配置目录 的顺序解析；目标按 `--ip` → `-t` → `br-auto-dev.json` 的 `target` → 内置 `arsim` 的顺序解析。兼容旧版的 `dedicated_test_plc`、`allow_auto_download`、`pvi.write_*` 字段。

## 安全规则摘要

- **角色分级**：`arsim` 允许所有仿真与读写操作；`test` 需显式配置 `allow_write` / `allow_download`；`production` 与 `unknown`（含非回环 `--ip`）只允许只读操作，拒绝写入、重启、下载。
- **内置禁写名单**（不可覆盖）：拒绝匹配 `*safety*`、`*safeio*`、`*physicalio*`、`*iomap*`、`iomodule:*` 的变量写入。
- **下载保护**：仿真包只能下载到 `arsim`，实机包只能下载到 `test`；`test` 目标遇到 CPU 或 AR 版本不一致直接拒绝。
- **日志保护**：模块名包含 `safe` 一律拒绝。
- **仿真隔离**：`sim stop` 仅停止 `plc-cli` 自己启动且 PID 与可执行路径校验通过的 ARsim 实例。

完整规则见 [.agents/skills/br-plc-toolchain/references/safety.md](.agents/skills/br-plc-toolchain/references/safety.md)。

## 输出格式与退出码

- **文本模式**（默认）：结果输出到 stdout，错误输出到 stderr（`error[CODE]: message` 及可选 `hint: ...`）。
- **JSON 模式**（`--json`）：输出单个 JSON 信封 `{"ok": true, "command": "...", "data": {...}}` 或 `{"ok": false, "command": "...", "error": {"code": "...", "message": "...", "hint": "..."}}`。`var read --watch --json` 为每条样本一行 JSON，最后一行输出结束信封。

| 退出码 | 含义 | 典型错误码 |
|---|---|---|
| `0` | 成功（含预演检查通过） | — |
| `1` | 运行时错误 | `BUILD_FAILED`、`PVITRANSFER_FAILED`、`PVI_ERROR`、`VAR_NOT_FOUND`、`READ_FAILED`、`SIM_LOADER_EXITED` |
| `2` | 用法、配置或环境错误 | `USAGE`、`PYTHON_NOT_FOUND`、`PYTHON_CONFIG_INVALID`、`PROJECT_NOT_FOUND`、`CONFIG_REQUIRED`、`TARGET_UNKNOWN`、`TOOLCHAIN_NOT_FOUND`、`RUC_NOT_FOUND`、`VALUE_INVALID`、`STRUCT_WRITE_UNSUPPORTED` |
| `3` | 安全策略拒绝 | `POLICY_DENIED` |
| `4` | 资源占用或冲突 | `BUILD_BUSY`、`SIM_IP_OCCUPIED` |
| `5` | 超时或目标不可达 | `PVI_UNREACHABLE`、`PVI_TIMEOUT`、`PVITRANSFER_TIMEOUT`、`SIM_START_TIMEOUT` |
| `6` | daemon 启动或通信失败 | `DAEMON_FAILED` |

## 本地配置（`.data/`）

仓库根目录下的 `.data/`（已纳入 `.gitignore`）用于存放本机环境与运行配置（不再使用 `BR_PLC_*` 环境变量）：

| 文件 | 说明 |
|---|---|
| `.data\python.txt` | 可选。手动指定 `plc-cli.cmd` 使用的 `python.exe` 路径或 venv 目录（支持相对路径、`#` 注释与引号）；不配置时自动按全局 Python → `.venv` 探测 |
| `.data\toolchain.json` | 首次运行自动生成，保存 AS4/AS6、PVI4/PVI6 路径缓存及 `daemon` 运行参数；可手动编辑覆盖，工具链路径失效时自动重新扫描（保留用户修改的 `daemon` 参数） |

`.data\toolchain.json` 中的 `daemon` 配置项（首次启动自动填入默认值）：

| 字段 | 默认值 | 说明 |
|---|---|---|
| `daemon.no_daemon` | `false` | 设为 `true` 时绕过 daemon，在 CLI 进程内临时执行在线 PVI 请求（调试用） |
| `daemon.idle_timeout` | `900` | daemon 空闲自动退出秒数 |

## 迁移说明

从 `pre-lean` 旧版迁移时，命令与架构有以下变化（已移除 MCP、OPC UA、Python SDK 与第三方依赖 `pvipy`）：

| 旧命令 | 新命令 |
|---|---|
| `plc-cli doctor` | `plc-cli --version` |
| `plc-cli arsim start\|stop\|status` | `plc-cli sim start\|stop\|status` |
| `plc-cli download check` | `plc-cli transfer` |
| `plc-cli download run` | `plc-cli transfer --execute` |
| `plc-cli runtime info` | `plc-cli plc info` |
| `plc-cli runtime restart` | `plc-cli plc restart warm\|cold --execute` |
| `plc-cli runtime list` | `plc-cli var list` |
| `plc-cli runtime read` | `plc-cli var read` |
| `plc-cli runtime write` | `plc-cli var write ... --execute` |
| `plc-cli trace start` / watch | `plc-cli var read ... --watch --interval MS --duration S` |
| `plc-cli logs` | `plc-cli logger read` |
| `plc-cli init` / `validate` / `targets` / `inspect` / `lib` / `report` / `audit` / `call` / `install-skill` / `package` / `probe` | 已移除 |

**需要在仓库外手动完成的清理项：**

1. 删除 Cursor、Codex、Antigravity 等客户端的 MCP 配置中指向旧版 `tools/mcp_server/server.py` 的条目（可通过 `agent-hub` 统一清理）。
2. 之前通过 `install-skill` 安装到下游业务工程中的旧 Skill（`.agents/skills/br-plc-toolchain/`）需手动替换为本仓库新的 `SKILL.md` 与 `references/`。
3. 仓库内旧版留下的 `var/` 目录（原审计、报告、日志目录）新版已不再使用，确认无需保留后可手动删除（新版运行时状态统一存放在 `%LOCALAPPDATA%\br-plc\`）。
