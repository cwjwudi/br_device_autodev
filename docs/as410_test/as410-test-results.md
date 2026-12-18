# plc-cli AS 4.10 功能支持测试结果

- 测试计划：`docs/as410_test/as410-support-test-plan.md`
- 被测代码：`main`（`86efc79`）+ 未提交改动（`src/br_plc_toolchain/{build,cli,project,toolchain}.py`、`tests/test_{cli,project,toolchain}.py`）
- 测试工程：`_AS\as410`（AS 4.10.2.37，`Config1`，`PC_any`，AR B4.91，ARsim `127.0.0.4`）
- 开始日期：2026-12-18
- 当前进度：全部完成（含 9.4；P7、P8 已修复）

## 记录格式

每项一节：编号与标题、命令、关键输出摘录、耗时、结论（PASS / FAIL / SKIP + 原因）。

## 阶段一：准备

### 1.1 基线记录 — PASS
- `git status`：`main...origin/main [ahead 1]`，HEAD `86efc79`，7 个被测文件有未提交改动。
- 外部进程基线：`PviMan` PID 37068（`C:\Program Files\BRAutomation4\PVI\V4.12\PVI\Tools\PVIRTBin\PviMan.exe`）、`Pvi6Man` PID 7652（`C:\Program Files (x86)\BRAutomation\PVI6\Bin\Pvi6Man.exe`）；另有 `PviMon` 39720、`Pvi6Mon` 28736。无 `ar000loader`、无 `PVITransfer`。
- `sim status --json` → `{"instances": [], "cleaned": 0}`；`daemon status --json` → `{"daemons": []}`。

### 1.2 备份缓存、确认工程未被占用 — PASS
- `.data\toolchain.json.bak-as410` 已创建（旧格式：无 `builds`，`as4.build_exe` → AS412）。
- 无 AS IDE 进程（仅 `BR.AS.UpgradeService` ×3 与 PVI 进程）。

### 1.3 配置仿真 IP — PASS（附发现）
- 帮助 `Help-en\Data\automationruntime\targets\ar000\onlineconnection\online_connection_physicalinterface.htm` 只描述概念，未给出 XML 键名。
- 硬件定义 `C:\BrAutomation\AS410\AS\Hardware\ArCfgCpuPC.xml`：`PC_any` 默认 `AutomationRuntime=AR000`（AR Simulation）分支**不包含** `ArCfgGroupSimulation`；`Simulation` / `SimulationIPAddress`（`SysConfPath="CPUSIMULATION:IPAddress"`）只在 `AR010`（AR Windows）分支中。AR000 分支的网络参数来自 `ArCfgGroupEthernetARsim`（无 IP 字段）。
- 结论：AS4.10 下对 `PC_any`/ARsim，`SimulationIPAddress` 不是 AS 定义的有效参数；ARsim 实际 IP 由 plc-cli 启动 loader 的 `-simulationIP=<ip>` 决定。按计划仍写入（供 plc-cli `read_simulation_ip()` 与 `check_sim` 策略使用），未加 `Simulation=1`：
  ```xml
  <Module Name="PC" Type="PC_any" Version="1.1.1.0" OrderNumber="PC">
    <Parameter ID="SimulationIPAddress" Value="127.0.0.4" />
  </Module>
  ```
- 3.3 的构建结果 `errors: 0, warnings: 0`，AS4.10 接受该参数且不报警。

### 1.4 注入测试任务与变量 — PASS
- `Logical\As410Test\{IEC.prg, Main.st, Variables.var}`，登记到 `Logical\Package.pkg`，挂到 `Cpu.sw` 的 `Cyclic#1`。
- `Global.typ`：`As410Test_typ`（`Enable:BOOL`、`Input:REAL`、`Output:REAL`、`CycleCount:UDINT`、`Name:STRING[32]`、`Arr:ARRAY[0..9] OF INT`、`Sub:As410Sub_typ`），`As410Sub_typ`（`Level:UINT`、`Leaf:As410Leaf_typ`），`As410Leaf_typ`（`Value:DINT`、`Flag:BOOL`）；叶子共 6 + 10 + 3 = 19 个。
- `Global.var`：`gAs410Test : As410Test_typ`。
- 程序：`_INIT` 中 `Name:='init'`、`Sub.Level:=2`；`_CYCLIC` 中 `CycleCount+1`、`Enable` 时 `Output:=Input*0.1`、`uiTick` 在 0..99 循环、`Sub.Leaf.Value:=CycleCount MOD 1000`。
- `_AS\as410\br-auto-dev.json`：`config: Config1`，`target: arsim` → `127.0.0.4`（role `arsim`），`write_whitelist: ["gAs410Test.*"]`。

## 阶段二：离线单元测试

