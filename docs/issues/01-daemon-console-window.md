# 1. Issue: 后台 daemon 启动及辅助子进程存在弹出黑屏控制台窗口隐患

- **状态**：Resolved (2026-12-18)
- **记录日期**：2026-12-16
- **影响范围**：Windows 环境下 `plc-cli` 后台 PVI daemon 启动及子进程清理

## 现象描述

启动或运行 `plc-cli` 后台 PVI daemon 时，在某些终端/GUI 宿主环境下存在弹出或闪现黑屏 `cmd` / 控制台窗口的风险。

> 注：排查时本机运行中的 `python.exe -m br_plc_toolchain __daemon__ pvi4` 未附带可见窗口，但代码中确实存在多处不符合 Windows 无窗口进程规范的写法，在不同宿主环境或触发特定分支时会弹出黑窗。

## 根因分析

### 1. `daemon.py` 混用了互斥的 Win32 进程创建标志
- **位置**：`src/br_plc_toolchain/daemon.py` 第 345、368 行（`_spawn_daemon`）
- **现状**：
  ```python
  flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB
  ```
- **问题**：在 Win32 `CreateProcess` 规范中，`DETACHED_PROCESS (0x00000008)` 与 `CREATE_NO_WINDOW (0x08000000)` 属于互斥的控制台创建标志。两者混用在不同终端宿主（如 GUI 应用、Windows Terminal、Agent 壳）下行为不稳定，可能导致 `CREATE_NO_WINDOW` 失效或拉起新的控制台窗口。（对比 `src/br_plc_toolchain/sim.py` 第 262 行则正确地仅使用了 `CREATE_NO_WINDOW`，未混用 `DETACHED_PROCESS`。）

### 2. daemon 默认使用控制台子系统程序 `python.exe`
- **位置**：`src/br_plc_toolchain/daemon.py` 第 344 行（`_spawn_daemon`）
- **现状**：
  ```python
  cmd = [sys.executable, "-m", "br_plc_toolchain", "__daemon__", f"pvi{family}"]
  ```
- **问题**：`sys.executable` 通常为控制台子系统程序 `python.exe`；在非控制台宿主环境拉起后台守护进程时，相比无控制台的 `pythonw.exe` 更容易产生控制台窗口。

### 3. 多处 `taskkill` 调用缺少 `CREATE_NO_WINDOW`
- **位置**：
  - `src/br_plc_toolchain/daemon.py` 第 77–82 行（`_kill_pid`）
  - `src/br_plc_toolchain/build.py` 第 148–153 行（`_kill_tree`）
  - `src/br_plc_toolchain/pvitransfer.py` 第 27–32 行（`_kill_tree`）
  - `src/br_plc_toolchain/sim.py` 第 68–73 行
- **问题**：上述 `subprocess.run(["taskkill", "/PID", ..., "/T", "/F"], ...)` 均未传入 `creationflags=CREATE_NO_WINDOW`。当无控制台的后台进程触发清理时，Windows 会为 `taskkill.exe` 临时创建并闪现黑屏控制台窗口。

## 建议修复方案

1. **移除互斥标志**：在 `src/br_plc_toolchain/daemon.py` 的 `_spawn_daemon()` 中移除 `DETACHED_PROCESS`，统一改为 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB`（fallback 分支同样移除 `DETACHED_PROCESS`）。
2. **优先使用 `pythonw.exe` + 隐藏窗口启动信息**：
   - 在 `_spawn_daemon()` 中优先查找与 `sys.executable` 同目录的 `pythonw.exe`，存在时优先使用，不存在则回退到 `sys.executable`；
   - 配合 `subprocess.STARTUPINFO` 设置 `STARTF_USESHOWWINDOW` 与 `SW_HIDE` 作为双保险。
3. **补齐 `taskkill` 的无窗口标志**：为 `daemon.py`、`build.py`、`pvitransfer.py`、`sim.py` 中所有 `taskkill` 调用补充 `creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)`。
4. **补充单元测试**：在 `tests/` 下校验 `_spawn_daemon` 构造的 `creationflags` 不再同时包含 `DETACHED_PROCESS` 与 `CREATE_NO_WINDOW`，且清理调用包含 `CREATE_NO_WINDOW`。

## 修复与验证记录（2026-12-18）

- **代码修改**：
  - `src/br_plc_toolchain/daemon.py`：移除 `DETACHED_PROCESS`，`_spawn_daemon()` 统一使用 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB`（fallback 为 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`）；新增 `_daemon_python_executable()` 优先选用同目录 `pythonw.exe` 并回退到 `sys.executable`；新增 `_hidden_startupinfo()` 传入 `STARTF_USESHOWWINDOW` + `SW_HIDE`；`_kill_pid()` 补充 `creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)`。
  - `src/br_plc_toolchain/build.py`、`src/br_plc_toolchain/pvitransfer.py`、`src/br_plc_toolchain/sim.py`：为各自 `taskkill` 清理调用补充 `creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)`。
  - `tests/test_daemon.py`：新增 `test_daemon_python_executable_prefers_pythonw`、`test_spawn_daemon_flags_and_startupinfo_no_detached_conflict`、`test_taskkill_helpers_use_create_no_window` 3 项单元测试。
- **验证结果**：
  - 全量单元测试 `python -m unittest discover -s tests -p "test_*.py" -v` 通过（66/66）。
  - 本机 Windows 实测 `_daemon_python_executable()` 命中 `pythonw.exe`，结合 `_hidden_startupinfo()` (`dwFlags=1, wShowWindow=0`) 与 `CREATE_NO_WINDOW` 启动子进程无弹窗且 `stdout`/`stderr` 正常重定向写入日志文件。
