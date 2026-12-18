# plc-cli AS 4.10 功能支持测试计划（逐项执行清单）

## 新会话启动指引

1. 工作目录：`C:\Users\CNWECUI2\codex_ws\br_device_autodev`（不使用 worktree）。所有命令在该目录下执行，相对路径都相对于它。
2. 先运行 `git status --short -b`，确认在 `main` 上且以下 7 个文件有未提交改动（即被测代码）：`src/br_plc_toolchain/{build,cli,project,toolchain}.py`、`tests/test_{cli,project,toolchain}.py`。不要提交、还原或 stash 这些改动。
3. 打开结果文件 `docs/as410_test/as410-test-results.md`（不存在则新建），找到第一个未勾选的项，从那里继续。
4. 用户已授权：可直接修改测试工程 `_AS\as410`（加任务、变量、仿真 IP、`br-auto-dev.json`）；除下列情况外不需要再征求意见，直接执行：
   - 要修改 `src/` 或 `tests/` 下的代码（包括修复发现的问题、9.4 扩展 e2e 脚本）；
   - PVI 试用授权锁定（错误码 `12059`），需要用户手动重启 `PviMan.exe` / `Pvi6Man.exe`；
   - 任何会触及第 3 节安全约束的操作。

## 0. 目标、范围与执行原则

- **目标**：验证本次"按 AS 次版本选择工具链"的改动（AS 4.10 支持）在离线（发现/构建）与在线（仿真/变量/下载/日志）全链路可用，且不破坏既有 AS 4.12 / AS6 能力。
- **被测代码**：`C:\Users\CNWECUI2\codex_ws\br_device_autodev` 的 `main`（`86efc79`）上的未提交改动，入口统一使用仓库根目录的 `.\plc-cli.cmd`。
- **测试工程**：用户提供的 `_AS\as410`（`test.apj`），直接在该工程上修改与测试。
- **执行原则**：从上到下逐项执行；每项通过后在本文件勾选 `- [x]`，并把实测输出摘录写入结果文件 `docs/as410_test/as410-test-results.md`；任一项失败先记录现象与根因，再决定修复或跳过，不静默绕过。所有测试记录、结果与问题清单都放在 `docs/as410_test/` 下。
- **不在范围内**：压力/并发极限（已由 `docs/stress_test/` 覆盖）、CoTrace 扩展、实机（非 127.x）下载。

## 1. 被测改动摘要

| 文件 | 改动 | 需验证的行为 |
|---|---|---|
| `project.py` | 新增 `normalize_as_version()`、`detect_as_version()`；`ProjectInfo.as_version` | `.apj` 头 `Version="4.10.2.37" WorkingVersion="4.10"` → `family=AS4`、`as_version=4.10` |
| `toolchain.py` | `_find_build_exes()` 按版本分组收集 AS4 的 `BR.AS.Build.exe`；`ToolchainInfo.builds`；缓存校验兼容无 `builds` 的旧缓存；新增 `resolve_build_exe()` | 同时发现 4.10 与 4.12；精确匹配次版本，缺失时报 `TOOLCHAIN_NOT_FOUND` 并列出已装版本，不静默降级；缓存未命中时自动刷新一次 |
| `build.py` | `run_build()` 新增 `as_version`，优先级：`--as-version` > `br-auto-dev.json` 的 `as_version` > `.apj` 版本 | 4.10 工程用 `C:\BrAutomation\AS410\bin-en\BR.AS.Build.exe` 构建 |
| `cli.py` | `build --as-version` | 参数解析与透传 |

## 2. 测试环境

### 2.1 本机已装 B&R 软件（2026-12-18 实测注册表）

| 软件 | 版本 | 安装位置 |
|---|---|---|
| Automation Studio V4.10 | 4.10.2.37 | `C:\BrAutomation\AS410`（`bin-en\BR.AS.Build.exe` 存在） |
| Automation Studio 4.12 | 4.12.6.106 | `C:\Program Files\BRAutomation4\AS412` |
| Automation Studio 6 | 6.7.0.187 | `C:\Program Files (x86)\BRAutomation\AS6` |
| Automation Runtime B4.91 | B4.91.3 | `C:\BrAutomation`（as410 工程所需 AR） |
| PVI 4.12 | 4.12.6.86 | `C:\Program Files\BRAutomation4\PVI\V4.12`（**无独立 PVI 4.10**，AS4.10 在线链路全部走 PVI 4.12） |
| PVI 6 | 6.7.0.39 | `C:\Program Files (x86)\BRAutomation\PVI6` |

