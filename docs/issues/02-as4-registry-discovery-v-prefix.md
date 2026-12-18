# 2. Issue: AS4.10 无法经注册表发现，只能靠兜底目录

- **状态**：Open
- **记录日期**：2026-12-18
- **来源**：AS4.10 支持测试 3.2（`docs/as410_test/as410-test-results.md`，问题 P1）
- **影响范围**：`plc-cli` 发现 AS4 各次版本的 `BR.AS.Build.exe`

## 现象描述

本机 AS4.10 装在 `C:\BrAutomation\AS410`，`toolchain.json` 的 `builds` 中能出现 `4.10`，但只是因为 `C:\BrAutomation` 恰好在兜底目录列表里。注册表路径实际上没有命中 AS4.10。若 AS4.10 装在其他非默认目录（如 `D:\BrAutomation`），将完全发现不了，`--as-version 4.10` 会报 `TOOLCHAIN_NOT_FOUND`。

## 根因分析

- **位置**：`src/br_plc_toolchain/toolchain.py` 第 146 行（`_find_build_exes`）
- **现状**：
  ```python
  reg_roots = _read_uninstall_locations("Automation Studio 4")
  ```
- **问题**：AS4.10 卸载项的 `DisplayName` 是 `Automation Studio V4.10`（带 `V`），不匹配前缀 `Automation Studio 4`；AS4.12 的 `DisplayName` 不带 `V`，所以能命中。

## 建议修复方案

1. `_find_build_exes(4)` 同时用 `Automation Studio 4` 与 `Automation Studio V4` 两个前缀读取卸载项，合并去重。
2. 补充单元测试：mock `_read_uninstall_locations`，验证 `V4.10` 前缀的安装目录能进入 `builds`。
