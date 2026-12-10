# Phase 3 阶段验收报告（PVI 子进程隔离、全局构建排队、高频 Trace 基准与去 PowerShell 重构）

交付版本：`0.18.0a1`  
验收日期：`2026-12-10`  
对应计划：[phase3-architecture-multiprocess-and-python-migration-plan.md](../plans/phase3-architecture-multiprocess-and-python-migration-plan.md)

---

## 1. 验收范围与环境基线

- **仓库路径**：`C:\Users\CNWECUI2\codex_ws\br_device_autodev`
- **基线 Git Commit**：`880b9ec`（`0.17.0a2` → `0.18.0a1`）
- **Python 解释器**：`C:\Users\CNWECUI2\codex_ws\br_device_autodev\.venv\Scripts\python.exe`（Python `3.12.10`，pytest `9.2.0`，pvipy `1.2.11`）
- **工具链**：
  - `as4_default`：Automation Studio `4.12` + `PVI4`（`C:\Program Files\BRAutomation4\PVI\V4.12\Bin`）
  - `as6_default`：Automation Studio `6.7` + `PVI6`（`C:\Program Files (x86)\BRAutomation\PVI6\Bin`）
- **端到端测试工程**：
  - AS4 工程：`C:\Users\CNWECUI2\codex_ws\data_collector_runtime_as\SD_SMA_SCADA_DEMO.apj`（Config `cp1586`，AR `J4.93`，目标 IP `127.0.0.1`）
  - AS6 工程：`C:\Users\CNWECUI2\codex_ws\p000_base_as_prj\base_prj\base_prj.apj`（Config `Config1`，AR `6.7.8`，隔离测试目标 IP `127.0.0.35`）
- **验收范围**：
  1. PVI Worker 子进程隔离（`SubprocessPviWorker` + `worker_main.py` + Windows Job Object `KILL_ON_JOB_CLOSE`），`PviSessionManager` 默认启用隔离以支持同进程共存 AS4/AS6，`PviClient` 保持向后兼容并提供 `isolate_process` 选项；
  2. 跨工程全局构建排队锁（`global:as_build` + `build.queue_timeout_seconds` 默认 120s + `BUILD_QUEUE_TIMEOUT` 结构化持锁者信息 + 取消感知）；
  3. 高频 PVI Trace 性能基准（`scripts/benchmark_pvi_trace.py`）与采样路径优化（`PviWorker._read_fast` 元数据缓存、`TraceManager` 长连接文件流写入、`estimated_min_interval_ms` 实测校准）；
  4. `DescribePackage`（`services/ruc_package.py`）与 `Build`（`services/as_build.py`）迁回纯 Python（完整保留 AS6 `security risk(s)` 与 `PC_any` RUC `error 511` 自动兜底），并将 `tools/mcp_server/toolchain.py`（2495 行 → 1060 行）按职责拆分为 `tools/mcp_server/handlers/` 下 7 个模块。

---

## 2. 自动化测试结果汇总

- **回归命令**：
  ```powershell
  cd C:\Users\CNWECUI2\codex_ws\br_device_autodev
  .\.venv\Scripts\python.exe -m pytest -v > var\verification\phase3-20261210\pytest.log 2>&1
  .\.venv\Scripts\python.exe scripts\maintenance\generate_mcp_docs.py --check
  ```
- **测试统计**：
  - 基线用例数：283（其中 1 个原有测试因 `arsim_registry.list_arsim_instances` 默认参数早绑定受本机真实注册表影响，本次顺手改为调用期解析后全绿）
  - 新增 Phase 3 专项用例：10 个（`tests/test_pvi_subprocess_worker.py` 3 个、`tests/test_build_queue_lock.py` 4 个、`tests/test_python_ruc_and_build.py` 3 个）
  - 最终全套回归结果：**293 passed, 0 failed, 0 skipped, 240 subtests passed**（退出码 `0`）
- **MCP 文档同步检查**：`scripts/maintenance/generate_mcp_docs.py --check` 退出码 `0`（`README.md` 与 `schemas.py` / `0.18.0a1` 完全一致）。
- **原始日志路径**：`var/verification/phase3-20261210/pytest.log`

---

## 3. 端到端实测用例矩阵（本机真实 AS4 + AS6 工程与 ARsim）

所有 5 项实测均在真实 Automation Studio 4.12 / 6.7 与本机双版本 ARsim 上完成，原始结构化结果保存于 `var/verification/phase3-20261210/e2e_results.json`。

