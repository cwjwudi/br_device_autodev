# 5. Issue: `PC_any` 工程 transfer 总是报 CPU mismatch 误报

- **状态**：Open
- **记录日期**：2026-12-18
- **来源**：AS4.10 支持测试 7.1 / 7.2（`docs/as410_test/as410-test-results.md`，问题 P9）
- **影响范围**：`plc-cli transfer` 对 `PC_any`（AR000 / ARsim）工程的下载前检查

## 现象描述

as410 工程（`PC_any`，AR000）每次 transfer 都带警告：

```
CPU mismatch: target=1A4000.00, package=['PC']
```

ARsim 上报的 `cpu_type` 是 HardwareID `1A4000.00`，而 RUC 包里只有订货号 `PC`（`compatible_cpu_code` 为空），两者永远不相等。

目前 `arsim` 角色只警告、不拦截，但：
- 每次都出现的警告会让真正的 CPU 不匹配被忽略；
- 对非 `arsim` 角色（如 `test` 角色接真实 PC）此分支是 `_deny`，若真实 PC 上报值同样与 `PC` 不一致，会直接拒绝下载（未验证）。

as6 工程同为 `PC_any`，需确认是否存在同样的警告。

## 根因分析

- **位置**：`src/br_plc_toolchain/policy.py` 第 60–65 行（`check_download`）
- **现状**：
  ```python
  pkg_cpus = [... for k in ("order_number", "compatible_cpu_code") ...]
  if probe_cpu and pkg_cpus and not any(probe_cpu.lower() == c.lower() for c in pkg_cpus):
  ```
- **问题**：只做字符串精确比对，没有考虑 `PC_any` 订货号与 ARsim HardwareID 的对应关系。

## 建议修复方案

1. 包的 `cpu_type` 为 `AR000`（仿真包）且目标为 `arsim` 时，跳过 CPU 比对；或把 `1A4000.00` 视为 `PC` 的等价值（`PC_any.hwx` 中 `<Runtime ... AutomationRuntime="AR000" HardwareID="1A4000.00">`）。
2. 非 `arsim` 角色的 `PC_any` 行为先在真实设备上确认，再决定是否放宽。
3. 补充单元测试：`PC_any` 仿真包 + ARsim 探测结果不产生 CPU mismatch 警告。
