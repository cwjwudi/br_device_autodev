# Phase 5 修改计划：PVI C 接口并发批量读、ANSL 周期推送与高频 Trace 引擎优化

状态：已验收（`0.20.0a1`，见 [phase5-verification-20261210.md](../verification/phase5-verification-20261210.md)）。  
前置依赖：已完成 [Phase 3](phase3-architecture-multiprocess-and-python-migration-plan.md)（PVI 子进程隔离与基准脚手架）；可与 [Phase 4](phase4-safety-regression-and-real-plc-plan.md) 独立推进或在其后实施。  
预计交付版本：`0.20.0a1`

---

## 1. 背景与改造目标

在 [Phase 3 验收报告](../verification/phase3-verification-20261210.md) 的真实 AS6 ARsim 吞吐基准测试（`P3-E2E-05`）中，我们定位了多变量高频读取与 Trace 的真实性能瓶颈：
1. **同步单变量阻塞读导致耗时与变量数呈线性放大**：当前 `PviWorker` 按 `RF=0` 创建变量，`pvipy` 的 `variable.value` 每次调用同步阻塞 C 接口 `PviXRead(..., POBJ_ACC_DATA, ...)`，在 Windows 回环 ARsim 上每个变量固定消耗约 **`15.5 ms`**（32 变量 P50 `496.55 ms`，54 变量 P50 `836.75 ms`，128 变量约 `2000 ms`）。
2. **串行往返未利用 PVI/ANSL 协议并发能力**：`PviCom64.dll` / `Pvi6Com64.dll` 原生提供了非阻塞并发请求（`PviXReadRequest` / `PviXGetNextResponse` / `PviXReadResponse`）以及 ANSL 周期刷新事件推送（`RF=<ms>` + `POBJ_EVENT_DATA`），但 `pvipy` 上层默认路径未利用这些能力。
3. **Windows 默认时钟粒度限制高频定时精度**：`TraceManager._run()` 依赖 `Event.wait()` 调度，在 Windows 默认 `15.625 ms`（64 Hz）系统时钟下，20 ms 周期采样天然存在 `15.6 ms / 31.2 ms` 的量化抖动。

本阶段以**“不破坏现有 MCP / CLI / `PviClient` 契约与安全护栏”**为前提，直接从 B&R PVI C 接口层出发，突破多变量并发读取与高频 Trace 吞吐瓶颈，将 `32~128` 变量批量读取与 `20 ms` Trace 推向工程可用水平。

---

## 2. 现网代码基线核对

| 模块 | 现有文件 | 现状与限制 |
| :--- | :--- | :--- |
| PVI 变量读取 | `src/br_plc_toolchain/backends/pvi/worker.py` | `_get_variable` 固定 `RF=0`；`_read_many` 通过 `for` 循环串行调用 `variable.value`（底层同步 `PviXRead`） |
| 子进程 Worker 边界 | `src/br_plc_toolchain/backends/pvi/subprocess_worker.py`<br>`src/br_plc_toolchain/backends/pvi/worker_main.py` | 已实现独立子进程 JSON-RPC 隔离（IPC 开销 `< 2 ms`），为底层替换为 C-API/原生采集器提供干净边界 |
| 高频 Trace 调度 | `src/br_plc_toolchain/services/pvi_trace.py` | 定时线程周期调用 `service.read_many`，仅支持轮询模式（`sampling_mode="polling_fast"`），未启用 Windows 1 ms 定时精度 |
| 性能基准脚本 | `scripts/benchmark_pvi_trace.py` | 已支持在真实 ARsim 上测量进程内/子进程模式下的单轮 P50/P95/P99 耗时、实际采样间隔与丢点率 |

---

## 3. 详细实施方案

按“先用 C API 消除串行 RTT → 再上 ANSL 周期推送与 1 ms 时钟 → 视实测决定是否下沉原生 C/C++ Worker”三步渐进推进：

### 3.1 异步并发批量读（直调 `PviXReadRequest` / `PviXReadResponse`）

1. **新增底层 C-API 并发批读模块 `src/br_plc_toolchain/backends/pvi/c_batch.py`**
   - 绕过 `pvipy` 的同步 `Variable.value` 属性，直接调用 `PviCom64.dll` / `Pvi6Com64.dll` 已导出的非阻塞 C 接口：
     - 并发提交阶段：对批次内全部已链接变量连续调用 `PviXReadRequest(hPvi, linkID, POBJ_ACC_DATA, ...)`，分配唯一 `request_tag` 关联 `(ref, variable, type_desc)`；
     - 统一收包阶段：在有界超时内循环调用 `PviXGetNextResponse` + `PviXReadResponse`（或配合 `doEvents()` / 事件回调）回收全部响应，按原始 `TypeDescription` 解码为 Python 值；
   - **错误隔离与降级保护**：
     - 单个变量读错（如变量不存在、类型变更）仅标记该条 `ok=False`，不中断同批次其余变量；
     - 遇到传输级错误（`12004` / `12059` / `12060` / 超时）立即取消挂起请求（`POBJ_ACC_CANCEL`）并标记 Worker `dirty`，触发既有断连恢复逻辑；
     - 保留同步串行路径作为显式降级开关（例如环境变量 `BR_PLC_PVI_BATCH_MODE=serial` 或参数回退），确保旧版 PVI / 特殊类型兼容。