| Case ID | 验收项 | 操作步骤与关键参数 | 预期结果 | 实测结果摘要 | 耗时 | 判定 |
| :--- | :--- | :--- | :--- | :--- | :---: | :---: |
| **P3-E2E-01** | 同进程双版本（AS4 + AS6）并存 | 单个 Python/MCP 进程（`parent_pid=43936`）启用 `PviSessionManager(isolate_process=True)`，同时连接 AS4 ARsim（`127.0.0.1` / `PVI4`）与 AS6 ARsim（`127.0.0.35` / `PVI6`），读取双方健康状态与全局变量 | 无需重启，两目标各分配独立 `worker_main` 子进程且均可读出有效变量 | AS4 子进程 `PID=16976`（`AR J4.93`，读 `DATA_SQL_PARALLEL_SIZE` 成功）；AS6 子进程 `PID=32300`（`AR 6.7.8`，读 `gScaleTest` 成功） | < 5 s | **PASS** |
| **P3-E2E-02** | PVI 子进程崩溃自隔离与恢复 | 在 P3-E2E-01 基础上外部 `SIGTERM` 强杀 AS4 子进程（`PID=16976`），检查 AS6 状态并重新访问 AS4 | AS6 全程不受影响（PID 不变）；AS4 自动拉起新子进程恢复正常 | AS6 维持 `PID=32300`（`as6_unaffected=true`）；AS4 自动重建新子进程 `PID=7744`（`as4_recovered_ok=true`），父进程未退出 | ~2 s | **PASS** |
| **P3-E2E-03** | 跨工程并行构建排队（AS4 + AS6） | 并发线程同时对 AS6（`base_prj/Config1`）与 AS4（`SD_SMA_SCADA_DEMO/cp1586`）发起 `plc_build_project(build_ruc_package=true)` | 两者均 0 errors 构建成功，无 `9207` 碰撞，时间戳体现排队串行 | AS6 `33.89s`（`0 errors`, `4 security risks`, `ruc_fallback_used=true`）；AS4 排队后完成总计 `148.72s`（`0 errors`）；全程 `no_9207=true` | 149.0 s | **PASS** |
| **P3-E2E-04** | Python 版 RUC 解析与 5 次下载冒烟 | 对 AS4/AS6 RUC 包执行纯 Python `plc_describe_ruc_package`，释放隔离 ARsim，执行 `plc_check_download` + 5 次连续 `plc_download_ruc` 与结果恢复 | 元数据完整，安全检查通过，5/5 下载与恢复状态一致 | `desc_as6_ok=true` (`6.7.8`)、`desc_as4_ok=true` (`J4.93`)、`check_as6_ok=true`；**5/5** 下载 `transfer_succeeded`（单次 `13.17~14.39 s`），恢复查询全部一致 | ~75 s | **PASS** |
| **P3-E2E-05** | 高频 Trace 吞吐实测基准 | 运行 `scripts/benchmark_pvi_trace.py` 对 AS6 ARsim（`127.0.0.35`，发现 54 个可读标量叶子）分别跑进程内与子进程模式 `32 / 54` 变量 × `20 ms / 50 ms`（每档 5s） | 产出可复现的 P50/P95/P99 单轮读取耗时、实际采样间隔与丢点率实测表 | 两种模式零错误完成全部档位，IPC 额外开销 `< 2 ms`，详见第 4 节实测表 | ~120 s | **PASS** |

---

## 4. 高频 Trace 吞吐性能基准实测表（P3-E2E-05）

测试目标：本机 AS6 ARsim（`127.0.0.35`，`base_prj/Config1`，`AR 6.7.8`，共发现 `54` 个可读叶子变量，因此 `64/128` 档位实际采样 `54` 变量）。

| 运行模式 | 变量数 | 目标周期 (ms) | 单轮 `read_many` P50 (ms) | 单轮 `read_many` P95 (ms) | 实测采样间隔 P50 (ms) | 实测采样间隔 P95 (ms) | 采样数 | 丢点数 | 错误数 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 进程内 (`PviWorker`) | 32 | 20 | 496.55 | 504.75 | 500.0 | 509.6 | 10 | 240 | 0 |
| 子进程 (`SubprocessPviWorker`) | 32 | 20 | 495.32 | 520.50 | 500.0 | 516.0 | 10 | 241 | 0 |
| 进程内 (`PviWorker`) | 32 | 50 | 496.55 | 504.75 | 500.0 | 533.4 | 10 | 92 | 0 |
| 子进程 (`SubprocessPviWorker`) | 32 | 50 | 495.32 | 520.50 | 546.5 | 953.3 | 9 | 99 | 0 |
| 进程内 (`PviWorker`) | 54 | 20 | 836.75 | 853.17 | 844.0 | 856.0 | 6 | 246 | 0 |
| 子进程 (`SubprocessPviWorker`) | 54 | 20 | 838.43 | 857.18 | 843.0 | 856.2 | 6 | 247 | 0 |
| 进程内 (`PviWorker`) | 54 | 50 | 836.75 | 853.17 | 858.0 | 859.8 | 6 | 96 | 0 |
| 子进程 (`SubprocessPviWorker`) | 54 | 50 | 838.43 | 857.18 | 845.0 | 895.8 | 6 | 97 | 0 |