### 2.1 全量单元测试 — PASS（附说明）
- 计划中的 `python -m unittest discover -s tests -v` 直接运行时 12 个模块 `ModuleNotFoundError: No module named 'br_plc_toolchain'`（包未安装，需 `src` 在路径中）。属计划命令的环境前提，非代码问题。
- `$env:PYTHONPATH='src'; python -m unittest discover -s tests -v` → `Ran 61 tests ... OK`。
- 三项新增用例均 `ok`：`test_as410_version_detection_and_normalization`、`test_multi_version_as4_discovery_and_resolution`、`test_resolve_build_exe_auto_refreshes_cache_for_newly_installed_as410`。
- 用例总数为 61（计划写"基线 50 + 新增 3"），以实测为准。

### 2.2 版本归一化边界 — PASS
| 输入 | 输出 |
|---|---|
| `4.10.2.37` / `4.10` / `AS410` / `as4.10` / `410` / `' 4.10 '` | `4.10` |
| `412` | `4.12` |
| `4.9` | `4.9` |
| `6.7.0.187` | `6.7` |
| `6` | `6` |
| `4` / `AS4` | `4` |
| `invalid` / `''` | `PlcError USAGE Invalid Automation Studio version: ...` |

- `resolve_build_exe(4, "4")` / `("AS4")` → `TOOLCHAIN_NOT_FOUND: BR.AS.Build.exe for AS 4 was not found`，hint：`Installed AS4 versions: 4.10, 4.12. Install AS 4 or pass --as-version 4.12 to override.` 不会静默降级，可接受；hint 中 "Install AS 4" 措辞不准确（见问题 P2）。

## 阶段三：工具链发现

### 3.1 全新扫描 — PASS
- 删除缓存后 `.\plc-cli.cmd --version --json`（0.69 s）：
  - `as4.build_exe` = `C:\Program Files\BRAutomation4\AS412\bin-en\BR.AS.Build.exe`（最高版本）
  - `as4.builds` = `{"4.10": "C:\BrAutomation\AS410\Bin-en\BR.AS.Build.exe", "4.12": "C:\Program Files\BRAutomation4\AS412\bin-en\BR.AS.Build.exe"}`
  - `as6` 与旧缓存一致，`builds: {}`。
- 缓存文件已写入 `builds`。4.10 路径为实际目录名 `Bin-en`（大小写与 4.12 的 `bin-en` 不同，Windows 下无影响）。

### 3.2 注册表名称不匹配的兜底发现 — PASS（风险确认）
- `_read_uninstall_locations("Automation Studio 4")` → `[C:\Program Files\BRAutomation4]`（只有 AS412）。
- `_read_uninstall_locations("Automation Studio V4")` → `[C:\BrAutomation]`。
- `_find_build_exes(4)` → best AS412，`{"4.10": C:\BrAutomation\AS410\Bin-en\..., "4.12": ...}`。
- 结论：4.10 仅经兜底目录 `C:\BrAutomation` 发现。装在非默认目录的 AS4.10 会漏掉（见问题 P1）。

### 3.3 旧缓存兼容与自动刷新 — PASS
- 用 `.bak-as410` 覆盖缓存后 `.\plc-cli.cmd build -p _AS\as410 --json`（33.3 s）：
  `{"ok": true, ..., "config": "Config1", "cpu": "PC", "errors": 0, "warnings": 0, "security_risks": 0, "duration_s": 32.64}`
- 构建日志 `Temp\plc-cli\build-Config1.log` 第 11 行：`Compiling C:\BrAutomation\AS410\AS\gnuinst\V4.1.2\4.9\i386-elf\include\bur\_bur_pvdef.st ...`，证实使用 AS4.10。
- 刷新后缓存 `as4.builds` 含 `4.10` 与 `4.12` 两项。`.apj` 头仍为 `Version="4.10.2.37" WorkingVersion="4.10"`。

### 3.4 缓存中路径失效 — PASS（附发现）
- 首次用 PowerShell `Set-Content -Encoding utf8` 改缓存，写入了 BOM，`_load_config` 以 `utf-8` 解码失败而整体重扫——不能证明路径校验，作废重做。
- 用 Python（无 BOM）把 `builds["4.10"]` 改为 `C:\BrAutomation\AS410_missing\Bin-en\BR.AS.Build.exe`，`--version --json` → exit 0，`builds["4.10"]` 恢复为 `C:\BrAutomation\AS410\Bin-en\BR.AS.Build.exe`，缓存文件同步修正。
- 附带发现：带 BOM 的 `toolchain.json` 会被视为无效并整体重写，`daemon` 段的自定义值被重置为默认（见问题 P3，既有行为，非本次改动引入）。

## 阶段四：版本解析与构建

### 4.1 工程版本识别 — PASS
- `load_project("_AS/as410")` → `family=AS4, as_version=4.10, pvi_family=4, configs=("Config1",), active_config=Config1`。
- `read_simulation_ip(root, "Config1")` → `127.0.0.4`（补完 1.3 预期）。

### 4.2 默认增量构建 — PASS
- `.\plc-cli.cmd build -p _AS\as410 --json`（9.2 s）→ `ok: true, errors: 0, warnings: 0, config: Config1, cpu: PC`。
- 使用 AS4.10 的证据见 3.3（首次构建日志的编译器路径 `C:\BrAutomation\AS410\AS\gnuinst\V4.1.2`）与 4.4（进程监控）。`.apj` 头仍为 `4.10.2.37`。

