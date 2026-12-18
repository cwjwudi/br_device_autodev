# 6. Issue: loader 提前退出时 `SIM_START_TIMEOUT` 信息误导

- **状态**：Open
- **记录日期**：2026-12-18
- **来源**：AS4.10 支持测试 8.1（`docs/as410_test/as410-test-results.md`，问题 P10）
- **影响范围**：`plc-cli sim start` 的失败诊断

## 现象描述

as4 工程首次 `sim start` 约 14 s 就失败，报错：

```
SIM_START_TIMEOUT: ARsim did not listen on 127.0.0.3:11169 within 180.0s
log_tail: []
```

实际并未等满 180 s，而是 `ar000loader.exe` 自己提前退出了。错误中既没有 loader 的退出码，也没有已用时间，`AR000log.txt` 还没来得及写入，`log_tail` 为空，无法判断原因。重试后成功，首次失败的根因至今未知。

## 根因分析

- **位置**：`src/br_plc_toolchain/sim.py` 第 290–305 行（`sim_start`）
- **现状**：
  ```python
  if proc.poll() is not None:
      break
  ...
  if not ready:
      raise PlcError("SIM_START_TIMEOUT", f"ARsim did not listen on ... within {timeout}s", ...)
  ```
- **问题**：loader 退出与真实超时走同一个错误分支、同一条信息。

## 建议修复方案

1. 区分两种失败：
   - loader 退出：新错误码（如 `SIM_LOADER_EXITED`）或在信息中写明 `ar000loader exited with code X after Y s`；
   - 真实超时：保留原信息，附上已用时间。
2. 两种情况都附带 runtime 目录内容概要（是否只有 exe 与 `Transfer\artransfer.br`），便于判断是安装不完整还是启动失败。
3. 考虑把 loader 的 stdout/stderr 重定向到 runtime 目录下的日志文件，作为 `AR000log.txt` 为空时的补充诊断。
4. 补充单元测试：mock 一个立即退出的进程，断言错误信息含退出码且不含 "within 180"。
