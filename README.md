# B&R PLC 自动开发工具链

版本：**0.18.0a1（预发布基线）**。本项目提供 B&R Automation Studio 工程解析、构建与 RUC 打包、ARsim 生命周期与隔离部署、RUC 安全下载、实时 PVI 读写、20 ms / 128 变量异步 Trace、Logger 聚合诊断等能力。构建和下载分别调用 B&R 的 `BR.AS.Build.exe` 与 `PVITransfer.exe`。

推荐采用 **「薄 CLI（`plc-cli.cmd`）+ 懒启动本地 Daemon + 项目级 Skill」** 按需调用形态：在 Antigravity、Codex、Cursor 中平时 **0 常驻 MCP 工具 Schema 开销**，触发 PLC 任务时按需加载项目级 Skill，首次调用自动拉起本地 `127.0.0.1` Token 鉴权 Daemon 复用 PVI 连接与 Trace/Download 状态；多步闭环编排使用公开 `PviClient` Python SDK；原有 stdio MCP Server 完整保留兼容。

> 本版本仍是开发基线，使用前请阅读下方的安全边界与限制。本仓库本身不是 Automation Studio 工程，需另行准备 `.apj` 业务工程。

## 环境与安装

- Windows、PowerShell、Python 3.11 或更新版本。
- 与工程主版本匹配的 Automation Studio 4 或 6，以及对应版本的 PVI、PVITransfer 和 PVI DLL（Daemon 与 MCP Server 默认通过 PVI 子进程隔离支持同会话共存 PVI4 / PVI6；独立脚本使用 `PviClient(..., isolate_process=True)` 也可同进程跨版本访问）。
- 运行 CLI / Daemon / MCP Server 需保留完整工具链仓库。

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_venv.ps1
.\plc-cli.cmd --version
```

安装脚本会在仓库根目录创建或复用 `.venv` 并安装 `pyproject.toml` 中的依赖（含 `plc-cli` 入口）。`plc-cli.cmd` 优先使用本仓库 `.venv\Scripts\python.exe`，也可通过环境变量 `BR_PLC_PYTHON` 指定解释器。

## 推荐用法一：薄 CLI + 项目级 Skill（下游业务项目一键接入）

### 1. 安装 Skill 到下游 PLC 业务项目

在工具链仓库根目录执行以下命令，将 `.agents/skills/br-plc-toolchain/`（含精简 `SKILL.md`、`references/` 按需文档及指向本机工具链的 `scripts/plc-cli.cmd` 包装器）一键安装到目标 PLC 业务项目：

```powershell
# 默认同步安装到 .agents/skills、.gemini/skills、.codex/skills、.cursor/skills
.\plc-cli.cmd install-skill --project-dir C:\path\to\p101_inmay_at --force --json

# 或使用 PowerShell 包装脚本（也可通过 --targets / -Targets 指定子集，如 agents cursor）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_skill.ps1 -ProjectDir C:\path\to\p101_inmay_at -Force -Json
```

安装完成后，Antigravity、Codex、Cursor 打开下游业务项目即可自动发现 `br-plc-toolchain` Skill，无需再配置全局 MCP Server。若本机工具链仓库路径后续迁移，重新执行 `install-skill --force` 或设置环境变量 `BR_PLC_TOOLCHAIN_ROOT` 即可。

### 2. 懒启动本地 Daemon 与运行模式

- **默认模式（Lazy Local Daemon）**：首次执行 `plc-cli.cmd` 业务命令时自动以分离后台进程拉起本地 Daemon（仅绑定 `127.0.0.1` 随机端口 + 随机 Bearer Token 鉴权，带启动锁防并发重复拉起），按 `(project_root, target)` 隔离并复用 PVI 连接与异步 Trace / Download 状态。
- **自动回收与热更新**：空闲默认 `900s`（15 分钟，可在 `config/defaults/base.json` 的 `daemon.idle_timeout_seconds` 或环境变量 `BR_PLC_DAEMON_IDLE_SECONDS` 中覆盖）无活跃请求/Trace/下载时自动释放 PVI 并退出；检测到代码或版本变更时自动平滑重启。
- **Daemon 管理与直跑模式**：

```powershell
.\plc-cli.cmd daemon status --json
.\plc-cli.cmd daemon restart --json
.\plc-cli.cmd daemon stop --json