### 4.3 全量构建 + 仿真 RUC 包 — PASS
- 第一次执行等待 60 s 后返回 `BUILD_BUSY`（退出码 4）：当时另一会话正用同一 plc-cli 安装构建 `data_collector_runtime\_AS\SD_SMA_SCADA_DEMO.apj`（AS412，PID 34916）。全局构建锁行为正确，非本项缺陷。
- 外部构建结束后重跑 `build -p _AS\as410 --rebuild --sim --ruc --json`（21.9 s）→ `errors: 0`，`ruc: ...\Binaries\Config1\PC\RUCPackage\RUCPackage.zip`（7 885 567 B）。
- `read_ruc_info` → `{'configuration_id': 'test_Config1', 'cpu_type': 'AR000', 'order_number': 'PC', 'runtime_type': 'AR Simulation', 'ar_version': 'B4.91', 'is_simulation': True}`。

### 4.4 `--as-version` 与项目文件一致 — PASS
- 构建期间轮询 `Win32_Process` 记录实际 `BR.AS.Build.exe`：

| 参数 | 结果 | 实际 exe |
|---|---|---|
| `--as-version 4.10` | ok, errors 0, 8.4 s | `C:\BrAutomation\AS410\Bin-en\BR.AS.Build.exe` |
| `--as-version AS410` | ok, errors 0, 8.5 s | 同上 |
| `--as-version 4.10.2.37` | ok, errors 0, 9.5 s | 同上 |

- 构建结果 JSON 不含实际使用的 exe 路径，只能靠进程监控核对（见问题 P5）。

### 4.5 `br-auto-dev.json` 的 `as_version` 优先级 — PASS（附发现）
- `"as_version": "4.9"` → `TOOLCHAIN_NOT_FOUND`，退出码 2，hint：`Installed AS4 versions: 4.10, 4.12. Install AS 4.9 or pass --as-version 4.12 to override.`
- 同时加 `--as-version 4.10` → `ok: true, errors: 0`（CLI 覆盖配置文件）。
- `"as_version": 410`（整数）→ 静默忽略，回落到 `.apj` 的 4.10，构建成功（见问题 P6）。
- 测完已还原 `br-auto-dev.json`（无 `as_version` 字段）。
- 发现：hint 固定建议最高已装版本 `4.12`，对 4.10 工程而言等于引导用户使用会尝试升级/打不开工程的版本（见问题 P4）。

### 4.6 错误输入 — PASS
| 命令 | 结果 | 退出码 | 是否启动 BR.AS.Build.exe |
|---|---|---|---|
| `-p as410 --as-version 4.9` | `TOOLCHAIN_NOT_FOUND`，hint 列出 `4.10, 4.12` | 2 | 否 |
| `-p as410 --as-version 6.7` | `USAGE: Requested AS version '6.7' does not match project family AS4` | 2 | 否 |
| `-p as410 --as-version abc` | `USAGE: Invalid Automation Studio version: 'abc'` | 2 | 否 |
| `-p as6 --as-version 4.10` | `USAGE: Requested AS version '4.10' does not match project family AS6` | 2 | 否 |

- 退出码与 `errors.py` 映射一致（`USAGE`/`TOOLCHAIN_NOT_FOUND` → 2）。之后 `build_lock(timeout=2)` 立即获取成功（`C:\Users\CNWECUI2\AppData\Local\br-plc\build.lock`），无残留锁。

### 4.7 显式跨版本覆盖（一次性副本）— PASS（结论见下）
- `robocopy _AS\as410 _AS\as410_override /E /XD Temp Binaries`，执行 `build -p _AS\as410_override --as-version 4.12 --json`（7.3 s）。
- 实际 exe：`C:\Program Files\BRAutomation4\AS412\bin-en\BR.AS.Build.exe`（plc-cli 按指令使用 AS412）。
- `BR.AS.Build.exe` 反应：`Analyzing project ...` 后报 `error 9225:Could not find Automation Runtime directory B4.91.`，`Build: 1 error(s)`，plc-cli 返回 `BUILD_FAILED`（退出码 1）。无升级提示、无挂起。
- `.apj` 头仍为 `Version="4.10.2.37" WorkingVersion="4.10"`；与原工程逐文件比对（排除 `Temp`）无任何改动或新增文件。
- 结论：在本机环境（B4.91 只装在 AS4.10 的 `C:\BrAutomation` 下）用 AS4.12 构建 4.10 工程会快速失败且不改写工程；若 AS4.12 也装有对应 AR，行为可能不同（可能触发升级），文档中仍应警告该用法。副本已删除。

