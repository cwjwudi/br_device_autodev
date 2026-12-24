# plc-cli 命令参考

入口：`.\plc-cli.cmd <命令> [选项]`

> **Windows Python 调用提示**：`plc-cli` 实际入口为 `plc-cli.cmd`，直接 `subprocess.run(["plc-cli", ...])` 会触发 `[WinError 2]`。在 Python 中应使用 `shutil.which("plc-cli")` 解析完整路径，或显式传入 `plc-cli.cmd`（或复用下游封装）。

## 全局选项（可置于任意位置）

- `-p, --project PATH`：工程目录或 `.apj` 文件，默认从当前目录向上查找。
- `--config NAME`：AS 配置名。解析顺序：`--config` → `br-auto-dev.json` → `LastUser.set` → 唯一配置。
- `-t, --target NAME`：`br-auto-dev.json` 中的目标名。
- `--ip ADDR`：临时目标 IP，覆盖 `-t`（`127.0.0.0/8` 视为 `arsim`，其余视为 `unknown`）。
- `--pvi {4,6}`：无工程时指定 PVI 家族，默认优先 PVI6。
- `--json`：输出 JSON 信封（watch 模式为 JSONL + 结尾信封）。
- `--timeout SECONDS`：覆盖命令默认超时。
- `-h, --help`：显示帮助。
- `--version`：显示版本、Python 路径与 AS/PVI 工具链发现结果。

## 构建与仿真

### `build`

```powershell
.\plc-cli.cmd build [-p PATH] [--config NAME] [--rebuild] [--ruc] [--sim] [--as-version VER] [--wait-lock SECONDS]
```

- 默认超时：900 s；`--wait-lock` 控制等待全局构建锁的秒数（默认 `min(timeout, 60)`），锁被占用时返回 `BUILD_BUSY` 及持有者信息（PID、工程、配置、开始时间）。
- 取全局构建锁后执行 `BR.AS.Build.exe`，AS6 下打 RUC 包遇到 `error 511` 自动补救。
- 返回：`config`、`cpu`、`errors`、`warnings`、`security_risks`、`diagnostics`（最多 50 行）、`log`、`ruc`（`--ruc` 时）、`duration_s`。

### `sim start` / `sim stop` / `sim status`

```powershell
.\plc-cli.cmd sim start [-p PATH] [--config NAME] [-t TARGET | --ip ADDR] [--foreground]
.\plc-cli.cmd sim stop  [-p PATH] [--config NAME] [-t TARGET | --ip ADDR]
.\plc-cli.cmd sim status
```

- `sim start`（默认超时 180 s）：要求目标为 `arsim` 且 RUC 包为仿真包，安装并启动 ARsim 后等待 `<ip>:11169` 就绪。`--foreground` 阻塞到 Ctrl+C 后自动停止。
- `sim stop`（默认超时 30 s）：仅停止由 `plc-cli` 启动且 PID/路径校验通过的实例。
- `sim status`（默认超时 10 s）：列出记录的全部 ARsim 实例状态（`alive`、`listening`）并清理已失效记录。

## 下载与日志

### `transfer`

```powershell
.\plc-cli.cmd transfer [-p PATH] [--config NAME] [-t TARGET | --ip ADDR] [--package ZIP] [--execute]
```

- 默认超时：300 s。
- 不加 `--execute` 时仅读取 RUC 包信息、探测目标并执行安全/兼容性校验（`executed: false`）。
- 加 `--execute` 时通过 `PVITransfer.exe` 下载，完成后再次探测并通知 daemon 失效旧连接。

### `logger read`

```powershell
.\plc-cli.cmd logger read [-p PATH] [-t TARGET | --ip ADDR] [--module NAME]... [--level info|warning|error] [--count N] [--redact-paths | --no-redact-paths]
```

- 默认超时：120 s；默认读取 `$arlogsys` 与 `$arlogusr`，默认返回最近 50 条（按时间倒序）。
- 默认开启路径脱敏（`--redact-paths`），将返回结果及错误 `data` 中 `file` / `log` 字段的本机用户目录前缀替换为 `<LOCALAPPDATA>` / `<HOME>`（其他绝对路径仅保留 `br-plc\...` 相对标识或文件名）；如需本机调试用原始绝对路径，可加 `--no-redact-paths`。
- 模块名包含 `safe`（不区分大小写）一律拒绝（退出码 3）。

## 在线控制器与变量（经 daemon）

### `plc info`

```powershell
.\plc-cli.cmd plc info [-p PATH] [-t TARGET | --ip ADDR] [--pvi 4|6]
```

- 默认超时：30 s。
- 返回：`ip`、`role`、`pvi`、`cpu_type`、`ar_version`、`run_state`（`RUN`/`SERV`/`DIAG`/`BOOT`/`UNKNOWN`）、`status`、`tasks`、`cpu_info`。

### `plc restart`