# 单次只读诊断或 CI 环境可加 --no-daemon 直接在当前进程执行，不拉起后台 Daemon
.\plc-cli.cmd doctor -p C:\path\to\project -t arsim --no-daemon --json
```

### 3. 结构化输出与退出码

所有子命令均支持 `--json`（前后置均可）输出严格 JSON，并返回确定性退出码便于 AI Agent 与 CI 判断：

| 退出码 | 含义 | 典型 `error_code` |
|---:|---|---|
| `0` | 执行成功 | — |
| `1` | 一般运行/工具链错误 | `TOOLCHAIN_ERROR`、`INTERNAL_ERROR` |
| `2` | CLI 用法/参数 Schema/配置错误 | `CLI_USAGE_ERROR`、`CONFIGURATION_ERROR`、`INVALID_TARGET_NAME` |
| `3` | 安全策略/黑名单/生产目标/缺少 `--execute` 拦截 | `POLICY_DENIED`、`CONFIRMATION_REQUIRED`、`TOOL_DISABLED` |
| `4` | 资源锁冲突/目标受保护/限流/Trace 冲突 | `LOCK_CONFLICT`、`DOWNLOAD_TARGET_PROTECTED`、`RATE_LIMITED`、`TRACE_ALREADY_RUNNING` |
| `5` | 超时或 PVI 连接不可用 | `TOOLCHAIN_TIMEOUT`、`PVI_OPERATION_TIMEOUT`、`PVI_CONNECTION_UNAVAILABLE` |
| `6` | 本地 Daemon 启动或通信异常 | `DAEMON_START_FAILED`、`DAEMON_UNAVAILABLE` |

完整 CLI 子命令清单与参数见 [.agents/skills/br-plc-toolchain/references/cli-commands.md](.agents/skills/br-plc-toolchain/references/cli-commands.md)。

## 基本配置

CLI、Daemon、`PviClient` SDK 与 MCP Server 共用同一套两级配置：一份本机全局工具链注册表，以及每个 AS 工程的 `br-auto-dev.json`。

### 1. 本机全局工具链

仓库的 [config/toolchains/toolchains.json](config/toolchains/toolchains.json) 包含 AS4 / AS6 的完整示例。建议将其复制到被 Git 忽略的 `config/local/toolchains.json` 并按本机实际安装路径修改（存在时自动优先使用）；也可通过 `--toolchains-path` 临时指定。

```json
{
  "schema_version": 1,
  "default_toolchain": "as6_default",
  "toolchains": {
    "as6_default": {
      "enabled": true,
      "family": "AS6",
      "version": "6.x",
      "automation_studio": {
        "install_root": "C:/Program Files (x86)/BRAutomation/AS6",
        "bin_dir": "C:/Program Files (x86)/BRAutomation/AS6/bin-en",
        "build_exe": "C:/Program Files (x86)/BRAutomation/AS6/bin-en/BR.AS.Build.exe",
        "library_roots": ["C:/Program Files (x86)/BRAutomation/AS6"]
      },
      "pvi": {
        "family": "PVI6",
        "transfer_exe": "C:/Program Files (x86)/BRAutomation/PVI6/PVI/Tools/PVITransfer/PVITransfer.exe",
        "dll_dir": "C:/Program Files (x86)/BRAutomation/PVI6/Bin"
      }
    }
  }
}
```

### 2. 项目配置（`br-auto-dev.json`）

推荐使用 CLI 自动发现工程 `.apj`、Physical 配置、`SimulationIPAddress` 与匹配工具链来生成配置：

```powershell
# 先预览（只读），确认无误后再带 --execute 写入
.\plc-cli.cmd init -p C:\path\to\as_project --json
.\plc-cli.cmd init -p C:\path\to\as_project --execute --json
```

或手动复制 `config/examples/` 中对应模板到工程目录并命名为 `br-auto-dev.json`：

- [ARsim 模板](config/examples/br-auto-dev.example.json)：回环地址，PVI 可读写，默认允许下载。
- [物理测试 PLC 白名单模板](config/examples/br-auto-dev.test-plc-whitelist.example.json)：默认禁止下载，仅允许写入白名单变量。
- [物理测试 PLC 黑名单模板](config/examples/br-auto-dev.test-plc-blacklist.example.json)：默认禁止下载，拦截黑名单（如 `Safety:*`、`*physicalio*`）变量。

关键规则：
- `-p/--project` 可指向含 `br-auto-dev.json` 的目录或 `.apj` 文件；相对路径在 CLI 中以当前工作目录解析。
- `project_path`、`arsim_work_dir`、`arsim_loader_exe` 在配置文件中的相对路径以 `br-auto-dev.json` 所在目录为基准。
- ARsim IP 必须是回环地址；AS4 的 `SimulationIPAddress` 需与目标 IP 一致并在构建前配置。详见 [ARsim 工作流程](docs/arsim-workflow.md)。
- [config/defaults/base.json](config/defaults/base.json) 保存下载超时、运行时批读写上限（`128`/`20`）与 Daemon 默认空闲退出时间（`900s`）；[config/mcp/tool_filter.json](config/mcp/tool_filter.json) 定义全局禁用工具列表（CLI 与 MCP 共同遵守）；`var/` 保存运行报告、审计、并发锁、Daemon 状态与 Trace 文件。

### 3. 给 AI 的配置规则

先读取工程的 `br-auto-dev.json` 与全局工具链配置，不要猜测工程路径、AS config、IP、目标角色或变量名。物理 PLC 的白名单、黑名单与下载许可必须由用户手动确认，AI 不得为使操作通过而自行放宽策略。严禁外部 Agent 直接导入或反射 `tools.mcp_server.toolchain` 私有对象，一律通过公开 `plc-cli.cmd` 或 `from br_plc_toolchain import PviClient` 调用。

## 标准操作流程（CLI）

所有状态变更命令必须显式指定 `-t/--target` 并传入 `--execute`，全流程自动经过 Schema 校验、并发锁（`locks.py`）、策略校验与审计日志（`audit.py`）：

```powershell
# 1. 工程拓扑与静态 XML 完整性检查
.\plc-cli.cmd inspect -p <project_dir> --json

