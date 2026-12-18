# plc-cli AS4 / AS6 全功能压力测试计划（逐项执行清单）

## 0. 约束与测试原则

- **逐项推进**：严格按照本清单从上到下**一项一项执行**，每完成并验证通过一项即勾选 `- [x]`，并记录实测指标后再进入下一项。
- **并发上限**：所有并发场景**最多同时存在 5 个客户端**（`<= 5` 并发进程），不模拟超大规模并发风暴。
- **双平台全覆盖**：同时覆盖 **AS6 + PVI6**（`_AS/as6`，`Config1`，ARsim `127.0.0.2`）与 **AS4 + PVI4**（`_AS/as4`，`cp1586`，ARsim `127.0.0.3`）。
- **大变量规模准备**：需修改现有 `_AS/as6` 与 `_AS/as4` 工程程序，批量注入 **约 10,000 个变量**（混合嵌套复杂结构体、多维/结构体数组、基础标量），用于压测 `var list` 变量发现性能及批量同步读写。
- **安全红线**：仅操作 `127.0.0.2` / `127.0.0.3` 回环仿真目标及离线 Mock 配置；严禁触碰非本机授权实机 IP 或手动强杀非 `plc-cli` 启动的 `ar000loader.exe`、`PviMan.exe`、`Pvi6Man.exe`；注意 PVI 试用版 2 小时锁定窗口。

---

## 阶段一：环境基线与大变量工程改造

- [x] **1.1 环境与单元测试基线检查**
  - 运行 `.\plc-cli.cmd --version --json` 确认 AS4/AS6 与 PVI4/PVI6 路径发现正常。
  - 运行 `python -m unittest discover -s tests` 确认全部单元测试通过。
  - 运行 `python tests/e2e_local.py as6 as4` 确认双平台基础端到端通路正常。

- [x] **1.2 修改 AS6 与 AS4 测试工程：注入约 10,000 个混合变量**
  - 已在 `_AS/as6`（2,122 全局符号，~9,100+ 叶子）与 `_AS/as4`（2,160 全局符号，~10,400+ 叶子）中注入混合 3 层嵌套结构体、结构体数组、基础数组、标量与 300 叶子边界结构体 `gStressBig`，并在任务 `_INIT` 中引用以防止编译器裁剪，同时配置 `VolatileGlobalPvSize="262144"`，双平台均编译通过（`errors: 0`）。

---

## 阶段二：构建、仿真与下载压力测试（逐项执行）

- [x] **2.1 AS6 / AS4 连续构建循环测试（`build`）**
  - 对 `_AS/as6`（`--sim --ruc`）与 `_AS/as4`（`--config cp1586 --sim --ruc`）分别连续执行 5 轮 `--rebuild` + 5 轮增量构建。
  - 观测：全量/增量构建耗时（含 ~10,000 变量后的编译耗时变化）、AS6 `error 511` 自动补救稳定性。

- [x] **2.2 全局构建锁并发测试（`build`，最多 5 客户端）**
  - 同时启动 **5 个客户端** 并发调用 `build`（混合 AS4 与 AS6）。
  - 观测：`build.lock` 串行排队无死锁，超时返回 `BUILD_BUSY`（退出码 `4`），锁释放后后续构建立即恢复。

- [x] **2.3 ARsim 高频启停与双实例并行（`sim start / stop / status`）**
  - 分别对 AS6 与 AS4 连续执行 `sim start -> plc info -> sim stop` 各 10 轮，确认无孤儿进程与端口残留。
  - 同时启动 AS6（`127.0.0.2`）与 AS4（`127.0.0.3`）ARsim，交替调用 `sim status` 20 次，确认双实例完全隔离。

- [x] **2.4 仿真端口占用与 `--foreground` 中断保护（`sim`）**
  - 外部占用 `127.0.0.2:11169` 后执行 `sim start`，验证返回 `SIM_IP_OCCUPIED`（退出码 `4`）且不误杀外部进程。
  - 启动 `sim start --foreground` 后发送 Ctrl+C，确认自动停止对应 ARsim。

- [x] **2.5 连续下载与跨家族兼容性拦截（`transfer`）**
  - 对 AS6 与 AS4 ARsim 分别连续执行 5 轮 `transfer --execute --json`，每次下载后立即执行 `plc info` 与 `var read`，验证 `PVITransfer.exe` 清理与 daemon 重连自愈。
  - 并发 **5 个客户端** 执行 `transfer` 预演（`executed: false`）及包/角色错配拦截（仿真包投 `test`、实机包投 `arsim`），确认 100% 返回 `POLICY_DENIED`（退出码 `3`）。

---

## 阶段三：10,000 变量发现与 128 变量同步读写压测

- [x] **3.1 大规模变量发现耗时测试（`var list`）**
  - 在注入 ~10,000 变量后的 AS6 与 AS4 上，分别测试 `var list`（全局）、`var list <TASK>`（任务）及 `--filter` 通配符过滤。
  - 并发 **5 个客户端** 连续执行 `var list --json` 各 20 轮，记录首次耗时、缓存/稳态耗时与 P95 延迟，验证变量发现速度满足交互预期（无明显卡顿或超时）。

- [x] **3.2 复杂结构体与数组展开压测（`var read`）**
  - 连续读取多层嵌套结构体、大型结构体数组元素及接近/超过 **256 叶子上限** 的复杂结构体（AS6 与 AS4 各 50 次）。
  - 观测：叶子展开完整性、类型解码准确性（BOOL/数值/STRING/数组下标）、超过 256 叶子时的边界处理是否稳定不崩溃。

