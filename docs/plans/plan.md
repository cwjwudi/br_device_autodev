# plc-cli 轻量化重构计划

> 状态：待执行 · 起草：2026-12-15 · 分支：`main`（就地修改）
>
> 本文件是这次重构的唯一依据。执行者每次开始工作前，必须完整阅读第 0–5 章、第 6 章中当前阶段的条目，以及该阶段引用的附录。

---

## 0. 执行者须知

### 0.1 工作方式

1. 一次只做一个阶段，严格按顺序做。从第 5 章进度表中第一个"未开始"或"进行中"的阶段开始。
2. 开工前检查：
   - `git status --short` 只允许出现被忽略的目录和 `.mcode/`；
   - `git log -1 --format=%s` 应该是上一阶段的提交（`refactor(lean): stage NN ...`）。
   - 如果不满足，先读最近的阶段成果文件弄清状态，不要直接覆盖。
3. 每个阶段结束前必须全部完成：
   1. 运行本阶段"验收"列出的全部命令，把关键输出摘录进阶段成果文件；
   2. 从阶段 2 起运行 `python -m unittest discover -s tests`，必须全部通过；
   3. 停掉本阶段启动的 ARsim 和 daemon（阶段 7 之后用 `plc-cli sim stop`、`plc-cli daemon stop`），并记录检查结果；
   4. 写阶段成果文件 `docs/plans/stage-NN-<slug>.md`，和本计划放在同一个目录，模板见附录 H；
   5. 在第 5 章进度表中把该阶段状态改为"完成"；
   6. 提交：`git add -A`，然后 `git commit -m "refactor(lean): stage NN <slug>"`。不要 push，不要改写历史。
4. 验收不通过就不算完成。成果文件里不许出现"应该可以""理论上通过"这类说法。做不到时，把阶段标为"阻塞"，写清原因，停下来问用户。

### 0.2 遇到与计划不一致的情况

- **实际行为与附录不同**（尤其是标了【待探测】的条目）：以实测为准。在成果文件的"偏差与发现"里记录，并在同一个提交里修改本计划对应的附录。
- **需要改变第 2 章决策、第 3 章禁止事项或 4.3 命令表**：停下来问用户，不要自行决定。
- **计划没写到的细节**：选最简单、代码最少的做法，并在成果文件里说明。

### 0.3 参考旧实现

- 旧实现保存在 tag `pre-lean`（阶段 0 创建）。
  - 查看某个文件：`git show pre-lean:<路径>`
  - 列出全部文件：`git ls-tree -r --name-only pre-lean`
- 附录 G 列出每个阶段值得参考的旧文件。只借鉴其中的知识和算法，不要照搬旧代码结构，尤其不要搬 MCP、策略引擎、审计和锁框架。
- `reference/GitHubAScli` 是一个 C# 参考项目（只在本地，已被 git 忽略），它的 `docs/architecture-design.md` 可以作为设计思路的参考。

### 0.4 环境安全红线（违反任何一条立即停止）

- 只允许操作 `_AS/as4`、`_AS/as6` 两个测试工程，以及由 plc-cli 自己启动的 ARsim。
- 本机可能有其他 ARsim 正在运行，例如 `C:\Users\CNWECUI2\codex_ws\p007_beizisuo_tension\...\ar000loader.exe`。不得停止、重启、下载或写入任何不是本次测试自己启动的 ARsim。
- 不得结束 `PviMan.exe` 和 `Pvi6Man.exe`。
- 不得对 127.x 以外的地址执行下载、写入或重启。实机相关逻辑只用单元测试验证，或者用 `192.0.2.x`（文档保留地址，不可达）验证拒绝路径。
- 测试 IP 固定：AS6 用 127.0.0.2，AS4 用 127.0.0.3。
- 不修改 `_AS` 以外的任何 AS 工程。

---

## 1. 背景与目标

**现状（tag `pre-lean`）：**
- 约 24,000 行 Python 和 PowerShell；
- 依赖 `pvipy`、`mcp`、`asyncua`，`.venv` 约 109 MB；
- 一条 CLI 命令要依次经过：CLI、本地 HTTP daemon、dispatcher、动态加载的 MCP server、handler、`toolchain.py`、PowerShell 脚本，最后才到 B&R 工具。

**参考项目的思路：**
- 只用机器上已经装好的东西；
- 一个入口，一份命令表；
- 守护进程只负责维持昂贵的长连接；
- 功能克制。

**目标：**
- **运行时零第三方依赖。** 只用 Python 3.11+ 标准库：
  - PVI 用 ctypes 直接调用 `PviCom64.dll` / `Pvi6Com64.dll`；
  - 构建、下载、仿真、读日志都调用 B&R 自带的 `BR.AS.Build.exe`、`PVITransfer.exe`、`ar000loader.exe`。
- **一个入口。** 一个 `plc-cli.cmd`，一份声明式命令表，支持文本和 JSON 两种输出。
- **daemon 只服务在线命令。** `plc`、`var` 和 cotrace 的在线部分经过按 PVI 版本区分的 daemon，最多两个（pvi4、pvi6）。其余命令在 CLI 进程内直接执行。
- **同时支持 AS4 和 AS6。**
- **控制代码量。** `src/` 总行数不超过 3,500 行，目标在 3,000 行左右。

---

## 2. 已确定的决策（执行中不得更改）

| # | 决策 |
|---|---|
| D1 | 用 Python 标准库实现，运行时不装任何第三方包。测试也只用 `unittest`。 |
| D2 | 保留 AS4 兼容（AS 4.12 加 PVI 4.12）。 |
| D3 | 保留 daemon，但只用于在线命令。 |
| D4 | 删除 Python SDK，包括 `PviClient`、`ScenarioRunner`、`RingBufferCollector` 以及 `CoTraceClient` 的公共 API。 |
| D5 | 删除以下命令：`init`、`validate`、`doctor`、`targets`、`inspect`、`lib`、`report`、`audit`、`logs`、`call`、`install-skill`、`package`、`probe`，以及 `arsim`、`download`、`runtime`、`trace` 下的全部子命令。功能分别并入 4.3 中的命令，或者直接放弃。 |
| D6 | 删除全部 MCP 接口，包括 `tools/mcp_server`、schema 文档生成和 `tool_filter`。 |
| D7 | 删除全部 OPC UA 功能。 |
| D8 | 删除 `pvipy` 依赖。不复制 `pvipy` 的代码，按附录 A 自己实现。 |
| D9 | trace 和 watch 合并为 `var read --watch`。多种采样模式合并为一种订阅：用 PVI 刷新周期（RF）加数据事件实现。 |
| D10 | CoTrace 改成扩展，放在 `ext/` 目录，自动加载。 |
| D11 | 命令名保持 `plc-cli`（入口 `plc-cli.cmd`），Python 包名保持 `br_plc_toolchain`。 |
| D12 | 旧文档全部归档到 `docs/archive/`（计划阶段已完成，阶段 0 随基线一起提交）。本计划和每个阶段的成果文件都放在 `docs/plans/`。 |
| D13 | 在 `main` 分支上就地修改，每个阶段一个提交。不开 worktree，不 push。 |
| D14 | 允许修改 `_AS/as4` 中的仿真 IP 设置（`SimulationIPAddress`）。 |
| D15 | 安全策略采用最小版，规则见 4.6。 |

---

## 3. 禁止事项（非目标）

- 不引入任何第三方包，包括 `pytest`、`psutil`、`pywin32`、`pvipy`。
- 不实现以下任何一项：MCP、HTTP 服务、Python SDK、审计日志、会话、限流、下载恢复日志、ARsim 占用登记表和槽位扫描、变量目录缓存、工程拓扑检查、库管理。
- 不实现 4.3 命令表以外的命令或选项，也不给旧命令加兼容别名。
- 不把 PowerShell 作为运行时组件。测试脚本也用 Python 写。
- 不实现异步批量读、轮询采样、1 ms 定时调度、ring buffer，也不做多种采样模式的切换。
- 不为"以后可能有用"预留抽象层。扩展机制只做"自动加载 `ext/` 目录下的模块"这一层。
- 不修改 `_AS` 以外的任何 AS 工程。

---

## 4. 目标设计

### 4.1 目录结构与行数预算

行数按 `(Get-Content <file>).Count` 统计，空行和注释都算在内。表中是单个文件的上限，超出时必须在成果文件里说明理由。`src/` 合计不得超过 3,500 行。

```text
plc-cli.cmd                    启动器
pyproject.toml                 dependencies = []
README.md
.gitignore
.agents/skills/br-plc-toolchain/SKILL.md
.agents/skills/br-plc-toolchain/references/cli-commands.md
.agents/skills/br-plc-toolchain/references/safety.md
docs/architecture.md
docs/plans/plan.md             本文件
docs/plans/stage-NN-*.md       阶段成果文件
docs/archive/                  旧文档归档（只读，不再修改）
src/br_plc_toolchain/
  __init__.py                  __version__ = "1.0.0a1"                         ≤ 10
  __main__.py                  入口，也处理内部子命令 __daemon__                ≤ 30
  errors.py                    PlcError、错误码与退出码映射                     ≤ 60
  cli.py                       命令表、参数解析、输出渲染、handler 分派          ≤ 500
  project.py                   工程、配置、目标解析，br-auto-dev.json           ≤ 220
  toolchain.py                 AS 和 PVI 安装发现                               ≤ 160
  policy.py                    安全规则                                         ≤ 100
  build.py                     BR.AS.Build.exe、构建锁、511 补救                ≤ 220
  pvitransfer.py               PIL 生成与执行、日志解析、目标探测               ≤ 180
  transfer.py                  RUC 信息、下载检查与执行                         ≤ 180
  sim.py                       ARsim 安装、启动、停止、状态                     ≤ 240
  logger.py                    Logger 读取与 .csvx 解析                         ≤ 180
  daemon.py                    命名管道服务端和客户端                           ≤ 300
  pvi/__init__.py                                                               ≤ 5
  pvi/dll.py                   ctypes 绑定与常量                                ≤ 150
  pvi/types.py                 类型串解析、编解码、结构体展开                   ≤ 200
  pvi/host.py                  PVI 线程：连接、信息、列表、读写、重启、订阅     ≤ 450
  ext/__init__.py              扩展自动加载                                     ≤ 30
  ext/cotrace.py               CoTrace 扩展                                     ≤ 280
  ext/cotrace_agent/           PLC 侧 CoTraceAgent 模板（阶段 1 从 docs/archive/examples 迁来）
tests/
  test_*.py                    只测纯逻辑，不需要 AS 或 PVI
  fixtures/                    日志、csvx、ProjectInformation.xml、小型假工程等样本
  e2e_local.py                 本机端到端脚本（需要 AS、PVI、ARsim），unittest 不会自动发现它
```

### 4.2 进程模型

**CLI 进程**依次做四件事：解析参数，解析工程和目标，做策略检查，执行 handler。
- `build`、`sim`、`transfer`、`logger`、`cotrace parse`：在 CLI 进程内直接调用外部 exe。
- `plc`、`var`、`cotrace status|run`：通过 daemon 客户端发送请求。

**daemon 进程**每个 PVI 家族一个：pvi4 加载 `PviCom64.dll`，pvi6 加载 `Pvi6Com64.dll`。同一个进程只能加载其中一个。内部结构：
- 一个 PVI 线程，独占 PVI 句柄，执行所有 PVI 调用并泵事件；
- 主线程负责接受管道连接，每个连接起一个线程。连接线程把请求放进 PVI 线程的命令队列，然后等待结果；
- 对于 watch 请求，PVI 线程把数据事件放进该订阅自己的队列，连接线程再把队列内容流式发回客户端。

**调试开关：** 环境变量 `BR_PLC_NO_DAEMON=1` 时，在线命令在 CLI 进程内临时起一个 PVI 线程执行。阶段 8 先用这个模式开发，阶段 9 再接入 daemon。

