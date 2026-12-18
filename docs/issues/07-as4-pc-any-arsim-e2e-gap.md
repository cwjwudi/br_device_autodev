# 7. Issue: AS4.12 + `PC_any` 的 ARsim IP 缺少端到端测试

- **状态**：Open
- **记录日期**：2026-12-18
- **来源**：AS4.10 支持测试 5.1 的后续分析（`docs/as410_test/as410-test-results.md`，问题 P7）
- **影响范围**：AS4 系列（4.10 / 4.12）`PC_any` 工程的 `sim start` 及默认 arsim 目标

## 背景

P7 已修复：AS4 `PC_any`（AR000）工程的 ARsim IP 取自 `IF3` 的 `InternetAddress`，不再读 `SimulationIPAddress`（`project.read_simulation_ip`、`policy.check_sim`）。

后续核对确认，问题根源在 ARsim loader 本身，而不在 AS 版本：

| | `PC_any` AR000 的 IP 来源 | `ar000loader.exe` 是否认 `-simulationIP=` |
|---|---|---|
| AS4.10 | IF3 `InternetAddress`（默认 127.0.0.1），AR000 无 `ArCfgGroupSimulation` | 否（loader 1.0.0.1，二进制中无该字符串） |
| AS4.12 | 与 4.10 相同（`PC_any.hwx`、`ArCfgCpuPC.xml`、`ArCfgEthAR000.xml` 一致） | 否（loader 1.0.0.1） |
| AS6 | sysconf 仍写 `IF3 /IP=127.0.0.1` | 是（loader 6.7.8），实际监听 plc-cli 传入的 IP |

所以 AS4.12 + `PC_any` 存在与 AS4.10 相同的问题；AS6 不受影响。

## 测试缺口

- as4 测试工程（AS4.12）用的是真实 CPU `5APC3100.KBU2-000`，IP 走 `SimulationIPAddress` → `CPUSIMULATION`，从未覆盖 `PC_any`。
- as6 工程虽是 `PC_any`，但 AS6 loader 认参数，不会暴露问题。
- 目前只有 as410 在真机上验证过 AS4 + `PC_any`；P7 修复按 AS4 系列判断，AS4.12 只有单元测试 `test_pc_any_arsim_ip_comes_from_if3` 覆盖。

## 其他遗留

- `sim.py` 仍向 AS4 loader 传 `-simulationIP=`，该参数在 AS4 上无效，容易让人误以为 IP 由 plc-cli 控制。可考虑只对 AS6 传，或在 AS4 上注释说明。
- AS4 `PC_any` 工程若 `IF3` 未配置 `InternetAddress`，ARsim 会绑 127.0.0.1，可能与本机其他 ARsim 冲突。`check_sim` 会拒绝，但 `sim start` 前没有提示"多个工程都在用 127.0.0.1"。

## 建议修复方案

1. 准备一个 AS4.12 `PC_any` 测试工程（如复制 as4 工程，CPU 换为 `PC_any`，`IF3.InternetAddress` 设为 127.0.0.5），在 `tests/e2e_local.py` 中增加一组：`build --sim` → `sim start` → `plc info`（确认 IP 为 127.0.0.5）→ `sim stop`。
2. 增加负向用例：`Hardware.hw` 只有 `SimulationIPAddress`、`IF3` 不同时，`check_sim` 应拒绝并给出指向 `IF3 InternetAddress` 的 hint。
3. 视情况调整 AS4 下 `-simulationIP=` 参数的传递。
