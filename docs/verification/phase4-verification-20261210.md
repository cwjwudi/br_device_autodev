# Phase 4 阶段验收报告（安全策略解耦收紧、`ScenarioRunner` 回归脚手架与真机护栏）

交付版本：`0.19.0a1`  
验收日期：`2026-12-10`  
对应计划：[phase4-safety-regression-and-real-plc-plan.md](../plans/phase4-safety-regression-and-real-plc-plan.md)  
第二段物理测试 PLC 验收状态：**`PENDING_HARDWARE`**（本机无可用专用物理测试 PLC 授权；未以 ARsim 结果替代真机结论）

---

## 1. 验收范围与环境基线

- **仓库路径**：`C:\Users\CNWECUI2\codex_ws\br_device_autodev`
- **基线 Git Commit**：`f3184c5`（`0.18.0a1` → `0.19.0a1`）
- **Python 解释器**：`C:\Users\CNWECUI2\codex_ws\br_device_autodev\.venv\Scripts\python.exe`（Python `3.12.10`，pytest `9.2.0`，pvipy `1.2.11`）
- **工具链**：`as6_default`（Automation Studio `6.7` + `PVI6`）
- **端到端测试工程**：`C:\Users\CNWECUI2\codex_ws\p000_base_as_prj\base_prj\base_prj.apj`（Config `Config1`，AR `6.7.8`，隔离测试目标 `arsim_slot2` / IP `127.0.0.2`）
- **验收范围**：
  1. **角色天花板与写策略解耦**：`role`（`arsim` / `dedicated_test_plc` / `production`）仅负责硬件性质与不可逾越的最高安全边界；支持 `targets.<name>.pvi` 覆盖工程顶层 `pvi`；支持 `write_policy` 三种模式（`whitelist` / `blacklist` / `allow_all`，其中 `allow_all` 仅限 `arsim`）；ARsim 显式白名单严格生效且空白名单拒绝写入；新增全局不可变 Safety / 物理 I/O 底层护栏（`*safety*`、`*safeio*`、`*physicalio*`、`*iomap*`、`iomodule:*`）；并在 `RuntimePviService.write` / `write_many` 中实现前置静态策略快速拦截（在发起任何在线 PVI 请求之前即阻断违规写入）；
  2. **公开场景回归测试脚手架 `ScenarioRunner`**：新增 `src/br_plc_toolchain/testing/scenario.py` 并从顶层 `br_plc_toolchain` 导出，提供结构化分步计时、自动后台 Trace、失败自动 Logger 聚合取证、`finally` 异常安全变量还原（显式报告 `restore_ok`）与 JSON + Markdown 双格式报告；新增 `docs/examples/scenario_regression_template.py` 并更新 `SKILL.md`；
  3. **物理测试 PLC 分级下载超时与安全护栏**：`config/defaults/base.json` 新增 `download.physical_timeout_seconds`（默认 `180` 秒，工程可在 `30~300` 秒范围内调整；ARsim 保持 `1~60` 秒）；`dedicated_test_plc` 默认启用 `strict_download_check: true`（元数据不匹配时阻断而非降级为告警）；服务端在 `handlers/download.py` 层对 `production` 与非 ARsim 的 `bypass_download_safety` / `force_arsim_download` 直接返回 `POLICY_DENIED`。

---

## 2. 自动化测试结果汇总

