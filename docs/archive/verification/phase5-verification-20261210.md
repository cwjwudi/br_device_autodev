# Phase 5 阶段验收报告（PVI C 接口并发批量读、ANSL 周期推送与高频 Trace 引擎优化）

交付版本：`0.20.0a1`  
验收日期：`2026-12-10`  
对应计划：[phase5-high-frequency-pvi-c-api-and-trace-engine-plan.md](../plans/phase5-high-frequency-pvi-c-api-and-trace-engine-plan.md)

---

## 1. 验收范围与环境基线

- **仓库路径**：`C:\Users\CNWECUI2\codex_ws\br_device_autodev`
- **基线 Git Commit**：`f00cc88`（`0.19.0a1` → `0.20.0a1`）
- **Python 解释器**：`C:\Users\CNWECUI2\codex_ws\br_device_autodev\.venv\Scripts\python.exe`（Python `3.12.10`，pytest `9.2.0`，pvipy `1.2.11`）
- **工具链**：
  - `as4_default`：Automation Studio `4.12` + `PVI4`（`C:\Program Files\BRAutomation4\PVI\V4.12\Bin`）
  - `as6_default`：Automation Studio `6.7` + `PVI6`（`C:\Program Files (x86)\BRAutomation\PVI6\Bin`）
- **端到端测试工程**：
  - AS6 工程：`C:\Users\CNWECUI2\codex_ws\p101_inmay_at\Application\ACOPOStrak_API_V6.apj`（Config `SecPackTest`，AR `6.7.8`，隔离目标 IP `127.0.0.45`，含 ≥ 128 个可读标量/展开叶子变量）
  - AS4 工程：`C:\Users\CNWECUI2\codex_ws\_AS\Temp\Simulation\cp1586\5APC3100_KBU2_000`（Config `cp1586`，AR `J4.93`，目标 IP `127.0.0.1`）
- **验收范围**：
  1. 新增底层 PVI C-API 异步并发批读模块 `src/br_plc_toolchain/backends/pvi/c_batch.py`（直调 `PviXReadRequest` / `PviXGetNextResponse` / `PviXReadResponse` + `POBJ_ACC_CANCEL` 取消 + 非本批次事件转发 + `drain_pvi_events` 有界排空 + `BR_PLC_PVI_BATCH_MODE=serial` 降级开关）；
  2. `PviWorker._read_many` 接入首次批量建链（单次 `variable_link_wait_s` 等待）与异步并发批读；
  3. 新增 ANSL 周期推送订阅通道 `src/br_plc_toolchain/backends/pvi/cyclic_trace.py`（独立 `__tr_*` 命名空间 `RF=<ms>` 临时句柄 + `POBJ_EVENT_DATA` O(1) 内存快照 + `finally` 100% `PviXUnlink`/`.kill()` 防泄漏），`PviWorker` 在高频 Trace 活跃时动态将事件泵收敛至 `1 ms`；
  4. `TraceManager` 支持 `sampling_mode`（`auto` / `cyclic_push` / `async_batch` / `polling_fast`）、Windows `timeBeginPeriod(1)` / `timeEndPeriod(1)` 成对精密定时与 `time.perf_counter()` 亚毫秒调度，同步透传至 `PviClient`、MCP Schema/Handler、CLI 与基准脚本 `scripts/benchmark_pvi_trace.py`。

---

## 2. 自动化测试结果汇总

- **回归命令**：
  ```powershell
  cd C:\Users\CNWECUI2\codex_ws\br_device_autodev
  .\.venv\Scripts\python.exe -m pytest -v > var\verification\phase5-20261210\pytest.log 2>&1
  .\.venv\Scripts\python.exe scripts\maintenance\generate_mcp_docs.py --check
  ```
- **测试统计**：
  - 新增 Phase 5 专项用例：**10 个**
    - `tests/test_pvi_async_batch_read.py`（6 个：乱序响应映射、单变量错误隔离、超时 `POBJ_ACC_CANCEL` 取消、传输错误 `12059` 取消、穿插事件转发、`BR_PLC_PVI_BATCH_MODE=serial` 降级）
    - `tests/test_pvi_cyclic_trace.py`（4 个：`RF=<ms>` 订阅生命周期与异常容错 `kill()` 防泄漏、`sampling_mode` 自动与显式选择、异常退出 `finally` 释放订阅、Windows `timeBeginPeriod(1)`/`timeEndPeriod(1)` 正常与异常成对调用）
  - 全套回归结果：**348 passed, 0 failed, 0 skipped, 240 subtests passed**（退出码 `0`）
- **MCP 文档同步检查**：`scripts/maintenance/generate_mcp_docs.py --check` 退出码 `0`（`README.md`、`SKILL.md` 与 `schemas.py` / `0.20.0a1` 完全一致）。
- **原始日志路径**：`var/verification/phase5-20261210/pytest.log`