已在运行、**禁止触碰**的外部进程：`PviMan`（PVI 4.12）、`Pvi6Man`（PVI6）。执行前再记录一次全部 `ar000loader` / `PviMan` / `Pvi6Man` 的 PID 作为基线。

### 2.2 as410 工程现状

- `test.apj`：AS `4.10.2.37`，`WorkingVersion="4.10"`；`LastUser.set` 与 `CNWECUI2.set` 的活动配置均为 `Config1`。
- 唯一配置 `Config1`，CPU 目录 `PC`，模块 `PC_any`，AR `B4.91`，GCC `4.1.2`。
- `Hardware.hw` 只有 `PC_any` 模块，**没有** `Simulation` / `SimulationIPAddress` 参数（plc-cli 会按默认 `127.0.0.1` 处理）。
- `Logical` 只有 4 个系统库（`AsIecCon`、`astime`、`operator`、`runtime`），`Global.var` / `Global.typ` 为空，`Cpu.sw` 只有 4 个空任务类，**没有任何任务或变量**。
- `Temp\Simulation\Config1\PC` 下有 AS IDE 启动过的 ARsim（`AR000log.txt` 显示 B4.91、已 `COMMAND_TERMINATE`）；目前没有 `Binaries` 目录（尚无 RUC 包）。

### 2.3 测试地址与路径约定

| 项 | 值 |
|---|---|
| as410 测试工程 | `_AS\as410`（`_AS/` 已被 git 忽略；直接在其上修改） |
| as410 ARsim IP | `127.0.0.4` |
| as4（AS 4.12）回归工程 | `_AS\as4`，`cp1586`，`127.0.0.3` |
| as6 回归工程 | `_AS\as6`，`Config1`，`127.0.0.2` |
| 工具链缓存 | `.data\toolchain.json`（当前为旧格式：无 `builds` 字段，`as4.build_exe` 指向 AS412） |

下文命令中 `$P410 = "_AS\as410"`，`$P4 = "_AS\as4"`，`$P6 = "_AS\as6"`。

## 3. 安全约束

- 只对 `127.0.0.2` / `127.0.0.3` / `127.0.0.4` 执行写变量、下载、重启；不对任何非 127.x 地址执行这些操作。
- 只停止 plc-cli 自己启动的 ARsim；不手动结束外部 `ar000loader.exe`、`PviMan.exe`、`Pvi6Man.exe`。
- 会"用 AS 4.12 打开 4.10 工程"的用例（覆盖版本构建）只在一次性副本 `_AS\as410_override` 上执行，防止工程被升级。
- PVI 4.12 / PVI6 为试用授权，连续使用 2 小时会锁定（错误码 `12059`）；在线阶段若出现该错误，暂停并请用户重启 `PviMan.exe`，不自行处理。

---

## 阶段一：准备

- [x] **1.1 基线记录**
  - 记录 `Get-Process ar000loader,PviMan,Pvi6Man` 的 PID 与路径；记录 `.\plc-cli.cmd sim status --json`、`daemon status --json`。
  - 预期：仅有外部 `PviMan` / `Pvi6Man`；plc-cli 无记录实例。

- [x] **1.2 备份工具链缓存与确认工程未被占用**
  - `Copy-Item .data\toolchain.json .data\toolchain.json.bak-as410`（供 3.3 使用旧缓存，测试结束后不需要还原）。
  - 确认 Automation Studio IDE 没有打开 `_AS\as410`（IDE 打开时可能覆盖手工修改的工程文件）；若已打开，请用户关闭。
  - 预期：备份存在；工程未被 IDE 占用。

- [x] **1.3 给 as410 配置仿真 IP**
  - 先在 `C:\BrAutomation\AS410\Help-en` 中确认 AS4.10 下 `PC_any` 模块的 `Simulation` / `SimulationIPAddress` 参数写法。
  - 在 `_AS\as410\Physical\Config1\Hardware.hw` 的 `PC_any` 模块内加入 `<Parameter ID="SimulationIPAddress" Value="127.0.0.4" />`（若帮助要求，同时加 `Simulation=1`）。
  - 预期：后续 `build` 不报硬件配置错误；`read_simulation_ip()` 返回 `127.0.0.4`。