### 4.8 构建锁跨版本串行 — PASS
- 同时启动 `build -p _AS\as410 --rebuild` 与（0.5 s 后）`build -p _AS\as4 --config cp1586`，每秒采样一次 `BR.AS.Build.exe`：`[410]` ×17、`[412]` ×30、`[]` ×1、`[other]` ×1（另一会话的构建），**从未同时出现 410 与 412**。
- as410：11:11:00.9 → 11:11:26.2，exit 0，`errors: 0`；as4：11:11:01.6 → 11:12:07.4，exit 0，`errors: 0, warnings: 1`（`warning 9233: Additional directory "script" found`，工程既有）。无 `9207`。
- `BUILD_BUSY`（退出码 4）分支已在 4.3 由外部会话的构建实际触发过。
- 附注：不带 `--sim --ruc` 的 `--rebuild` 会删除已有 `RUCPackage` 目录（AS 行为），阶段五前已重建仿真包。

## 阶段五：仿真

### 5.1 启动 as410 ARsim — FAIL → 工程侧修正后 PASS
- 首次 `sim start -p _AS\as410 --json`（185.8 s）→ `SIM_START_TIMEOUT`（退出码 5）：`CreateARsimStructure` 安装成功，AR000log：`COMMAND_COLDSTART` → `Version: B4.91` → `COMMAND_TERMINATE`，180 s 内 `127.0.0.4:11169` 未监听。
- 根因分析：
  - as4（AS4.12，`5APC3100`）安装后的 `RPSHD\SYSROM\00000005.br` 含 `<n ID="CPUSIMULATION"><d ID="IPAddress">127.0.0.3</d>`，ARsim 据此绑定 IP。
  - as410（AS4.10，`PC_any`/AR000）的 sysconf **无 `CPUSIMULATION` 节点**，只有 `IF3`（`DdVxEth`）的 `DeviceParam=/IP=127.0.0.1`。`Hardware.hw` 中的 `SimulationIPAddress` 对 AR000 无效（见 1.3）。
  - 两版 runtime 的 exe/dll 中都搜不到 `simulationIP` 字符串，plc-cli 传给 loader 的 `-simulationIP=<ip>` 实际不起作用。
  - 结果 as410 的 ARsim 绑定 `127.0.0.1`，与另一会话 11:11 启动的 `127.0.0.1` ARsim（`data_collector_runtime`，PID 37140）冲突而失败。该外部实例未受影响（之后 `sim status` 仍 `alive/listening`）。
- 工程修正（属已授权的"仿真 IP"修改）：`PC_any.hwx` 中 AR000 的 `IF3` 引用 `ArCfgEthAR000.xml`，其 `InternetAddress`（`SysConfPath="DEVICES:%NW_ADDRESS%:DeviceParam/IP"`，默认 `127.0.0.1`）决定 ARsim IP。`Hardware.hw` 改为：
  ```xml
  <Module Name="PC" Type="PC_any" Version="1.1.1.0" OrderNumber="PC">
    <Connector Name="IF3">
      <Parameter ID="InternetAddress" Value="127.0.0.4" />
    </Connector>
    <Parameter ID="SimulationIPAddress" Value="127.0.0.4" />
  </Module>
  ```
  （保留 `SimulationIPAddress` 仅供 plc-cli `read_simulation_ip()`/`check_sim` 使用。）重建后 RUC 包 `FilesToTransfer\Data0\$$sysconf.br` 含 `/IP=127.0.0.4`。
- 重试时又遇到 `USAGE: Refusing to overwrite unmanaged simulation directory ...\127.0.0.4`：失败的 `sim start` 不写 `plc-cli-sim.json` 标记，plc-cli 自己创建的目录在下次被当成非托管目录（见问题 P8）。确认无进程使用该目录后手动删除。
- 再次 `sim start`（10.7 s）→ `ok: true, pid 32404`，`127.0.0.4:11169` 就绪。AR000log 同样出现 `COMMAND_TERMINATE`，随后就绪——它是安装后自重启的正常环节，不是失败信号。
- 返回警告 `ARsim started without CREATE_BREAKAWAY_FROM_JOB; it follows the current shell`；实测 shell 调用结束后 `ar000loader`(32404)/`AR000`(22744) 仍存活。
- 结论：4.10 RUC 包 + PVI 4.12 `CreateARsimStructure` 组合可用；plc-cli 对 AS4.10 `PC_any` 的仿真 IP 读取/设置存在缺口（问题 P7，需改代码）。

### 5.2 状态与停止 — PASS
- `sim status --json` 列出 `127.0.0.4`（pid 32404，`alive: true, listening: true`）以及外部会话的 `127.0.0.1`。
- `sim stop -p _AS\as410 --json` → `{"pid": 32404, "stopped": true, "listening": false}`；端口探测 `False`，无 as410 残留进程。
- 再次 `sim start`（12.2 s）→ `ok: true, pid 36496`。