**状态目录：** `%LOCALAPPDATA%\br-plc\`，用来放 daemon 状态和日志、ARsim 实例记录、构建锁、PIL 临时文件、logger 输出。新代码不再使用仓库内的 `var/`。

### 4.3 命令表

**全局选项**可以写在命令行任意位置：

| 选项 | 含义 |
|---|---|
| `-p, --project PATH` | 工程目录或 `.apj` 文件。默认从当前目录向上查找 |
| `--config NAME` | AS 配置名，解析顺序见 4.5 |
| `-t, --target NAME` | `br-auto-dev.json` 里的目标名 |
| `--ip ADDR` | 临时目标，会覆盖 `-t`。角色规则见 4.6 |
| `--pvi {4,6}` | 没有工程时指定 PVI 家族。默认优先用已安装的 PVI6 |
| `--json` | 输出 JSON，格式见 4.4 |
| `--timeout SECONDS` | 覆盖本条命令的默认超时 |
| `-h, --help` | 帮助 |
| `--version` | 打印版本、Python 路径和发现到的工具链。它取代了旧的 `doctor` |

**命令**（需要工程的命令，找不到工程时报 `PROJECT_NOT_FOUND`）：

| 命令 | 行为 | 默认超时 |
|---|---|---|
| `build [--rebuild] [--ruc] [--sim]` | 先取全局构建锁，然后运行 `BR.AS.Build.exe "<apj>" -c <config>`，按需追加 `-buildMode Rebuild`、`-buildRUCPackage`、`-simulation`。解析诊断信息，AS6 遇到 511 时自动补救。输出：`config`、`cpu`、`errors`、`warnings`、`security_risks`、`diagnostics`（最多 50 行）、`log`、`ruc`（仅 `--ruc` 时）、`duration_s` | 900 |
| `sim start [--foreground]` | 目标必须是 arsim 角色。用当前配置的 RUC 包安装 ARsim，然后启动它，并等待 `<ip>:11169` 可以连接。`--foreground` 会阻塞到 Ctrl+C，然后停止 ARsim。详见 6 阶段 7 和附录 E | 180 |
| `sim stop` | 停止由 plc-cli 启动、IP 为目标 IP 的那个 ARsim。只停自己启动的实例 | 30 |
| `sim status` | 列出 plc-cli 记录的全部 ARsim 实例，给出 `alive` 和 `listening`，并顺手清理已失效的记录 | 10 |
| `transfer [--execute] [--package ZIP]` | 读 RUC 包信息，用 PIL 探测目标，按 4.6 检查。不加 `--execute` 只输出检查结果；加了才真正下载，下载后再探测一次，并通知 daemon 让该目标的连接失效 | 300 |
| `plc info` | 输出：`ip`、`role`、`pvi`、`cpu_type`、`ar_version`、`run_state`（RUN/SERV/DIAG/BOOT/UNKNOWN）、`status`（原始值）、`tasks`、`cpu_info`（原始字典） | 30 |
| `plc restart warm\|cold [--execute]` | 按 4.6 检查。加 `--execute` 时，写 CPU 状态 `ST=WarmStart` 或 `ST=ColdStart`，然后等待恢复到 RUN、SERV 或 DIAG。PVI 写失败时退回用 PIL 执行 `WarmStart`/`ColdStart`。输出：`before`、`after`、`elapsed_s` | 120 |
| `var list [TASK] [--filter GLOB]` | 不带 TASK 时列全局变量，带 TASK 时列该任务的变量。只输出名字。`--filter` 是区分大小写的 fnmatch 匹配 | 30 |
| `var read VAR... [--watch] [--interval MS] [--duration S] [--count N]` | 不带 `--watch` 时同步读一次，结构体自动展开成叶子成员。带 `--watch` 时进入订阅，语义见 4.8。`--interval` 默认 100，最小 1 | 30（watch 不受这个超时限制） |
| `var write VAR=VALUE... [--execute]` | 先对所有变量做预检：类型、可写性、策略。任何一项不通过就一个都不写。加 `--execute` 时逐个写入并回读，输出每个变量的 `before`、`written`、`readback`、`verified` | 30 |
| `logger read [--module NAME]... [--level info\|warning\|error] [--count N]` | 默认读取 `$arlogsys` 和 `$arlogusr`，用一次 PVITransfer 读完，合并后按时间倒序排列，按级别过滤，最多返回 N 条（默认 50）。名字里含 `safe` 的模块一律拒绝 | 120 |
| `daemon status` | 列出正在运行的 daemon：家族、PID、启动时间、空闲秒数、已连接目标、活动订阅数 | 10 |
| `daemon stop [--pvi {4,6}]` | 停止全部 daemon，或者只停指定家族的那个 | 15 |
| `cotrace status\|run\|parse ...` | 扩展命令，见阶段 12 | — |

**`--execute` 的统一语义：** `var write`、`plc restart`、`transfer`、`cotrace run` 这四条命令，不加 `--execute` 时就是预演——会做全部检查和探测，输出 `"executed": false` 以及"将要做什么"。检查通过时退出码为 0，被拒绝时为 3。只有加了 `--execute` 才真正执行。

### 4.4 输出格式与退出码

**JSON 模式（`--json`）**，stdout 只输出一个 JSON 对象：

```json
{"ok": true, "command": "var read", "data": {...}, "warnings": ["..."]}
{"ok": false, "command": "var read", "error": {"code": "PVI_UNREACHABLE", "message": "...", "hint": "..."}, "data": {...}}
```

- `warnings` 没有内容时省略。
- 失败时可以带 `data`，比如部分变量读成功的情况。
- **watch 例外**：输出多行 JSON。每个样本一行 `{"t": 0.123, "var": "x", "value": 1}`，出现错误时一行 `{"t": ..., "var": "x", "error": {...}}`，最后一行是上面格式的结束信封，`data` 里放统计信息。

**文本模式（默认）：**
- 成功时，人类可读的内容写到 stdout；失败时写到 stderr，格式为 `error[CODE]: message`，有提示时再加一行 `hint: ...`。
- 通用渲染：字典渲染成"缩进的 key: value"，列表每项一行。以下几条命令有专门格式：
  - `var read`：`name = value  (type)`
  - watch：`  12.345  name = value`
  - `logger read`：`time  severity  module  id  text`
  - `build`：先一行汇总，然后是诊断信息
- stdout 和 stderr 一律重设为 UTF-8。

**退出码：**

| 退出码 | 含义 | 典型错误码 |
|---|---|---|
| 0 | 成功，包括预演检查通过 | — |
| 1 | 运行时错误 | `BUILD_FAILED`、`PVITRANSFER_FAILED`、`PVI_ERROR`、`VAR_NOT_FOUND`、`READ_FAILED`、`NOT_IMPLEMENTED` |
| 2 | 用法、配置或环境错误 | `USAGE`、`PROJECT_NOT_FOUND`、`CONFIG_REQUIRED`、`TARGET_UNKNOWN`、`TOOLCHAIN_NOT_FOUND`、`RUC_NOT_FOUND`、`VALUE_INVALID`、`STRUCT_WRITE_UNSUPPORTED` |
| 3 | 被安全策略拒绝 | `POLICY_DENIED` |
| 4 | 资源占用或冲突 | `BUILD_BUSY`、`SIM_IP_OCCUPIED` |
| 5 | 超时或目标不可达 | `PVI_UNREACHABLE`、`PVI_TIMEOUT`、`PVITRANSFER_TIMEOUT`、`SIM_START_TIMEOUT` |
| 6 | daemon 启动或通信失败 | `DAEMON_FAILED` |

错误码和退出码的映射集中写在 `errors.py` 里。新增错误码时，必须同时更新这张表。

### 4.5 工程、配置与 `br-auto-dev.json`

**工程定位：**
- 给了 `-p` 时：如果是 `.apj` 文件就直接用；如果是目录，就在该目录里找 `.apj`。
- 没给 `-p` 时：从当前目录开始逐级向上，找到第一个含 `.apj` 的目录。
- 同一个目录里有多个 `.apj` 时，报 `USAGE` 并要求用 `-p` 指定。

**AS 家族判断：** 读 `.apj` 首行的 `<?AutomationStudio Version="X..." WorkingVersion="Y..."?>`。优先取 `WorkingVersion` 的主版本号，没有就取 `Version` 的。4 对应 AS4，6 对应 AS6。

**配置名，按以下顺序取第一个有的：**
1. 命令行的 `--config`；
2. `br-auto-dev.json` 的 `config`；
3. 工程目录下 `LastUser.set` 里 `<ConfigurationManager ActiveConfigurationName="..."/>`；
4. `Physical/Physical.pkg` 里只有一个 `<Object Type="Configuration">` 时，就用它；
5. 以上都没有，报 `CONFIG_REQUIRED`，并在提示里列出全部配置。

**CPU 目录：** `Physical/<config>/` 下含有 `Cpu.pkg` 的那个子目录名，比如 `PC`、`5APC3100_KBU2_000`。

**RUC 包路径：** `<工程>/Binaries/<config>/<cpu>/RUCPackage/RUCPackage.zip`，`Transfer.pil` 和它放在同一个目录。

**`br-auto-dev.json`** 放在 `.apj` 所在目录，可以没有。新的 schema：

```json
{
  "config": "Config1",
  "target": "arsim",
  "targets": {
    "arsim": {"ip": "127.0.0.2", "role": "arsim"},
    "bench": {"ip": "192.168.0.10", "role": "test", "allow_write": true, "allow_download": true,
              "write_blacklist": ["Safety*"], "write_whitelist": []}
  },
  "write_blacklist": [],
  "write_whitelist": []
}
```

**兼容旧文件：**

| 旧字段 | 新的处理方式 |
|---|---|
| `role: "dedicated_test_plc"` | 当作 `test` |
| `allow_auto_download: true` | 当作 `allow_download: true` |
| `pvi.write_policy` 为 `whitelist` 或 `blacklist` | 对 test 角色视为 `allow_write: true`，同时读 `pvi.write_whitelist`、`pvi.write_blacklist` |
| `pvi.write_policy` 为 `allow_all` | 只在 arsim 角色上有意义，等同于默认行为 |
| `targets.<name>.pvi.*` | 覆盖顶层 `pvi.*` |
| `project_path`、`toolchain`、`logger`、`opcua` 及其余字段 | 忽略 |

**目标解析，按以下顺序：**
1. 给了 `--ip`：生成临时目标，规则见 4.6。
2. 给了 `-t`：从 `targets` 里取，取不到报 `TARGET_UNKNOWN`。
3. 配置文件里有 `target` 字段：用它。
4. 都没有：用内置的 `arsim` 目标。IP 的取法是：AS4 读 `Physical/<config>/Hardware.hw` 里的 `SimulationIPAddress`，AS6 或没设置时用 127.0.0.1。

### 4.6 安全规则（最小版）

**角色**只有 `arsim`、`test`、`production` 三种，配置里出现其他值一律当作 `unknown`。用 `--ip` 生成的临时目标：回环地址（127.0.0.0/8）当作 `arsim`，其他地址当作 `unknown`。

| 操作 | arsim | test | production | unknown |
|---|---|---|---|---|
| 读：`plc info`、`var list`、`var read`、`logger read` | 允许 | 允许 | 允许 | 允许 |
| 写变量 `var write`（以及 `cotrace run`） | 允许 | 目标配了 `allow_write: true` 才允许 | 拒绝 | 拒绝 |
| 重启 `plc restart` | 允许 | 目标配了 `allow_write: true` 才允许 | 拒绝 | 拒绝 |
| 下载 `transfer` | 只接受仿真包 | 目标配了 `allow_download: true`，且只接受实机包 | 拒绝 | 拒绝 |
| `sim start` / `sim stop` | 允许 | 拒绝 | 拒绝 | 拒绝 |

**变量写入的附加规则，依次检查：**
1. **内置禁写名单（不可配置）。** 对小写后的全名（`task:var.member` 或 `var.member`）做 fnmatch 匹配，命中以下任一模式就拒绝：`*safety*`、`*safeio*`、`*physicalio*`、`*iomap*`、`iomodule:*`。
2. **黑名单。** 合并顶层和目标里的 `write_blacklist`，命中就拒绝。
3. **白名单。** 合并后的 `write_whitelist` 不为空时，只允许命中的变量。
4. **匹配方式。** 不区分大小写的 fnmatch。另外，条目本身是变量的前缀、后面紧跟 `.` 或 `[` 时也算命中。

**下载的兼容性检查：** 比较 RUC 包的 `ProjectInformation.xml` 和 PIL 探测结果。
- **仿真包的判定：** `CPUType == "AR000"`，或者 `RuntimeType` 里含 `sim`（不区分大小写）。
- **CPU 比较：** 包的 `OrderNumber` 或 `CompatibleCpuCode`，与探测得到的 `CPUType` 比较。
- **AR 版本比较：** 包的 `ARVersion` 与探测得到的 `SSWVersion` 比较。
- **不一致时：** arsim 目标给警告，test 目标直接拒绝。
- **包与角色不匹配：** 仿真包对应非 arsim 目标，或实机包对应 arsim 目标，一律拒绝。

**`sim start` 的检查：** 目标 IP 必须在 127.0.0.0/8 内。AS4 还要求 `Hardware.hw` 里的 `SimulationIPAddress`（默认 127.0.0.1）等于目标 IP，并且 RUC 包比 `Hardware.hw` 新。

**`logger read`：** 模块名里含 `safe`（不区分大小写）的一律拒绝。

### 4.7 变量名语法与取值

**变量名：**
- 全局变量写成 `name`，任务变量写成 `Task:name`；
- 成员和下标直接拼在后面，比如 `gScaleTest.Parameters.InMin`、`Main:arr[3]`；
- 不支持旧版的 `::`、`AsGlobalPV:` 等写法。

**写入值：** `VAR=VALUE` 以第一个 `=` 为分隔。`VALUE` 先按 JSON 解析（`true`、`1`、`2.5`、`"text"`、`[1,2]` 都可以），解析失败就当作原始字符串，然后按变量类型转换：

| 类型 | 接受的输入 |
|---|---|
| boolean | `true`/`false`/`1`/`0`，以及大小写不同的 `"TRUE"`/`"FALSE"` 字符串 |
| 整数类 | 整数，或者没有小数部分的数字字符串。超出范围报 `VALUE_INVALID` |
| 浮点类 | 数字 |
| string / wstring | 转成字符串后编码。长度必须小于 `VL`（要留出结尾的 NUL） |
| 数组 | JSON 列表，长度必须等于元素个数 |
| struct | 报 `STRUCT_WRITE_UNSUPPORTED`，提示改为逐个写成员 |

**读取输出：** `data.values` 的结构是 `{全名: 值}`，结构体按叶子成员展开；`data.types` 的结构是 `{全名: VT}`；读失败的变量放进 `data.errors`，结构是 `{全名: {code, message}}`。只要有一个变量读失败，`ok` 就是 false，退出码为 1。

### 4.8 订阅（`var read --watch`）语义

1. 结构体展开成叶子成员后，每个叶子单独建一个刷新周期 `RF=interval` 的 PVI 对象，链接描述符为 `EV=ed`。叶子总数上限 256，超出时报 `USAGE`。
2. 先同步读一次所有叶子并输出（`t≈0`），然后输出每一次数据事件。`t` 是从订阅开始算起的秒数，保留 3 位小数，以 daemon 收到事件的时刻为准。
3. 结束条件，满足任意一个即结束：
   - 到达 `--duration`；
   - 收到的样本数达到 `--count`；
   - 用户按 Ctrl+C，此时客户端关闭连接，服务端发送失败后停止订阅；
   - 目标断开，此时先输出一行错误，再以退出码 5 结束。
4. 结束时，服务端解除该订阅的全部链接，并返回结束信封，`data` 里包含 `samples`、`duration_s`、`per_var_counts`。
5. 同一个 daemon 里可以同时有多个订阅，也可以和写入并发进行。
6. 精度大约在 10 ms 级，取决于 PVI 刷新周期和 Windows 调度。需要 1 ms 硬实时的场景用 CoTrace 扩展。

### 4.9 daemon 协议

**传输：** `multiprocessing.connection`，family 用 `AF_PIPE`。
- 地址：`\\.\pipe\br-plc-<sha1(用户名)前 8 位>-pvi<4|6>`；
- `authkey`：32 字节随机数；
- 消息用 `send_bytes`/`recv_bytes` 收发 UTF-8 JSON，不使用 pickle。

**状态文件：** `%LOCALAPPDATA%\br-plc\daemon-pvi<4|6>.json`，内容为 `{pid, address, authkey(hex), version, fingerprint, started}`。先写临时文件，再用 `os.replace` 替换，保证原子性。

**指纹：** 对 `__version__`，以及 `src/br_plc_toolchain/**/*.py` 每个文件的（相对路径、大小、mtime_ns）做 sha256，取前 16 个十六进制字符。客户端发现指纹不一致时，先发 `shutdown`；没有响应就结束该 PID，然后重新拉起。

**拉起 daemon：**
1. 先取启动锁：对 `%LOCALAPPDATA%\br-plc\daemon-pvi<N>.lock` 用 `msvcrt.locking` 加锁，最多等 15 s。
2. 用 `subprocess.Popen([sys.executable, "-m", "br_plc_toolchain", "__daemon__", "pvi6"], ...)` 启动，参数设置：
   - `stdin=DEVNULL`；
   - stdout 和 stderr 都追加写到 `daemon-pvi6.log`；
   - `close_fds=True`；
   - `cwd=仓库根目录`；
   - `env` 里设置 `PYTHONPATH=<仓库>\src`；
   - `creationflags` 为 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB`，如果报 `OSError`，就去掉 BREAKAWAY 再试一次。
3. 等到状态文件里出现新 PID，并且 `ping` 成功，最多等 15 s。

**请求格式：** `{"op": "...", "target": {"ip": "...", "port": 11169} | null, "args": {...}}`。

**op 列表：** `ping`、`status`、`info`、`list`、`read`、`write`、`restart`、`watch`、`invalidate`、`shutdown`。

**响应格式：** 成功为 `{"ok": true, "data": ...}`，失败为 `{"ok": false, "error": {code, message, hint?}}`。`watch` 在最终响应之前会先发若干条 `{"event": "sample"|"error", ...}`。

**超时：**
- 客户端按命令的超时等待响应。
- daemon 内单个 PVI 调用超过 60 s 时，返回 `PVI_TIMEOUT`，把自己标记为损坏，回复完成后退出。下一次请求时客户端会重新拉起 daemon。

**空闲退出：** 没有任何活动连接、并且空闲时间超过 `BR_PLC_DAEMON_IDLE`（默认 900 s）时退出。退出时先在 PVI 线程里解除全部链接并调用 `PviXDeinitialize`，再删除状态文件，最后 `os._exit(0)`。

### 4.10 工具链发现

**AS 构建程序：**
- AS6：`C:\Program Files (x86)\BRAutomation\AS6\bin-*\BR.AS.Build.exe`。
- AS4：先查 `C:\Program Files*\BRAutomation4\AS4*\bin-*\BR.AS.Build.exe`，再查 `C:\BrAutomation\AS4*\bin-*\BR.AS.Build.exe`。
- 匹配到多个时，取版本目录号最大的那个，同一版本里优先 `bin-en`。

**PVI Bin 目录：** 先读注册表 `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Pvi6Man.exe`（PVI6）或 `...\PviMan.exe`（PVI4）的 `Path` 值；读不到时依次退回 `C:\Program Files (x86)\BRAutomation\PVI6\Bin`、`C:\Program Files*\BRAutomation4\PVI\V4.*\Bin`、`C:\BrAutomation\PVI\V4.*\Bin`。

**PVI 相关文件：**
- DLL：`<Bin>\Pvi6Com64.dll`（PVI6）或 `<Bin>\PviCom64.dll`（PVI4）；
- PVITransfer：`<Bin 的上一级>\PVI\Tools\PVITransfer\PVITransfer.exe`。

**环境变量覆盖：** 只有自动发现失败时才需要。`BR_PLC_AS4_BIN`、`BR_PLC_AS6_BIN` 指向 AS 的 bin 目录；`BR_PLC_PVI4_BIN`、`BR_PLC_PVI6_BIN` 指向 PVI 的 Bin 目录。不再使用 `config/toolchains.json`。

**本机实测路径（2026-12-15）：**

| 项目 | 路径 |
|---|---|
| AS6 构建程序 | `C:\Program Files (x86)\BRAutomation\AS6\bin-en\BR.AS.Build.exe` |
| AS4 构建程序 | `C:\Program Files\BRAutomation4\AS412\bin-en\BR.AS.Build.exe` |
| PVI6 | Bin 为 `C:\Program Files (x86)\BRAutomation\PVI6\Bin`，DLL 为 `Pvi6Com64.dll`（6.7.0.1） |
| PVI4 | Bin 为 `C:\Program Files\BRAutomation4\PVI\V4.12\Bin`，DLL 为 `PviCom64.dll` |
| PVITransfer（PVI6） | `C:\Program Files (x86)\BRAutomation\PVI6\PVI\Tools\PVITransfer\PVITransfer.exe` |
| PVITransfer（PVI4） | `C:\Program Files\BRAutomation4\PVI\V4.12\PVI\Tools\PVITransfer\PVITransfer.exe` |
| Python | 3.12 64 位，路径为 `.venv\Scripts\python.exe`。新代码不依赖 venv 里的任何包 |

---

## 5. 进度表

| 阶段 | 名称 | 状态 | 成果文件 |
|---|---|---|---|
| 0 | 基线与准备 | 完成 | `stage-00-baseline.md` |
| 1 | 清理 | 完成 | `stage-01-prune.md` |
| 2 | CLI 骨架 | 完成 | `stage-02-cli-skeleton.md` |
| 3 | 工程与工具链 | 完成 | `stage-03-project-toolchain.md` |
| 4 | 安全策略 | 完成 | `stage-04-policy.md` |
| 5 | build | 完成 | `stage-05-build.md` |
| 6 | PVITransfer 执行器 | 完成 | `stage-06-pvitransfer.md` |
| 7 | sim | 完成 | `stage-07-sim.md` |
| 8 | PVI 层（进程内） | 完成 | `stage-08-pvi.md` |
| 9 | daemon | 完成 | `stage-09-daemon.md` |
| 10 | transfer | 完成 | `stage-10-transfer.md` |
| 11 | logger | 完成 | `stage-11-logger.md` |
| 12 | cotrace 扩展 | 完成 | `stage-12-cotrace.md` |
| 13 | AS4 全流程 | 完成 | `stage-13-as4.md` |
| 14 | 文档 | 未开始 | `stage-14-docs.md` |
| 15 | 总验收 | 未开始 | `stage-15-acceptance.md` |

状态只能填：未开始、进行中、完成、阻塞。

---

## 6. 阶段详细

下文中的命令都在仓库根目录 `C:\Users\CNWECUI2\codex_ws\br_device_autodev` 下用 PowerShell 执行。`plc-cli` 指的是 `.\plc-cli.cmd`。

### 阶段 0：基线与准备

**目标：** 冻结旧实现，作为回退点和参考，并把计划阶段已经完成的文档归档一起提交。

**任务：**
1. 确认 `git status --short` 只包含以下几类内容，有其他内容就停下来问用户：
   - `.gitignore` 有修改（暂存或未暂存都可以）：已加入 `_AS/` 和 `reference/`；
   - 一批 `R  docs/... -> docs/archive/...`：计划阶段已用 `git mv` 完成的归档，已暂存；
   - `?? docs/archive/arsim-download-reliability-change-plan.md` 和 `?? docs/archive/arsim-download-return-investigation-20261118.md`：原来未跟踪的文档，同样已归档；
   - `?? docs/plans/`：本计划；
   - `?? .mcode/`；
   - `?? bug_report/`。
2. 按用户决定删除 `bug_report/` 整个目录。它不在 git 里，删了无法恢复，这是用户已确认的操作。`.mcode/` 不要碰。
3. 如果旧 daemon 还在运行，用旧 CLI 停掉它：`.\plc-cli.cmd daemon stop --json`（这是旧版命令，在阶段 1 之前还能用）。
4. 记录环境信息，写进成果文件：
   - Python 版本，即 `.\.venv\Scripts\python.exe -V`；
   - 4.10 表中每个路径是否存在，用 `Test-Path` 检查；
   - 当前在运行的 `ar000loader`、`PviMan`、`Pvi6Man` 进程（名称、PID、路径），用 `Get-Process ar000loader,PviMan,Pvi6Man -ErrorAction SilentlyContinue | Select Name,Id,Path`。这些是后续阶段不能碰的进程。
5. 提交 `.gitignore` 和整个 `docs/`（包括归档和 `docs/plans/`），提交信息为 `refactor(lean): stage 00 baseline`。在这个提交上打 tag：`git tag pre-lean`。这个提交只动了文档和忽略规则，所以 tag 指向的程序仍然是完整的旧实现。

**验收：**
- `git tag --list pre-lean` 有输出；
- `git show pre-lean --stat` 里包含 `docs/plans/plan.md` 和 `docs/archive/` 下的文件；
- `docs/` 下只有 `archive/` 和 `plans/` 两个目录；
- `git status --short` 只剩 `?? .mcode/`；
- `Test-Path bug_report` 结果为 False。

### 阶段 1：清理

**目标：** 删掉旧实现，只留下骨架。旧文档在计划阶段已经归档，这一步不再处理。

**任务：**
1. 删除：
   ```powershell
   git rm -r -q tools scripts config src tests requirements.txt
   git rm -q .agents/skills/br-plc-toolchain/references/pvi-sdk-recipes.md
   ```
2. 迁移 CoTrace 资产。它不是文档，是扩展要部署到 PLC 上的资源，所以从归档里取出来，放到扩展旁边：
   ```powershell
   git mv docs/archive/examples/cotrace_agent src/br_plc_toolchain/ext/cotrace_agent
   ```
   `git mv` 前需要先建好目标父目录。
3. `pyproject.toml`：
   - 版本改为 `1.0.0a1`；
   - `dependencies = []`；
   - 保留 `[project.scripts] plc-cli = "br_plc_toolchain.cli:main"`；
   - 删除 `[tool.pytest.ini_options]`。
4. `.gitignore`：删除已经不存在的条目（`tools/.generated/`、`tools/*.log`、`PrintDemo/...`、`config/local/*`、`!config/local/.gitkeep`、`.br-auto-dev/`），保留 `var/`、`Temp/`、Python 相关条目、`_AS/`、`reference/`。
5. 把 `README.md` 和 `.agents/skills/br-plc-toolchain/SKILL.md` 暂时换成占位文本，写一句"重构进行中，见 docs/plans/plan.md"。删除 `references/cli-commands.md` 和 `references/safety-and-policy.md`，阶段 14 会重写。
6. `plc-cli.cmd` 先保持原样，阶段 2 再改。

**验收：**
- 执行下面的命令，输出只能是附录 I.1 中列出的文件：
  ```powershell
  git ls-files | Where-Object { $_ -notlike 'docs/archive/*' }
  ```
- 下面的搜索结果为空：
  ```powershell
  rg -l "pvipy|import pvi|from pvi|mcp|asyncua|opcua" --glob "!docs/archive/**" --glob "!docs/plans/**"
  ```

### 阶段 2：CLI 骨架

**目标：** 命令表完整，全部 handler 先用桩实现，输出格式和退出码定型。

**任务：**
1. 新建 `__init__.py`、`__main__.py`、`errors.py`、`cli.py`。
2. 用 argparse 实现 4.3 的全部命令和选项。全局选项要能出现在任意位置，做法是：每个子解析器都挂同一个父解析器，父解析器的选项设 `default=argparse.SUPPRESS`。
3. 每个 handler 先抛 `PlcError("NOT_IMPLEMENTED", ...)`。
4. 实现 4.4 的信封格式、文本渲染、错误码到退出码的映射，以及 `--version`（此阶段的工具链部分先输出空值）。
5. 扩展加载：`ext/__init__.py` 用 `pkgutil.iter_modules` 加载 `ext` 下的全部模块，调用每个模块的 `register(subparsers, common_parents)`。本阶段只放一个空的 `ext/__init__.py`，阶段 12 再加 `cotrace.py`。
6. 重写 `plc-cli.cmd`：
   - 选 Python 的顺序：`%BR_PLC_PYTHON%`，然后 `.venv\Scripts\python.exe`（存在时），然后 `py -3`，最后 `python`；
   - 设置 `PYTHONPATH=<仓库>\src`；
   - 执行 `-m br_plc_toolchain %*`，并原样返回退出码。
7. 新建 `tests/test_cli.py`，覆盖：参数解析、全局选项出现在不同位置、错误码与退出码的映射、JSON 信封、`VAR=VALUE` 的切分。

**验收：**
- `plc-cli --help` 和 `plc-cli var read --help` 正常输出；
- `plc-cli var read x --json` 输出 `{"ok": false, ... "code": "NOT_IMPLEMENTED"}`，退出码为 1（用 `$LASTEXITCODE` 看）；
- `plc-cli bogus` 的退出码为 2；
- `plc-cli --json var read x` 和 `plc-cli var read x --json` 的输出一致；
- 设置 `$env:BR_PLC_PYTHON="py"` 后执行 `plc-cli --version` 也能运行，说明不依赖 venv；
- `python -m unittest discover -s tests` 全部通过。

### 阶段 3：工程与工具链

**目标：** 实现 4.5 和 4.10。

**任务：**
1. `project.py`，实现以下内容：
   - 查找工程；
   - 判断 AS 家族；
   - 列出配置（`Physical.pkg`）；
   - 读当前配置（`LastUser.set`）；
   - 找 CPU 目录；
   - 读 AS4 的 `SimulationIPAddress`；
   - 读 `br-auto-dev.json` 并兼容旧字段；
   - 解析目标；
   - 生成 RUC 包路径。
2. `toolchain.py`：发现 AS 和 PVI 的安装，支持环境变量覆盖。返回一个 dataclass：`family`、`build_exe`、`pvi_bin`、`pvi_dll`、`pvitransfer_exe`，找不到的字段为 None。
3. `--version` 输出两个家族的发现结果。
4. 新建测试配置。`_AS` 已被 git 忽略，这两个文件不会进仓库：
   - `_AS/as6/br-auto-dev.json`：
     ```json
     {"target": "arsim", "targets": {"arsim": {"ip": "127.0.0.2", "role": "arsim"}}}
     ```
   - `_AS/as4/br-auto-dev.json`：
     ```json
     {"config": "cp1586", "target": "arsim", "targets": {"arsim": {"ip": "127.0.0.3", "role": "arsim"}}}
     ```
5. 新建测试：
   - `tests/test_project.py`：在临时目录里搭建假工程（`.apj` 首行、`Physical.pkg`、`LastUser.set`、`Hardware.hw`），覆盖 4.5 全部解析顺序和旧字段兼容；
   - `tests/test_toolchain.py`：覆盖环境变量覆盖、找不到时返回 None。

**验收：**
- `plc-cli --version --json` 能看到 AS4 和 AS6 的全部路径，且都不为 null；
- 用一段 Python 调用 `project.py` 的 API，打印两个测试工程的解析结果。脚本里先 `import sys; sys.path.insert(0, 'src')`。预期结果：
  - `as6`：family 为 AS6，configs 为 `[Config1]`，当前配置 `Config1`，CPU 目录 `PC`，目标 `arsim@127.0.0.2`；
  - `as4`：family 为 AS4，configs 为 `[Config1, Config2, cp1586, PC3100]`，配置 `cp1586`（来自 json），CPU 目录 `5APC3100_KBU2_000`，目标 `arsim@127.0.0.3`；
- 单测全部通过。

### 阶段 4：安全策略

**目标：** 实现 4.6，做成纯函数，不访问网络。

**任务：**
1. `policy.py` 提供以下函数，被拒绝时抛 `PlcError("POLICY_DENIED")`：
   - `check_write(target, full_name)`
   - `check_restart(target)`
   - `check_download(target, package_info, probe)`，返回 warnings 列表
   - `check_sim(target, project, config)`
   - `check_logger_module(name)`
2. 在 cli 的 handler 里接入。`--execute` 的预演语义在 handler 里实现：没有 `--execute` 时，返回检查结果和 `executed: false`。
3. 新建 `tests/test_policy.py`，用表格驱动的方式覆盖 4.6 每一行和每条附加规则，包括内置禁写名单不可被白名单放行、`--ip 192.0.2.10` 被判为 unknown 等。

**验收：**
- 单测全部通过；
- `plc-cli var write x=1 --ip 192.0.2.10 --json` 的退出码为 3、错误码为 `POLICY_DENIED`，并且命令立即返回、没有任何网络访问（它在 daemon 之前就被拒绝了）。

### 阶段 5：build

**目标：** 实现 `build` 命令，参考附录 C。

**任务：**
1. `build.py` 的执行流程：
   1. 取构建锁：对 `%LOCALAPPDATA%\br-plc\build.lock` 用 `msvcrt.locking`，在超时之内反复尝试；超时报 `BUILD_BUSY`。
   2. 运行 `BR.AS.Build.exe`。用后台线程读取输出，到超时就结束进程树。
   3. 解码输出、解析汇总行和诊断信息。
   4. 满足条件时执行 511 补救。
   5. 完整日志写到 `<工程>/Temp/plc-cli/build-<config>.log`。
   6. `--ruc` 时检查 RUC 包是否存在。
2. 新建 `tests/test_build.py`，从附录 C 的样本生成 fixture，覆盖：汇总行解析、退出码判定、511 条件判断、从 `Build.log` 提取 RUCPackageCreator 调用、PC_any 的 HardwareID 解析（用假的 hwx 文件）。

**验收：**
- `plc-cli build -p _AS\as6 --sim --ruc --json`：
  - `ok` 为 true；
  - `data.ruc` 指向的文件存在；
  - 如果发生了 511 补救，`warnings` 里要提到。预期会发生，旧版在同一个工程上就触发过。
- `plc-cli build -p _AS\as4 --sim --ruc --json`：`ok` 为 true，配置为 `cp1586`，RUC 包存在。这个工程可能要构建几分钟。
- 解压上面两个 RUC 包里的 `ProjectInformation.xml`，作为 `tests/fixtures/ProjectInformation-as4.xml` 和 `-as6.xml`，留给阶段 10 用。
- 单测全部通过。

### 阶段 6：PVITransfer 执行器

**目标：** 一个能可靠运行 PIL 的执行器，外加目标探测，参考附录 B。

**任务：**
1. `pvitransfer.py`：
   - `run(pil_lines, *, cwd=None, extra_args="", timeout)`：
     - PIL 文件用 `mbcs` 编码、CRLF 换行，写到 `%LOCALAPPDATA%\br-plc\pil\<uuid>\job.pil`；
     - 运行方式和完成判定见附录 B.2；
     - 返回值：`exit_code`、`lines`、`log_path`、`completion`（success/failure/timeout）。
   - `command_value(lines, command)`：从日志里取某条命令的值，比如 CPUType。
   - `probe(ip, port=11169, pvi_family)`：返回 `cpu_type`、`ar_version`、`plc_status`、`log`。
2. 新建 `tests/test_pvitransfer.py`：
   - 用附录 B.3 的探测日志样本测 `command_value`；
   - 用一个假的 PVITransfer 测执行器的完成判定，包括正常退出、日志写了成功但进程不退出（必须在宽限期后被结束）、日志写了失败、超时，共 4 种情况。假程序就是一个 Python 脚本：先写日志，然后 sleep，模拟进程不退出。

**验收：**
- 单测全部通过；
- 对一个空闲 IP 探测，`probe("127.0.0.2")` 应在 `WT+10` 秒之内返回失败（此时还没有 ARsim），而且不会留下 PVITransfer 进程。用 `Get-Process PVITransfer -ErrorAction SilentlyContinue` 确认。

### 阶段 7：sim

**目标：** 实现 `sim start/stop/status`，参考附录 E。

**任务：**
1. `sim.py`，按以下流程实现：
   1. **检查。** 调用 `policy.check_sim`。RUC 包必须存在且是仿真包；不存在时报 `RUC_NOT_FOUND`，提示 `plc-cli build --sim --ruc`。
   2. **占用处理。** 如果 `<ip>:11169` 能连上：
      - 记录显示是自己启动的实例（PID 还活着，且可执行文件路径和记录一致）：先停掉它，再继续；
      - 否则报 `SIM_IP_OCCUPIED`，退出码 4。
   3. **安装。** 安装目录是 `<工程>/Temp/Simulation/plc-cli/<ip>/`。目录已存在时，只有里面有 `plc-cli-sim.json` 标记文件才允许删除重建，否则报错。然后用 PIL 安装（附录 B.1 的 ARsim 安装模板），并确认生成了 `runtime\ar000loader.exe`。
   4. **启动。** 按附录 E 启动 loader，进程标志里要带 BREAKAWAY；退回到不带 BREAKAWAY 时，在 warnings 里说明"ARsim 跟随当前 shell"。
   5. **就绪。** 等待 `<ip>:11169` 能连上。超时就停掉 loader，报 `SIM_START_TIMEOUT`，并附上 `AR000log.txt` 的最后 20 行（如果存在）。
   6. **记录。** 写 `%LOCALAPPDATA%\br-plc\sim\<ip>.json` 和安装目录下的 `plc-cli-sim.json`，内容包括 ip、pid、exe、project、config、dir、started、family。
   7. **`--foreground`。** 阻塞，直到 Ctrl+C，然后执行 stop。
   8. **stop。** 读记录，核对 PID 和可执行文件路径，执行 `taskkill /PID <pid> /T /F`，等待端口关闭（最多 10 s），最后删除记录。没有记录时返回 `ok` 并说明没有可停止的实例。
   9. **status。** 列出全部记录，给出 `alive` 和 `listening`，清理 PID 已失效的记录。
2. 新建 `tests/test_sim.py`：用假的记录文件和假的 PID 覆盖记录校验逻辑，比如可执行文件路径不一致时拒绝停止。

**验收：**
1. 先记录当前全部 `ar000loader` 进程（PID 和路径），作为"不能碰"的清单。
2. `plc-cli sim start -p _AS\as6 --json`：`ok` 为 true，且 `Test-NetConnection 127.0.0.2 -Port 11169` 成功。
3. 用一段 Python 调用 `pvitransfer.probe('127.0.0.2')`，能拿到 `cpu_type` 和 `ar_version`，把结果记进成果文件。
4. 再执行一次 `plc-cli sim start -p _AS\as6 --json`：成功，而且是替换了自己的实例，PID 改变。
5. `plc-cli sim status --json`：显示一个实例，`alive` 为 true。
6. `plc-cli sim stop -p _AS\as6 --json`：端口关闭，记录删除。
7. 对比第 1 步的清单，原有的 `ar000loader` 进程全部还在，PID 不变。

### 阶段 8：PVI 层（先在进程内运行）

**目标：** 实现 `pvi/dll.py`、`pvi/types.py`、`pvi/host.py`，打通 `plc` 和 `var` 两组命令，并用 `BR_PLC_NO_DAEMON=1` 运行。参考附录 A。

**任务：**

**8.1 探测（必须先做）**

1. 先启动测试仿真：`plc-cli sim start -p _AS\as6`。
2. 写临时脚本 `var\pvi_probe.py`。`var/` 被 git 忽略，脚本不进仓库，只把结论写进成果文件。脚本只用 ctypes 和附录 A 的知识，依次做以下事情：
   - 初始化，等待 ARRANGE；
   - 依次创建 line、device、cpu，然后打印收到的每一个事件：`nType`、`ErrCode`、`LinkID`；
   - 读取 CPU 的 STATUS、CPU_INFO、VERSION、LIST_TASK、LIST_PVAR（全局变量）；
   - 为 `gScaleTest`、`gScaleTest.Input`、`gScaleTest.Enable`、`gScaleTest.CycleCount` 建变量对象，读 TYPE、TYPE_EXTERN、TYPE_INTERN 三种类型串，并读 DATA；
   - 建一个 `RF=100` 的 `gScaleTest.CycleCount` 对象，泵 2 秒事件，统计 DATA 事件的次数和间隔，确认是"按周期推送"还是"值变化才推送"；
   - 建好对象后立刻同步读 DATA，确认能否直接读到值，还是需要先泵一会事件。
3. 把所有标了【待探测】的条目逐条在成果文件里给出实测结论，并修改附录 A 的对应条目。

**8.2 `dll.py` 和 `types.py`**

1. 按附录 A 实现 ctypes 原型、常量、错误码文本。
2. 实现类型串解析、编码和解码、叶子展开。
3. 新建 `tests/test_types.py`，fixture 用 8.1 抓到的真实类型串。覆盖：每种 VT 的编码和解码往返、数组、字符串长度检查、展开结构体数组、超过 256 个叶子时报错。

**8.3 `host.py`，并接入 CLI**

1. `PviHost` 类：
   - `start()`：启动 PVI 线程；
   - `call(fn, timeout)`：跨线程调用，内部用 Future 实现；
   - `close()`。
   - 线程循环按附录 A.6 写。
2. 每个目标对应的 PVI 操作：`info`、`list`、`read`、`write`、`restart`、`watch`（这个用回调或队列实现）、`invalidate`。缓存任务对象和变量对象（含 TypeInfo）；CPU 断开后要能重连。
3. CLI 的 `plc` 和 `var` 两组 handler，在 `BR_PLC_NO_DAEMON=1` 下调用进程内的 `PviHost`。阶段 9 会把这一步替换成 daemon 客户端，所以 handler 只依赖一个小接口：`request(op, target, args)` 加上 `stream(...)`。
4. 新建 `tests/e2e_local.py`，先写 AS6 的 PVI 用例，就是下面验收里的第 2 到第 10 条。用法：`python tests/e2e_local.py as6`。

**验收（全部在 `$env:BR_PLC_NO_DAEMON="1"` 下执行，目标为 `-p _AS\as6`）：**
1. 先确认 ARsim 已经起来：`plc-cli sim start -p _AS\as6`。
2. `plc-cli plc info --json`：`run_state` 为 RUN，`tasks` 里有 `ScaleTest`，`cpu_type` 和 `ar_version` 都不为空。
3. `plc-cli var list --filter "g*" --json`：包含 `gScaleTest`。
4. `plc-cli var read gScaleTest --json`：`values` 里有 15 个叶子，其中 `gScaleTest.Parameters.InMax` 为 100.0，`gScaleTest.CycleCount` 大于 0。
5. `plc-cli var write gScaleTest.Enable=true gScaleTest.Input=50 --json`：没加 `--execute`，退出码为 0，`executed` 为 false，PLC 上的值不变。
6. `plc-cli var write gScaleTest.Enable=true gScaleTest.Input=50 --execute --json`：两个变量的 `verified` 都为 true。过 0.5 秒后，读 `gScaleTest.Active`、`gScaleTest.Output`，结果是 true 和 5.0。
7. `plc-cli var write gScaleTest.Input=150 --execute`，然后读 `gScaleTest.Output` 和 `gScaleTest.Clamped`，结果是 10.0 和 true。
8. `plc-cli var read gScaleTest.CycleCount --watch --interval 100 --duration 3 --json`：除最后一行外每行都是样本，样本数至少 10，值单调递增，最后一行是结束信封。
9. `plc-cli var write gScaleTest=1 --execute` 报 `STRUCT_WRITE_UNSUPPORTED`；`plc-cli var read NoSuchVar --json` 的退出码为 1，`errors` 里有这个变量。
10. `plc-cli plc restart warm --execute --json`：成功，之后 `run_state` 为 RUN，`gScaleTest.CycleCount` 比重启前小。
11. 结束时执行 `plc-cli sim stop -p _AS\as6`。

### 阶段 9：daemon

**目标：** 在线命令改走 daemon，按 4.9 实现。

**任务：**
1. `daemon.py` 的服务端：
   - Listener、接受循环、每个连接一个线程；
   - `PviHost`；
   - 空闲看门狗；
   - 状态文件；
   - 损坏后自动退出。
2. `daemon.py` 的客户端：
   - 发现、拉起、指纹比对、重试一次；
   - 请求和响应；
   - 流式接收，Ctrl+C 时关闭连接。
3. CLI 的在线 handler 默认走 daemon，`BR_PLC_NO_DAEMON=1` 时仍走进程内。
4. 实现 `daemon status` 和 `daemon stop`。
5. 新建 `tests/test_daemon.py`：用一个假的 host（不加载 PVI DLL）启动真实的命名管道服务端，覆盖以下几点：
   - 请求和响应；
   - 认证失败被拒绝；
   - 流式输出，以及客户端中途断开后服务端能停止；
   - 指纹不一致时的处理；
   - 空闲退出，测试里把空闲时间设成 2 s。

   为了能做这个测试，服务端要能注入 host 工厂。

**验收（不设 `BR_PLC_NO_DAEMON`）：**
1. 重跑阶段 8 验收的第 2 到第 10 条，全部通过：`python tests/e2e_local.py as6`。
2. 冷启动后，第二次 `plc-cli var read gScaleTest.CycleCount` 的耗时小于 0.5 s。用 `Measure-Command` 测，把数值记下来。
3. 在一个终端里跑 `var read gScaleTest.Input --watch --duration 5 --json`，同时在另一个后台进程里执行 `var write gScaleTest.Input=77 --execute`，watch 的输出里要出现 77。
4. `plc-cli var read gScaleTest.CycleCount --json | Out-String` 能正常返回，不会因为 daemon 继承了管道句柄而卡住。
5. `plc-cli daemon status --json` 能看到 pvi6 的 daemon；`plc-cli daemon stop --json` 之后，该进程已经不存在。
6. 设置 `$env:BR_PLC_DAEMON_IDLE="10"`，执行一次读，等 15 s，daemon 应该已经退出。
7. 修改 `src/br_plc_toolchain/__init__.py` 的 mtime（用 `(Get-Item ...).LastWriteTime = Get-Date`），再执行一次读，`daemon status` 里的 PID 应该已经变了。
8. 结束时停掉 ARsim 和 daemon。

### 阶段 10：transfer

**目标：** 实现 `transfer` 命令，参考附录 B 和附录 D。

**任务：**
1. `transfer.py`：
   - 读 RUC 包，按附录 D 解析 `ProjectInformation.xml`；
   - 调用 `pvitransfer.probe`；
   - 调用 `policy.check_download`；
   - 加 `--execute` 时，按附录 B.1 的下载方式运行，完成后再探测一次。如果 daemon 在运行，向它发送 `invalidate`。
2. 新建 `tests/test_transfer.py`：用阶段 5 存下的两个 `ProjectInformation` fixture 加上假的探测结果，覆盖 4.6 下载规则的每一行。

**验收：**
1. 先启动 ARsim：`plc-cli sim start -p _AS\as6`。
2. `plc-cli transfer -p _AS\as6 --json`：`executed` 为 false，`ok` 为 true，并给出比较详情。
3. `plc-cli transfer -p _AS\as6 --execute --json`：`ok` 为 true，下载后的探测也成功。之后 `plc-cli var read gScaleTest.CycleCount` 能正常读，说明 daemon 自动重连了。
4. `plc-cli transfer -p _AS\as6 --ip 192.0.2.10 --json` 的退出码为 3。临时目标是 unknown 角色，所以在探测之前就被拒绝。
5. 单测全部通过。
6. 结束时停掉 ARsim 和 daemon。

### 阶段 11：logger

**目标：** 实现 `logger read`，参考附录 F。

**任务：**
1. `logger.py`：
   - 用一个 PIL 包含一行 Connection 和多行 Logger 命令（每个模块一行），输出到 `%LOCALAPPDATA%\br-plc\logger\<时间戳>\`；
   - 解析 .csvx，合并，按级别过滤，按时间倒序排序，截取前 N 条；
   - 某个模块读取失败时，在 `data.modules` 里记录这个错误，其他模块照常输出。
2. 新建 `tests/test_logger.py`，用附录 F 的样本做 fixture，覆盖：引号内带分号或引号的字段、级别映射、排序、截断。

**验收：**
1. 先启动 ARsim：`plc-cli sim start -p _AS\as6`。
2. `plc-cli logger read -p _AS\as6 --json`：`entries` 不为空，`data.modules` 里两个模块都成功。
3. `plc-cli logger read -p _AS\as6 --level error --count 5 --json`：只包含 error 级别，最多 5 条。
4. `plc-cli logger read -p _AS\as6 --module '$safety' --json`：退出码为 3。
5. 把实际出现过的 `Severity` 取值记录到成果文件和附录 F。
6. 结束时停掉 ARsim。

### 阶段 12：cotrace 扩展

**目标：** 实现扩展机制，并移植 CoTrace，参考附录 G 中的 `cotrace.py`。

**任务：**
1. `ext/cotrace.py` 提供 `register(subparsers, common)`，注册以下命令：
   - `cotrace status [--agent gCoTraceAgent]`
   - `cotrace run DP... --duration S [--sample-time S] [--task-class N] [--trigger DP --condition NAME --threshold X --window X] [--file-device USER] [--file-name NAME] [--fetch-dir DIR] [--local-user-dir DIR | --ftp HOST [--ftp-user U] [--ftp-password P] [--ftp-dir D]] [--execute]`
   - `cotrace parse CSV [--jsonl OUT]`
2. `status` 和 `run` 通过 daemon 客户端的 `read`/`write` 访问 `<agent>.Status.*`、`<agent>.Cfg.*`、`<agent>.Cmd.*`。具体的变量名、状态码表、记录器状态表、触发条件表，从 `git show pre-lean:src/br_plc_toolchain/services/cotrace.py` 移植过来。
3. `run` 和 `var write` 走同样的策略与 `--execute` 语义。
4. `parse` 不需要 PLC。
5. 新建 `tests/test_cotrace.py`：手写一个符合 `CoTraceDataSaveCsv` 格式的 CSV，表头为 `EpochTimestamp,SiosTimeUsec,RelativeTime,<dp>...`，覆盖 `parse` 和 JSONL 输出。

**验收：**
- 单测全部通过；
- `plc-cli --help` 里能看到 `cotrace`；
- 把 `ext/cotrace.py` 临时改名，`plc-cli --help` 里就不再有 `cotrace`，并且其他命令不受影响（这是在验证扩展是可插拔的）。验证完改回来。
- 启动 AS6 的 ARsim 后执行 `plc-cli cotrace status -p _AS\as6 --json`：因为工程里没有 CoTraceAgent，应当得到清晰的错误，比如 `VAR_NOT_FOUND`，并且提示去部署 `ext/cotrace_agent`。

### 阶段 13：AS4 全流程

**目标：** 验证 AS4 兼容，以及 AS4 和 AS6 的 daemon 能共存。

**任务：**
1. 修改 `_AS/as4/Physical/cp1586/Hardware.hw`：在 `5APC3100_KBU2_000` 模块里、`<Parameter ID="Simulation" Value="1" />` 旁边，加一行 `<Parameter ID="SimulationIPAddress" Value="127.0.0.3" />`。这是用户在 D14 中允许的操作。如果 AS4 不认这个写法（构建报错，或者 ARsim 没有监听在 127.0.0.3），就在成果文件里记录实际情况，然后停下来问用户。
2. 依次执行：`plc-cli build -p _AS\as4 --sim --ruc`，`plc-cli sim start -p _AS\as4`，`plc-cli plc info -p _AS\as4`。
3. 先 `var list`，再挑一个全局结构体，比如 `gSmaPart11Ctrl`，读它。
4. 挑一个会周期变化的变量做 watch：先用 `var list` 和短时间的 watch 找到合适的变量，把选择记录下来。
5. 对 `gSmaPart11Ctrl.ExtErrorId` 写入并回读。
6. 执行 `logger read`，并做一次 `transfer` 的预演和真实下载。
7. 共存：AS6 的 ARsim 也起来，分别从两个工程各读一个变量，`daemon status` 里应该能看到 pvi4 和 pvi6 两个 daemon。
8. 在 `tests/e2e_local.py` 里加入 `as4` 用例。

**验收：**
- `python tests/e2e_local.py as4` 和 `python tests/e2e_local.py as6` 都通过；
- 共存检查通过；
- 结束时两个 ARsim 和两个 daemon 都已停掉。

### 阶段 14：文档

**目标：** 让用户和 AI 能正确使用新工具。

**任务：**
1. `README.md`：
   - 一句话定位；
   - 环境要求（Windows，AS4 或 AS6，对应的 PVI，Python 3.11+，没有第三方依赖）；
   - 快速开始：`build --sim --ruc`、`sim start`、`var read`、`var write`、`--watch`、`sim stop`；
   - 命令总表，和 4.3 一致；
   - `br-auto-dev.json` 的说明；
   - 安全规则摘要；
   - 输出格式和退出码；
   - 环境变量：`BR_PLC_PYTHON`、`BR_PLC_NO_DAEMON`、`BR_PLC_DAEMON_IDLE`，以及 4.10 中的四个覆盖变量。
2. `docs/architecture.md`，参考 `reference/GitHubAScli/docs/architecture-design.md` 的写法：
   - 分层；
   - 一条请求从命令行到输出经过的路径；
   - 进程模型；
   - 关键设计决策和取舍；
   - 如何新增一条命令；
   - 如何写扩展。
3. `.agents/skills/br-plc-toolchain/SKILL.md`：控制在 80 行以内，只写高频决策规则：
   - 先 build 再 sim；
   - 写入一律带 `--execute`；
   - watch 一定要带 `--duration`；
   - ARsim 进入 SERV 时，执行 `plc restart warm --execute`；
   - 不碰非本次启动的 ARsim。
4. `references/cli-commands.md`：完整的命令参考。`references/safety.md`：4.6 的完整规则。
5. 在 README 末尾写一个"迁移说明"小节，列出旧命令到新命令的对照表，以及需要用户在仓库外完成的事（见第 8 章）。

**验收：**
- 文档里出现的每一条命令都真实执行一遍。需要 ARsim 的在 AS6 ARsim 上执行，其余至少执行 `--help`。逐条记录到成果文件。
- `rg -n "mcp|pvipy|runtime read|trace start|install-skill" README.md .agents docs/architecture.md`：只允许出现在迁移说明里。

### 阶段 15：总验收

**任务：**
1. `python -m unittest discover -s tests -v`：全部通过，记录用例数。
2. `python tests/e2e_local.py as6` 和 `python tests/e2e_local.py as4`：全部通过，记录耗时。
3. 统计行数：`src/` 下每个文件的行数和总计，与 4.1 的预算对比。
4. 依赖检查：
   ```powershell
   rg -n "^\s*(import|from)\s+" src | Select-String -NotMatch "br_plc_toolchain|__future__"
   ```
   逐个确认出现的都是标准库模块。
5. 残留检查：
   - 没有 plc-cli 启动的 ARsim（`sim status` 为空）；
   - 没有 daemon（`daemon status` 为空）；
   - 没有 PVITransfer 进程；
   - 阶段 0 记录的那些"不能碰"的进程全部还在。
6. `git status` 干净。
7. 在成果文件里写一份总结：新旧对比（行数、依赖、命令数、调用层数），以及已知限制和后续建议。

---

## 7. 风险与应对

| 风险 | 应对 |
|---|---|
| PVI 的行为和附录 A 的推断不一致，比如类型串格式、CPU 连接事件、RF 推送语义 | 阶段 8.1 先探测再实现，以实测为准并修正附录 |
| agent 的 shell 使用了 job object，shell 结束时会杀掉子进程，ARsim 或 daemon 跟着被结束 | 启动时带 `CREATE_BREAKAWAY_FROM_JOB`；如果不被允许，在 warnings 里说明，并提供 `sim start --foreground` |
| PVITransfer 日志已经写了成功，但进程不退出 | 附录 B.2 的完成判定：看到成功标记后等 2 s，然后结束进程树 |
| 路径里有空格或非 ASCII 字符，PVITransfer 不认 | PIL 和日志放在 `%LOCALAPPDATA%\br-plc\pil\<uuid>\`，PIL 用 `mbcs` 编码；工程路径里有空格时，在阶段 6 和阶段 10 实测，并把结论写进附录 B |
| AS4 工程带 mappView，构建慢或者缺依赖 | 构建失败时先看诊断信息；如果是本机缺少 mapp 版本，记录下来并问用户，不要改工程源码 |
| 127.0.0.1 被 AS IDE 自己的仿真占用 | 测试一律用 127.0.0.2 和 127.0.0.3 |
| 多个并发构建报 9207 | 全局构建锁 |

---

## 8. 需要用户在仓库外完成的事（阶段 14 写进 README 的迁移说明）

1. Cursor、Codex、Antigravity 等客户端的 MCP 配置里，凡是指向 `tools/mcp_server/server.py` 的条目都要删除。可以用 agent-hub 统一处理。
2. 之前用 `install-skill` 装到下游业务工程里的旧 Skill（`.agents/skills/br-plc-toolchain/` 等目录），需要手动换成新的 SKILL.md 和 references。
3. 仓库里的 `var/` 目录是旧版的审计、报告、日志，新版不再使用，确认没用后可以手动删除。

---

## 附录 A：PVI C 接口速查

标了【待探测】的条目，在阶段 8.1 用实测确认后要修改本附录。

### A.1 DLL 加载

- **只能用 64 位 Python。** PVI6 用 `<PVI6 Bin>\Pvi6Com64.dll`，PVI4 用 `<PVI4 Bin>\PviCom64.dll`。
- 加载前先调用 `os.add_dll_directory(<Bin>)`，然后用 `ctypes.WinDLL(<完整路径>)` 加载。
- 同一个进程只能加载一个家族的 DLL。

### A.2 函数原型

所有函数的返回值都是 `int32`，0 表示成功。x64 上 `WPARAM` 对应 `c_uint64`，`LPARAM` 对应 `c_int64`。

```text
PviXInitialize     (DWORD* phPvi, INT Timeout, INT RetryTime, LPCSTR pInitParam, LPVOID pRes)
PviXDeinitialize   (DWORD hPvi)
PviXSetGlobEventMsg(DWORD hPvi, DWORD nGlobEvent, LPVOID hEventMsg, DWORD EventMsgNo, LPARAM EventParam)
PviXCreate         (DWORD hPvi, LPDWORD pLinkID, LPCSTR pObjectName, DWORD ObjectTyp, LPCSTR pObjectDescriptor,
                    LPVOID hEventMsg, DWORD EventMsgNo, LPARAM EventParam, LPCSTR pLinkDescriptor)
PviXUnlink         (DWORD hPvi, DWORD LinkID)
PviXRead           (DWORD hPvi, DWORD LinkID, DWORD nAccess, LPVOID pArgData, LONG ArgDataLen, LPVOID pData, LONG DataLen)
PviXWrite          (DWORD hPvi, DWORD LinkID, DWORD nAccess, LPVOID pData, LONG DataLen, LPVOID pRstData, LONG RstDataLen)
PviXGetNextResponse(DWORD hPvi, WPARAM* pwParam, LPARAM* plParam, LPVOID* phMsg, HANDLE hEvent)
PviXGetResponseInfo(DWORD hPvi, WPARAM wParam, LPARAM* pParam, LPDWORD pDataLen, T_RESPONSE_INFO* pInfo, DWORD InfoLen)
PviXReadResponse   (DWORD hPvi, WPARAM wParam, LPVOID pData, LONG DataLen)

struct T_RESPONSE_INFO { DWORD LinkID; DWORD nMode; DWORD nType; DWORD ErrCode; DWORD Status; }
```

### A.3 常量

```text
对象类型：PVI 0, LINE 1, DEVICE 2, STATION 3, CPU 4, MODULE 5, TASK 6, PVAR 7
轮询模式：hEventMsg = PVI_HMSG_NIL = 1；EventMsgNo = SET_PVIFUNCTION = 0xFFFFFFFC
         （响应进入队列，用 PviXGetNextResponse 取）
访问类型：VERSION 2, LIST 6, LIST_EXTERN 7, DATA 11, STATUS 12, TYPE 13, TYPE_EXTERN 14, REFRESH 15,
         TYPE_INTERN 19, LIST_TASK 35, LIST_PVAR 36, CPU_INFO 50, CANCEL 128
事件类型：ERROR 3, CONNECT 10, DATA 11, STATUS 12, DATAFORM 13, PROCEEDING 128,
         PVI_CONNECT 240, PVI_DISCONN 241, PVI_ARRANGE 242
ANSL 端口：11169
```

### A.4 初始化与对象层次

1. `PviXInitialize(&h, 5, 0, b"", None)`。Timeout 的单位是秒，初始化参数为空串表示连接本机的 PVI Manager。
   - 如果返回 12050（PVI Manager 没有启动）：启动 `<Bin>\Pvi6Man.exe` 或 `<Bin>\PviMan.exe`，等 3 s，再重试一次。
2. 对 240、241、242 三个全局事件，各调用一次 `PviXSetGlobEventMsg(h, ev, 1, 0xFFFFFFFC, 0)`。
3. 泵事件，直到收到 `PVI_ARRANGE`，最多等 5 s。只有在 ARRANGE 之后才创建对象。
   - 收到 `PVI_DISCONN` 时，所有 LinkID 都已失效：清空全部缓存，通知所有订阅出错。
   - 下次收到 ARRANGE 时重建 line 和 device。CPU 及其以下的对象等到下次请求时再按需重建。
   - 【已实测】初始化并注册全局事件后，必然立即依次收到 `PVI_CONNECT (240)` 与 `PVI_ARRANGE (242)`。
4. 对象名是层级路径，descriptor 中 `CD` 的值一律加双引号：

   | 对象 | 名称 | 类型 | descriptor | link descriptor |
   |---|---|---|---|---|
   | Line | `@Pvi/LNANSL` | LINE | `CD=LNANSL` | `EV=e` |
   | Device | `@Pvi/LNANSL/TCP` | DEVICE | `CD="/IF=TcpIp"` | `EV=e` |
   | CPU | `@Pvi/LNANSL/TCP/c<序号>` | CPU | `CD="/IP=<ip> /COMT=2500 /PT=<port>"` | `EV=ep` |
   | Task | `<cpu 名>/t<序号>` | TASK | `CD="<任务名>"` | `EV=e` |
   | 变量（一次性读写） | `<父对象名>/v<序号>` | PVAR | `CD="<变量路径>" RF=0` | `EV=e` |
   | 变量（订阅） | `<父对象名>/v<序号>` | PVAR | `CD="<变量路径>" RF=<interval>` | `EV=ed` |

   - 全局变量的父对象是 CPU，任务变量的父对象是 Task。
   - 对象名里用序号，而不用变量名，这样可以避开特殊字符，也不会和其他 PVI 客户端重名。每个进程的序号从 1 开始递增，CPU 名再加上 PID，即 `c<pid>_<n>`。
5. **CPU 连接判定：** 创建 CPU 之后泵事件，收到该 CPU 链接上 `ErrCode == 0` 的 ERROR 事件就认为已连接，最多等 10 s。
   - 期间只收到非 0 的 ErrCode：继续等，直到超时，然后报 `PVI_UNREACHABLE`，并附上最后一次的错误码文本。
   - 如果一直没有事件，再试一次同步读 STATUS，成功也算连上。
   - 运行中，CPU 链接上收到非 0 的 ERROR 事件，说明连接断了：把该 CPU 标记为断开，下一次请求时解除并重建它和它下面的全部对象。
   - 【已实测】依次创建 Line、Device、CPU 后，每个对象各收到一条 `nType=3 (ERROR)`、`ErrCode=0` 的连接成功事件。
6. **列表：** `PviXRead(cpu, LIST_TASK)` 返回以制表符分隔的任务名。`PviXRead(cpu 或 task, LIST_PVAR)` 返回以制表符分隔的项，每项的格式是 `name OT=...`，取第一个空格之前的部分。
   - 缓冲区从 64 KiB 开始，结果里找不到 NUL 就加倍，最大 16 MiB。只用固定大小会被截断，旧版遇到过这个问题。
7. **CPU 状态：**
   - 读：`PviXRead(cpu, STATUS)` 得到 `ST=WarmStart` 这样的 `KEY=value` 串。`ST` 到 RunState 的映射为：WarmStart、ColdStart 对应 RUN，Diagnose 对应 DIAG，Error、Reset 对应 SERV，其他为 UNKNOWN。
   - 写：`PviXWrite(cpu, STATUS, b"ST=WarmStart\0")`，或者 `ST=ColdStart`。
   - 【已实测】`PviXWrite(cpu, STATUS, b"ST=WarmStart\0")` 返回 0 后，约 1.1 s 收到 CPU `nType=3, ErrCode=11022`（断开），约 4.1 s 收到 `nType=3, ErrCode=0`（重连），随后读 STATUS 为 `ST=WarmStart`。
8. **CPU 信息：** `PviXRead(cpu, CPU_INFO)` 返回 `KEY=value` 串，解析用的正则是 `(\w+)=("[^"]*"|\S*)`。
   - 【已实测】AS6 下 `CPU_INFO (50)` 返回 `CT=1A4000.00`（`CT` 为 CPU 型号），`VERSION (2)` 返回 `6.7.8`（AR 版本）。

### A.5 变量类型串与编解码

- 读取类型：先 `PviXRead(var, TYPE_EXTERN)`，得到类型、成员、`VS`、`AT`、`SN`；再 `PviXRead(var, TYPE_INTERN)`，得到 DATA 实际使用的 `VL`。缓冲区从 64 KiB 起按需加倍，最大 4 MiB。
  - 【已实测】只用 `TYPE (13)` 不够：它会省略结构体成员名（返回 `{. VT=boolean}`）。必须用 `TYPE_EXTERN (14)` 获取成员名/SN/AT/VS，并用 `TYPE_INTERN (19)` 获取打包后的线缆 `VL`（如 `gScaleTest` 的 EXTERN `VL=48`、INTERN `VL=39`）。创建变量对象后可直接同步 `PviXRead(DATA)`，无需先泵事件。
- **类型串格式**（推断自 pvipy）：先是变量自身的 `KEY=value` 列表，后面跟着若干个成员块 `{.Member VT=... VL=.. VN=.. VO=..}`。正则：
  - 顶层：`([A-Z]{2}=[\w\x2C\x3B\x2D]+)|(\{[^}]+\})`
  - 成员：`(\x2E[\w\x2E]+)|([A-Z]{2}=[\w\x2C\x3B\x2D]+)`，成员名以 `.` 开头
  - `VS` 中的数组维度：`a,(-?\d+),(-?\d+)`，可以出现多次（多维）；枚举：`e,(\d+),([A-Za-z_]\w*)`；子范围：`v,(-?\d+),(-?\d+)`
  - 没有 `a` 但 `VN > 1` 时，视为数组 `[0..VN-1]`
- **字段含义：** `VT` 类型，`VL` 单个元素的字节长度，`VN` 元素个数，`AT` 访问权限（含 `r` 可读，含 `w` 可写），`SN` 结构体类型名，`VO` 偏移。
- **解码**（小端；`DATA` 缓冲区大小为 `VL × VN`；数组按 `VL` 切片）：

  | VT | 格式 | JSON 输出 |
  |---|---|---|
  | boolean | `<?` | bool |
  | i8 / i16 / i32 / i64 | `<b` / `<h` / `<l` / `<q` | int |
  | u8 / u16 / u32 / u64 | `<B` / `<H` / `<L` / `<Q` | int |
  | f32 / f64 | `<f` / `<d` | float，f32 保留 7 位有效数字 |
  | time | `<l` | int，单位毫秒 |
  | dt / date | `<L` | int，自 1970 年起的秒数（UTC） |
  | tod | `<L` | int，单位毫秒 |
  | string | 取到第一个 NUL 为止的字节 | 先按 utf-8 解码，失败再按 `mbcs` 解码 |
  | wstring | 取到第一个 NUL 为止，utf-16-le | str |
  | struct / data / 其他 | — | 十六进制字符串，并在 `types` 里标注原始 VT |

  枚举（`VT=i32` 且 `VS` 里有 `e`）输出整数值。

- **编码：** 4.7 规则的反向操作，用 `struct.pack` 打包成 `VL × VN` 字节，然后 `PviXWrite(var, DATA, buf, len, None, 0)`。
- **结构体叶子展开：**
  1. 依次遍历成员；
  2. 遇到 `VT=struct` 且带数组维度的成员，记下它的名字和下标集合；
  3. 遇到非 struct 的成员，就是一个叶子：沿着它的名字逐级检查每一层前缀，凡是带维度的前缀都插入下标，然后对所有下标组合做笛卡尔积；
  4. 如果变量本身是结构体数组，就在最前面插入它自己的下标。
  5. 叶子本身是数组时，整体作为一个叶子读取，值为列表。
  6. 叶子总数超过 256 时报错。
  7. 每个叶子单独建变量对象来读取，`CD` 为 `<变量名><成员路径>`，比如 `gScaleTest.Parameters.InMin`。
  - 【已实测】成员名形如 `.Parameters.InMax`（以 `.` 开头，嵌套路径完整展开），结构体数组下标按 `VS=a,lo,hi` 笛卡尔积插入。

### A.6 事件泵与线程循环

- 创建一个自动重置事件：`kernel32.CreateEventW(None, False, False, None)`。它的句柄同时有两个用途：作为 `PviXGetNextResponse` 的 `hEvent` 参数，PVI 在队列由空变为非空时会触发它；其他线程放入命令后也会调用 `SetEvent` 来唤醒 PVI 线程。
- **循环：**
  1. 执行队列里全部待处理的命令；
  2. 排空事件，单次最多处理 512 个；
  3. 这一轮既没有命令也没有事件时，`WaitForSingleObject(event, 50)`。
- **排空单个事件的步骤：**
  1. `PviXGetNextResponse(h, &w, &l, &m, hEvent)`，`w == 0` 说明队列已空；
  2. `PviXGetResponseInfo(h, w, None, &len, &info, sizeof)`；
  3. 按 `info.nType` 和 `info.LinkID` 分派。**每个响应都必须恰好调用一次 `PviXReadResponse`。** DATA 事件传入缓冲区以读出数据；其他事件，以及不认识的 LinkID，传 `NULL, 0` 丢弃。
- 订阅期间，DATA 事件对应的 LinkID 会被映射到订阅的回调，回调负责解码，并把 `(t, var, value)` 放进订阅的队列。
- 【已实测】`RF > 0` 加 `EV=ed` 时，创建后会推送 1 次初始值，此后**仅在值变化时按 `RF` 周期推送**（实测 2 s 内变化的 `CycleCount` 收到 14 次，静态 `InMax` 仅收到 1 次）。

### A.7 常见错误码

| 错误码 | 含义 |
|---|---|
| 4808 | No connection to PLC available |
| 4813 | Identification error：控制器上找不到这个对象，可能是变量名或任务名写错了 |
| 11020 | Unable to establish ANSL communication connection |
| 11021 | ANSL communication timeout |
| 12002 | Object name already exists |
| 12004 | Undefined object handle (LinkID) |
| 12008 | Syntax error in connection description |
| 12009 | Illegal object hierarchy |
| 12012 | Illegal data length |
| 12034 | Write-protected object |
| 12040 | Connection aborted |
| 12045 | Invalid instance handle (client) |
| 12050 | PVI Manager not started |
| 12054 | Illegal response data |
| 12055 | No response data found |
| 12058 | Unsupported access mode |
| 12059 | Communication timeout (application / PVI Manager) |
| 12060 | Process timeout (request/response) |

**映射规则：**
- 4813 对应 `VAR_NOT_FOUND`；
- 4808、11020、11021、12040、12059、12060 对应 `PVI_UNREACHABLE` 或 `PVI_TIMEOUT`；
- 12050 对应 `PVI_UNREACHABLE`，提示里说明 PVI Manager 没有启动；
- 其余错误码统一为 `PVI_ERROR`，message 里同时给出错误码和上表的英文描述。

## 附录 B：PVITransfer 与 PIL

### B.1 PIL 模板

```text
# 连接行（WT 是等待连接的秒数）
Connection "/IF=tcpip", "/IP=<ip> /COMT=2500 /AM=* /PT=11169", "WT=<sec>"

# 探测（WT=10）
Connection ...
CurrentConnection
CPUType
SSWVersion
OnErrorResume
PLCStatus
ClearError

# 重启（PVI 写失败时的退路）
Connection ...
WarmStart              或者 ColdStart

# Logger（每个模块一行，WT=30）
Connection ...
Logger "<Type>", "<Name>", ".csvx", "<输出文件绝对路径>", "en"
    模块和 Type 的对应：$arlogsys 对应 System，$arlogusr 对应 User，$motion 对应 Motion，
    $fieldbus 对应 Fieldbus，其他模块用 Named

# ARsim 安装（路径里不能有引号）
AS6: OfflineCommissioning "<RUCPackage.zip>", "ARSim", "", "DestinationDirectory='<runtime 目录>'", "Start=0"
AS4: CreateARsimStructure "<RUCPackage.zip>", "<runtime 目录>", "Start=0"
    成功的判定：退出码为 0，日志里有 PROCESS FINISHED (SUCCESS)，并且 <runtime>\ar000loader.exe 存在

# 下载
不另外生成 PIL，直接使用 RUC 包旁边、由 AS 生成的 Transfer.pil，工作目录设为 RUC 包所在目录，
用 -Conn 覆盖其中的连接（见 B.2）。Transfer.pil 的样本（AS4，cp1586）：
  Connection "/IF=COM1 /BD=57600 /PA=2 /IT=20 /RS=0", "/RT=1000 /AM=*"
  Transfer "RUCPackage.zip", "KeepPvValues=0 ExecuteInitExit=1 InstallMode=Consistent InstallRestriction=AllowUpdatesWithoutDataLoss IgnoreVersion=1"
-Conn 参数的值：'/IF=tcpip', '/IP=<ip> /COMT=2500 /AM=* /PT=11169', 'WT=60', 'IGNORE'
成功的判定：日志里匹配到 Transfer .* SUCCESSFUL
```

### B.2 运行与完成判定

- **命令行：** 用字符串形式手工拼出完整命令，不要传列表，否则会被 `list2cmdline` 改写引号：
  `"<PVITransfer.exe>" -silent -<pil 路径> -<log 路径>`，下载时再追加 ` -Conn:"<上面的 -Conn 值>"`。
  - `cwd` 设为 PIL 所在目录，下载时设为 RUC 包所在目录；
  - `creationflags=CREATE_NO_WINDOW`；
  - stdout 和 stderr 都丢弃。
  - 【待验证】路径中有空格时该怎么写，在阶段 6 或阶段 10 实测。
- **完成判定**（来自旧版 Python 执行器）：
  1. 先等进程正常退出，最多 `min(10 s, timeout/2)`。这段时间不读日志，避免和 PVITransfer 争抢文件锁。
  2. 之后每 0.5 s 读一次日志。读日志时，按字节读出，再用 `mbcs` 解码，`errors="replace"`。
     - 匹配到成功标记：再等 2 s 宽限期，进程还在就执行 `taskkill /PID <pid> /T /F`，结果算成功；
     - 匹配到失败标记：等 0.5 s，然后结束进程树，结果算失败；
     - 超过总超时：结束进程树，结果算超时。
- **标记的正则：**
  - 成功：`PROCESS FINISHED \(SUCCESS\)|Transfer .* SUCCESSFUL`
  - 失败：`PROCESS FINISHED \((?:FAILURE|ERROR)\)|Transfer .* (?:FAILED|ERROR)`

### B.3 日志格式与取值（探测日志的真实样本）

```text
PROCESS STARTED: 14-12-2026, 23:36:28
1: @START@ "C:\...\probe.pil"
2: Connection "/IF=tcpip", "/IP=127.0.0.1 /COMT=2500 /AM=* /PT=11169", "WT=10"
Connection "/IF=tcpip", "/IP=127.0.0.1 /COMT=2500 /AM=* /PT=11169", "WT=10" SUCCESSFUL
3: CurrentConnection
'/IF=tcpip', '/IP=127.0.0.1 /COMT=2500 /AM=* /PT=11169'
CurrentConnection SUCCESSFUL
4: CPUType
5APC3100.KBU2-000
CPUType SUCCESSFUL
5: SSWVersion
J4.93
SSWVersion SUCCESSFUL
6: OnErrorResume
OnErrorResume SUCCESSFUL
7: PLCStatus
WarmStart
PLCStatus SUCCESSFUL
8: ClearError
ClearError SUCCESSFUL
9: @END@ "C:\...\probe.pil"
PROCESS FINISHED (SUCCESS): 14-12-2026, 23:36:31
```

**取某条命令的值：** 先找到匹配 `^\d+:\s+<Command>\s*$` 的行，然后往下找第一个非空、且不是 `<Command> SUCCESSFUL` 的行，那一行就是值。

## 附录 C：BR.AS.Build.exe

**命令行：**
```text
BR.AS.Build.exe "<工程.apj>" -c <config> [-buildMode Build|Rebuild] [-simulation] [-buildRUCPackage]
```
- `-simulation`：按仿真方式构建该配置。AS 6 和 AS 4.12 的帮助里都有这个参数。
- `-t`、`-o` 不要传，会改变输出位置。

**退出码：** 0 表示无警告，1 表示只有警告，3 表示有错误。成功与否以汇总行里的错误数为准，退出码只作参考。

**汇总行的正则：** `Build:\s+(\d+)\s+error\(s\),(?:\s+(\d+)\s+security risk\(s\),)?\s+(\d+)\s+warning\(s\)`。样本：
- AS6：`Build: 1 error(s), 4 security risk(s), 0 warning(s)`
- AS4：`Build: 0 error(s), 2 warning(s)`

**诊断行：** 含单词 `error` 或 `warning`（不区分大小写）、且不是汇总行的行，各取前 50 条。

**输出解码：** 依次尝试 `utf-8-sig`、`utf-8`，都失败时用 `locale.getpreferredencoding(False)`，`errors="replace"`。

**AS6 的 511 补救**（AS6 下 PC_any/AR000 打 RUC 包时出错）：
- **触发条件，必须同时满足：**
  - AS6；
  - 加了 `--ruc`；
  - 汇总只有 1 个错误；
  - 有一行诊断匹配 `error 511:Missing command line option '-C'`。
- **步骤：**
  1. 在 `<工程>/Temp/Objects/<config>/` 下找所有 `Build.log`，按修改时间从新到旧，找第一个包含以下正则匹配行的文件：
     `BR\.AS\.RUCPackageCreator\.exe,\s*Error\s*=\s*True\.\s*Call\s*=\s*BR\.AS\.RUCPackageCreator\.exe\s+(.+)$`
     捕获组就是原始参数。
  2. 原始参数里必须同时有 `-S "AR000"` 和 `-RuntimeType "ARSim"`，并且没有单独的 `-C`。否则放弃补救。
  3. 确定 HardwareID：遍历 `<AS6 根目录>\AS\Hardware\Modules\PC_any\**\PC_any.hwx`，找本地名为 `Runtime`、且属性 `AutomationRuntime="AR000"` 的元素，取它的 `HardwareID`。找不到时用 `1A4000.00`。
  4. 运行 `"<bin 目录>\BR.AS.RUCPackageCreator.exe" <原始参数> -C "<HardwareID>"`，工作目录为工程目录，超时 120 s。退出码为 0 且 `-o` 指定的 zip 存在、大小不为 0，才算补救成功。成功时在 warnings 里加一条说明。
- **一次真实的补救命令**（`base_prj`，AS 6.7.8）：
  ```text
  "...\AS6\bin-en\BR.AS.RUCPackageCreator.exe" -o "<prj>\Binaries\Config1\PC\RUCPackage\RUCPackage.zip" -include "<prj>\Binaries\Config1\PC" -f "<prj>\Binaries\Config1\PC\Transfer.lst" -systemDirectory "C:\Program Files (x86)\BRAutomation\AS6\AS\System\6.7.8\SG4\Ia32" -d "<prj>\Temp\Transfer\Config1\PC\FilesToTransfer" -configurationId "base_prj_Config1" -configurationVersion "1.0.0" -v "6.7.8" -S "AR000" -moduleSystem SAFE -OrderNumber "PC" -loggerModuleSize "2252800" -userPartitionSize 0 -compatibleCpuCode "" -RuntimeType "ARSim" -installStickZipPrefix "AR000" -C "1A4000.00"
  ```

**9207 冲突：** 多个 `BR.AS.Build.exe` 并发运行时会出现。用全局构建锁避免。

## 附录 D：RUC 包

- **路径：** `<工程>/Binaries/<config>/<cpu>/RUCPackage/RUCPackage.zip`，旁边是 `Transfer.pil`。
- **zip 里的 `ProjectInformation.xml`**，AS4 的真实样本：
  ```xml
  <ProjectInformation>
    <ConfigurationID>SD_SMA_SCADA_DEMO_Config1</ConfigurationID>
    <ConfigVersion>1.0.0</ConfigVersion>
    <CPUType>AR000</CPUType>
    <CompatibleCpuCode>5APC3100.KBU2-000</CompatibleCpuCode>
    <OrderNumber>5APC3100.KBU2-000</OrderNumber>
    <RuntimeType>AR Simulation</RuntimeType>
    <ARVersion>J4.93</ARVersion>
    <BRModuleSystem>SAFE</BRModuleSystem>
    <UserPartitionSize>104857600</UserPartitionSize>
    <LoggerModulesSize>2252800</LoggerModulesSize>
    <InstallstickZipPrefix>APCRTH</InstallstickZipPrefix>
  </ProjectInformation>
  ```
  AS6 的仿真包里 `RuntimeType` 实测同样是 `AR Simulation`（`RucPackageVersion="2"`，`ARVersion` 为 `6.7.8`，`OrderNumber` 为 `PC`），已导出为 `tests/fixtures/ProjectInformation-as6.xml`。
- **输出给用户的字段：** `configuration_id`、`config_version`、`cpu_type`、`compatible_cpu_code`、`order_number`、`runtime_type`、`ar_version`、`is_simulation`。

## 附录 E：ARsim

- **目录：** `<工程>/Temp/Simulation/plc-cli/<ip>/`，其中 `runtime/` 是 PIL 安装的目标目录，`plc-cli-sim.json` 是归属标记。
- **启动：** `"<runtime>\ar000loader.exe" -s -simulationIP=<ip>`，`cwd` 为 `runtime`。`creationflags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB`，报 `OSError` 时去掉 BREAKAWAY 再试。
  - AS4 的 IP 由构建时的 `SimulationIPAddress` 决定，`-simulationIP` 可能不起作用。所以 AS4 必须先通过 4.6 的 IP 一致性检查。
- **就绪：** 用 `socket.create_connection((ip, 11169), timeout=0.5)` 反复尝试，直到成功。
  - ARsim 可能启动在 SERV 状态。如果是这样，建议执行 `plc-cli plc restart warm --execute`，这条建议写进 SKILL。
- **日志：** 启动失败时，依次查找 `<runtime>\AR000log.txt`、`<runtime>\ar000log.txt`、`<runtime>\USER\AR000log.txt`，取最后 20 行。
- **进程归属校验：** `OpenProcess(0x1000 /*PROCESS_QUERY_LIMITED_INFORMATION*/, False, pid)`，然后 `QueryFullProcessImageNameW(h, 0, buf, &size)`，最后 `CloseHandle`。得到的路径与记录比较时，先规范化再忽略大小写。
- **停止：** `taskkill /PID <pid> /T /F`，然后等待端口关闭。只停止记录里有、并且通过了归属校验的进程。
- **AS4 的 `Hardware.hw`：** 在 CPU 模块的 `<Module ...>` 元素里找 `<Parameter ID="SimulationIPAddress" Value="..."/>`，没有时默认 127.0.0.1。`<Parameter ID="Simulation" Value="1"/>` 表示这个配置启用了仿真。

## 附录 F：Logger 的 .csvx 文件

**真实样本**（PVITransfer 导出，UTF-8）：

```text
Origin="C:\...\$arlogusr.bin" formatVersion="1" Count="1" Version="4128" OffsetUtc="480" DaylightSaving="0" ...

Severity;RecordID;Time;ID;Area;Entered by;Origin;ASCII Data;Binary Data;Logbook;Format;Facility;Code;...;Help
"Info";"1";"2026-12-15T02:11:01.964000";"31280";"0";"ROOT";;"base log module created";"00 20 03 00";"$arlogusr";...
```

**格式要点：**
- 第一行是 `Origin=...` 元数据，然后是一个空行，再往下第一个含 `;` 的行是表头。
- 字段以 `;` 分隔，带引号。引号内可能有未转义的引号，所以不能用 `csv` 模块解析。拆分算法：遇到 `"` 时，一直找到满足"`"` 后面紧跟 `;` 或行尾"的那个引号为止。旧实现是 `_split_csvx_row`，见附录 G。

**输出字段：**

| 输出字段 | 来源列 |
|---|---|
| `time` | Time |
| `severity` | Severity |
| `module` | Logbook，没有时用模块名 |
| `id` | ID |
| `entered_by` | Entered by |
| `text` | ASCII Data，为空时退回 Description |
| `record_id` | RecordID |

**级别映射：**
- info、information、success、notice、debug 都映射为 info；
- warning 映射为 warning；
- error、fatal 都映射为 error；
- 其他值映射为 info，并记一条 warning。
- 【已实测】AS6 ARsim 实测出现 `Info`、`Success`、`Warning`，均命中上述映射表，无未知级别。

**排序：** Time 是 ISO 格式，可以直接按字符串排序，倒序。

## 附录 G：旧实现参考索引（`git show pre-lean:<路径>`）

| 阶段 | 文件 | 可以参考的内容 |
|---|---|---|
| 2 | `src/br_plc_toolchain/cli/exit_codes.py` | 旧版的退出码分类 |
| 3 | `config/toolchains/toolchains.json`、`src/br_plc_toolchain/config/toolchains.py` | 旧版的工具链路径 |
| 4 | `src/br_plc_toolchain/policy/runtime.py` | 内置禁写名单、名单匹配方式 |
| 5 | `src/br_plc_toolchain/services/as_build.py` | 汇总行解析、511 补救的完整实现 |
| 6 | `tools/plc_logger_read.py`（`execute_pvitransfer_silent`）、`scripts/windows/invoke-pvitransfer-silent.ps1` | PVITransfer 的完成判定 |
| 6、10 | `tools/plc_toolchain.ps1`（`New-ProbePil`、`Get-PviCommandValue`、`Get-PackageInfo`、`Test-DownloadSafety`、`Invoke-Download`） | 探测、包信息、下载检查和执行 |
| 7 | `tools/mcp_server/arsim_provision.py`、`tools/mcp_server/arsim_registry.py` | ARsim 的安装和启动、进程路径校验、BREAKAWAY |
| 8 | `src/br_plc_toolchain/backends/pvi/worker.py`、`c_batch.py`（`_Win32Event`、`drain_pvi_events`）、`cyclic_trace.py`、`values.py` | PVI 对象的用法、事件泵、订阅、值的转换 |
| 8 | 本机 `.venv\Lib\site-packages\pvi\pvi_objects\`（pvipy 源码，如果还在） | 只用来对照附录 A，不要复制 |
| 9 | `src/br_plc_toolchain/daemon/client.py`（约第 280 行起） | daemon 的分离启动方式 |
| 11 | `tools/plc_logger_read.py`（`_split_csvx_row`、`_parse_csvx_rows`、`SEVERITY_RANKS`、`DEFAULT_DIAGNOSTIC_MODULES`） | csvx 解析 |
| 12 | `src/br_plc_toolchain/services/cotrace.py` | CoTraceAgent 接口和各种代码表 |

## 附录 H：阶段成果文件模板

```markdown
# 阶段 NN：<名称> — 成果

- 日期：YYYY-MM-DD
- 状态：完成 / 阻塞
- 提交说明：refactor(lean): stage NN <slug>

## 1. 完成内容
（按计划中的任务编号逐条说明，未做的写明原因）

## 2. 文件变更
| 文件 | 新增/修改/删除 | 行数 |

## 3. 验收记录
（逐条列出计划中的验收项：执行的命令、关键输出摘录、结论 PASS/FAIL）

## 4. 单元测试
（命令、用例数、结果）

## 5. 偏差与发现
（与计划不一致的地方、实测得到的新事实、对附录的修改）

## 6. 清理检查
（本阶段启动的 ARsim、daemon、PVITransfer 是否都已停止；阶段 0 记录的进程是否都还在）

## 7. 遗留问题
```

## 附录 I：清单

### I.1 阶段 1 之后的跟踪文件（不含 `docs/archive/`）

如果阶段 1 的成果文件已经写好，还要再加上 `docs/plans/stage-01-prune.md`。

```text
.agents/skills/br-plc-toolchain/SKILL.md
.gitignore
README.md
docs/plans/plan.md
docs/plans/stage-00-baseline.md
plc-cli.cmd
pyproject.toml
src/br_plc_toolchain/ext/cotrace_agent/CoTraceAgent.st
src/br_plc_toolchain/ext/cotrace_agent/CoTraceAgent.typ
src/br_plc_toolchain/ext/cotrace_agent/CoTraceAgent.var
```

### I.2 测试工程速览

| | `_AS/as6` | `_AS/as4` |
|---|---|---|
| 工程文件 | `base_prj.apj`（AS 6.7.0.187，WorkingVersion 6.5） | `SD_SMA_SCADA_DEMO.apj`（AS 4.12.6.106） |
| 配置 | `Config1`，CPU 目录 `PC`，`LastUser.set` 里的当前配置也是 `Config1` | `Config1`、`Config2`、`cp1586`、`PC3100`；仿真用 `cp1586`，CPU 是 5APC3100.KBU2-000 |
| 测试 IP | 127.0.0.2 | 127.0.0.3（阶段 13 时修改 `Hardware.hw`） |
| 可用变量 | 全局结构体 `gScaleTest`，由任务 `ScaleTest` 每个周期更新 | `gSmaPart11Ctrl`（结构体，由 `SmaPart11Task` 周期写 `Enable` 和 `AutoAck`）、`gDataSQLOperate`、`guiDBHeartBeat` |
| 预期值 | `Parameters` 初始化为 InMin=0、InMax=100、OutMin=0、OutMax=10、ClampEnable=TRUE。`Enable` 出现上升沿后：`Input=50` 时 `Output=5.0`；`Input=150` 时 `Output=10.0` 且 `Clamped=TRUE`。`CycleCount` 每个周期加 1 | `gSmaPart11Ctrl` 展开为 139 个叶子成员，`Enable=true`、`AutoAck=true`、`ExtErrorId=0`（可读写）；周期变化变量 `LoadCtrl:uiTick` 以 10 ms 周期在 0..99 递增 |