- [x] **1.4 注入测试任务与变量**
  - 新增 ST 程序 `Logical\As410Test`（`IEC.prg`、`Main.st`、`Variables.var`），挂到 `Cpu.sw` 的 `Cyclic#1`，并在 `Logical\Package.pkg` 中登记。
  - 全局变量 `gAs410Test`（`Global.typ` / `Global.var`），成员：`Enable : BOOL`、`Input : REAL`、`Output : REAL`、`CycleCount : UDINT`、`Name : STRING[32]`、`Arr : ARRAY[0..9] OF INT`、`Sub : 嵌套结构体（2 层）`。
  - 程序逻辑：每周期 `CycleCount := CycleCount + 1`；`Enable` 时 `Output := Input * 0.1`；任务局部变量 `uiTick : USINT` 在 `0..99` 循环递增（用于 watch）。
  - 新增 `_AS\as410\br-auto-dev.json`：`config: Config1`，目标 `arsim` → `127.0.0.4`，写白名单 `gAs410Test.*`。
  - 预期：工程文件可被 AS 4.10 正常解析（在阶段四构建中验证）。

---

## 阶段二：离线单元测试

- [x] **2.1 全量单元测试**
  - `python -m unittest discover -s tests -v`
  - 预期：全部通过（基线为 50 项，本次改动新增 3 项）；重点确认 `test_as410_version_detection_and_normalization`、`test_multi_version_as4_discovery_and_resolution`、`test_resolve_build_exe_auto_refreshes_cache_for_newly_installed_as410` 通过。

- [x] **2.2 版本归一化边界（交互式 Python 调用，不改代码）**
  - 对 `normalize_as_version` 输入：`4.10.2.37`、`4.10`、`AS410`、`as4.10`、`410`、`412`、`4.9`、`6.7.0.187`、`6`、`4`、`AS4`、` 4.10 `、`invalid`、空串。
  - 预期：前 6 项分别得到 `4.10 / 4.10 / 4.10 / 4.10 / 4.10 / 4.12`；`4.9→4.9`；`6.7.0.187→6.7`；`invalid` 与空串报 `USAGE`。`4` / `AS4` 得到 `4`，记录该行为（后续 `resolve_build_exe(4, "4")` 会报 `TOOLCHAIN_NOT_FOUND`，判断是否可接受）。

---

## 阶段三：工具链发现

- [x] **3.1 全新扫描**
  - 临时删除 `.data\toolchain.json`（1.2 已备份），执行 `.\plc-cli.cmd --version --json`。
  - 预期：`as4.builds` 同时包含 `4.10 → C:\BrAutomation\AS410\bin-en\BR.AS.Build.exe` 与 `4.12 → C:\Program Files\BRAutomation4\AS412\bin-en\BR.AS.Build.exe`；`as4.build_exe` 为 4.12（最高版本）；`as6` 字段与改动前一致；缓存文件写入了 `builds`。

- [x] **3.2 注册表名称不匹配的兜底发现**
  - 背景：AS4.10 卸载项 `DisplayName` 为 `Automation Studio V4.10`，不以 `Automation Studio 4` 开头，注册表扫描找不到它，只能靠兜底目录 `C:\BrAutomation` 发现。
  - 用 Python 直接调用 `toolchain._read_uninstall_locations("Automation Studio 4")` 与 `toolchain._find_build_exes(4)`，记录 4.10 是由哪一层发现的。
  - 预期：4.10 仍被发现（经兜底目录）。若用户机器的 4.10 装在非默认目录，将无法发现——记录为风险，由用户决定是否把匹配前缀扩展到 `Automation Studio V4`。

- [x] **3.3 旧缓存兼容与自动刷新**
  - 用备份 `.data\toolchain.json.bak-as410`（无 `builds` 字段，`build_exe` 指向 AS412）覆盖 `.data\toolchain.json`。
  - 执行 `.\plc-cli.cmd build -p $P410 --json`（阶段一完成后）。
  - 预期：旧缓存被推断为 `builds={"4.12": ...}`，因缺少 4.10 自动刷新一次，构建使用 AS410；刷新后缓存文件含 4.10 与 4.12 两项。

- [x] **3.4 缓存中路径失效**
  - 手动把缓存里 `builds["4.10"]` 改成不存在的路径，再执行 `--version --json`。
  - 预期：缓存校验失败后重新扫描，输出恢复正确路径，不报错。

---

## 阶段四：版本解析与构建

