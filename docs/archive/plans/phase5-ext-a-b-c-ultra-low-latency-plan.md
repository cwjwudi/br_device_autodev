# Phase 5 扩展计划（A / B / C）：PVI 亚 15ms 内核唤醒、5~10ms 高频推送与 PLC 侧 Ring Buffer 块读采集

状态：已验收（`0.21.0a1`，见 [phase5-ext-a-b-c-verification-20261210.md](../verification/phase5-ext-a-b-c-verification-20261210.md)）。  
预计交付版本：`0.21.0a1`

---

## 1. 背景与优化目标

在 [Phase 5 验收报告](../verification/phase5-verification-20261210.md) 与随后的微基准拆解中，我们定位了 `async_batch` 单轮读取停留在 `~30.5 ms` 的精确原因：
1. **约 15.4 ms 来自 Windows 默认 15.625 ms 系统时钟滴答**：`c_batch.py` 中的 `time.sleep(0.0005)` 在未开启 1 ms 时钟精度时实际休眠 `15.625 ms`，使 32~128 变量批读落入 2 个系统滴答（`~30.8 ms`）；开启 1 ms 定时或改用内核事件等待后，`1 / 32 / 64 / 128` 变量全部立即收敛至 **`~15.4 ms`**。
2. **剩余固定 ~15.4 ms 来自 Windows ARsim + `PviMan.exe` 代理层节拍**：即便纯 C 忙等 1 变量，在 Windows ARsim 上也固定在 ~15.4 ms；而在硬实时真机 PLC 上，ANSL 通信 RTT 可低至 `1~5 ms`。
3. **确定性 0.4~4 ms 波形需要 PLC 侧缓存**：任何基于上位机 TCP/IP 逐帧拉取的方案均受网络与 OS 抖动限制，唯有 PLC 侧高速循环缓冲区（Ring Buffer）+ 上位机块读才能实现确定性 `1 ms` 甚至 `400 µs` 无丢帧采集。

本扩展按 **A → B → C** 三个递进子阶段依次设计、实施与实测验证：

| 子阶段 | 名称 | 核心目标 | 预期效果 |
| :--- | :--- | :--- | :--- |
| **Phase 5-A** | `hEvent` 内核事件唤醒 + 零轮询批读 | 消除 `c_batch.py` 的 `time.sleep` 轮询，使用 Windows `CreateEventW` + `PviXGetNextResponse(..., hEvent)` + `WaitForSingleObject` | `32~128` 变量批读从 **`~30.8 ms` → `~15.4 ms`**（ARsim 砍半），`async_batch @ 20 ms` 丢点率大幅下降，CPU 占用更低 |
| **Phase 5-B** | `5~10 ms` 超高频 `cyclic_push` 探索与内核事件泵 | 将 `TraceManager` `MIN_INTERVAL_MS` 下调至 `5 ms`，`PviWorker` 事件循环与 `cyclic_push` 支持高频 `RF=5~10 ms`，实测 ARsim 物理极限并为真机 `2~10 ms` 做好协议就绪 | 支持 `interval_ms >= 5`，实测量化 ARsim `5 / 10 / 20 ms` 实际间隔与丢点边界 |
| **Phase 5-C** | PLC 侧高速 Ring Buffer 块读采集引擎 | 提供标准 IEC 61131-3 ST 环形缓冲模板 + 上位机 `RingBufferCollector` 块读拼接与 JSONL 导出引擎 | 单次 PVI 块读（`~15 ms`）带回 `64~1000` 帧确定性 `1 ms` 实时数据，等效单帧通信成本 **`< 0.1 ms/帧`** |

---

## 2. 阶段 5-A 详细设计：Windows `hEvent` 内核事件唤醒

