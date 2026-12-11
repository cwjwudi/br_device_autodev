# Phase 5-D 扩展计划：基于贝加莱官方 `CoTrace` 库的命令行硬实时 Trace 封装

状态：已验收（`0.21.0a2`，见 [phase5-ext-d-cotrace-verification-20261211.md](../verification/phase5-ext-d-cotrace-verification-20261211.md)）。  
预计交付版本：`0.21.0a2`

---

## 1. 背景与目标

贝加莱官方未提供独立的命令行 Trace 工具，但 Automation Runtime / mapp Cockpit 底层提供了完整的官方硬实时 Trace 系统库 **`CoTrace`**（`CoTrace.fun` / `CoTrace.typ` / `CoTrace.var`）：
- 支持 PLC 全局/任务变量及 ACOPOS 驱动器 ParID（`*ACP:IF3.ST2_Axis1:355`）；
- 支持硬实时 Task Class 采样（如 `coTRACE_PARAM_PV_TASK_CLASS = 1.0`、`coTRACE_PARAM_PLC_SAMPLE_TIME = 0.001` s = 1 ms，或 ACOPOS 400 µs）；
- 支持硬件/软件条件触发与预触发（`CoTraceConfigAddStartTriggerExt`、`TriggerOffsetTime < 0`）；
- 支持 `CoTraceDataSaveCsv` 直接输出标准 `<FileName>000.csv` 与 `<FileName>.dat` 到 PLC `FileDevice`（如 `USER` 分区）。

本扩展通过“**PLC 侧极薄通用控制模块 `CoTraceAgent` + 上位机 `CoTraceClient` & `plc-cli cotrace` CLI**”打通官方硬实时 Trace 的全自动命令行调用与 CSV 回收闭环，**后续增删采样变量、调整采样率/触发条件均无需重新编译下载 PLC**。

---

## 2. 架构与接口契约

### 2.1 PLC 侧通用薄封装（`docs/examples/cotrace_agent/`）

基于 AS6 官方 `CoTrace.fun`（已逐项核对真实 FB 签名与枚举值），提供可直接拖入任意 AS 工程的 `CoTraceAgent`（`CoTraceAgent.typ` / `CoTraceAgent.var` / `CoTraceAgent.st`），暴露统一全局结构体 `gCoTraceAgent : CoTraceAgent_typ`：
- **配置区 `Cfg`**：`TotalRecordingTime (REAL)`、`TriggerOffsetTime (REAL)`、`PlcSampleTime (REAL)`、`PvTaskClass (USINT)`、`DataPointCount (USINT, 1..16)`、`DataPoints[0..15] (STRING[127])`、`TriggerEnabled (BOOL)`、`TriggerDataPoint (STRING[127])`、`TriggerCondition (DINT)`、`TriggerThreshold (LREAL)`、`TriggerWindow (LREAL)`、`FileDevice (STRING[63])`、`FileName (STRING[63])`、`ColumnSeparator (STRING[1])`、`DecimalMark (STRING[1])`；
- **命令区 `Cmd`**：`Start (BOOL)`、`ForceTrigger (BOOL)`、`ForceStop (BOOL)`、`Reset (BOOL)`；
- **状态区 `Status`**：`State (UINT)`（`0=IDLE, 10=RESET_OLD, 20=CREATE, 30=SET_TIMING, 35=SET_PARAMS, 40=ADD_DP, 45=ADD_TRIG, 50=RECORDING, 60=SAVE_CSV, 70=DONE, 90=ERROR`）、`Busy (BOOL)`、`Done (BOOL)`、`DataAvailable (BOOL)`、`Saved (BOOL)`、`Error (BOOL)`、`ErrorStep (UINT)`、`StatusID (DINT)`、`RecorderState (DINT)`、`OutputFileName (STRING[80])`、`RunCounter (UDINT)`。
- **遵循官方生命周期约束**：每次新录制前强制 Disable `CoTraceRecorder` 与 `CoTraceConfigCreate` 至少 1 个周期以释放旧 `ConfigIdent`；等待 `CoTraceDataSaveCsv.Done=TRUE` 后再结束录制。

### 2.2 上位机控制器与 CLI（`src/br_plc_toolchain/services/cotrace.py` & `cli/app.py`）

1. **`CoTraceSpec` & `CoTraceClient`**：
   - `status()`：只读查询 `gCoTraceAgent.Status`（含 `StatusID` 官方错误码文字翻译，来自 `CoTrace.var`）；
   - `run(spec, *, execute=False, ...)`：严格遵守 `RuntimePolicy` 与 `execute=True` 安全门禁（`production` 永久拒绝），依次写入 `Cfg` → 置位 `Cmd.Start=TRUE` → 轮询状态直到 `Saved=TRUE` 或 `Error=TRUE` → 自动从本地 ARsim `USER` 目录或目标 FTP 服务器拉回 `<FileName>000.csv` → 解析官方 CSV 并输出结构化统计与可选 JSONL；
   - `parse_cotrace_csv(csv_path)`：解析 B&R `CoTraceDataSaveCsv` 生成的标准 CSV（支持 `,` / `;` 分隔符与 `.` / `,` 小数点），返回列名、样本数、起止时间、实测采样周期 P50/P95 及导出 JSONL。
2. **CLI 子命令 `plc-cli cotrace`**：
   - `plc-cli cotrace status -p <dir> -t <target> [--agent-var gCoTraceAgent] --json`
   - `plc-cli cotrace run -p <dir> -t <target> <dp1> [dp2 ...] --duration 2.0 --sample-time 0.001 --task-class 1 --file-device USER --file-name trace_cli [--local-user-dir ... | --ftp-host ...] --execute --json`
   - `plc-cli cotrace parse <csv_path> [--jsonl-out ...] --json`

---

## 3. 测试与端到端实测验收

1. **自动化单元测试（`tests/test_pvi_ext_d_cotrace.py`）**：
   - 模拟 `gCoTraceAgent` 完整录制与保存状态机，验证 `CoTraceClient.run()` 写入参数、轮询状态、拉取本地 CSV、解析波形与导出 JSONL；
   - 验证 `execute=False` 被安全拒绝、`CoTrace` 官方错误码（如 `-2124414958` `INVALID_DP_NAME`、`-2124414950` `FILEIO_FAILED`）准确诊断；
   - 验证 CSV 解析兼容 `,` / `;` 与科学计数法。
2. **真实 AS6 ARsim 端到端实测（`P5D-E2E-01`）**：
   - 在独立沙箱副本工程（不修改任何既有项目）中集成官方 `CoTrace` 库与 `CoTraceAgent`，用 `plc-cli build` 编译生成 RUC 包并启动隔离 AS6 ARsim；
   - 通过 `plc-cli cotrace run` 真实触发官方 `CoTraceRecorder` 录制高频变量并由 `CoTraceDataSaveCsv` 输出真实 CSV，自动拉回并解析验证采样间隔、样本数与数值变化，产出验收报告 `docs/verification/phase5-ext-d-cotrace-verification-20261211.md`。