### 5.3 仿真策略拦截 — PASS（第三项不适用）
- `sim start --ip 127.0.0.5` → `POLICY_DENIED: AS4 SimulationIPAddress (127.0.0.4) != target IP (127.0.0.5)`，退出码 3。
- 更新 `Hardware.hw` 修改时间后 `sim start` → `POLICY_DENIED: RUC package is older than Hardware.hw`，hint `Rebuild with plc-cli build --sim --ruc`，退出码 3；重建后恢复。
- 不带 `--sim` 的 `build --ruc`：`PC_any` 的 AR000 本身就是 AR Simulation，生成的包仍为 `runtime_type: AR Simulation, is_simulation: True`，`sim start` 正常放行（pid 36996）。该工程无法产生"实机包"，此子项与 7.3 不适用（N/A）。
- 测完重建 `--sim --ruc` 并重启 ARsim（pid 31732）。

## 阶段六：在线功能

### 6.1 `plc info` — PASS
- `{"ip": "127.0.0.4", "pvi": 4, "cpu_type": "1A4000.00", "ar_version": "B4.91", "run_state": "RUN", "status": "ST=WarmStart", "tasks": ["As410Test"], "role": "arsim"}`（1.2 s）。
- `cpu_type` 上报为 `1A4000.00`（`PC_any.hwx` 中 AR000 的 `HardwareID`）。

### 6.2 `var list` — PASS
- `var list` → `gAs410Test`（count 1）；`var list As410Test` → `gAs410Test, uiTick`（count 2，任务作用域同时列出被引用的全局变量，AS4 常规表现）；`--filter "gAs*"` → `gAs410Test`。

### 6.3 `var read` — PASS
- `var read gAs410Test` 展开 9 个键：`Enable(boolean)=false, Input(f32)=0.0, Output(f32)=0.0, CycleCount(u32)=256, Name(string)="init", Arr(i16)=[0×10], Sub.Level(u16)=2, Sub.Leaf.Value(i32)=257, Sub.Leaf.Flag(boolean)=false`；与类型定义一致（数组以列表返回，叶子合计 19）。
- 约 1 s 后 `CycleCount=275`，递增。
- `var read gAs410Test.Arr[3] gAs410Test.Name As410Test:uiTick` → `0, "init", 82`。
- 混入 `gNoSuchVar` → `ok: false, READ_FAILED`，退出码 1；`data.values` 保留 `gAs410Test.Name`，`errors.gNoSuchVar = VAR_NOT_FOUND [11033]`。

### 6.4 `var read --watch` — PASS
- `--interval 10 --duration 3` → 32 个样本 + 结尾信封 `{"ok": true, ..., "samples": 32, "duration_s": 3.016}`，退出码 0。
- 值 22 → 52（约 10 次/s，说明 ARsim 上 `Cyclic#1` 实际周期约 100 ms，属工程/ARsim 设置）；0..99 回绕在 6.6 中观察到（82 → 7）。

### 6.5 `var write` — PASS
- 预演 `Enable=true Input=50` → `executed: false`，`planned` 含 before/value；读回未变化。
- `--execute` → 两项 `verified: true`；0.5 s 后 `Output = 5.0`。
- `Name="as410"`、`Arr[3]=7` → `verified: true`，回读一致。
- `gAs410Test=1` → `POLICY_DENIED: Variable 'gAs410Test' is not in write_whitelist`（白名单 `gAs410Test.*` 不匹配根变量，策略检查先于结构体检查）。改测白名单内结构体：`gAs410Test.Sub=1`、`gAs410Test.Sub.Leaf=1` → `STRUCT_WRITE_UNSUPPORTED`，退出码 2。
- `As410Test:uiTick=5` → `POLICY_DENIED`，退出码 3。
- 收尾：`Enable=false, Input=0, Output=0, Name="init", Arr[3]=0` 全部 `verified: true`。

### 6.6 `plc restart` — PASS
- 不带 `--execute` → `executed: false, action: "restart warm"`。
- `warm --execute` → `before: RUN, after: RUN, elapsed_s: 3.99`；`cold --execute` → `after: RUN, elapsed_s: 3.51`。
- 重启前 `CycleCount=962`；重启后立即读为 0，2 s 间隔读到 82 → 107 → 132，`plc info` 为 `ST=ColdStart`。热重启同样清零是因为变量非 retain（`DefaultRetain="false"`）。

### 6.7 `logger read` — PASS
- 默认：7 条（`$arlogsys` ×6、`$arlogusr` ×1），时间倒序（03:23:13 → 03:23:09 → 03:21:30 ...）。
- `--level error` → 0 条（当前无错误条目）。
- `--module '$arlogsys' --count 10` → 6 条，均为 `$arlogsys`。
- `--module SafeLog` → `POLICY_DENIED: Logger module 'SafeLog' is forbidden (contains 'safe')`，退出码 3。

## 阶段七：下载

### 7.1 预演 — PASS（附发现）
- `transfer -p _AS\as410 --json`（5.1 s）→ `executed: false, target: 127.0.0.4, role: arsim`；`package_info` 为 AR B4.91、`is_simulation: true`；`probe`：`cpu_type 1A4000.00, ar_version B4.91, plc_status ColdStart`。兼容性校验通过。
- 警告 `CPU mismatch: target=1A4000.00, package=['PC']`：`PC_any` 在 ARsim 下上报 HardwareID，包内只有订货号 `PC`，属误报（arsim 下只警告，见问题 P9）。