# 2. 环境与依赖校验
.\plc-cli.cmd validate -p <project_dir> -t arsim --json
.\plc-cli.cmd doctor -p <project_dir> -t arsim --json

# 3. 编译并生成 RUC 包
.\plc-cli.cmd build -p <project_dir> -t arsim --ruc --json

# 4. ARsim 占用检查与全新隔离部署（或已有目标安全检查 + 下载）
.\plc-cli.cmd arsim occupancy --json
.\plc-cli.cmd arsim provision -p <project_dir> -t arsim --execute --json
# 已有实例更新：
.\plc-cli.cmd download check -p <project_dir> -t arsim --json
.\plc-cli.cmd download run -p <project_dir> -t arsim --request-id dl-01 --execute --json

# 5. 在线验证、批量读写、异步高频 Trace 与 Logger 诊断
.\plc-cli.cmd runtime discover -p <project_dir> -t arsim --json
.\plc-cli.cmd runtime read-batch -p <project_dir> -t arsim Main:eState gAlive --json
.\plc-cli.cmd runtime write -p <project_dir> -t arsim --name Main:bStart --value true --execute --json
.\plc-cli.cmd trace start -p <project_dir> -t arsim Main:eState gAlive --duration 15 --interval-ms 20 --json
.\plc-cli.cmd trace stop --trace-id <trace_id> --json
.\plc-cli.cmd logger read -p <project_dir> -t arsim --mode aggregate --min-severity warning --json
```

缺少 Library 时按 `lib find` → `lib plan` → `lib add --execute` 事务式处理（自动回滚失败构建，拒绝 Safety 库）。

## 安全边界与当前实现限制

- 生产角色（`role="production"`）永久拒绝所有 PVI 写入、RUC 下载与运行时重启（`runtime control`）。状态变更必须显式传 `--target` 与 `--execute`；ARsim 包和物理 PLC 包不能跨目标类型下载。
- ARsim 默认允许构建/下载与 PVI 读写（配置 `write_policy: "blacklist"` 时同样严格执行黑名单拦截）；物理测试目标默认写入白名单为空且禁止下载。**禁止自动修改或写入 Safety 工程、任务、变量、Safety Logger 与未授权物理 I/O**。
- 物理测试 PLC 如需下载，用户必须手动在目标配置中设置 `allow_auto_download: true` 并明确授权。下载安全检查对可信开发目标会将部分兼容性差异降为告警，人工须审阅所有告警，不得把 `ok=true` 当作完整兼容性证明。
- `--bypass-download-safety` 和 `--force-arsim-download` 仅限本机 `role=arsim`，在物理或生产目标上永久禁止。
- 下载超时或状态不明时，禁止盲目重试：应使用 `plc-cli.cmd download result --request-id <id> --json` 核查进程保护与传输证据。

## 推荐用法二：公开 Python PVI SDK

针对多步骤闭环编排（*写命令 → 条件等待 → 分阶段 20 ms / 128 变量 Trace → 状态机跳变断言*）或 >128 变量分块快照，可直接使用受相同 `RuntimePolicy` 约束的公开 SDK（`from br_plc_toolchain import PviClient`）：

```python
from br_plc_toolchain import PviClient