### 实测结论与选型依据
1. **子进程隔离 IPC 开销可忽略**：对比进程内与子进程模式，32 变量（`496.55 ms` vs `495.32 ms`）与 54 变量（`836.75 ms` vs `838.43 ms`）差值均在 `2 ms` 以内。
2. **瓶颈定位**：`pvipy==1.2.11` 每次读取单个 `Variable.value` 均触发一次同步 `PviXRead` 往返，在 Windows 回环 ARsim 上固定消耗约 **`15.5 ms / 变量`**（受 Windows 系统时钟滴答影响）。
3. **落地策略**：
   - 在 `PviWorker._read_fast` 中缓存变量元数据（`pvi_path` / `dataType` / `readable` / `writable`）并跳过基础标量类型的重复序列化；
   - 在 `TraceManager._run` 中将每帧重复 `open()/close()/stat()` 改为采样期间复用单文件流 + 内存字节计数，消除 Windows 文件系统与杀毒扫描抖动；
   - 在 `plc_start_pvi_trace` / `plc_get_pvi_trace_status` 返回中新增基于实测斜率校准的 **`estimated_min_interval_ms`**（`max(20, round(N * 15.5))`）与 `sampling_mode: "polling_fast"`，诚实告知调用方多变量轮询的实际最小采样周期。

---

## 5. 故障注入与安全护栏验证结果

| 负面 / 安全场景 | 验证层级 | 实测结果 / 错误码 | 判定 |
| :--- | :--- | :--- | :---: |
| 外部 `SIGTERM` 强杀 PVI 子进程（单目标崩溃） | 实测（P3-E2E-02）+ 单测 | 另一版本目标零影响；直接调用报 `PVI_CONNECTION_LOST`；可重连读操作自动拉起新子进程 | **PASS** |
| 子进程 RPC 操作超时挂起 | 单测故障注入 | 抛 `TimeoutError(PVI_OPERATION_TIMEOUT)` 并通过 Job Object 立即终止子进程，无僵尸残留 | **PASS** |
| 跨工程并发构建等待超过 `queue_timeout_seconds` | 单测故障注入 | 返回 `BUILD_QUEUE_TIMEOUT`（`retryable=true`），附带持锁 `pid`、`project_path`、`config`、`elapsed_seconds` | **PASS** |
| 构建排队等待期间收到取消信号 | 单测故障注入 | 立即退出等待并报 `OPERATION_CANCELLED`，未破坏持锁者锁文件 | **PASS** |
| 进程内模式下尝试混用 `PVI4` / `PVI6` | 单测回归 | 仍拦截并报 `cannot be mixed`；子进程模式下允许双版本共存 | **PASS** |

---

## 6. 原始证据索引、遗留限制与清理确认

- **自动化测试日志**：`var/verification/phase3-20261210/pytest.log`
- **端到端实测脚本与结果**：
  - `var/verification/phase3-20261210/run_phase3_e2e.py`、`run_phase3_e2e_part2.py`
  - `var/verification/phase3-20261210/e2e_results.json`
  - `var/verification/phase3-20261210/benchmark_inproc.json`、`benchmark_subprocess.json`
- **构建日志证据**：
  - AS6：`var/logs/build_base_prj_58b5f913_Config1_85347ac4a2ea4b279f64a194e34bacae.log`
  - AS4：`var/logs/build_SD_SMA_SCADA_DEMO_ef5583f4_cp1586_d767c06f6bbe49858501a978b1a862ef.log`
- **环境收尾核查结果**（见 `var/verification/phase3-20261210/cleanup_check.log`）：
  ```text
  === Get-Process ar000loader, ar000, PVITransfer ===
  Name           Id Path
  ----           -- ----
  ar000loader 33528 C:\Users\CNWECUI2\codex_ws\data_collector_runtime_as\Temp\Simulation\cp1586\5APC3100_KBU2_000\ar000loader.exe

  === worker_main Python subprocesses ===
  (none)
  ```
  无任何残留 `worker_main` Python 子进程、无残留 `PVITransfer` 或本次创建的测试 ARsim 进程；原有 `ar000loader`（PID `33528`）保持完好。
- **已知限制**：
  - `Probe` 与 `Download` 仍保留经 `plc_toolchain.ps1` 的既有成熟实现，待后续版本按需再评估迁移；
  - 受 `pvipy` 同步单变量读取限制（约 `15.5 ms/变量`），若需在 128 变量下达到 20 ms 真正无丢点采样，未来需评估基于 PLC 侧循环缓冲区或 C/PVI 批量异步事件订阅的专用采集路径。
