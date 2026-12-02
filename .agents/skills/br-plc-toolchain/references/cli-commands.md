# CLI Command Reference (`plc-cli.cmd`)

All commands accept global flags either before or after the subcommand:
- `--json`: emit strictly valid JSON to stdout.
- `--no-daemon`: run directly in-process (bypass local daemon; ideal for single diagnostics or CI).
- `--daemon-dir <DIR>` / `--idle-timeout <SEC>`: override daemon state dir or idle timeout (default `900s`).

Common project flags: `-p/--project <DIR|.apj>`, `-t/--target <NAME>`, `--config <CFG>`, `--toolchain <ID>`, `--toolchains-path <PATH>`, `--targets-path <PATH>`, `--timeout <SEC>`.

## Exit Codes

| Code | Meaning | Typical `error_code` |
|---:|---|---|
| `0` | Success | — |
| `1` | Execution / toolchain / runtime failure | `TOOLCHAIN_ERROR`, `INTERNAL_ERROR` |
| `2` | CLI usage / schema / config error | `CLI_USAGE_ERROR`, `CONFIGURATION_ERROR`, `INVALID_TARGET_NAME` |
| `3` | Policy / safety / confirmation denied | `POLICY_DENIED`, `CONFIRMATION_REQUIRED`, `TOOL_DISABLED` |
| `4` | Lock / target protected / rate limit / busy / IP occupied | `LOCK_CONFLICT`, `DOWNLOAD_TARGET_PROTECTED`, `RATE_LIMITED`, `TRACE_ALREADY_RUNNING`, `ARSIM_IP_OCCUPIED` |
| `5` | Timeout or PVI connection unavailable | `TOOLCHAIN_TIMEOUT`, `PVI_OPERATION_TIMEOUT`, `PVI_CONNECTION_UNAVAILABLE`, `ARSIM_START_TIMEOUT`, `INSTALL_TIMEOUT` |
| `6` | Local daemon startup or transport error | `DAEMON_START_FAILED`, `DAEMON_UNAVAILABLE` |

## Daemon & Skill Management

```powershell
plc-cli daemon status --json
plc-cli daemon restart --json
plc-cli daemon stop --json

# Install this skill into a downstream PLC project (default: agents,gemini,codex,cursor)
plc-cli install-skill --project-dir C:\ws\p101_inmay_at --force --json
plc-cli install-skill --project-dir C:\ws\p101_inmay_at --targets agents cursor --force --json
```

## Project, Environment & Build

```powershell
plc-cli inspect -p <dir> [--include-files] [--no-check-integrity] --json
plc-cli init -p <dir> [--template arsim|test_plc_whitelist|test_plc_blacklist] [--ip <ip>] [--overwrite] [--execute] --json
plc-cli validate -p <dir> -t <target> --json
plc-cli doctor -p <dir> -t <target> --json
plc-cli targets -p <dir> --json

plc-cli build -p <dir> -t <target> [--ruc] [--timeout 300] --json
plc-cli package describe -p <dir> -t <target> [--package-path <zip>] --json

plc-cli lib find -p <dir> --symbol TcpOpen --json
plc-cli lib plan -p <dir> --library AsTCP [--version <ver>] --json
plc-cli lib add -p <dir> --library AsTCP [--version <ver>] [--no-rebuild] --execute --json
```

## ARsim Lifecycle

```powershell
plc-cli arsim occupancy [--addresses 127.0.0.1 127.0.0.2] --json
plc-cli arsim provision -p <dir> -t arsim [--replace-existing] [--readiness listening|runtime|run] [--ensure-run] [--foreground] [--timeout 180] --execute --json
plc-cli arsim list [-p <dir>] [-t arsim] [--run-id <id>] --json
plc-cli arsim stop -p <dir> -t arsim [--run-id <id>] --execute --json
plc-cli arsim restart -p <dir> -t arsim [--run-id <id>] --execute --json
plc-cli arsim clean [-p <dir>] [--keep-latest 2] --execute --json
plc-cli arsim start -p <dir> -t arsim [--readiness process|runtime|run|application] [--ensure-run] [--foreground] [--start-wait 3] --execute --json
```

## Probe & RUC Download

```powershell
plc-cli probe -p <dir> -t <target> --json
plc-cli download check -p <dir> -t <target> [--package-path <zip>] [--force-arsim-download] --json
plc-cli download run -p <dir> -t <target> --request-id dl-20261127-01 [--async] --execute --json
plc-cli download result --request-id dl-20261127-01 --json
```

## Offline Variable Catalog

```powershell
plc-cli var list -p <dir> [--offset 0] [--limit 200] --json
plc-cli var search -p <dir> [--query State] [--module Main] [--access read|write] [--limit 200] --json
```

## Online Runtime PVI & Control

Variable shorthand in `--name`: plain names (`--name gAlive`) default to global scope without requiring `--scope global`; colon-separated names (`--name Main:eState`) auto-parse into `scope=task, task=Main, name=eState`. Explicit `--scope global --name gAlive` and `--scope task --task Main --name bStart` also work.

```powershell
plc-cli runtime discover -p <dir> -t arsim --json
plc-cli runtime health -p <dir> -t arsim --json
plc-cli runtime tasks -p <dir> -t arsim --json
plc-cli runtime vars -p <dir> -t arsim [--scope task|global] [--task Main] [--pattern "*"] [--refresh] --json
plc-cli runtime info -p <dir> -t arsim --name Main:stCtrl [--expand] [--max-depth 3] [--max-fields 128] --json

plc-cli runtime read -p <dir> -t arsim --name gAlive --json
plc-cli runtime read -p <dir> -t arsim --name Main:eState --json
plc-cli runtime read-batch -p <dir> -t arsim Main:eState Main:bReady gAlive --json

# Single write (--value parses JSON literals: true, false, 42, 3.14; use --value-json for strict JSON)
plc-cli runtime write -p <dir> -t arsim --name Main:bStart --value true --execute --json

# Atomic-preflight batch write (up to 20 variables)
plc-cli runtime write-batch -p <dir> -t arsim --set Main:bStart=true --set Main:nSpeed=1200 --execute --json
plc-cli runtime write-batch -p <dir> -t arsim --writes-json '[{"variable":"Main:bStart","value":true}]' --execute --json
plc-cli runtime write-batch -p <dir> -t arsim --writes-file writes.json --execute --json

# Warmstart / Coldstart (production permanently denied)
plc-cli runtime control -p <dir> -t arsim --action warmstart --execute --json
```

## Asynchronous PVI Trace (Daemon-Persisted)

```powershell
plc-cli trace start -p <dir> -t arsim Main:eState gAlive --duration 15 --interval-ms 20 --json
plc-cli trace status --trace-id <trace_id> --json
plc-cli trace read --trace-id <trace_id> [--from-ms 0] [--to-ms 5000] [--max-samples 1000] [--downsample 1] --json
plc-cli trace stop --trace-id <trace_id> --json
```

## Logger, Reports, Audit & Logs

```powershell
plc-cli logger read -p <dir> -t arsim --mode aggregate --min-severity warning [--since-minutes 10] --json
plc-cli logger read -p <dir> -t arsim --logger-type System --logger-name '$arlogsys' --limit 20 --json

plc-cli report list [--limit 20] [--kind all|build|verification|io_test] [--status all|passed|failed] --json
plc-cli report show --path <report_filename> --json

plc-cli audit list [--limit 20] --json
plc-cli audit show <attempt_id> --json
plc-cli logs tail [--kind all|daemon|error|build] [--lines 50] [--file <rel_path_under_var>] --json
```