```powershell
.\plc-cli.cmd plc restart warm|cold [-p PATH] [-t TARGET | --ip ADDR] [--pvi 4|6] [--execute]
```

- 默认超时：120 s。
- 加 `--execute` 时通过 PVI 写 `ST=WarmStart` 或 `ST=ColdStart`（失败时退回 PIL），等待控制器恢复，返回 `before`、`after`、`elapsed_s`。

### `var list`

```powershell
.\plc-cli.cmd var list [TASK] [--filter GLOB] [-p PATH] [-t TARGET | --ip ADDR] [--pvi 4|6]
```

- 默认超时：30 s。不带 `TASK` 列全局变量，带 `TASK` 列任务变量；`--filter` 为区分大小写的 fnmatch。

### `var read`

```powershell
.\plc-cli.cmd var read VAR... [--watch] [--interval MS] [--duration S] [--count N] [-p PATH] [-t TARGET | --ip ADDR] [--pvi 4|6]
```

- 变量语法：全局变量 `name`，任务变量 `Task:name`，成员与下标直接拼接（如 `gScaleTest.Parameters.InMin`、`Main:arr[3]`）。
- **JSON 返回结构**：单次读（默认超时 30 s，多变量批量异步读取，但不保证同一 PLC 周期；需要同周期数据请整体读一个数组）将值放在 `data.values[var_name]`（而非 `data.value`），类型放在 `data.types[var_name]`，错误放在 `data.errors[var_name]`。结构体自动展开为叶子成员（上限 256 个）；任一变量失败则 `ok: false`（退出码 1），同时在 `data.values` 中返回成功部分。
- **禁止轮询反模式**：不要在脚本循环中反复启动单次 `plc-cli var read` 做采样（进程启动开销会把间隔拖到约 `0.67 ~ 0.77 s`），连续监控应改用 `var read --watch --interval MS --duration S --json`。
- **`--watch` 边界与三档分工**：
  - 单次读写：`var read` / `var write --execute`。
  - 连续监控：`var read --watch`（默认 `--interval 100` ms，最小 1 ms；到达 `--duration`、达到 `--count`、Ctrl+C 或目标断开时结束）。底层经 daemon 长连接为每个叶子建立 PLC 事件变量订阅（`AT=re` + `RF={interval}` + `EV=ed`），由 PLC 按 `--interval` 检查变化（实际最快约 11 ms，会占用 PLC 空闲时间），是**变化触发、逐叶子推送、非同周期原子快照**。
  - 高速确定性轨迹 / 同周期对齐：`cotrace` 或在 PLC 侧做周期锁存。
- `--watch --json` 先逐行输出样本 JSON（`{"t": ..., "var": ..., "value": ...}`），最后一行输出 `ok: true` 的汇总信封。

### `var write`

```powershell
.\plc-cli.cmd var write VAR=VALUE... [--execute] [-p PATH] [-t TARGET | --ip ADDR] [--pvi 4|6]
```

- 默认超时：30 s。按第一个 `=` 拆分；`VALUE` 先按 JSON 解析，失败时按字符串处理并按目标变量类型转换。
- **默认预演契约**：不加 `--execute` 时仅完成类型/可写性/策略预检，返回 `ok: true` 且 `data.executed: false`（含 `data.planned`），不会真正写入控制器；加 `--execute` 后才逐个写入并回读校验（返回 `data.executed: true` 与 `data.results`）。
- 写结构体本身报 `STRUCT_WRITE_UNSUPPORTED`（退出码 2），需逐个写叶子成员。
- 所有变量先完成预检，任一失败则全部不写。

## Daemon 管理

```powershell
.\plc-cli.cmd daemon status
.\plc-cli.cmd daemon stop [--pvi 4|6]
```

## CoTrace 扩展（`ext/cotrace.py`）

```powershell
.\plc-cli.cmd cotrace status [--agent gCoTraceAgent] [-p PATH] [-t TARGET | --ip ADDR]
.\plc-cli.cmd cotrace run DP... --duration S [--sample-time S] [--task-class N] `
  [--trigger DP --condition NAME --threshold X --window X] `
  [--file-device USER] [--file-name NAME] [--fetch-dir DIR] `
  [--local-user-dir DIR | --ftp HOST [--ftp-user U] [--ftp-password P] [--ftp-dir D]] `
  [--agent gCoTraceAgent] [--execute]
.\plc-cli.cmd cotrace parse CSV [--jsonl OUT]
```

- `cotrace status`：读取 PLC 侧 `CoTraceAgent` 状态；工程未部署代理时会提示部署 `src/br_plc_toolchain/ext/cotrace_agent/`。
- `cotrace run`：遵循与 `var write` 相同的策略检查与 `--execute` 预演语义。
- `cotrace parse`：离线解析 `CoTraceDataSaveCsv` 生成的 CSV，可选导出 JSONL。