- **回归命令**：
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -v | Tee-Object -FilePath var\verification\phase4-20261210\pytest.log
  .\.venv\Scripts\python.exe scripts\maintenance\generate_mcp_docs.py --check
  ```
- **测试统计**：
  - Phase 3 基线用例数：293
  - Phase 4 新增专项测试文件（3 个）：
    - `tests/test_runtime_policy_v2.py`（角色天花板、目标级 `targets.<name>.pvi` 覆盖、ARsim 白名单/空白名单/`allow_all`/黑名单、全角色不可变 Safety 护栏、`loader.py` 校验）
    - `tests/test_scenario_runner.py`（PASS 闭环 + Trace + 还原、FAIL 自动 Logger 取证 + 还原、还原失败显式 `restore_ok=false`）
    - `tests/test_physical_plc_guardrails.py`（物理 PLC `30~300s` 超时预算、`bypass_download_safety` 非 ARsim 永久 `POLICY_DENIED`、`production` 全路径拒绝、`strict_download_check=true` 默认传播与 PowerShell 严格阻断检查）
  - 最终全套回归结果：**338 passed, 0 failed, 0 skipped, 240 subtests passed**（退出码 `0`）
- **MCP 文档同步检查**：`scripts/maintenance/generate_mcp_docs.py --check` 退出码 `0`（`README.md` 与 `schemas.py` / `0.19.0a1` 完全一致）。
- **原始日志路径**：`var/verification/phase4-20261210/pytest.log`

---

## 3. 第一段：本机 ARsim 端到端实测矩阵（P4-ARSIM-01 ~ P4-ARSIM-04）

所有 4 项均在本机隔离 AS6 ARsim（`127.0.0.2`，`base_prj/Config1`，AR `6.7.8`）上实测完成，原始结构化结果保存于 `var/verification/phase4-20261210/e2e_results.json`。

| Case ID | 验收项 | 操作步骤与关键参数 | 预期结果 | 实测结果摘要 | 耗时 | 判定 |
| :--- | :--- | :--- | :--- | :--- | :---: | :---: |
| **P4-ARSIM-01** | ARsim 白名单生效、目标级 `pvi` 覆盖与 Safety 不可变拦截 | 顶层 `pvi` 设 `allow_all`，目标级 `targets.arsim_slot2.pvi` 覆盖为 `whitelist: ["gScaleTest.Input"]`；分别写名单内变量、名单外变量 `gScaleTest.Parameters.InMax` 与 `Safety:Enable` | 名单内写入成功并还原；名单外与 Safety 均在发起在线写之前被拒绝 | `allowed_write_ok=true`；名单外报 `Variable is not in the PVI write whitelist`；`Safety:Enable` 报 `POLICY_DENIED: ... immutable Safety/physical I/O guardrail`（未触发 PVI 11033） | 1.14 s | **PASS** |
| **P4-ARSIM-02** | `ScenarioRunner` 正常回归闭环 | 启动 20 ms 后台 Trace（`gScaleTest.Input`, `gScaleTest.Parameters.InMax`），写入目标值并 `assert_eventually`，退出时自动按 `restore_writes` 还原 | 报告状态 `PASS`，Trace 文件完整可读，退出后变量已还原为 `0.0` | `status=PASS`、`restore_ok=true`、`post_restore_value=0.0`、Trace 采样 `8` 帧文件存在，产出 JSON + Markdown 报告 | 1.64 s | **PASS** |
| **P4-ARSIM-03** | `ScenarioRunner` 失败自动留证与还原 | 写入 `gScaleTest.Input` 后注入不可能满足的 `assert_eventually(..., lambda _v: False, timeout_s=0.3)` | 报告状态 `FAIL`，自动采集 Trace 与 Logger 聚合快照，且 `restore_writes` 仍完整执行 | `status=FAIL`、`restore_ok=true`、`post_restore_value=0.0`、`logger_ok=true`（真实 AS6 Logger 聚合采集成功），Trace 与双格式报告均完整落盘 | 10.44 s | **PASS** |
| **P4-ARSIM-04** | 全量现有下载可靠性复测 | 运行 `scripts/verify_arsim_downloads.py --case base_prj.apj arsim_slot2 --count 10` | 10 次连续下载全部可闭合查询状态，无残留进程，不退化既有可靠性 | **10/10** `transfer_succeeded`（单次 `12.562s ~ 19.922s`，全部 `reply=True closed=True`，退出码 `0`） | 177.52 s | **PASS** |

- **`ScenarioRunner` PASS 报告证据**：
  - `var/verification/phase4-20261210/scenarios/20261210_080939_p4_arsim_pass_regression.json`
  - `var/verification/phase4-20261210/scenarios/20261210_080939_p4_arsim_pass_regression.md`
- **`ScenarioRunner` FAIL 报告证据**：
  - `var/verification/phase4-20261210/scenarios/20261210_080940_p4_arsim_fail_regression.json`
  - `var/verification/phase4-20261210/scenarios/20261210_080940_p4_arsim_fail_regression.md`

---

## 4. 故障注入与安全护栏验证结果

| 负面 / 安全场景 | 验证层级 | 实测结果 / 错误码 | 判定 |
| :--- | :--- | :--- | :---: |
| 对不存在的 Safety 变量 `Safety:Enable` 发起 PVI 写 | 实测（P4-ARSIM-01）+ 单测 | `RuntimePviService` 前置静态拦截立即抛 `AccessDenied`（`POLICY_DENIED`），未向 PVI 发送在线请求（实测阶段暴露并修复了先查 `variable_info` 导致报 `Pvi-Error 11033` 的缺陷） | **PASS** |
| ARsim 显式配置空白名单 `write_whitelist: []` | 单测（`test_runtime_policy_v2.py`） | 拒绝写入并明确提示可改为 `allow_all` 或 `blacklist` | **PASS** |
| 非 ARsim 角色配置 `write_policy: "allow_all"` | 单测（`test_runtime_policy_v2.py`） | `load_project_config` 加载期与 `RuntimePolicy` 运行期双重拒绝 | **PASS** |
| `dedicated_test_plc` 启用 `bypass_download_safety=true` | 单测（`test_physical_plc_guardrails.py`） | 服务端直接返回 `POLICY_DENIED`，不调用 PowerShell | **PASS** |
| `dedicated_test_plc` 元数据不完整且未关闭 `strict_download_check` | 单测（`test_download_target_defaults.py` + `test_physical_plc_guardrails.py`） | `Test-DownloadSafety` 默认阻断（`ok=false`），不再静默降级为警告 | **PASS** |
| `production` 角色发起写、下载检查或 RUC 下载 | 单测（`test_runtime_policy_v2.py` + `test_physical_plc_guardrails.py`） | 全路径硬拒绝（`POLICY_DENIED` / `Production writes are permanently denied`） | **PASS** |
| `ScenarioRunner` 退出还原写入失败 | 单测（`test_scenario_runner.py`） | 报告明确标注 `restore_ok: false`、`ok: false` 并记录失败明细，不静默吞错 | **PASS** |

---

## 5. 第二段：专用物理测试 PLC 专项验收（P4-PLC-01 ~ P4-PLC-06）

- **当前状态**：**`PENDING_HARDWARE`**
- **说明**：本次验收环境未接入获用户显式授权的专用物理测试 PLC 台架 IP。遵循阶段纪律，不以 ARsim 结果替代真机验收结论；`P4-PLC-01` ~ `P4-PLC-06`（真实硬件只读探针与 `strict_download_check` 核对、真机变量读写、安全护栏负向实测、>60 秒大包真机 RUC 下载与结果恢复、授权 Warmstart）待后续上物理台架后补测并追加记录。

---

## 6. 原始证据索引、清理确认与 `1.0.0` 发布就绪评估

- **原始证据路径**：
  - 自动化测试日志：`var/verification/phase4-20261210/pytest.log`
  - 端到端实测脚本与结果：`var/verification/phase4-20261210/run_phase4_e2e.py`、`var/verification/phase4-20261210/e2e_results.json`
  - `ScenarioRunner` PASS / FAIL 报告：`var/verification/phase4-20261210/scenarios/`
  - 下载可靠性 10 次连续复测记录：`var/verification/phase4-20261210/download_reliability_1796890191.jsonl`
  - 清理核查日志：`var/verification/phase4-20261210/cleanup_check.log`
- **环境收尾核查结果**：
  ```text
  === Get-Process ar000loader, ar000, PVITransfer ===
  Name           Id Path
  ----           -- ----
  ar000loader 33528 C:\Users\CNWECUI2\codex_ws\data_collector_runtime_as\Temp\Simulation\cp1586\5APC3100_KBU2_000\ar000loader.exe

  === worker_main Python subprocesses ===
  (none)
  ```
  本次测试创建的 3 个 `arsim_slot2` 临时实例目录已全部通过 `arsim clean` 清理完毕，无残留测试 ARsim、`PVITransfer` 或 `worker_main` 子进程；原有 `ar000loader`（PID `33528`）保持完好。
- **工具链 `1.0.0` 发布就绪评估**：
  - **本机 ARsim 工程开发与自动回归基线**：Phase 1~4 全部能力、338 项单元测试、AS4/AS6 双版本并存、下载可靠性与 `ScenarioRunner` 闭环均已实测通过，**已具备 `0.19.0a1` 交付条件**。
  - **升级 `1.0.0` 前唯一阻塞项**：需在专用物理测试 PLC 台架上完成第二段真机验收（`P4-PLC-01` ~ `P4-PLC-06`），验证真实网络环境下的 `physical_timeout_seconds`（>60s 传输）、`strict_download_check=true` 真实元数据匹配以及真机 Warmstart 恢复，完成后即可正式发布 `1.0.0`。