- [x] **3.3 同时读取最大 128 个变量测试（`var read`）**
  - 单条命令同时传入 **128 个独立变量**（`var read v1 v2 ... v128 --json`），在 AS6 与 AS4 上分别：
    - 串行连续执行 100 次，记录单次平均耗时与 P95 延迟；
    - **5 个客户端并发** 各执行 50 次，验证总吞吐量、返回值 100% 完整且无丢失/错位。
  - 补充边界：传入 128 个变量中混入无效变量名，确认返回退出码 `1` 的同时有效变量仍在 `data.values` 中返回。

- [x] **3.4 同步批量写入与回读校验测试（`var write`）**
  - 单条命令批量写入多变量（逐步增至 64 / 128 个变量）并加 `--execute`，在 AS6 与 AS4 上连续执行 30 轮。
  - **5 个客户端并发** 混合执行 `var read`（128 变量/次）与 `var write --execute`（不含 `--execute` 预演穿插其中），验证全部 `verified: true` 回读一致，非法类型/写结构体稳定返回退出码 `2`。

---

## 阶段四：PVI Trace 最小循环周期与高速采样测试

- [x] **4.1 `var read --watch` PVI Trace 最小循环周期测试（AS6 & AS4）**
  - 针对周期自增变量（如 AS6 `gScaleTest.CycleCount`、AS4 `LoadCtrl:uiTick` 或新增快速周期变量），依次梯度测试 `--interval`：
    - `--interval 20`（20ms，持续 10s）
    - `--interval 10`（10ms，持续 10s）
    - `--interval 5`（5ms，持续 10s）
    - `--interval 2`（2ms，持续 10s）
    - `--interval 1`（1ms，极限周期，持续 15s / `--count 2000`）
  - 观测并对比 AS4（PVI4）与 AS6（PVI6）：实际达到的最小稳定采样周期、样本时间戳间隔分布（P50/P95/最大抖动）、是否丢帧、JSONL 每行及结尾信封完整性。

- [x] **4.2 多客户端并发 Watch 下的最小周期稳定性（最多 5 客户端）**
  - 同时开启 **5 个客户端** 执行 `var read --watch --interval 1 --duration 20 --json`（或当前测得的最小稳定周期），期间穿插 1 次 `var write --execute`。
  - 观测：5 路并发下最小周期是否退化、样本是否错串、daemon 单线程 PVI 事件泵是否阻塞。

- [x] **4.3 Watch 中遇控制器重启的恢复测试**
  - 在 `--watch --interval 10 --duration 30` 运行到第 10s 时执行 `plc restart warm --execute`，验证 watch 客户端能优雅结束或报告断开并输出结尾 JSON 信封，daemon 不卡死。

- [x] **4.4 `cotrace` 高速录波扩展压测（`status / run / parse`）**
  - **5 客户端并发** 执行 `cotrace status --json` 各 20 次。
  - 若工程已部署 `CoTraceAgent`：测试 `cotrace run --execute` 满载 **16 个数据点** 下的最小 `--sample-time`（如 `0.001` / 最小 TaskClass 周期）录制 10s 并拉取 CSV；若未部署则验证报错提示准确性。
  - `cotrace parse --jsonl`：对 10 万行与 50 万行 CoTrace CSV（16 列）各连续解析 5 次，记录解析耗时与峰值内存。

---

## 阶段五：控制器重启、日志、Daemon 与安全策略压测

- [x] **5.1 控制器信息与温/冷重启耐久（`plc info / restart`）**
  - **5 客户端并发** 循环请求 `plc info --json` 共 100 次（AS4 + AS6 同时）。
  - 对 AS6 与 AS4 分别执行 `plc restart warm --execute` 5 轮 + `plc restart cold --execute` 3 轮（穿插不带 `--execute` 预演），确认每次 `after == "RUN"` 且计数重置。

- [x] **5.2 日志并发导出与安全过滤（`logger read`）**
  - **5 客户端并发** 执行 `logger read --module $arlogsys --module $arlogusr --count 500 --json` 与 `--level error/warning/info` 过滤。
  - 传入含 `safe`（大小写混合）的 `--module`，验证 100% 返回 `POLICY_DENIED`（退出码 `3`）。

- [x] **5.3 双家族 Daemon 并发稳定性与生命周期测试（`daemon`）**
  - 同时保持 `daemon-pvi4` 与 `daemon-pvi6` 运行，**5 客户端并发** 持续运行 30 分钟混合操作（128 变量读 + 写入 + 短时 watch + `plc info`），每 5 分钟记录 daemon 内存（RSS）与句柄数，确认无泄漏。
  - `daemon stop` 后 **5 客户端瞬间并发** 请求，验证 `_startup_lock` 仅拉起 1 个 daemon 且无退出码 `6`（`DAEMON_FAILED`）。
  - 验证 `BR_PLC_DAEMON_IDLE=10` 空闲自动退出，以及 `BR_PLC_NO_DAEMON=1` 直连模式对比。

- [x] **5.4 安全策略引擎全边界测试（`policy.py`）**
  - 覆盖角色矩阵（`arsim` / `test` / `production` / `unknown` / 非回环 `--ip`）、内置禁写名单（`*safety*`、`*safeio*`、`*physicalio*`、`*iomap*`、`iomodule:*` 及前缀 `.` / `[` 变体）、黑白名单与 `--execute` 预演语义，确认应拦截项 100% 返回退出码 `3`。

- [x] **5.5 压测收尾与环境清理**
  - 执行 `sim stop -p _AS\as6`、`sim stop -p _AS\as4`、`daemon stop`。
  - 确认 `sim status --json` 与 `daemon status --json` 均为空，无残留进程或大体积临时文件。
