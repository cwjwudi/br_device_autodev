# plc-cli 命令参考

入口：`.\plc-cli.cmd <命令> [选项]`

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
- 同步读（默认超时 30 s）：结构体自动展开为叶子成员（上限 256 个）；任一变量失败则 `ok: false`（退出码 1），同时在 `data.values` 中返回成功部分。
- `--watch`：按刷新周期 `--interval`（默认 100 ms，最小 1 ms）订阅变化，到达 `--duration`、达到 `--count`、Ctrl+C 或目标断开时结束。

### `var write`

```powershell
.\plc-cli.cmd var write VAR=VALUE... [--execute] [-p PATH] [-t TARGET | --ip ADDR] [--pvi 4|6]
```

- 默认超时：30 s。按第一个 `=` 拆分；`VALUE` 先按 JSON 解析，失败时按字符串处理并按目标变量类型转换。
- 写结构体本身报 `STRUCT_WRITE_UNSUPPORTED`（退出码 2），需逐个写叶子成员。
- 所有变量先完成类型/可写性/策略预检，任一失败则全部不写；加 `--execute` 时逐个写入并回读校验。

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