### 7.2 真实下载与重连 — PASS
- `Main.st` 改为 `Output := Input * 0.2`，`build --sim --ruc`（15.0 s，errors 0）。
- `transfer --execute -p _AS\as410 --json`（15.0 s）→ `executed: true`，`probe_before/after` 均 B4.91；结束后无残留 `PVITransfer`；loader PID 31732 未变。
- 随后 `var write gAs410Test.Enable=true gAs410Test.Input=50 --execute`（0.77 s）全部 `verified: true`（daemon 自动重连），1 s 后 `gAs410Test.Output = 10.0`（= 50 × 0.2），新程序已生效。测完已把 `Enable/Input/Output` 恢复为初值。
- 附注：9.4 前已把源码恢复为 `* 0.1` 并重建仿真包。

### 7.3 角色错配拦截 — 原方向 N/A，替代验证 PASS
- 原计划"实机包 → arsim"：`PC_any` 工程不论是否 `--sim` 都只产生 AR Simulation 包（见 5.3），无法构造。
- 替代：在 `br-auto-dev.json` 临时加 `test` 角色目标（`127.0.0.4`），只做预演：
  - `t410`（`role: test, allow_download: true`）→ `POLICY_DENIED: Package/target mismatch: simulation_package=True, target_role='test'`，退出码 3。
  - `t410nd`（`role: test`，无 `allow_download`）→ `POLICY_DENIED: Download denied for target 't410nd' with role 'test'`，退出码 3。
- 临时目标已删除，配置文件已还原。

## 阶段八：多版本共存

### 8.1 AS4.10 与 AS4.12 共用 PVI4 daemon — PASS（附一次启动失败记录）
- as4 首次 `sim start` 13.99 s 失败：`SIM_START_TIMEOUT: ARsim did not listen on 127.0.0.3:11169 within 180.0s`，`log_tail: []`。PVITransfer `CreateARsimStructure ... SUCCESSFUL`，但 runtime 只有 exe 与 `Transfer\artransfer.br`，loader 在 AR000 尚未写日志前就退出。错误信息称"180 s 内"但实际 14 s 即返回，且不含 loader 退出码（见问题 P10）。
- 重试先被问题 P8 拦截（`Refusing to overwrite unmanaged simulation directory`），确认无进程使用后手动删除目录；再次 `sim start` 约 30 s 成功（进程监控：loader 15.3 s 启动 → `ar000.exe brm` 16.0 s → 第二个 `ar000.exe brm` 29.8 s；AR000log：J4.93 冷启动 → `COMMAND_TERMINATE` → 再次冷启动后就绪）。首次失败未能复现，原因不明。
- 交替各读 10 次 `gAs410Test.CycleCount`（3600 → 3679 递增）与 `gSmaPart11Ctrl.Enable`（True），20 次全部 `ok: true`。
- `daemon status`：仅一个 `family: 4` daemon（pid 13256），`connected_targets: ["127.0.0.4:11169", "127.0.0.3:11169"]`。

### 8.2 加入 AS6 — PASS
- `sim start -p _AS\as6`（25.5 s）→ `127.0.0.2` 就绪。
- 三目标交替读 3 轮：`gScaleTest.CycleCount` 63 → 74 → 85、`gAs410Test.CycleCount` 4109 → 4120 → 4131、`gSmaPart11Ctrl.Enable` True，全部成功。
- `daemon status`：`family: 4`（`127.0.0.4`、`127.0.0.3`）与 `family: 6`（pid 38484，`127.0.0.2`）并存；`sim status` 列出 3 个实例，均 `alive/listening: true`。

### 8.3 一个实例停止不影响其他 — PASS
- `sim stop -p _AS\as410` → `stopped: true, listening: false`。
- as6 `gScaleTest.CycleCount=292`、as4 `gSmaPart11Ctrl.Enable=true` 读取正常；之后 as6 再读 405。
- 读 `127.0.0.4` → 10.4 s 后 `PVI_UNREACHABLE: Connect 127.0.0.4:11169: [11020] Unable to establish ANSL communication connection`，退出码 5，未卡死。
- daemon 的 `connected_targets` 中 `127.0.0.4` 已移除。

## 阶段九：回归

### 9.1 AS 4.12 工程仍用 AS412 构建 — PASS
- `load_project("_AS/as4").as_version == "4.12"`（as6 为 `6.5`）。
- `build -p _AS\as4 --config cp1586 --sim --ruc --json`（95.2 s）→ `errors: 0, warnings: 1`（既有 `warning 9233`），`ruc` 已生成。
- 实际 exe（进程监控）`C:\Program Files\BRAutomation4\AS412\bin-en\BR.AS.Build.exe`；日志含 `C:\Program Files\BRAutomation4\AS412\AS\TechnologyPackages\mappView\5.24.1\...`。

