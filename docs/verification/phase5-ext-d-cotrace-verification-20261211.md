# Phase 5-D 扩展验收报告：基于贝加莱官方 `CoTrace` 库的命令行硬实时 Trace 封装

交付版本：`0.21.0a2`  
验收日期：`2026-12-11`  
对应计划：[phase5-ext-d-cotrace-cli-plan.md](../plans/phase5-ext-d-cotrace-cli-plan.md)

---

## 1. 验收范围与环境基线

- **仓库路径**：`C:\Users\CNWECUI2\codex_ws\br_device_autodev`
- **基线 Git Commit**：`a4b64c4`（`0.21.0a1` → `0.21.0a2`）
- **权威接口核对来源**：本机 AS6 `mappCockpit 6.7.0` 官方 `CoTrace.fun` / `CoTrace.typ` / `CoTrace.var`
- **交付内容**：
  1. **PLC 侧通用薄封装模板**：`docs/examples/cotrace_agent/`（`CoTraceAgent.typ` / `CoTraceAgent.var` / `CoTraceAgent.st`），暴露统一全局结构体 `gCoTraceAgent`，支持动态配置最多 16 个 PLC 变量或 ACOPOS ParID、采样周期、任务类、触发器与 `CoTraceDataSaveCsv` 导出（**改变量与采样率无需重新编译下载 PLC**）；
  2. **上位机控制器与 CSV 解析器**：`src/br_plc_toolchain/services/cotrace.py`（`CoTraceSpec`、`CoTraceClient`、`fetch_cotrace_csv`、`parse_cotrace_csv`），完整内置官方 `CoTrace.var` 状态码与 `CoTraceRecorderStateEnum` 诊断翻译，支持本地 ARsim `USER` 分区与真机 FTP 自动拉取官方 `<FileName>_001.csv`，原生识别 `EpochTimestamp,SiosTimeUsec,RelativeTime,...` 官方列格式并导出同构 JSONL；
  3. **CLI 子命令组 `plc-cli cotrace`**：`cotrace status`（只读）、`cotrace run`（受 `--execute` 与 `RuntimePolicy` 门禁保护）、`cotrace parse`（离线解析官方 CSV）。

---

## 2. 自动化测试结果汇总

- **新增专项用例（4 个）**：`tests/test_pvi_ext_d_cotrace.py`
  - 覆盖官方 5 列 CSV（`EpochTimestamp,SiosTimeUsec,RelativeTime,...`）、德语 `;` + `,` 格式、JSONL 导出、`CoTraceClient.run()` 完整状态机与拉取、官方错误码 `-2124414958` / `-2124414950` 翻译、`execute=False` 拒绝、`plc-cli cotrace parse`；
- **全套回归结果**：**358 passed, 0 failed, 0 skipped, 240 subtests passed**（退出码 `0`）；
- **MCP 文档同步检查**：`scripts/maintenance/generate_mcp_docs.py --check` 退出码 `0`；
- **原始日志路径**：`var/verification/phase5-ext-d-cotrace-20261211/pytest.log`。

---

## 3. 真实 AS6 ARsim 端到端实测结果（`P5D-E2E-01`）

在独立沙箱副本工程（基于 `p101_inmay_at`，不改动原工程）中集成 `CoTrAgent`（`Main.st`）并以 `BR.AS.Build.exe -simulation -buildRUCPackage` 编译生成 `AR Simulation` RUC 包，启动隔离 AS6 ARsim（`127.0.0.46`，`AR 6.7.8`，TC#1 周期 `8 ms`）执行全链路实测：

| 验收项 | 命令 / 操作 | 实测结果 | 判定 |
| :--- | :--- | :--- | :---: |
| **沙箱编译与仿真启动** | `BR.AS.Build.exe -simulation -buildRUCPackage` + `OfflineCommissioning` | `0 error(s)`，ARsim 进入 `RUN`，测试计数器 `186 → 205` 稳定递增 | **PASS** |
| **只读状态查询** | `plc-cli cotrace status -p <sandbox> -t arsim_cotrace --json` | `exit=0`, `state=IDLE`, `recorder=DISABLED`, `ok=True` | **PASS** |
| **官方硬实时录制 + CSV 拉取解析** | `plc-cli cotrace run ... gCoTraceTestCounter gCoTraceTestWave --duration 0.5 --sample-time 0.002 --task-class 1 --file-device myFileDevice --file-name cli_official --local-user-dir <USER> --execute --json` | `exit=0`, `ok=True`；自动拉回 `cli_official_001.csv` 并生成 JSONL；**`64` 样本、`duration=0.504 s`、实测采样间隔 `P50 = 8.0 ms, P95 = 8.0 ms`（0 抖动）**；`gCoTraceTestCounter` 从 `998 → 1061`（64/64 连续递增、**0 丢帧**），`gCoTraceTestWave` 从 `499.0 → 530.5` | **PASS** |
| **安全门禁（负面用例）** | `plc-cli cotrace run` 不传 `--execute` | `exit=3` (`EXIT_POLICY`), `error_code=CONFIRMATION_REQUIRED` | **PASS** |

### 实测拉回的官方 `CoTraceDataSaveCsv` 原始 CSV 片段
```csv
EpochTimestamp,SiosTimeUsec,RelativeTime,gCoTraceTestCounter,gCoTraceTestWave
1796955514.533000,14508000,-0.008000,998,499
1796955514.541000,14516000,0.000000,999,499.5
1796955514.549000,14524000,0.008000,1000,500
1796955514.557000,14532000,0.016000,1001,500.5
1796955514.565000,14540000,0.024000,1002,501
```

---

## 4. 原始证据与清理确认

- **原始证据**：
  - `var/verification/phase5-ext-d-cotrace-20261211/cotrace_e2e_results.json`
  - `var/verification/phase5-ext-d-cotrace-20261211/fetched_csv/cli_official_001.csv` & `cli_official_001.jsonl`
  - `var/verification/phase5-ext-d-cotrace-20261211/pytest.log`
- **环境收尾核查**：已清理临时沙箱目录 `var/ct_sb` 与 `var/ct_rt`，确认无残留 `worker_main` Python 子进程及本次测试拉起的 ARsim 进程。