2. **接入 `PviWorker._read_many`**
   - 对批次内尚未链接的新变量，先批量创建并统一等待一次 `variable_link_wait_s`（而非逐个等待 `N × 0.25 s`），彻底消除首次批量读 128 变量耗时数十秒的问题；
   - 全部已链接变量走 `c_batch.read_many_async(...)`，目标将 `32~128` 变量单轮读取从 `500~2000 ms` 压缩至 **`< 50 ms`** 级别。

### 3.2 ANSL 周期订阅事件驱动 Trace（`RF=<ms>` + `POBJ_EVENT_DATA`）

1. **新增订阅式 Trace 采集通道（`src/br_plc_toolchain/backends/pvi/cyclic_trace.py` 或集成至 `PviWorker`）**
   - **与常规读写句柄严格隔离**：常规按需读/写仍使用 `RF=0` 变量句柄，Trace 启动时在独立命名空间/临时 Link 集合上创建带 `RF=<interval_ms>`（及 `POBJ_EVENT_DATA` 事件掩码）的订阅变量；
   - **PLC 侧合包推送 + 上位机内存快照**：
     - `PviWorker` 持续泵事件（`doEvents()`，在高频 Trace 活跃时将 `event_poll_s` 动态收敛至 `1~2 ms`），收到 `POBJ_EVENT_DATA` 回调后仅以 O(1) 成本更新内存快照数组与时间戳；
     - 采样线程按目标 `interval_ms` 读取内存快照写入 JSONL 流，避免采样节拍被网络往返阻塞；
   - **严格的资源回收护栏**：
     - Trace 停止、完成、超时或异常退出时，必须在 `finally` 中逐个 `PviXUnlink` / `.kill()` 所有 `RF>0` 临时变量，防止在 PLC / PVI Manager 侧残留周期订阅占用通信带宽。
2. **扩展 `TraceManager` 采样模式选择**
   - 支持 `sampling_mode`: `"auto"`（默认）| `"cyclic_push"` | `"async_batch"` | `"polling_fast"`；
   - `"auto"` 策略：当 `interval_ms <= 50` 且变量数 `>= 4` 时优先选用实测最优的 `"cyclic_push"`（或 `"async_batch"`），低频/单变量可直接走 `"async_batch"`；
   - 在 `plc_start_pvi_trace` 与 `plc_get_pvi_trace_status` 返回中准确标注实际生效的 `sampling_mode`、更新后的 `estimated_min_interval_ms` 以及订阅统计（如 `event_updates_received`）。

### 3.3 Windows 精密时钟调度与原生 C/C++ Worker 决策门槛

1. **Windows 1 ms 定时精度（`winmm.dll`）**
   - 在 `TraceManager._run()` 中，当 `interval_ms < 50` 且运行在 Windows 上时，通过 `ctypes.windll.winmm.timeBeginPeriod(1)` 提升系统定时器精度，并在 `finally` 中严格配对调用 `timeEndPeriod(1)` 还原，避免全局功耗副作用。
2. **原生 C/C++ 采集器下沉决策门槛（按数据驱动，不盲目引入编译链）**
   - 完成 3.1 + 3.2 + 3.3(1) 后，立即使用 `scripts/benchmark_pvi_trace.py` 在真实 AS6 ARsim 上复测 `32 / 64 / 128` 变量 × `20 ms / 50 ms`；
   - **决策标准**：
     - 若 Python + `ctypes` 直调 PVI C API 已稳定达成 **64 变量 @ 20 ms 丢点率 < 1%** 且 **128 变量 @ 20 ms 丢点率 < 2%（P95 间隔 < 25 ms）**，则以纯 Python + `ctypes` 方案收口，保持仓库零额外 C 编译器依赖；
     - 若 Python GIL 或回调调度在 128 变量 @ 20 ms 下仍导致明显丢点或 CPU 飙升，则基于 Phase 3 已建立的 `SubprocessPviWorker` 子进程边界，新增独立原生 C/C++ 工程（`native/pvi_worker/`，使用 MSVC / MinGW 动态加载 `PviCom64.dll` / `Pvi6Com64.dll`，输出预编译或按需构建的 `pvi_fast_worker.exe`），实现完全无 GIL 的 C 级高频采集。

### 3.4 安全红线与契约兼容

- 本阶段涉及的批量读与周期订阅均严格为**只读操作**，不得绕过 `RuntimePolicy` 或对 `production` / Safety 对象放宽任何权限；
- 保持 `MAX_READ_BATCH = 128`、`MAX_VARIABLES = 128`、`MAX_SAMPLES = 30_000`、`MAX_FILE_BYTES = 50 MiB` 与 `RETENTION_DAYS = 7` 有界约束；
- 如增改任何 MCP Schema 字段（例如为 `plc_start_pvi_trace` 增加可选 `sampling_mode`），必须同步运行 `scripts/maintenance/generate_mcp_docs.py` 并更新 `SKILL.md`。