### 9.2 AS6 工程不受影响 — PASS
- `build -p _AS\as6 --sim --ruc --json`（17.9 s）→ `errors: 0`，`security_risks: 4`；`diagnostics: ["error 511:Missing command line option '-C'."]`，`warnings: ["AS6 error 511 remediated via BR.AS.RUCPackageCreator.exe -C \"1A4000.00\""]`，自动补救生效。

### 9.3 端到端脚本 — PASS
- `$env:PYTHONPATH='src'; python tests\e2e_local.py as4 as6`（105.7 s，exit 0）：
  - `[as4] plc info OK: 5APC3100.KBU2-000 J4.93 RUN` … `transfer + reconnect read OK` … `[as4] ALL PASSED in 75.6s`
  - `[as6] plc info OK: 1A4000.00 6.7.8 RUN` … `warm restart OK (CycleCount 83 -> 0)` … `[as6] ALL PASSED in 30.0s`
- 脚本结束时自行停止了 as4 / as6 的 ARsim。

### 9.4（可选）把 as410 纳入端到端脚本 — PASS（用户已同意）
- `tests\e2e_local.py` 新增 `run_as410()` 与 `as410` 参数，覆盖：`plc info`（pvi 4、`127.0.0.4`、`1A4000.00`、B4.91、RUN、`As410Test`）、`var list`（全局/任务/过滤）、`var read`（9 键、`Arr` 10 元素、`CycleCount` 递增、无效名退出码 1）、`--watch`（≥10 样本、值在 0..99）、`var write`（预演、执行后 `Output=5.0`、字符串/数组、`STRUCT_WRITE_UNSUPPORTED`、`POLICY_DENIED`）、`transfer` 预演 + 执行 + 重连后 `Input=30 → Output≈3.0`，最后恢复初值并停止 ARsim。
- 前提：`As410Test` 恢复为 `Output := Input * 0.1`（7.2 测试时临时改为 `* 0.2`），并已 `build --sim --ruc`。
- `$env:PYTHONPATH='src'; python tests\e2e_local.py as410 as4 as6`（142.6 s，exit 0）：`[as410] ALL PASSED in 41.8s`、`[as4] ALL PASSED in 71.0s`、`[as6] ALL PASSED in 29.7s`。
- 之后 `sim status` 无实例，`daemon stop` 后无 daemon，外部 `PviMan` 37068 / `Pvi6Man` 7652 不变。

## 修复（用户确认 P7 + P8）

### P7：AS4.10 `PC_any` 仿真 IP
- `project.py`：`read_simulation_ip()` 先查 `Type="PC_any"` 且 `AutomationRuntime` 为 AR000（未设置时默认 AR000）的模块，返回其 `IF3` 的 `InternetAddress`（缺省 `127.0.0.1`，与 `ArCfgEthAR000.xml` 一致）；其他情况仍读 `SimulationIPAddress`。
- `policy.py`：`check_sim` 的拒绝信息改为 `AS4 simulation IP in Hardware.hw (x) != target IP (y)`，hint 指明 `SimulationIPAddress; for PC_any: IF3 InternetAddress` 并提示重建。
- 效果：按原计划只写 `SimulationIPAddress=127.0.0.4` 的 `PC_any` 工程，现在在启动前就被 `POLICY_DENIED` 拦下（读到实际会绑定的 `127.0.0.1`），不会再悄悄绑到 `127.0.0.1` 与其他 ARsim 冲突。as410（127.0.0.4）、as4（127.0.0.3）读取结果不变。
- 新增单测 `test_project.test_pc_any_arsim_ip_comes_from_if3`；同步更新 `.agents/skills/br-plc-toolchain/SKILL.md` 与 `references/safety.md` 中的仿真 IP 说明。

### P8：失败的 `sim start` 阻塞重试
- `sim.py`：创建 `runtime` 目录后立即写入 `plc-cli-sim.json`（`state: provisioning`），成功后照旧覆盖为完整记录。非 plc-cli 创建（无标记）的目录仍拒绝覆盖。
- 新增单测 `test_sim.test_failed_start_can_be_retried_but_foreign_dir_is_refused`（连续两次 PVITransfer 失败都返回 `PVITRANSFER_FAILED` 而非 `USAGE`；删除标记后返回 `USAGE`）。
- 单元测试：`Ran 63 tests ... OK`。

## 阶段十：清理

### 10.1 停止与核对 — PASS
- 三个工程 `sim stop` 均返回 `No managed ARsim instance recorded`（as410 已在 8.3 停止，as4/as6 由 e2e 脚本停止）；`daemon stop` → 停止 family 4（13256）与 family 6（38484）。
- `sim status --json` → `{"instances": [], "cleaned": 0}`；`daemon status --json` → `{"daemons": []}`；无 `PVITransfer`。
- 外部进程：`PviMan` 37068、`Pvi6Man` 7652，与基线一致。

