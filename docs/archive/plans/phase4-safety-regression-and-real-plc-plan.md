# Phase 4 修改计划：安全策略解耦收紧、场景回归脚手架与测试台架 / 真机验收

状态：第一段（代码改造 + 单元测试 + 本机 ARsim 端到端实测）已验收交付 `0.19.0a1`（见 [phase4-verification-20261210.md](../verification/phase4-verification-20261210.md)）；第二段物理测试 PLC 验收状态：`PENDING_HARDWARE`。  
前置依赖：完成 [Phase 1](phase1-runtime-lifecycle-and-diagnostics-plan.md)、[Phase 2](phase2-project-topology-and-variable-dx-plan.md) 与 [Phase 3](phase3-architecture-multiprocess-and-python-migration-plan.md)。  
目标交付版本：`0.19.0a1`（向 `1.0.0` 工程级发布基线收口）

---

## 1. 背景与改造目标

在前三阶段补齐工具能力与底层架构后，工具链从“本机 ARsim 辅助开发”迈向“可长期沉淀回归用例、可受控用于专用测试台架 / 物理测试 PLC”仍存在 3 项关键短板：
1. **角色天花板与写策略耦合、作用域错位**：
   - `role` 定义在 `targets.<name>` 级，但 `pvi.write_policy / write_whitelist / write_blacklist` 仅挂在工程顶层，多目标工程无法同时表达“ARsim 放开调试 + 物理测试 PLC 严格白名单”；
   - `src/br_plc_toolchain/policy/runtime.py` 中 `role == "arsim" and mode != "blacklist"` 直接绕过白名单校验，导致 ARsim 显式配置 `write_policy: "whitelist"` 时静默失效；
   - `pvi_write_error` 缺少不可变 Safety / 物理 I/O 底层护栏。
2. **复杂闭环验证难以沉淀为可复用回归套件**：缺少基于 `PviClient` 的统一回归夹具，无法自动串起分步计时、后台 Trace、失败自动 Logger 取证与异常安全变量还原。
3. **测试台架 / 真实 PLC 缺少分级超时与严格下载检查**：`download.timeout_seconds` 硬限 `1~60` 秒，不区分 `arsim` 与 `dedicated_test_plc`；`Test-DownloadSafety` 对 `dedicated_test_plc` 将部分元数据不匹配降级为告警而非默认阻断；且尚无真机端到端验收记录。

本阶段完成上述 **3 项工程化与安全收口任务**。

---

## 2. 现网代码基线核对

| 模块 | 现有文件 | 现状与限制 |
| :--- | :--- | :--- |
| 运行时写策略 | `src/br_plc_toolchain/policy/runtime.py` | 第 23-24 行忽略 ARsim 白名单；不支持 `allow_all`；无 `targets.<name>.pvi` 覆盖；无不可变 Safety 拦截 |
| 工程配置校验与初始化 | `src/br_plc_toolchain/config/loader.py`<br>`tools/mcp_server/project_init.py` | 顶层 `pvi.write_policy` 仅接受 `whitelist`/`blacklist`；`arsim` 模板默认写入 `whitelist: []` |
| 下载超时与安全检查 | `config/defaults/base.json`<br>`tools/mcp_server/download.py`<br>`tools/plc_toolchain.ps1` | `download.timeout_seconds` 硬限 `1~60` 秒；`dedicated_test_plc` 与 `arsim` 同样把元数据不匹配降级为告警 |
| 公开 Python SDK | `src/br_plc_toolchain/client.py`<br>`src/br_plc_toolchain/__init__.py` | 已提供 `PviClient`，缺少带自动留证与自动还原的 `ScenarioRunner` |

---

## 3. 详细实施方案

### 3.1 解耦角色天花板与写策略，支持目标级 `pvi` 覆盖（所见即所得）

采用正交两层模型，彻底消除 `role` 与 `write_policy` 的职责重叠：

1. **`role` 仅定义设备身份与硬性安全天花板（共 3 个合法配置值）**
   - `arsim`：本机仿真器（必须是 loopback IP；允许 ARsim 生命周期管理、`allow_all` 写策略、只接收 AR000 包）；
   - `dedicated_test_plc`：专用物理测试 PLC（只接收物理包；禁止 `allow_all` 与 `bypass_download_safety`；下载/重启默认关闭，需显式开启；默认启用 `strict_download_check: true`）；
   - `production`：生产 PLC（硬熔断：永久拒绝一切写入、下载与重启，无视任何局部开关）；
   - （内部兜底态 `unregistered`：未登记的非回环 IP 默认只读，拒绝写入/下载/重启）。
