---
name: br-plc-toolchain
description: B&R Automation Studio (AS4/AS6) and PVI zero-dependency CLI toolchain (`plc-cli`) for build, ARsim, transfer, online PLC/var access, logger, and CoTrace.
---

# br-plc-toolchain (`plc-cli`)

使用 `.\plc-cli.cmd`（推荐始终加 `--json` 便于程序解析）操作 B&R AS4/AS6 工程与 PLC。完整命令见 [references/cli-commands.md](references/cli-commands.md)，安全规则见 [references/safety.md](references/safety.md)。

## 高频操作规则

1. **先 build 再 sim**：启动仿真前必须先生成最新仿真 RUC 包：
   ```powershell
   .\plc-cli.cmd build -p <proj> --sim --ruc --json
   .\plc-cli.cmd sim start -p <proj> --json
   ```
   AS4 工程修改 `Hardware.hw` 中的仿真 IP（`SimulationIPAddress`；`PC_any` 为 `IF3` 的 `InternetAddress`）后也必须重新构建，否则 `sim start` 会拒绝启动。
2. **所有变更类命令默认是预演（返回 `ok: true` 且 `executed: false`），真正执行必须加 `--execute`**：
   - `var write VAR=VAL... --execute`
   - `plc restart warm|cold --execute`
   - `transfer --execute`
   - `cotrace run ... --execute`
   不确定影响时先不加 `--execute` 预检（退出码 0 表示通过，3 表示策略拒绝）。不要仅看 `ok: true` 就认为写入或下载已生效，务必确认 `data.executed === true`。
3. **禁止在脚本循环中反复启动单次 `var read` 做轮询；连续观测请用 `--watch`（并带 `--duration` 或 `--count`）**：
   ```powershell
   .\plc-cli.cmd var read <var> --watch --interval 100 --duration 5 -p <proj> --json
   ```
   反复拉起子进程会叠加进程启动开销（实测间隔约 0.67 ~ 0.77 s），应按三档场景选工具：
   - **单次读写**：`var read` / `var write --execute`；
   - **连续监控**：`var read --watch`（底层经 daemon 长连接使用 PLC 事件变量 `AT=re` + `RF={interval}` + `EV=ed`，实际最快约 11 ms 一次，**变化触发、逐叶子推送、非同周期原子快照**）；
   - **高速确定性轨迹 / 同周期对齐**：`cotrace` 或在 PLC 侧做周期锁存。
4. **关键 JSON 与调用契约**：
   - `var read --json`：变量值位于 `data.values[var_name]`（不是 `data.value`），类型在 `data.types[var_name]`，失败项在 `data.errors[var_name]`。
   - Windows 上 Python 调用：`subprocess.run(["plc-cli", ...])` 会报 `[WinError 2]`（实际入口是 `plc-cli.cmd`），请先用 `shutil.which("plc-cli")` 解析或直接传 `plc-cli.cmd` 路径（或复用下游封装）。
5. **ARsim 启动后进入 `SERV` 状态时，执行温重启**：
   先用 `plc info` 检查 `run_state`；若为 `SERV`，执行：
   ```powershell
   .\plc-cli.cmd plc restart warm --execute -p <proj> --json
   ```
6. **绝不触碰非本次启动的 ARsim 或 PVI 管理器**：
   - 只用 `plc-cli sim stop -p <proj>` 停止自己启动的仿真实例；
   - 严禁手动结束本机其他项目的 `ar000loader.exe`、`PviMan.exe`、`Pvi6Man.exe`；
   - 严禁对未经配置的非 `127.x` 实机 IP 执行写入、重启或下载。
7. **任务结束时清理资源**：
   验证完成后调用 `plc-cli sim stop -p <proj>` 与 `plc-cli daemon stop`，用 `sim status` / `daemon status` 确认无残留。

## 常见排错速查

- **退出码 3 (`POLICY_DENIED`)**：目标角色不允许或命中内置禁写名单，切勿绕过，检查 `br-auto-dev.json` 权限配置。
- **退出码 4 (`SIM_IP_OCCUPIED` / `BUILD_BUSY`)**：目标端口被外部进程占用或并发构建冲突；仿真应更换回环 IP（如 `127.0.0.2` / `127.0.0.3`）。
- **退出码 5 (`PVI_UNREACHABLE` / `PVI_TIMEOUT`)**：确认 ARsim/PLC 在线且本机对应版本的 `PviMan.exe` / `Pvi6Man.exe` 正常运行（试用版 2 小时后会锁定，需用户重启）。
- **调试 daemon 问题**：可临时在 `.data/toolchain.json` 中将 `daemon.no_daemon` 设为 `true`，在进程内直连 PVI 排查。