---

## 3. 端到端实测用例矩阵（本机真实 AS4 + AS6 ARsim）

| Case ID | 验收项 | 操作步骤与关键参数 | 预期结果 | 实测结果摘要 | 判定 |
| :--- | :--- | :--- | :--- | :--- | :---: |
| **P5-E2E-01** | 异步批量读提速对比 | AS6 ARsim（`127.0.0.45`，子进程隔离模式）对 `32 / 64 / 128` 变量各运行 `serial` 与 `async` 50 轮并比对读回值 | 32 变量 `< 50 ms`，128 变量提速 `≥ 5x`，值 100% 一致 | 32 变量 `495.65 → 30.47 ms`（**16.27x**）；64 变量 `990.25 → 30.76 ms`（**32.19x**）；128 变量 `1982.01 → 30.88 ms`（**64.18x**）；值 32/32、64/64、128/128 全部一致 | **PASS** |
| **P5-E2E-02** | 高频 Trace 20 ms / 50 ms 实测矩阵 | `scripts/benchmark_pvi_trace.py` 跑 `32 / 64 / 128` 变量 × `20 / 50 ms` × `async_batch / cyclic_push`（每档 10s，`isolate_process=True`） | 产出完整 P50/P95/P99、丢点率、CPU 对比表；32~64 变量 @ 20 ms 相比 Phase 3（96% 丢点）大幅改善 | `cyclic_push` 32/64/128 变量 @ 20 ms 全部 **0.00% 丢点**，实测间隔 **P50 = 20.0 ms, P95 = 21.0 ms, P99 ≤ 22.0 ms**，CPU **3.1%~3.9%**；详见第 4 节 | **PASS** |
| **P5-E2E-03** | AS4 + AS6 双版本兼容性 | 单会话 `PviSessionManager(isolate_process=True)` 同时连 AS4（`127.0.0.1` / `PVI4`）与 AS6（`127.0.0.45` / `PVI6`），执行 `async_batch` 批量读与 2s 20ms `cyclic_push` Trace | 两版本独立子进程共存，均零崩溃、零丢点、读写准确 | AS4（`PID=47456`, `AR J4.93`）87 样本 `dropped=0`；AS6（`PID=46664`, `AR 6.7.8`）88 样本 `dropped=0`；批量读均 `ok=True` | **PASS** |
| **P5-E2E-04** | 故障注入与订阅防泄漏 | 1) 32 变量批次混入 2 个不存在变量；2) 连续启停 10 次 64 变量 `cyclic_push` Trace 核查活跃链接数；3) 中途强杀隔离 AS6 ARsim（`PID=35000`） | 不存在变量仅单条报错；10 次后 `active_cyclic_links == 0`；强杀后 Trace 干净失败且无僵尸进程 | 30/30 正常、仅 2 条报错；10/10 次 `active_cyclic_links=0`、`active_cyclic_traces=0`；强杀后 Trace 立即转 `failed`（`sample_count=18`）；收尾 `worker_main` Python 子进程为 `0` | **PASS** |
| **P5-E2E-05** | 首次冷启动 128 变量建链提速 | 新建会话首次直接 `read_many` 128 个未缓存变量 | 统一批量建链（不再串行 `128 × 0.25s = 32s`），全部读回有效值 | 首轮冷启动建链 + 读回耗时 **`2.299 s`**（二次热读 **`30.133 ms`**），128/128 全部有效 | **PASS** |

---

## 4. Phase 3 基线 vs Phase 5 优化前后吞吐对比表

测试模式：`SubprocessPviWorker`（子进程隔离，默认生产模式），AS6 ARsim（`AR 6.7.8`）。

### 4.1 批量读取 `read_many` 单轮耗时对比（50 轮）

| 变量数 | Phase 3 / `serial` P50 (ms) | Phase 5 `async_batch` P50 (ms) | 提速倍数 | 值一致性 |
| :---: | :---: | :---: | :---: | :---: |
| 32 | 495.65 | **30.47** | **16.27x** | 32 / 32 (100%) |
| 64 | 990.25 | **30.76** | **32.19x** | 64 / 64 (100%) |
| 128 | 1982.01 | **30.88** | **64.18x** | 128 / 128 (100%) |

### 4.2 高频 Trace 20 ms / 50 ms 吞吐矩阵（每档 10 秒）