- [x] **4.1 工程版本识别**
  - Python 调用 `load_project("_AS/as410")`。
  - 预期：`family=AS4`、`as_version=4.10`、`pvi_family=4`、`configs=("Config1",)`、`active_config=Config1`。

- [x] **4.2 默认增量构建（按 .apj 选 4.10）**
  - `.\plc-cli.cmd build -p $P410 --json`
  - 预期：`ok: true`、`errors: 0`、`config: Config1`、`cpu: PC`；`Temp\plc-cli\build-Config1.log` 中可看到 AS 4.10 / `C:\BrAutomation\AS410` 的版本标识（记录日志前若干行）；工程文件头仍为 `4.10.2.37`（未被升级）。

- [x] **4.3 全量构建 + 仿真 RUC 包**
  - `.\plc-cli.cmd build -p $P410 --rebuild --sim --ruc --json`
  - 预期：`errors: 0`；生成 `Binaries\Config1\PC\RUCPackage\RUCPackage.zip`；其 `ProjectInformation.xml` 解析出 `ARVersion` 为 B4.91 且被判定为仿真包（`is_simulation: true`）；记录耗时。

- [x] **4.4 `--as-version` 与项目文件一致**
  - `.\plc-cli.cmd build -p $P410 --as-version 4.10 --json`、`--as-version AS410`、`--as-version 4.10.2.37`
  - 预期：三者都成功并使用 AS410。

- [x] **4.5 `br-auto-dev.json` 的 `as_version` 优先级**
  - 在 `br-auto-dev.json` 写 `"as_version": "4.9"`，执行 `build -p $P410 --json`；再加 `--as-version 4.10` 执行。
  - 预期：前者报 `TOOLCHAIN_NOT_FOUND`，`hint` 列出 `4.10, 4.12`；后者成功（CLI 覆盖配置文件）。测完删除该字段。
  - 补充：`"as_version": 410`（非字符串）时应被忽略并回落到 `.apj` 版本——记录实际行为。

- [x] **4.6 错误输入**
  - `build -p $P410 --as-version 4.9` → `TOOLCHAIN_NOT_FOUND`，退出码与 `errors.py` 映射一致，`hint` 列出已装版本，**不得**静默使用 4.12。
  - `build -p $P410 --as-version 6.7` → `USAGE`（家族不匹配）。
  - `build -p $P410 --as-version abc` → `USAGE`。
  - `build -p $P6 --as-version 4.10` → `USAGE`。
  - 预期：以上均不启动 `BR.AS.Build.exe`、不留下构建锁。

- [x] **4.7 显式跨版本覆盖（只在一次性副本上执行）**
  - 复制 `_AS\as410` 为 `_AS\as410_override`，执行 `build -p _AS\as410_override --as-version 4.12 --json`。
  - 预期：plc-cli 按指令使用 AS412；记录 `BR.AS.Build.exe` 的实际反应（报错、提示需要升级、或直接构建）以及 `.apj` 头是否被改写。结论写入结果文件，用于决定是否需要在文档中警告该用法。测完删除副本。

- [x] **4.8 构建锁跨版本串行**
  - 同时启动 `build -p $P410 --rebuild` 与 `build -p $P4 --config cp1586`（AS 4.12）。
  - 预期：两者串行执行，无 `9207` 错误；超出锁等待时间的一方返回 `BUILD_BUSY`（退出码 4）。

---

## 阶段五：仿真（ARsim，PVI 4.12）

- [x] **5.1 启动 as410 ARsim**
  - `.\plc-cli.cmd sim start -p $P410 --json`
  - 预期：通过 PVI 4.12 的 PVITransfer 执行 `CreateARsimStructure` 成功，安装到 `_AS\as410\Temp\Simulation\plc-cli\127.0.0.4\runtime`；`127.0.0.4:11169` 就绪；记录耗时。这是 4.10 RUC 包与 PVI 4.12 组合的首个关键验证点。

- [x] **5.2 状态与停止**
  - `sim status --json` → 列出 `127.0.0.4`，`alive: true`、`listening: true`。
  - `sim stop -p $P410 --json` → 停止成功，端口释放；再次 `sim start` 恢复（为后续阶段保持运行）。

