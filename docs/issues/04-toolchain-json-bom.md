# 4. Issue: 带 BOM 的 `toolchain.json` 被视为无效并整体重写

- **状态**：Open
- **记录日期**：2026-12-18
- **来源**：AS4.10 支持测试 3.4（`docs/as410_test/as410-test-results.md`，问题 P3）
- **影响范围**：`toolchain.json` 的读取与缓存，以及其中用户自定义的 `daemon` 等配置

## 现象描述

用 PowerShell `Set-Content -Encoding utf8`（Windows PowerShell 5.1 默认写 BOM）或记事本编辑 `toolchain.json` 后，下次运行 `plc-cli` 时文件被当成无效，重新发现工具链并整体覆盖写回。`daemon` 段等手工修改的值被重置为默认值，且没有任何警告。

测试中这一点还造成了一次假通过：手工改坏的 `builds` 路径被直接丢弃，看起来像"自动修复"，实际是整个文件被重写。

## 根因分析

- **位置**：`src/br_plc_toolchain/toolchain.py` 第 303 行（`_load_config`）
- **现状**：
  ```python
  data = json.loads(cfg_path.read_text(encoding="utf-8"))
  ```
- **问题**：`utf-8` 解码会保留 BOM（`\ufeff`），`json.loads` 抛 `JSONDecodeError`，被吞掉后返回 `None`，上层按"无配置"处理并重写。

## 建议修复方案

1. `_load_config` 改用 `encoding="utf-8-sig"`。
2. 文件存在但解析失败时，不要静默覆盖：至少输出警告，或先备份为 `toolchain.json.bak` 再重写。
3. 补充单元测试：带 BOM 的配置能正确读取，`daemon` 段保持不变。
