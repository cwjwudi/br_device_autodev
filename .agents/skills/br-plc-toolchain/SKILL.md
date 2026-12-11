---
name: br-plc-toolchain
description: Build, deploy, inspect, trace, and verify B&R Automation Studio PLC projects on ARsim or an explicitly authorized test PLC using the public br-plc-toolchain CLI (plc-cli.cmd) and PviClient Python SDK.
---

# B&R PLC Toolchain (CLI + PviClient Skill)

## 1. Entry Points & Lazy Daemon

- **CLI launcher**:
  - Inside the toolchain repo: `.\plc-cli.cmd <subcommand> ... --json`
  - Inside a downstream business project (installed via `install-skill`): `.\.agents\skills\br-plc-toolchain\scripts\plc-cli.cmd <subcommand> ... --json` (or see `references/local-toolchain.md` / `BR_PLC_TOOLCHAIN_ROOT`).
- Always pass `--json` for structured output and inspect exit codes (`0` OK, `1` runtime/toolchain error, `2` validation/config error, `3` policy/confirmation denied, `4` lock/rate-limit/busy conflict, `5` timeout/PVI unavailable, `6` daemon error).
- **Lazy Local Daemon**: CLI commands automatically start a local `127.0.0.1` token-authenticated daemon that reuses subprocess-isolated PVI workers (AS4/PVI4 and AS6/PVI6 coexist in one daemon without restarts) and active Trace/Download state per `(project_root, target)`, auto-exits after 15 minutes idle, and auto-restarts on code updates. Manage with `daemon status | restart | stop`, or pass `--no-daemon` for one-off direct diagnostics / CI.

## 2. Standard Project & Deployment Workflow

1. **Inspect & Configure**:
   - Inspect topology & static XML/reference integrity first (and after editing `.pkg`/`.prg`/`Cpu.sw`):
     `plc-cli inspect -p <project_dir> --json`
   - Read project `br-auto-dev.json` (never guess target/IP/toolchain). If missing, preview then write:
     `plc-cli init -p <project_dir> --json` -> `plc-cli init -p <project_dir> --execute --json`
   - Validate environment & local tools:
     `plc-cli validate -p <project_dir> -t arsim --json` and `plc-cli doctor -p <project_dir> -t arsim --json`
2. **Build & Package**:
   - `plc-cli build -p <project_dir> -t arsim --ruc --json` (runs in pure Python; cross-project concurrent builds automatically queue via `global:as_build` to prevent AS `9207` collisions, returning retryable `BUILD_QUEUE_TIMEOUT` if the queue budget expires).
3. **ARsim Provisioning vs Start, or RUC Download**:
   | Command | When to use | Key flags |
   |---|---|---|
   | `arsim provision` | Fresh isolated `codex-arsim` from RUC (clean state, safe `list/stop/restart/clean`) | `--readiness run` (or `--ensure-run`), `--replace-existing`, `--foreground`, `--timeout 180`, `--execute` |
   | `arsim start` | Reuse/launch project's existing `ar000loader.exe` | `--readiness process\|runtime\|run\|application`, `--ensure-run`, `--foreground`, `--execute` |
   - Check free slots first: `plc-cli arsim occupancy --json`, then `plc-cli arsim provision -p <project_dir> -t arsim --readiness run --execute --json` (use `--foreground` in job-scoped shells that kill child processes on exit).
   - Update existing target: `plc-cli download check -p <project_dir> -t <target> --json` -> review identity/warnings -> `plc-cli download run -p <project_dir> -t <target> --request-id <id> --execute --json` (add `--async` for non-blocking submit, poll via `plc-cli download result --request-id <id> --json`).
   - AS4 uses `SimulationIPAddress` (default `127.0.0.1`); fix simulation config and rebuild if it differs. Never take over or stop another project's occupied IP.
4. **Online Verification, Diagnostics & Recovery**:
   - Variable syntax: global `--name gAlive` (no `--scope` needed) or task `--name Main:eState`.
   - Batch read/write: `plc-cli runtime read-batch -p <dir> -t arsim Main:eState gAlive --json` and `plc-cli runtime write-batch -p <dir> -t arsim --set Main:bStart=true --execute --json`.
   - Logs & audit: `logger read --mode aggregate --min-severity warning`, `plc-cli audit show <attempt_id> --json`, `plc-cli logs tail --kind daemon --lines 50 --json`.
   - Recover from `SERVICE` mode on ARsim / authorized test PLC: `plc-cli runtime control -p <project_dir> -t <target> --action warmstart --execute --json`.

## 3. Interface Selection

1. **Interactive single/batch queries, writes, logs, build, deploy**: Use `plc-cli ... --json` (`runtime read`, `runtime read-batch` up to 128 vars, `runtime write`, `runtime write-batch` up to 20 vars, `runtime info --expand`, `runtime vars`).
2. **Short asynchronous tracing (down to 5 ms, up to 128 vars) & PLC Ring Buffer**: Use `plc-cli trace start` (optional `--sampling-mode auto|cyclic_push|async_batch|polling_fast`; `auto` selects ANSL `cyclic_push` for `<=50 ms` with `>=4` vars and Win32 `hEvent` async C-API batch read otherwise; set `BR_PLC_PVI_BATCH_MODE=serial` to force legacy serial reads) -> trigger via write -> `trace status` -> `trace stop` / `trace read`. For deterministic `<=1 ms` waveforms, use `PviClient.collect_ring_buffer(RingBufferSpec(...))` with `docs/examples/plc_ring_buffer_template.st`.
3. **Multi-step closed-loop orchestration & automated regression**: Write a standalone Python script using the public SDK (`from br_plc_toolchain import PviClient, ScenarioRunner`) run with the toolchain `.venv/Scripts/python.exe`. After fixing and verifying a complex state machine, persist the verification as a reusable `ScenarioRunner` script (auto-trace, auto-logger snapshot on failure, `finally` variable restore, JSON + Markdown reports; see `docs/examples/scenario_regression_template.py`).

## 4. Non-Negotiable Safety & Isolation Rules

- **NEVER** import, inspect, or reflect private internals from `tools.mcp_server.toolchain` (such as `TOOLS`, `_RUNTIME_SERVICE`, `_TRACE_MANAGER`). Use only `plc-cli.cmd` (or `python -m br_plc_toolchain`) and `from br_plc_toolchain import PviClient`.
- **Target & Policy Boundaries**: Strictly obey `br-auto-dev.json` (`role`, `write_policy`, `write_blacklist` / `write_whitelist`) and project `AGENTS.md`. State-changing actions require explicit `--target` and `--execute`. `production` targets permanently deny writes, downloads, and runtime control. Safety objects, Safety logger modules, and unauthorized physical I/O are always blocked.
- **No Implicit Authorization**: Never infer physical PLC authorization from ARsim permission. Never bypass a failed download safety check. After timeouts or unknown transfer states, inspect target state and `download result` / logs before retrying.
- Report build, deployment, PVI/runtime, and application verification results separately, including logs and limitations.

## 5. On-Demand Reference Docs

Read only when needed:
- `references/cli-commands.md` — full CLI subcommand & option reference, write value syntax, exit codes.
- `references/pvi-sdk-recipes.md` — `PviClient` closed-loop template, chunked reads, JSONL trace analysis.
- `references/safety-and-policy.md` — `br-auto-dev.json` rules, ARsim occupancy/ownership, download recovery.