with PviClient.from_project(r"C:\path\to\project", target="arsim") as plc:
    plc.discover()
    snapshot = plc.read_many(["Main:bEnable", "gAlive"])
    trace = plc.start_trace(["Main:eState", "gAlive"], duration_seconds=10, interval_ms=20)
    plc.write("Main:bEnable", True, execute=True)
    plc.wait_until("Main:eState", lambda v: v == 3, timeout_s=5.0)
    summary = plc.stop_trace(trace["trace_id"])
    data = plc.read_trace(trace["trace_id"], max_samples=1000)
```

独立 Python 脚本在 `with` 块内自行维持持久 PVI 连接并在退出时自动释放，不与 CLI Daemon 或 MCP Server 共享进程内句柄。

## 兼容模式：stdio MCP Server

如仍有客户端需要以传统 MCP 协议接入，可在支持 stdio 的 MCP 客户端中手动配置（替换为本机绝对路径；注意该模式会常驻约 17.5k schema tokens，新项目建议优先使用上面的「薄 CLI + 项目级 Skill」）：

```json
{
  "mcpServers": {
    "br-plc-toolchain": {
      "type": "stdio",
      "command": "C:/path/to/br_device_autodev/.venv/Scripts/python.exe",
      "args": ["C:/path/to/br_device_autodev/tools/mcp_server/server.py"],
      "cwd": "C:/path/to/br_device_autodev"
    }
  }
}
```

## MCP 工具

<!-- BEGIN GENERATED MCP TOOL CATALOG -->
当前 MCP 工具清单：

MCP server version: `0.18.0a1`

| MCP Tool | Risk | Backend | Confirmation | Description |
| --- | --- | --- | --- | --- |
| `plc_check_arsim_occupancy` | `readonly` | `p802 occupancy sampler` | - | Sample local ARsim address conflicts using p802 TCP/UDP occupancy rules; free is not a reservation. |
| `plc_provision_arsim` | `target_change` | `PVITransfer offline commissioning` | `execute=true` | Install the project's ARsim RUC into a new isolated working directory and start it on the configured free loopback IP. Optionally replaces an owned instance of the same project target when replace_existing=true, and can verify or ensure RUN mode. |
| `plc_manage_arsim` | `target_change` | `ARsim registry & process manager` | `execute=true` | Manage codex-arsim instances registered in var/arsim/instances.json: list live status (read-only with execute=false), safely stop or restart owned instances with executable-path verification, or clean stopped codex-arsim directories. |
| `plc_inspect_project` | `readonly` | `project/topology.py` | - | Read-only parser and static integrity checker for an Automation Studio project (.apj, Physical.pkg, Config.pkg, Cpu.pkg, Cpu.sw, Hardware.hw, Logical packages/programs). Reports CPU/AR/SimulationIP, safety hardware presence, TaskClass topology, global declarations, and dangling/malformed XML issues without invoking BR.AS.Build.exe. |
| `plc_init_project_config` | `project_write` | `project_init.py` | `execute=true` | Auto-discover an Automation Studio .apj, Physical/Physical.pkg configurations, SimulationIPAddress, and matching toolchain to preview (execute=false) or write (execute=true) br-auto-dev.json. |
| `plc_doctor` | `readonly` | `MCP native diagnostics` | - | Check local Python, PowerShell, Automation Studio, PVITransfer, PVI Python dependency, target config, project/config, ARsim loader, and generated-output write access. |
| `plc_validate_environment` | `readonly` | `MCP native diagnostics` | - | Validate the project configuration, toolchain, and target without connecting to a PLC. |
| `plc_list_reports` | `readonly` | `MCP native report index` | - | List compact metadata for historical JSON reports under var/reports without returning report bodies. |
| `plc_read_report_summary` | `readonly` | `MCP native report summary` | - | Read a compact summary of one JSON report confined to var/reports. Does not return large logs or arbitrary report fields. |
| `plc_build_project` | `local_write` | `Build` | - | Build the B&R Automation Studio project. Optionally generate a RUC package for download. |
| `plc_find_library_for_symbol` | `readonly` | `as_library_manager.py find` | - | Find the trusted, locally installed Automation Studio libraries that declare a missing function, function block, type, constant, or C symbol. |
| `plc_plan_project_library` | `readonly` | `as_library_manager.py plan` | - | Plan adding an installed Automation Studio library and its dependencies without modifying the project. Rejects ambiguous versions, incompatible Technology Packages, and Safety-related libraries. |
| `plc_add_project_library` | `project_write` | `as_library_manager.py add + Build` | `execute=true` | Transactionally copy a trusted installed Automation Studio library and dependencies into Logical/Libraries, update Package.pkg, and rebuild by default. Requires execute=true and rolls back automatically when the validation build fails. |
| `plc_start_arsim` | `target_change` | `StartArsim` | `execute=true` | Start or reuse an existing ARsim simulation instance. readiness=run ensures CPU RUN mode (auto-warmstarting from SERV if needed); readiness=application requires configured PLC status, bAlive, interface-version, and stage-marker checks. |
| `plc_probe_target` | `local_write` | `Probe` | - | Read-only probe of a configured B&R PLC/ARsim target via PVITransfer. Returns CPU type, AR version, PLC status, and log paths. |
| `plc_describe_ruc_package` | `readonly` | `DescribePackage` | - | Read the metadata of a RUC package zip file: CPU type, AR version, config version, runtime type, etc. |
| `plc_check_download` | `local_write` | `CheckDownload` | - | Run the download safety check without downloading. Compares the RUC package metadata with the target probe result. |
| `plc_download_ruc` | `target_change` | `Download` | `execute=true` | Download the RUC package after the server-side safety check passes. Generate a stable request_id before sending and use plc_get_download_result with that ID if the response is lost. |
| `plc_get_download_result` | `readonly` | `Download operation journal` | - | Look up one download by request_id. Read-only; reports process protection, transfer evidence, target probe and audit. Missing records are unknown. |
| `plc_read_pvi_batch` | `readonly` | `persistent PVI runtime or legacy ReadPvi adapter` | - | Read up to 128 explicitly named PLC variables in one compact request. Runtime uses the persistent PVI worker; legacy is retained only for compatibility. |
| `plc_read_logger` | `local_write` | `ReadLogger` | - | Read a PLC/AR logger module directly through PVITransfer Logger (enabled at project level via logger.enabled=true; Safety modules blocked). Returns report/log paths and a compact summary, defaults to .csvx. |
| `plc_list_targets` | `readonly` | `ListTargets` | - | List configured PLC/ARsim targets with IP, role, and automatic-download permission. |
| `plc_list_variables` | `local_write` | `plc_symbol_index.py` | - | Page through the complete project variable catalog cached in .br-auto-dev; changes refresh it while the server runs and are checked on each query. Fresh build artifacts are preferred; MCP responses are bounded. |
| `plc_search_variables` | `local_write` | `plc_symbol_index.py` | - | Search the full project variable catalog cached in .br-auto-dev. Changes refresh it while the server runs and are checked on each query. Results retain source, confidence, provenance, and warnings. |
| `plc_discover_runtime_target` | `local_write` | `persistent PVI runtime` | - | Connect through persistent PVI without source code or a policy file. Unknown physical targets are read-only; test roles must be explicitly declared. |
| `plc_runtime_health` | `readonly` | `persistent PVI runtime` | - | Return persistent PVI Manager, CPU, runtime, license and cache status. |
| `plc_list_runtime_tasks` | `readonly` | `persistent PVI runtime` | - | List tasks from the running PLC image through PVI, independent of local source code. |
| `plc_list_runtime_variables` | `readonly` | `persistent PVI runtime` | - | Scan online task or global variable names through PVI, then return a bounded page. Uses a 30-second per-(scope, task) in-memory cache so paging does not repeat full scans; pass refresh=true to force a fresh scan. Pattern is a case-sensitive glob, not a regex. |
| `plc_get_runtime_variable_info` | `readonly` | `persistent PVI runtime` | - | Read online PVI type, access rights and metadata for a discovered variable. Pass expand=true to expand structure or array variables into leaf variable paths. |
| `plc_read_runtime_variable` | `readonly` | `persistent PVI runtime` | - | Read an online PVI variable. Missing external policy defaults to safe read-only discovery. |
| `plc_start_pvi_trace` | `local_write` | `Runtime PVI TraceManager` | - | Start a read-only asynchronous Runtime PVI trace for up to 128 explicitly named variables (minimum 20 ms interval). Data is retained locally and queried by trace id. |
| `plc_get_pvi_trace_status` | `readonly` | `Runtime PVI TraceManager` | - | Return a compact status summary for a Runtime PVI trace. |
| `plc_read_pvi_trace` | `readonly` | `Runtime PVI TraceManager` | - | Read a bounded time range from a Runtime PVI trace as compact columnar rows. |
| `plc_stop_pvi_trace` | `local_write` | `Runtime PVI TraceManager` | - | Stop a Runtime PVI trace and return its final compact summary. Idempotent for completed traces. |
| `plc_write_runtime_variable` | `target_change` | `persistent PVI runtime + policy` | `execute=true` | Write a discovered variable under the project PVI policy; requires execute=true. |
| `plc_write_pvi_batch` | `target_change` | `persistent PVI runtime + policy` | `execute=true` | Preflight-validate and write up to 20 PLC variables in one policy-enforced Runtime PVI batch with unified readback verification. Any preflight failure rejects the entire batch before writing. Requires explicit target and execute=true; production is permanently denied. |
| `plc_control_runtime` | `target_change` | `persistent PVI runtime + policy` | `execute=true` | Trigger a policy-checked PLC/ARsim Warmstart or Coldstart via PVI (with controlled PVITransfer fallback), clear cached PVI objects, and wait for runtime recovery. Requires execute=true; production is permanently denied. |


## Hidden Tools

共有 15 个工具被 `config/mcp/tool_filter.json` 隐藏（实现仍注册，仅供内部编排调用，MCP 列表与直接调用不可用）；具体名单见该配置文件。
<!-- END GENERATED MCP TOOL CATALOG -->

工具目录由 `python scripts/maintenance/generate_mcp_docs.py` 从 MCP schema 生成；用 `--check` 检查文档是否同步。

## 测试与输出

需要运行测试时，先安装测试依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install pytest --index-url https://mirrors.aliyun.com/pypi/simple/
.\.venv\Scripts\python.exe -m pytest -q
```

测试以本地模拟为主，不代表本版本完成实机或 ARsim 验收。测试和调用可能生成 `var/`、`Temp/`、Python 缓存；`var/` 包含审计和历史报告，清理前应先确认保留需求。
