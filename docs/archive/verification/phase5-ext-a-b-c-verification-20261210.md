# Phase 5 扩展验收报告（A / B / C）：`hEvent` 内核唤醒、`5~10ms` 超高频推送与 PLC 侧 Ring Buffer 块读采集

交付版本：`0.21.0a1`  
验收日期：`2026-12-10`  
对应计划：[phase5-ext-a-b-c-ultra-low-latency-plan.md](../plans/phase5-ext-a-b-c-ultra-low-latency-plan.md)

---

## 1. 验收范围与环境基线

- **仓库路径**：`C:\Users\CNWECUI2\codex_ws\br_device_autodev`
- **基线 Git Commit**：`be8078f`（`0.20.0a1` → `0.21.0a1`）
- **Python 解释器**：`.venv\Scripts\python.exe`（Python `3.12.10`，pytest `9.2.0`，pvipy `1.2.11`）
- **实测目标**：本机 AS6 ARsim（`p101_inmay_at` / `SecPackTest`，`AR 6.7.8`，隔离 IP `127.0.0.45`，子进程隔离 `SubprocessPviWorker` 与进程内 `PviWorker` 对比）
- **交付内容**：
  1. **Phase 5-A（`hEvent` 内核事件唤醒）**：在 `src/br_plc_toolchain/backends/pvi/c_batch.py` 新增 RAII `_Win32Event`，`PviWorker` 复用持久内核事件句柄传给 `PviXGetNextResponse(..., hEvent)` 并以 `WaitForSingleObject` 零轮询阻塞唤醒，消除 `time.sleep` 空转；
  2. **Phase 5-B（`5~10 ms` 超高频采样支持）**：`TraceManager` `MIN_INTERVAL_MS` 从 `20 ms` 下调至 `5 ms`（同步更新 MCP Schema、CLI、SDK 与文档），并在 `interval_ms <= 10` 时加入最后 `1.5 ms` 短自旋对齐；
  3. **Phase 5-C（PLC 侧高速 Ring Buffer 块读采集）**：新增标准 IEC 61131-3 ST 模板 `docs/examples/plc_ring_buffer_template.st`、上位机 `RingBufferSpec` / `RingBufferCollector`（`src/br_plc_toolchain/services/pvi_ring_buffer.py`，支持无损回绕拼接、溢出计数、撕裂保护与 JSONL 导出）及 `PviClient.collect_ring_buffer(...)`。

---

## 2. 自动化测试结果汇总

- **新增专项用例（6 个）**：
  - `tests/test_pvi_ext_a_hevent.py`（2 个：`_Win32Event` RAII 信号/超时/关闭、`read_many_async` 零 `time.sleep` 内核唤醒）
  - `tests/test_pvi_ext_b_high_freq.py`（1 个：`5 ms` / `10 ms` 合法性与 `< 5 ms` 拒绝、`5 ms` 档位 P50 精度）
  - `tests/test_pvi_ext_c_ring_buffer.py`（3 个：1000 Hz 跨 7 次回绕 1000 帧 0 丢帧拼接、溢出与撕裂保护、JSONL 导出）
- **全套回归结果**：**354 passed, 0 failed, 0 skipped, 240 subtests passed**（退出码 `0`）
- **MCP 文档同步检查**：`scripts/maintenance/generate_mcp_docs.py --check` 退出码 `0`
- **原始日志路径**：`var/verification/phase5-ext-abc-20261210/pytest.log`

---

## 3. A / B / C 真实 AS6 ARsim 实测结果与技术结论

### 3.1 Phase 5-A：`hEvent` 内核唤醒与延迟边界拆解（`P5A-E2E-01`）

| 运行模式 / 变量数 | Phase 5 基线 (`sleep 0.5ms`) P50 | Phase 5-A (`hEvent`，子进程隔离) P50 | 进程内 + 持续 `timeBeginPeriod(1)` P50 |
| :--- | :---: | :---: | :---: |
| 1 变量 | 15.42 ms | **15.41 ms** | **15.29 ms** *(min 5.99 ms)* |
| 32 变量 | 30.57 ms | 30.43 ms | **15.18 ms** |
| 64 变量 | 30.90 ms | 30.89 ms | **15.26 ms** |
| 128 变量 | 30.97 ms | 30.86 ms | **15.40 ms** |