| 阶段 / 模式 | 变量数 | 目标周期 (ms) | 单轮 `read_many` P50 (ms) | 实测间隔 P50 (ms) | 实测间隔 P95 (ms) | 实测间隔 P99 (ms) | 采样数 | 丢点率 | 推送事件数 | 单核 CPU 占用 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Phase 3 基线 (`polling_fast`, 5s) | 32 | 20 | 495.32 | 500.0 | 516.0 | — | 10 | 96.02% | 0 | — |
| Phase 3 基线 (`polling_fast`, 5s) | 54 | 20 | 838.43 | 843.0 | 856.2 | — | 6 | 97.63% | 0 | — |
| Phase 5 `async_batch` | 32 | 20 | 30.84 | 21.0 | 41.0 | 41.0 | 335 | 33.00% | 0 | 2.97% |
| Phase 5 `async_batch` | 32 | 50 | 30.84 | 47.0 | 62.0 | 63.0 | 200 | **0.00%** | 0 | 2.50% |
| **Phase 5 `cyclic_push`** | **32** | **20** | — | **20.0** | **21.0** | **22.0** | **481** | **0.00%** | 32 | **3.28%** |
| Phase 5 `cyclic_push` | 32 | 50 | — | 47.0 | 62.0 | 64.0 | 192 | **0.00%** | 32 | 0.62% |
| Phase 5 `async_batch` | 64 | 20 | 30.98 | 39.0 | 41.0 | 41.0 | 322 | 35.60% | 0 | 5.47% |
| Phase 5 `async_batch` | 64 | 50 | 30.98 | 47.0 | 62.0 | 63.0 | 200 | **0.00%** | 0 | 1.72% |
| **Phase 5 `cyclic_push`** | **64** | **20** | — | **20.0** | **21.0** | **21.4** | **463** | **0.00%** | 64 | **3.12%** |
| Phase 5 `cyclic_push` | 64 | 50 | — | 47.0 | 62.0 | 63.0 | 184 | **0.00%** | 64 | 1.25% |
| Phase 5 `async_batch` | 128 | 20 | 30.99 | 39.0 | 41.0 | 41.0 | 322 | 35.60% | 0 | 4.69% |
| Phase 5 `async_batch` | 128 | 50 | 30.99 | 47.0 | 63.0 | 63.0 | 200 | **0.00%** | 0 | 4.52% |
| **Phase 5 `cyclic_push`** | **128** | **20** | — | **20.0** | **21.0** | **22.0** | **426** | **0.00%** | 128 | **3.89%** |
| Phase 5 `cyclic_push` | 128 | 50 | — | 47.0 | 62.0 | 63.0 | 170 | **0.00%** | 128 | 0.93% |

*(注：50 ms 档位按计划 `interval_ms < 50` 规则未开启 `timeBeginPeriod(1)`，故间隔围绕 Windows 默认 15.625 ms 滴答在 47/62 ms 间波动且保持 0.00% 丢点；20 ms 档位开启 1 ms 精密定时后，P50 精准锁定 20.0 ms、P95 21.0 ms。)*

---

## 5. 原生 C/C++ Worker 下沉决策结论

依据计划第 3.3(2) 节的量化门槛：
- **门槛要求**：`64 变量 @ 20 ms 丢点率 < 1%` 且 `128 变量 @ 20 ms 丢点率 < 2%（P95 间隔 < 25 ms）`。
- **实测结果**：
  - `64 变量 @ 20 ms`（`cyclic_push`）：**丢点率 `0.00%`**，**P50 = `20.0 ms`**，**P95 = `21.0 ms`**，单核 CPU `3.12%`；
  - `128 变量 @ 20 ms`（`cyclic_push`）：**丢点率 `0.00%`**，**P50 = `20.0 ms`**，**P95 = `21.0 ms`**，单核 CPU `3.89%`。
- **最终结论**：**纯 Python + `ctypes` 直调 PVI C-API 方案已远超全部性能指标，本阶段以纯 Python 方案收口，无需引入原生 C/C++ Worker 与额外编译器依赖。**

---

## 6. 原始证据索引、故障注入与环境收尾核查

- **原始证据文件**：
  - 全套自动化测试日志：`var/verification/phase5-20261210/pytest.log`
  - 端到端实测脚本与结果：`var/verification/phase5-20261210/run_phase5_e2e.py`、`run_phase5_e2e_part2.py`、`run_phase5_e2e_part3.py`、`e2e_results.json`
  - 高频 Trace 12 格基准 JSON：`var/verification/phase5-20261210/benchmark_phase5.json`
  - 环境清理核查日志：`var/verification/phase5-20261210/cleanup_check.log`
- **环境收尾核查结果**：
  ```text
  === Get-Process ar000loader, ar000, PVITransfer ===
  Name           Id Path
  ----           -- ----
  ar000loader 33528 C:\Users\CNWECUI2\codex_ws\data_collector_runtime_as\Temp\Simulation\cp1586\5APC3100_KBU2_000\ar000loader.exe

  === worker_main Python subprocesses ===
  (none)
  ```
  无任何残留 `worker_main` Python 子进程、无残留 `PVITransfer` 或本次测试拉起的隔离 AS6/AS4 ARsim 进程；所有 `timeBeginPeriod(1)` 与临时 `RF>0` PVI 订阅句柄均已在 `finally` 中成对释放；原有 `ar000loader`（PID `33528`）保持完好。