2. **写策略支持目标级覆盖（向后兼容顶层 `pvi`）**
   - `br-auto-dev.json` 允许在 `targets.<name>.pvi` 中配置该目标专属的 `enabled`、`write_policy`、`write_whitelist`、`write_blacklist`、`restore_writes` 等字段；
   - 解析顺序：`targets.<name>.pvi` 覆盖顶层 `pvi`（单目标工程可继续只配顶层 `pvi`，100% 向后兼容）。
3. **修改 `src/br_plc_toolchain/policy/runtime.py` 与 `src/br_plc_toolchain/config/loader.py`**
   - 支持三种 `write_policy`：`whitelist` | `blacklist` | `allow_all`（`allow_all` **仅限 `role == "arsim"`**，其他角色在配置加载期与运行期均直接拒绝）；
   - **不可变底层护栏**：无论任何 `role` 或 `write_policy`（含 `arsim` + `allow_all`），变量路径命中不可变 Safety / 物理 I/O 模式（`*safety*`、`*safeio*`、`*physicalio*`、`*iomap*`、`iomodule:*`）时永久拒绝写入；
   - **所见即所得的精确规则**：
     - `role == "arsim"` 且有效 `pvi` 未显式设置 `write_policy` 且未配置非空名单 → 默认等效 `allow_all`；
     - 显式配置 `write_policy: "whitelist"` 且 `write_whitelist` **非空** → **无论 `arsim` 还是 `dedicated_test_plc`，均严格按白名单校验**；
     - 显式配置 `write_policy: "whitelist"` 且 `write_whitelist` 为空 → 拒绝写入（对 `arsim` 明确提示可设为 `allow_all` 或切换 `blacklist`）；
     - 显式配置 `write_policy: "blacklist"` → 按黑名单拦截；
     - `dedicated_test_plc` 未配 `write_policy` 时默认 `whitelist`（空名单即拒写）。
4. **同步更新模板与文档**：更新 `config/examples/br-auto-dev.example.json`、`tools/mcp_server/project_init.py`（`arsim` 模板默认 `write_policy: "allow_all"`）、`README.md` 与 `SKILL.md`。

### 3.2 公开场景回归测试脚手架（`ScenarioRunner`）

1. **新建 `src/br_plc_toolchain/testing/scenario.py` 并从顶层 `br_plc_toolchain` 导出**
   - 基于 `PviClient` 的轻量 Python 夹具：
     ```python
     from br_plc_toolchain import PviClient, ScenarioRunner

     with PviClient.from_project(r"C:\path\to\project", target="arsim") as plc:
         runner = ScenarioRunner(
             plc,
             name="p106_cam_cycle_regression",
             report_dir=r"var/scenarios",
             trace_variables=["Main:eState", "Main:ReadyStep"],
             trace_interval_ms=20,
             auto_logger_on_fail=True,
             auto_restore=True,
         )
         with runner.run() as ctx:
             ctx.step("power_on", lambda: ...)
             ctx.assert_eventually("Main:eState", lambda v: v == 3, timeout_s=10.0)
     ```
   - 核心能力：
     - **结构化分步执行与计时**：记录每个 `step` / `assert_eventually` 的起止时间、耗时、结果、失败堆栈；
     - **自动后台 Trace**：进入上下文自动 `start_trace`，退出自动 `stop_trace` 并将 `trace_file` 与采样统计写入报告；
     - **失败自动取证**：任一步骤失败或异常时，自动采集 Logger 聚合摘要（支持内置调用 `diagnose_loggers` 或注入自定义 `logger_fetcher`）并附入报告；
     - **异常安全还原（`finally`）**：退出时按目标有效 `pvi.restore_writes` 与 `ctx.on_cleanup(...)` 回调还原变量，校验读回结果并明确记录 `restore_ok`（失败绝不静默吞错）；
     - **结构化产出**：每次运行生成 `var/scenarios/<timestamp>_<name>.json` 与易读 Markdown 摘要（`<timestamp>_<name>.md`）。
2. **提供参考模板与指引**：新增 `docs/examples/scenario_regression_template.py`，并在 `.agents/skills/br-plc-toolchain/SKILL.md` 中补充回归沉淀指引。

### 3.3 面向测试台架 / 真实 PLC 的分级超时与安全护栏

1. **下载超时按目标角色分级（`config/defaults/base.json`、`tools/mcp_server/download.py`、`tools/mcp_server/handlers/download.py`）**
   - `download.timeout_seconds`（`arsim` 上限）：保持 `60` 秒（允许 `1~60` 秒）；
   - 新增 `download.physical_timeout_seconds`（`dedicated_test_plc` 上限）：默认 `180` 秒（允许工程配置在 `30~300` 秒范围内调整）；
   - `production` 角色在服务端下载/检查入口直接返回 `POLICY_DENIED` 硬拒绝。