1. **升级 `src/br_plc_toolchain/backends/pvi/c_batch.py`**：
   - 新增轻量级 Windows 内核事件封装 `_Win32Event`（调用 `kernel32.CreateEventW`、`WaitForSingleObject`、`ResetEvent`、`CloseHandle`，支持上下文管理器自动防句柄泄漏；非 Windows 或 mock 环境下自动安全回退）；
   - 在 `read_many_async(...)` 收包阶段：
     - 创建单个复用 `hEvent`（或在 `try ... finally` 中关闭）；
     - 每次 `PviXGetNextResponse(h_pvi, byref(w_param), byref(l_param), byref(h_msg), h_event)` 传入真实 `h_event`：PVI 在新响应到达队列时立即 `SetEvent(h_event)`；
     - 当队列为空且仍有 `pending` 时，调用 `WaitForSingleObject(h_event, wait_ms)`（有界超时，单次最长 `min(remaining_ms, 50)`），在响应到达的**微秒级瞬间**被内核唤醒，彻底消除 `time.sleep(0.0005)` 触发的 15.625 ms 休眠惩罚；
     - 若 `c_api` 为测试注入的 mock（无真实内核信号），优雅回退到 `poll_sleep_s`。
2. **单元测试（`tests/test_pvi_ext_a_hevent.py`）**：
   - 验证 `_Win32Event` 创建、触发、等待、超时与 `CloseHandle` 成对释放；
   - 验证 `read_many_async` 在提供 `wait_event` 回调/句柄时按内核事件唤醒、零 `time.sleep` 调用且正确收齐乱序响应。
3. **AS6 ARsim 实测验收（`P5A-E2E-01`）**：
   - 对比 Phase 5 基线（`~30.5 ms`）与 Phase 5-A（`hEvent`）在 `1 / 32 / 64 / 128` 变量 × 50 轮下的 P50/P95 耗时，验证 `32~128` 变量降至 `~15.4 ms` 级别，并复测 `async_batch @ 20 ms` 丢点率改善。

---

## 3. 阶段 5-B 详细设计：`5~10 ms` 超高频采样支持与边界实测

1. **下调 `MIN_INTERVAL_MS` 并强化 1 ms 定时与动态事件泵**：
   - 将 `TraceManager` 的 `MIN_INTERVAL_MS` 从 `20` 下调至 `5`（同步更新 `schemas.py` `plc_start_pvi_trace.interval_ms.minimum = 5` 与 `cli/app.py` 帮助文本）；
   - 在 `TraceManager._run()` 中，当 `interval_ms < 50` 且位于 Windows 时保持 `timeBeginPeriod(1)`，且对于 `interval_ms <= 10` 的高频档位，在剩余等待 `< 2 ms` 时使用短自旋对齐目标 `next_deadline`（避免最后 1 ms 的线程调度过冲）；
   - `PviWorker` 在有活跃 `cyclic_traces` 时，支持在命令队列等待中配合 `hEvent` 或 `0.001 s` 极速泵事件，确保 `RF=5~10 ms` 推送不积压。
2. **单元测试（`tests/test_pvi_ext_b_high_freq.py`）**：
   - 验证 `interval_ms=5`、`10` 合法通过，`< 5` 被 `TRACE_INTERVAL_INVALID` 拒绝；
   - 验证 `auto` 模式在 `5 ms` / `10 ms` 下优先选 `cyclic_push` 且 `estimated_min_interval_ms` 正确反映下限；
   - 验证高频短自旋对齐下采样时间戳抖动 `< 2 ms`。
3. **AS6 ARsim 实测验收（`P5B-E2E-01`）**：
   - 在真实 AS6 ARsim 上实测 `32 / 64` 变量 × `5 ms / 10 ms / 20 ms`（`cyclic_push` 模式，每档 5 秒），记录实际间隔 P50/P95/P99、丢点率、推送事件数与 CPU 占用，明确标注 ARsim 仿真环境与真机 PLC 的适用边界。

---

## 4. 阶段 5-C 详细设计：PLC 侧高速 Ring Buffer 块读采集引擎