- [x] **5.3 仿真策略拦截**
  - `sim start -p $P410 --ip 127.0.0.5` → `POLICY_DENIED`（与 `Hardware.hw` 的 `127.0.0.4` 不一致）。
  - `touch` 一下 `Hardware.hw`（只更新修改时间）后 `sim start` → `POLICY_DENIED`（RUC 包比 `Hardware.hw` 旧），提示重新构建；重新 `build --sim --ruc` 后恢复。
  - 用不带 `--sim` 的 `--ruc` 构建后 `sim start` → `POLICY_DENIED`（非仿真包）；测完重建仿真包。

---

## 阶段六：在线功能（PVI 4.12 → AR B4.91）

- [x] **6.1 `plc info`**
  - `.\plc-cli.cmd plc info -p $P410 --json`
  - 预期：`pvi: 4`、`ip: 127.0.0.4`、`role: arsim`、`ar_version` 为 B4.91、`run_state: RUN`、`tasks` 含 `As410Test`；记录 `cpu_type`（`PC_any` 在 ARsim 下的上报值）。

- [x] **6.2 `var list`**
  - `var list -p $P410`、`var list As410Test -p $P410`、`var list --filter "gAs*" -p $P410`
  - 预期：全局变量含 `gAs410Test`；任务变量含 `uiTick`；过滤结果正确。

- [x] **6.3 `var read`（结构体与数组展开）**
  - `var read gAs410Test -p $P410 --json`；`var read gAs410Test.Arr[3] gAs410Test.Name As410Test:uiTick -p $P410 --json`；混入一个不存在的变量名。
  - 预期：结构体展开出全部叶子（数量与类型定义一致），`CycleCount > 0` 且两次读取递增；BOOL/REAL/UDINT/STRING/INT 解码正确；含无效名时 `ok: false`（退出码 1）且有效值仍在 `data.values`。

- [x] **6.4 `var read --watch`**
  - `var read As410Test:uiTick --watch --interval 10 --duration 3 -p $P410 --json`
  - 预期：JSONL 样本数与 AS4.12 工程同级（3 s 约 20 个以上），值在 `0..99` 循环，结尾信封完整。

- [x] **6.5 `var write`**
  - 预演：`var write gAs410Test.Enable=true gAs410Test.Input=50 -p $P410` → `executed: false`，读回值未变化。
  - 执行：加 `--execute` → 全部 `verified: true`；稍后读 `gAs410Test.Output == 5.0`。
  - 字符串与数组元素：`gAs410Test.Name="as410"`、`gAs410Test.Arr[3]=7` 写入并回读一致。
  - 拦截：写整个结构体 `gAs410Test=1` → `STRUCT_WRITE_UNSUPPORTED`（退出码 2）；写白名单外变量 → `POLICY_DENIED`（退出码 3）。
  - 收尾：把写过的值恢复为初值。

- [x] **6.6 `plc restart`**
  - 不带 `--execute` 的 `plc restart warm -p $P410` → 只预演。
  - `plc restart warm --execute`、`plc restart cold --execute` 各一次 → `after: RUN`；冷启动后 `CycleCount` 重新从小值开始。

- [x] **6.7 `logger read`**
  - `logger read -p $P410 --json`；`--level error`；`--module '$arlogsys' --count 10`；`--module SafeLog` 拦截。
  - 预期：读取到 `$arlogsys` / `$arlogusr` 条目，时间倒序；含 `safe` 的模块名返回 `POLICY_DENIED`（退出码 3）。

---

## 阶段七：下载（transfer）

- [x] **7.1 预演**
  - `.\plc-cli.cmd transfer -p $P410 --json`
  - 预期：`executed: false`；读出 RUC 包信息（AR B4.91、仿真包）并探测到 `127.0.0.4` 目标；兼容性校验通过。

- [x] **7.2 真实下载与重连**
  - 修改 `As410Test` 程序中一个可观测常量（例如 `Output := Input * 0.2`），`build --sim --ruc` 后 `transfer --execute -p $P410 --json`。
  - 预期：PVITransfer（PVI 4.12）下载成功并退出；之后 `var read gAs410Test.Output` 自动重连成功，且读到新逻辑的结果，证明新程序已生效。

- [x] **7.3 角色错配拦截**
  - 用不带 `--sim` 的实机包对 `127.0.0.4` 执行 `transfer`（预演即可）。
  - 预期：`POLICY_DENIED`（退出码 3）。测完重建仿真包。

---

## 阶段八：多版本共存