2. **收紧物理测试 PLC 的下载安全检查（`loader.py`、`schemas.py`、`handlers/download.py`、`toolchain.py`、`tools/plc_toolchain.ps1`）**
   - 对 `role == "dedicated_test_plc"` 增加可配置项 `strict_download_check`（默认 `true`）：当物理目标的 CPU 型号、订货号、RuntimeType、AR 版本、配置 ID/版本、分区布局或安装模式无法确认或存在不匹配时，默认**阻断而非降级为告警**；仅当用户显式设置 `strict_download_check: false` 时才允许降级为兼容性告警；
   - 严禁在 `role == "dedicated_test_plc"`（及任何非 `arsim` 角色）上使用 `bypass_download_safety` / `force_arsim_download`，在服务端即直接返回 `POLICY_DENIED`。

---

## 4. 自主开发测试与验收规程（分两段执行）

### 4.1 第一段：自动化单元测试与本机 ARsim 端到端验收

1. **新增自动化单元测试（`pytest`）**：
   - `tests/test_runtime_policy_v2.py`：全矩阵覆盖 `arsim` / `dedicated_test_plc` / `production` / `unregistered` × `whitelist`（空/非空）/ `blacklist` / `allow_all` / 目标级 `targets.<name>.pvi` 覆盖 / Safety 不可变拦截；
   - `tests/test_scenario_runner.py`：正常多步通过（JSON + Markdown + Trace + `restore_writes`）、中途断言失败（自动 Logger 取证 + 仍执行还原 + `FAIL` 报告）、还原阶段失败（明确 `restore_ok: false`）；
   - `tests/test_physical_plc_guardrails.py`：验证 `dedicated_test_plc` 超时预算（30~300 秒）、`strict_download_check=true` 阻断元数据不匹配、`bypass_download_safety` 非 ARsim 永久返回 `POLICY_DENIED`、`production` 全路径拒绝。
2. **全套回归命令**：
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -v > var\verification\phase4-YYYYMMDD\pytest.log 2>&1
   .\.venv\Scripts\python.exe scripts\maintenance\generate_mcp_docs.py --check
   ```
3. **本机 ARsim 实测验收矩阵（P4-ARSIM-01 ~ P4-ARSIM-04）**：

| Case ID | 验收项 | 操作步骤 | 通过标准 |
| :--- | :--- | :--- | :--- |
| **P4-ARSIM-01** | ARsim 白名单真正生效 & 目标级覆盖 | 对测试目标配置 `write_policy="whitelist"` 且仅列入 1 个变量，分别写名单内与名单外变量，并验证 Safety 模式拦截 | 名单内写入成功；名单外与 Safety 变量均被拒绝 |
| **P4-ARSIM-02** | `ScenarioRunner` 正常回归闭环 | 在本机 AS6 ARsim 上运行多步回归脚本（含 Trace、状态等待与退出自动还原） | 报告状态 `PASS`，Trace 文件完整可读，退出后测试变量已还原为初始值 |
| **P4-ARSIM-03** | `ScenarioRunner` 失败自动留证与还原 | 故意注入不可能满足的断言触发失败 | 报告状态 `FAIL`，自动附带 Trace 与 Logger 聚合快照，且 `restore_writes` 仍完整执行 |
| **P4-ARSIM-04** | 全量现有下载可靠性复测 | 运行 `scripts/verify_arsim_downloads.py` 进行抽样回归（至少 10 次连续下载与 1 次断流恢复） | 全部可闭合查询状态，无残留进程，不退化既有可靠性 |

### 4.2 第二段：专用物理测试 PLC 专项验收（需用户显式授权后执行）

> [!IMPORTANT]
> 本段涉及真实硬件，**绝不可在无用户明确授权和指定专用测试台架 IP 的情况下自动执行**。如验收时尚无可用物理测试 PLC，第一段验收完成后先交付 `0.19.0a1`，并将本段状态标注为 `PENDING_HARDWARE` 待上台架补测。

获得用户授权并确认台架处于安全空载状态后，按顺序执行 `P4-PLC-01` ~ `P4-PLC-06`（只读探针与严格安全检查、只读发现与读取、安全护栏负向测试、受控白名单写与读回、真机 RUC 下载与结果恢复、授权 Warmstart）。

### 4.3 必须交付的完整验收报告

生成 `docs/verification/phase4-verification-YYYYMMDD.md`（原始证据存入 `var/verification/phase4-YYYYMMDD/`），包含自动化测试统计、第一段 ARsim 实测矩阵、第二段物理测试 PLC 验收记录（或 `PENDING_HARDWARE` 说明）以及工具链 `1.0.0` 发布就绪评估。