---

## 4. 自主开发测试与验收规程（必须全部执行）

### 4.1 自动化单元测试与故障注入（`pytest`）

新增并运行以下测试文件，确保全套回归 100% 通过：

1. **`tests/test_pvi_async_batch_read.py`**
   - 模拟 `PviXReadRequest` / `PviXGetNextResponse` / `PviXReadResponse` 乱序返回响应，验证结果顺序与变量映射 100% 正确；
   - 单变量返回错误码时仅该项 `ok=False`，其余变量正常返回；
   - 超时或传输错误时正确调用 `POBJ_ACC_CANCEL` 并标记 Worker `dirty`；
   - 验证 `BR_PLC_PVI_BATCH_MODE=serial` 降级开关生效。
2. **`tests/test_pvi_cyclic_trace.py`**
   - 验证 `RF=<ms>` 订阅创建、内存快照更新、Trace 结束/异常时 `finally` 100% 释放临时 `RF>0` Link 句柄（无泄漏）；
   - 验证 Windows `timeBeginPeriod(1)` / `timeEndPeriod(1)` 成对调用（包括异常退出路径）；
   - 验证 `sampling_mode` 自动选择与显式指定逻辑。
3. **全套回归命令**：
   ```powershell
   cd C:\Users\CNWECUI2\codex_ws\br_device_autodev
   .\.venv\Scripts\python.exe -m pytest -v > var\verification\phase5-YYYYMMDD\pytest.log 2>&1
   .\.venv\Scripts\python.exe scripts\maintenance\generate_mcp_docs.py --check
   ```

### 4.2 本机真实 AS4 + AS6 ARsim 端到端与性能验收矩阵

使用本机真实 AS6 ARsim（含 ≥ 128 个可读标量/展开叶子变量的工程，如 `260004` 或 `p101_inmay_at`）及 AS4 ARsim（`SD_SMA_SCADA_DEMO`）完成以下 5 项实测：

| Case ID | 验收项 | 操作步骤 | 通过标准 |
| :--- | :--- | :--- | :--- |
| **P5-E2E-01** | 异步批量读提速对比 | 在真实 AS6 ARsim 上对 `32 / 64 / 128` 变量分别运行 `serial`（Phase 3 基线）与 `async_batch`（`PviXReadRequest`）各 50 轮 | `async_batch` P50 耗时显著优于串行基线（目标 32 变量 `< 50 ms`，128 变量相比串行提速 ≥ 5 倍），且读回值与串行 100% 一致 |
| **P5-E2E-02** | 高频 Trace 20 ms 实测矩阵 | 运行 `scripts/benchmark_pvi_trace.py` 跑 `32 / 64 / 128` 变量 × `20 ms / 50 ms`（每档 10 秒），覆盖 `async_batch` 与 `cyclic_push` 两种模式 | 产出完整 P50/P95/P99 间隔、丢点率、CPU 占用对比表；验证 32~64 变量 @ 20 ms 相比 Phase 3（96% 丢点）大幅改善 |
| **P5-E2E-03** | AS4 + AS6 双版本兼容性 | 在单会话子进程隔离模式下，分别对 AS4（`PVI4`）与 AS6（`PVI6`）执行 `async_batch` 批量读与 `cyclic_push` 短 Trace | 两个 PVI 家族 DLL 均正常调用 C API，无崩溃、无内存访问违例、读写准确 |
| **P5-E2E-04** | 故障注入与订阅防泄漏 | 1) 批次中混入 2 个不存在变量执行 `read_many`；2) 连续启动/停止 10 次 64 变量 `cyclic_push` Trace，并模拟中途强杀 ARsim 一次 | 不存在变量仅单条报错、其余变量正常；10 次启停后无残留 `RF>0` 订阅句柄、无句柄泄漏与进程残留 |
| **P5-E2E-05** | 首次冷启动 128 变量建链提速 | 新建会话首次直接调用 `read_many` 读取 128 个未缓存变量 | 统一批量建链（不再串行等 `128 × 0.25 s = 32 s`），首轮耗时显著缩短且全部读回有效值 |

### 4.3 必须交付的完整验收报告

实施完成后，生成 `docs/verification/phase5-verification-YYYYMMDD.md`（原始证据存入 `var/verification/phase5-YYYYMMDD/`），报告必须包含：
1. **自动化测试统计**：总用例数、新增用例数、通过/失败数、`pytest.log` 路径、`generate_mcp_docs.py --check` 结果。
2. **Phase 3 基线 vs Phase 5 优化前后吞吐对比表**：逐档列出 `32 / 64 / 128` 变量 × `20 ms / 50 ms` 的单轮耗时、实际间隔 P50/P95/P99、丢点率与 CPU 占用。
3. **是否需要原生 C/C++ Worker 的量化评估结论**：依据实测数据明确给出“纯 Python + `ctypes` C-API 已达标”或“已落地原生 C/C++ 采集器”的结论。
4. **故障注入、句柄清理与进程收尾核查**：确认无残留 `worker_main`、`ar000loader`、`PVITransfer` 进程及未释放的 `timeBeginPeriod(1)` / PVI 订阅对象。