- [x] **8.1 AS4.10 与 AS4.12 共用 PVI4 daemon**
  - 同时运行 as410（`127.0.0.4`）与 as4（`127.0.0.3`）的 ARsim，交替各读 10 次：`gAs410Test.CycleCount` 与 `gSmaPart11Ctrl.Enable`。
  - 预期：全部成功；`daemon status` 中只有一个 `family: 4` 的 daemon，`connected_targets` 同时包含 `127.0.0.3:11169` 与 `127.0.0.4:11169`。

- [x] **8.2 加入 AS6**
  - 再启动 as6（`127.0.0.2`），读 `gScaleTest.CycleCount`。
  - 预期：`family: 4` 与 `family: 6` 两个 daemon 并存，三个目标互不干扰；`sim status` 列出 3 个实例。

- [x] **8.3 一个实例停止不影响其他**
  - `sim stop -p $P410` 后读 as4 与 as6 的变量。
  - 预期：as4 / as6 读取正常；对 `127.0.0.4` 的读取返回明确的连接错误而非卡死。

---

## 阶段九：回归

- [x] **9.1 AS 4.12 工程仍用 AS412 构建**
  - `.\plc-cli.cmd build -p $P4 --config cp1586 --sim --ruc --json`
  - 预期：`errors: 0`，构建日志显示 AS 4.12；`load_project($P4).as_version == "4.12"`。

- [x] **9.2 AS6 工程不受影响**
  - `.\plc-cli.cmd build -p $P6 --sim --ruc --json`
  - 预期：`errors: 0`；如遇 `error 511`，自动补救仍生效。

- [x] **9.3 端到端脚本**
  - 运行 `python tests\e2e_local.py as4 as6`。
  - 预期：两个套件 `ALL PASSED`。

- [x] **9.4（可选）把 as410 纳入端到端脚本**
  - 若阶段四至七全部通过，在 `tests\e2e_local.py` 中新增 `run_as410()`（覆盖 6.1–6.5 与 7.2 的核心断言），并支持 `as410` 参数。此项涉及改代码，执行前单独征求同意。

---

## 阶段十：清理

- [x] **10.1 停止与核对**
  - `sim stop` 三个工程；`daemon stop`。
  - 预期：`sim status --json` 为 `{"instances": [], ...}`，`daemon status --json` 为 `{"daemons": []}`；无残留 `PVITransfer`；基线中的外部进程 PID 不变。

- [x] **10.2 文件收尾**
  - 删除 `_AS\as410_override` 与 `.data\toolchain.json.bak-as410`；保留改造后的 `_AS\as410` 与 `docs/as410_test/as410-test-results.md`；`git status` 中除本计划与结果文件外，没有新增的意外改动。

---

## 11. 通过标准

- 阶段二至八全部 PASS，阶段九回归无退化。
- 任何时候请求的 AS 次版本缺失都不会静默降级到其他版本。
- 4.10 工程在整个测试中未被任何 AS 版本升级（`.apj` 头保持 `4.10.2.37`，`_AS\as410_override` 除外）。
- 无安全约束违规，清理检查通过。

## 12. 已识别风险与关注点（来自代码审查）

1. **注册表前缀不匹配**：`_read_uninstall_locations("Automation Studio 4")` 匹配不到 `Automation Studio V4.10`，AS4.10 仅靠兜底目录 `C:\BrAutomation` 被发现；装在其他目录时会漏掉（3.2 验证）。
2. **在线链路只有 PVI 4.12**：`sim` / `transfer` / `logger` / `var` 全部经 PVI 4.12 访问 AR B4.91，4.10 RUC 包能否被 PVI 4.12 的 `CreateARsimStructure` 正确安装是主要不确定点（5.1、7.2 验证）。
3. **跨版本覆盖可能升级工程**：`--as-version 4.12` 作用于 4.10 工程的效果未知，因此只在一次性副本上测（4.7）。
4. **`--version` / 默认 `build_exe` 为最高版本 4.12**：任何仍直接使用 `tc.build_exe` 的路径都会对 4.10 工程用错版本；测试中通过构建日志核对实际使用的版本（4.2、9.1）。
5. **配置文件非字符串 `as_version` 被静默忽略**，以及 `4` / `AS4` 归一化为 `4` 后无法匹配（2.2、4.5 记录行为，由用户决定是否调整）。

## 13. 结果记录

执行结果写入 `docs/as410_test/as410-test-results.md`，每项格式：编号、命令、关键输出摘录、耗时、结论（PASS / FAIL / SKIP + 原因）。发现的问题汇总在结果文件末尾的"问题清单"，修复前先与用户确认方案。