### 10.2 文件收尾 — PASS
- `_AS\as410_override` 已于 4.7 删除；`.data\toolchain.json.bak-as410` 已删除。
- `git status --short -b` 与开始时完全一致（7 个被测文件 + `docs/as410_test/`、`docs/issues/`、`docs/stress_test/`）；`_AS/`、`.data/` 为忽略目录。
- `_AS\as410\test.apj` 头仍为 `Version="4.10.2.37" WorkingVersion="4.10"`。

## 结论

- 阶段二至八：除 5.1 首次失败（工程侧仿真 IP 配置方式与计划假设不同，已修正后通过）外全部 PASS；5.3 第三子项与 7.3 原方向因 `PC_any` 只能生成仿真包而不适用，7.3 以反向错配替代验证通过。
- 阶段九回归无退化（AS412 / AS6 构建与两套 e2e 全部通过）。
- 请求的 AS 次版本缺失时始终报 `TOOLCHAIN_NOT_FOUND`，未发生静默降级（2.2、4.5、4.6）。
- 4.10 工程在整个测试中未被升级；无安全约束违规；清理检查通过。
- P7 与 P8 已按用户确认修复（见"修复"一节），其余问题待用户决定。

## 问题清单

| 编号 | 发现于 | 现象 | 根因 | 处理（需用户确认的修复先列方案） |
|---|---|---|---|---|
| P1 | 3.2 | AS4.10 只能经兜底目录 `C:\BrAutomation` 发现 | 卸载项 `DisplayName` 为 `Automation Studio V4.10`，不匹配前缀 `Automation Studio 4` | 方案：`_find_build_exes(4)` 同时匹配 `Automation Studio 4` 与 `Automation Studio V4`。待用户决定 |
| P2 | 2.2 | `--as-version 4` 的 hint 为 "Install AS 4 ..." | 只给主版本时 `normalize_as_version` 返回 `4`，hint 直接拼接 | 方案：`resolve_build_exe` 对无次版本的 AS4 请求直接报 `USAGE`（"需指定次版本，如 4.10"）。低优先级，待用户决定 |
| P3 | 3.4 | 带 BOM 的 `toolchain.json` 被整体重写，`daemon` 自定义值丢失 | `toolchain._load_config` 用 `utf-8` 而非 `utf-8-sig` 解码 | 方案：改用 `utf-8-sig`。既有问题，低优先级，待用户决定 |
| P4 | 4.5 / 4.6 | `TOOLCHAIN_NOT_FOUND` 的 hint 固定建议最高版本（`--as-version 4.12`），即使工程 `.apj` 版本 4.10 已安装 | hint 取 `installed[-1]` | 方案：hint 优先建议 `.apj` 版本（已装时），否则列出已装版本并警告跨版本可能升级工程。待用户决定 |
| P5 | 4.4 | 构建结果 JSON 不含实际使用的 `BR.AS.Build.exe` 路径/版本 | `run_build` 未输出 | 方案：在 `data` 中增加 `build_exe` 与 `as_version`。待用户决定 |
| P6 | 4.5 | `br-auto-dev.json` 中非字符串 `as_version`（如 `410`）被静默忽略 | `run_build` 只接受 `str` | 方案：非字符串时报 `USAGE`，或把数字转字符串后归一化。待用户决定 |
| P7 | 5.1 | AS4.10 `PC_any`(AR000) 工程按计划只配 `SimulationIPAddress` 时 ARsim 实际绑定 `127.0.0.1`，可能与其他 ARsim 冲突 | ① AS4.10 的 `PC_any` AR000 无 `SimulationIPAddress`/`CPUSIMULATION`，IP 来自 `IF3` 的 `InternetAddress`；② loader 参数 `-simulationIP=` 无效；③ `read_simulation_ip()`/`check_sim` 只认 `SimulationIPAddress` | **已修复**：`PC_any`(AR000) 以 `IF3.InternetAddress` 为准，拒绝信息与 hint 指明该参数（见"修复"一节）。`-simulationIP=` 参数仍保留，未删除 |
| P8 | 5.1 / 8.1 | `sim start` 失败后再次启动报 `Refusing to overwrite unmanaged simulation directory`（as410、as4 各复现一次） | 标记文件 `plc-cli-sim.json` 只在成功后写入 | **已修复**：创建 `runtime` 目录后立即写标记（见"修复"一节） |
| P9 | 7.1 / 7.2 | `PC_any` 工程 transfer 总有警告 `CPU mismatch: target=1A4000.00, package=['PC']` | 包只有订货号 `PC`，ARsim 上报 HardwareID `1A4000.00` | 方案：AR000 包（`cpu_type == AR000`）跳过 CPU 比对，或把 `1A4000.00` 视为 `PC` 的等价值。低优先级，待用户决定 |
| P10 | 8.1 | loader 提前退出时 `SIM_START_TIMEOUT` 仍称"within 180.0s"，且不含退出码 | `sim_start` 循环在 `proc.poll()` 非空时 break，统一走超时分支 | 方案：区分"loader 退出（附 returncode、已用时间）"与"真实超时"两种错误。待用户决定 |
