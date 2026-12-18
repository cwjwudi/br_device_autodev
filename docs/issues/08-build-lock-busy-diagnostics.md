# 8. Issue: `BUILD_BUSY` 不说明锁的持有者，等待时间固定

- **状态**：Open
- **记录日期**：2026-12-18
- **来源**：AS4.10 支持测试 4.3
- **影响范围**：本机多个会话/工程共用 `plc-cli` 时的 `build`

## 现象描述

测试 4.3 构建时返回：

```
BUILD_BUSY: Another build is currently in progress
hint: Wait and retry
```

实际是本机另一个会话在构建另一个工程（全局锁 `%LOCALAPPDATA%\br-plc\build.lock`）。错误中没有持有者信息（PID、工程、开始时间），只能靠进程列表猜是谁、何时结束；最长只等 60 s，长构建期间调用方只能自己轮询重试。

## 根因分析

- **位置**：`src/br_plc_toolchain/build.py` 第 40–58 行（`build_lock`）、第 245 行（`build_lock(timeout=min(timeout, 60.0))`）
- **问题**：
  - 锁文件只写了一个占位字节，没有记录持有者；
  - 等待上限固定为 `min(timeout, 60.0)`，与构建本身的 `timeout`（默认 900 s）脱节，且不可配置。

## 建议修复方案

1. 获得锁后把持有者信息（PID、工程路径、config、开始时间）写到旁路文件（如 `build.lock.json`），`BUILD_BUSY` 时读出并放进错误信息/`data`。
2. 增加 `--wait-lock <秒>`（或沿用构建 `timeout`），让调用方选择排队等待而不是立即失败。
3. 持有者 PID 已不存在时，在信息中注明（锁由 `msvcrt.locking` 持有，进程退出会自动释放，正常不会残留）。
4. 补充单元测试：锁被占用时错误中含持有者信息。