1. **标准 IEC 61131-3 ST 环形缓冲模板（`docs/examples/plc_ring_buffer_template.st`）**：
   - 定义标准、紧凑的 PLC 侧结构体契约（推荐在 `1 ms` / `400 µs` Task Class #1 中运行）：
     - `SeqNo : UDINT`（全局单调递增采样序号，用于上位机精确检测丢帧/覆盖）；
     - `WriteIdx : UINT`（当前最新写入槽位索引 `0 .. N-1`）；
     - `SamplePeriodUs : UDINT`（PLC 侧实际采样周期，如 `1000` µs = 1 ms）；
     - `Capacity : UINT`（缓冲区槽位数，如 `256` / `512` / `1024`）；
     - `TimestampsUs : ARRAY[0..N-1] OF UDINT`（或每个通道独立数组 `Ch0 : ARRAY[0..N-1] OF REAL` 等，天然支持 PVI 单次整块数组读取！）。
2. **上位机高速块读与无损拼接引擎（`src/br_plc_toolchain/services/pvi_ring_buffer.py`）**：
   - `RingBufferSpec`：描述 PLC 侧 `seq_var`、`capacity`、`sample_period_us`、`channels: dict[str, VariableRef]`（以及可选 `timestamp_var`）；
   - `RingBufferCollector`：
     - 每轮以用户指定轮询周期（如 `50 ms` 或 `100 ms`）调用一次 `service.read_many` 整块读回 `seq_before` + 各通道数组 + `seq_after`（利用 Phase 5-A 的并发批读，整轮仅耗时 `~15 ms`！）；
     - **撕裂保护（Torn-Read Guard）与增量提取**：
       - 计算本次新增帧数 `delta = (seq_after - last_seq) & 0xFFFFFFFF`；
       - 若 `delta > capacity`：记录 `overrun_samples += delta - capacity` 并仅提取最新 `capacity` 帧；
       - 若 `seq_after - seq_before >= capacity`：判定发生写覆盖撕裂，丢弃脏帧并递增 `torn_reads` 计数；
       - 严格按环形回绕顺序 `(start_seq % capacity) .. ((seq_after - 1) % capacity)` 拼接所有新帧，写入与 `TraceManager` 兼容的 JSONL 波形文件（含 `header` / `sample` / `footer`），并支持返回统计摘要（`total_frames`、`effective_sample_rate_hz`、`overrun_samples`、`torn_reads`、`avg_poll_ms`、`effective_ms_per_frame`）。
   - 在 `PviClient` 中暴露 `collect_ring_buffer(...)` 公开方法，并在 `src/br_plc_toolchain/__init__.py` 导出 `RingBufferSpec`、`RingBufferCollector`。
3. **单元测试（`tests/test_pvi_ext_c_ring_buffer.py`）**：
   - 模拟 PLC 侧 `1 ms`（1000 Hz）高速写入 256 槽位环形缓冲，上位机每 `50 ms` 块读一次，验证 1000+ 帧跨多次回绕后 0 丢帧、数值与顺序 100% 精确；
   - 故障注入：模拟缓冲区溢出（`delta > capacity`）与读取撕裂（`seq_after - seq_before >= capacity`），验证精确计数与自恢复。
4. **AS6 ARsim 实测验收（`P5C-E2E-01`）**：
   - 在真实 AS6 ARsim 上实测单次 PVI 批量/数组块读大量数据点（如 128 个通道或大型数组）的耗时，并用真实 PVI 链路运行 `RingBufferCollector` 验证端到端块读 + JSONL 落盘与等效单帧通信成本（`< 0.2 ms/帧`）。

---

## 5. 安全红线与验收交付

- A / B / C 三个扩展均为**严格只读**采集能力，不绕过 `RuntimePolicy` 与 Safety 护栏；
- 同步更新 MCP Schema、`README.md`、`SKILL.md` 并通过 `scripts/maintenance/generate_mcp_docs.py --check`；
- 全套 `pytest` 100% 通过，产出完整验收报告 `docs/verification/phase5-ext-a-b-c-verification-YYYYMMDD.md` 及 `var/verification/phase5-ext-abc-YYYYMMDD/` 原始证据。