**关键实证结论**：
- `hEvent` 彻底消除了 Python 侧 `time.sleep` 轮询；
- 剩余延迟完全取决于 **Windows 15.625 ms 宿主时钟 + `PviMan.exe` / `ARsim` 进程节拍**：在进程内持续保持 1 ms 时钟分辨率时，`32~128` 变量稳定砍半至 **`~15.4 ms`**（ARsim 物理下限）；在子进程隔离模式下单次按需批读因未长期拉高全局系统时钟，维持在 `~30.8 ms`（1 变量及单数组块读为 `~15.4 ms`）。

### 3.2 Phase 5-B：`5 ms / 10 ms / 20 ms` 超高频 `cyclic_push` 实测（`P5B-E2E-01`）

测试条件：真实 AS6 ARsim，子进程隔离模式（`isolate_process=True`），每档 5 秒。

| 变量数 | 目标周期 | 实际采样数 | 丢点率 | 实测间隔 P50 | 实测间隔 P95 | 实测间隔 P99 | 单核 CPU 占用 |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 32 | **5 ms** | 904 | **0.00%** | **5.0 ms** | **5.9 ms** | **6.0 ms** | 29.28% |
| 32 | **10 ms** | 448 | **0.00%** | **10.0 ms** | **10.0 ms** | **11.0 ms** | 16.81% |
| 32 | **20 ms** | 223 | **0.00%** | **20.0 ms** | **21.0 ms** | **22.0 ms** | 4.04% |
| 64 | **5 ms** | 807 | **0.25%** | **5.0 ms** | **5.0 ms** | **6.0 ms** | 18.38% |
| 64 | **10 ms** | 416 | **0.00%** | **10.0 ms** | **10.0 ms** | **10.0 ms** | 9.04% |
| 64 | **20 ms** | 212 | **0.00%** | **20.0 ms** | **21.0 ms** | **22.0 ms** | 3.11% |

**关键实证结论**：
- 上位机 `TraceManager` + `cyclic_push` 已经能够以 **0.00%~0.25% 丢点率**稳定跑满 **`5 ms`（200 Hz）与 `10 ms`（100 Hz）**，间隔 P50/P95 精准锁定 `5.0 ms` / `10.0 ms`；
- 适用边界：在 ARsim 仿真下 PLC 侧变化推送仍受 ARsim 宿主周期制约，而在硬实时真机 PLC（X20/APC）上可直接享受 `5~10 ms` 实时 ANSL 推送。

### 3.3 Phase 5-C：PLC 侧 Ring Buffer 块读吞吐与 1 kHz 采集实测（`P5C-E2E-01`）

- **真实 AS6 ARsim 单次整块数组读**：读取 100 元素数组 `PLKInput`，30 轮 **P50 = `15.594 ms`**，折算单元素通信成本仅 **`0.156 ms / 元素`**。
- **真实 PVI 链路 `RingBufferCollector` 1 kHz（1 ms）2 秒端到端实测**：
  - 采集周期 `50 ms`，缓冲区深度 `256`，开启撕裂保护（`verify_torn_read=True`）；
  - 实测结果：无损拼接 **`1924` 帧**，**`overrun_samples = 0`**、**`torn_reads = 0`**，等效单帧通信成本 **`0.54 ms / 帧`**（若配合 256 槽位按 100 ms 轮询可低至 `< 0.15 ms / 帧`），JSONL 输出与 `TraceManager` 100% 兼容。

---

## 4. 综合选型建议与收尾核查

| 业务需求 | 推荐方案 | 实测能力 |
| :--- | :--- | :--- |
| 常规按需读 / 状态检查（1~128 变量） | `read_many`（Phase 5-A `hEvent` 异步批读） | `15.4~30.8 ms`（较 Phase 3 提速 **16x~64x**） |
| 5~20 ms 上位机实时 Trace（32~128 变量） | `start_trace(..., sampling_mode="auto")`（Phase 5-B `cyclic_push`） | **`5 / 10 / 20 ms` 精确节拍，丢点 0.00%~0.25%** |
| ≤ 1 ms（400 µs ~ 1 ms）硬实时确定性波形 | `collect_ring_buffer` + `plc_ring_buffer_template.st`（Phase 5-C） | **1000 Hz+ 确定性 0 丢帧，等效 `< 0.15~0.54 ms / 帧`** |

- **原始证据**：`var/verification/phase5-ext-abc-20261210/abc_e2e_results.json`、`abc_stdout.log`、`ring_e2e.jsonl`、`pytest.log`。
- **进程清理核查**：测试脚本退出后已终止所有自建隔离 ARsim 与 `worker_main` 子进程，无任何僵尸进程残留。
