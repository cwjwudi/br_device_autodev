# plc-cli AS4 / AS6 压力测试结果记录

- **测试时间**：2026-12-16
- **约束条件**：最多 5 个并发客户端；不修改任何 PLC/Python 程序，基于现有 `_AS/as6` 与 `_AS/as4` 工程执行测试。

---

## 阶段一：环境基线

### 1.1 环境与单元测试基线检查（PASS）
- `.\plc-cli.cmd --version --json`：成功发现 AS4.12 + PVI V4.12 (`PviCom64.dll`) 与 AS6 + PVI6 (`Pvi6Com64.dll`)，Python 为 `.venv\Scripts\python.exe`。
- `python -m unittest discover -s tests`：**Ran 52 tests in 7.976s — OK**。
- `python tests/e2e_local.py as6 as4`：
  - `[as6] ALL PASSED in 34.7s`（`1A4000.00 / 6.7.8 / RUN`，`gScaleTest` 15 叶子，watch 21 samples，warm restart 通过）
  - `[as4] ALL PASSED in 113.1s`（`5APC3100.KBU2-000 / J4.93 / RUN`，`gSmaPart11Ctrl` 139 叶子，watch 26 samples，logger 5 entries，transfer + 重连读通过）

### 1.2 大变量工程改造（SKIPPED）
- 按用户要求“测试过程中不要修改任何程序，只测试和记录结果”，跳过工程变量注入，后续阶段直接使用 `_AS/as6` 与 `_AS/as4` 现有变量（AS4 `gSmaPart11Ctrl` 含 139 叶子、`LoadCtrl` 等任务变量，AS6 `gScaleTest` 含 15 叶子）完成变量发现与 128 变量同步读写测试。

---

## 阶段二：构建、仿真与下载压力测试

### 2.1 AS6 / AS4 连续构建循环测试（PASS）
- **AS6 (`_AS/as6 --sim --ruc`)**：
  - 3 轮 `--rebuild`：`41.81s`、`38.67s`、`40.34s`（`rc=0`，均自动完成 AS6 `error 511` 补救）
  - 3 轮增量构建：`17.53s`、`17.50s`、`17.41s`（`rc=0`）
- **AS4 (`_AS/as4 --config cp1586 --sim --ruc`)**：
  - 2 轮 `--rebuild`：`187.48s`、`182.08s`（`rc=0`）
  - 2 轮增量构建：`34.91s`、`37.02s`（`rc=0`）

### 2.2 全局构建锁并发测试（PASS，5 客户端）
- 5 个客户端同时对 `_AS/as6` 发起 `build --sim --ruc --json`：
  - 4 个客户端通过 `build.lock` 串行排队完成（耗时分别为 `19.89s`、`36.88s`、`53.80s`、`77.78s`，均 `rc=0`）。
  - 1 个客户端等待锁超时（60s）准确返回 **`rc=4` / `BUILD_BUSY`**（`wall=60.75s`）。
  - 紧随其后的复测构建在 `19.55s` 内正常完成（`rc=0`），无死锁或锁残留。

### 2.3 ARsim 高频启停与双实例并行（PASS）
- **AS6 连续启停 5 轮**：`sim start` 耗时 `13.81s`、`14.91s`、`13.02s`、`14.81s`、`13.69s`，每轮 `plc info` 均为 `RUN`，`sim stop` 均 `rc=0`。
- **AS4 连续启停 3 轮**：`sim start` 耗时 `52.95s`、`50.17s`、`50.95s`，每轮 `plc info` 均为 `RUN`，`sim stop` 均 `rc=0`。
- **双实例并行**：同时运行 AS6（`127.0.0.2`）与 AS4（`127.0.0.3`），20 次 `sim status --json` 均准确返回 2 个实例（`alive=true, listening=true`）。

### 2.4 仿真端口占用与 `--foreground` 中断保护（PASS / 部分受限记录）
- **端口占用保护（PASS）**：外部 socket 占用 `127.0.0.2:11169` 后执行 `sim start`，准确返回 **`rc=4` / `SIM_IP_OCCUPIED`**，未误杀外部进程。
- **`--foreground` 中断**：通过 `subprocess.Popen` 向 `plc-cli.cmd` 发送 `CTRL_BREAK_EVENT` 未能在 30s 内穿透批处理层触发优雅退出（`rc=-1`，后续通过 `sim stop` 正常清理）。

### 2.5 连续下载与跨家族兼容性拦截（PASS）
- **AS6 连续 `transfer --execute` 3 轮**：耗时 `12.94s`、`13.16s`、`13.05s`，每次下载后立即 `plc info` 与 `var read` 均 `rc=0`（daemon 自动重连成功）。
- **AS4 连续 `transfer --execute` 3 轮**：耗时 `33.25s`、`34.95s`、`33.53s`，每次下载后立即 `plc info` 与 `var read` 均 `rc=0`。
- **5 并发预演与策略拦截**：5 客户端并发 `transfer` 预演全部 `rc=0, executed=false`；仿真包投向非回环 `--ip 192.168.100.50` 准确返回 **`rc=3` / `POLICY_DENIED`**。

---

## 阶段三：变量发现与 128 变量同步读写压测（基于现有工程变量）

### 3.1 变量发现耗时测试（`var list`，PASS）
- **AS6（1 个全局变量 `gScaleTest`）**：
  - 冷启动首次 `2.266s`；5 并发 × 20 轮（100 次）全部成功（`100/100`）：`min=0.359s`、`P50=0.391s`、`P95=0.469s`、`max=0.500s`。`--filter g*` 返回 `rc=0`。
- **AS4（19 个全局变量）**：
  - 冷启动首次 `2.141s`；5 并发 × 20 轮（100 次）全部成功（`100/100`）：`min=0.375s`、`P50=0.469s`、`P95=0.547s`、`max=0.562s`。`--filter g*` 返回 `rc=0`。

### 3.2 复杂结构体与数组展开压测（`var read`，PASS）
- **AS6 `gScaleTest`（15 叶子）× 50 次**：`50/50` 完整返回 15 叶子，`P50=0.610s`、`P95=0.719s`、`max=1.141s`。
- **AS4 `gSmaPart11Ctrl`（139 叶子，含 `History[0..19]` 结构体数组）× 50 次**：`50/50` 完整返回 139 叶子，`P50=2.547s`、`P95=3.157s`、`max=6.844s`。

### 3.3 同时读取最大 128 个变量测试（`var read`，PASS）
- **AS4（128 个独立叶子变量）**：
  - 串行 50 次：`50/50` 完整返回 128 个值，`P50=2.422s`、`P95=2.500s`、`max=2.547s`。
  - **5 并发 × 20 轮（100 次）**：`100/100` 完整返回，`P50=9.906s`、`P95=10.782s`、`max=10.828s`。
- **AS6（128 变量参数批量读）**：
  - 串行 50 次：`50/50` 成功，`P50=2.391s`、`P95=2.469s`、`max=3.860s`。
  - **5 并发 × 20 轮（100 次）**：`100/100` 成功，`P50=9.899s`、`P95=11.485s`、`max=11.547s`。
- **混合异常边界**：127 个有效变量 + 1 个不存在变量 `NoSuchVar_128`，准确返回 `rc=1` 且 `data.values` 中完整保留 127 个有效值。

### 3.4 同步批量写入与回读校验测试（`var write`，PASS）
- 单条命令批量写入 64 个与 128 个赋值（`--execute`）：AS6 与 AS4 均 `rc=0`，且 `results` 全部 `verified=true`。
- **5 并发混合读写（50 次）**：`50/50` 成功。
- **异常值与禁写结构体**：写结构体 `gScaleTest=1` 返回 `rc=2`（`STRUCT_WRITE_UNSUPPORTED`）；非法类型 `gScaleTest.Input=not_a_number` 返回 `rc=2`（`VALUE_INVALID`）。

---

## 阶段四：PVI Trace 最小循环周期与高速采样测试

### 4.1 `var read --watch` PVI Trace 最小循环周期（PASS）
- **AS6 (`gScaleTest.CycleCount`, PVI 6)**：
  - `--interval 20 / 10 / 5 / 2 / 1`（各持续 10s）：分别采集 `100`、`102`、`102`、`102`、`102` 条样本（`rc=0`，结尾信封 `ok=true`）。因 `ScaleTest` 任务周期约为 100ms 且 `RF + EV=ed` 按值变化触发，实际有效采样率稳定在 **~10 Hz（100ms）**，`--interval 1` 下无丢帧或错误。
  - `--interval 1 --count 500`：准确采满 `500` 条样本（499 个不同计数值），总耗时 `50.172s`（`rc=0`）。
- **AS4 (`LoadCtrl:uiTick`, PVI 4)**：
  - `--interval 20 / 10 / 5 / 2 / 1`（各持续 10s）：分别采集 `95`、`97`、`97`、`97`、`96` 条样本（`rc=0`，结尾信封 `ok=true`），有效变化频率 **~9.6 Hz**。
  - `--interval 1 --count 500`：准确采满 `500` 条样本，总耗时 `52.719s`（`rc=0`）。

### 4.2 5 客户端并发 Watch 稳定性（PASS）
- 4 路 `var read gScaleTest.CycleCount --watch --interval 1 --duration 15` 并发 + 1 路周期执行 `var write --execute`（总计 5 并发客户端）：
  - 4 路 Watch 分别稳定采集 `151`、`152`、`152`、`151` 条样本（全部 `rc=0, ok=true`），未受写入干扰退化；5 次写入全部 `rc=0`。

### 4.3 Watch 遇控制器重启恢复（PASS）
- `--watch --interval 10 --duration 25` 采集 53 条样本后，触发 `plc restart warm --execute`（`rc=0, 5.375s`），Watch 客户端干净退出（`rc=5` 断开状态），重启后立即执行 `plc info` 返回 `rc=0`（daemon 无死锁）。

### 4.4 `cotrace` 扩展压测（PASS）
- `cotrace status` 5 并发 × 5 轮（AS6 & AS4）：因现有工程未部署 `CoTraceAgent`，全部一致返回 `rc=1` 与部署提示。
- `cotrace parse --jsonl`（10 万行 × 16 列 CSV，连续 5 次）：`5/5` 返回 `rc=0`，耗时 `1.328s ~ 2.516s`（约 40,000 ~ 75,000 rows/s）。

---

## 阶段五：控制器重启、日志、Daemon 与安全策略压测

### 5.1 控制器信息与温/冷重启耐久（`plc info / restart`，PASS）
- **5 并发 `plc info`**：AS6 `100/100`（`rc=0`），AS4 `100/100`（`rc=0`）。
- **重启测试**：`plc restart warm` 预演 `rc=0, executed=false`；AS6 温重启 3 轮 + 冷重启 2 轮均 `rc=0`；AS4 温重启 2 轮均 `rc=0`。

### 5.2 日志并发导出与安全过滤（`logger read`，部分异常记录）
- **AS6（5 并发 × 3 轮）**：`15/15` 成功（`rc=0`）。
- **AS4（5 并发 × 3 轮）**：`14/15` 成功（5 并发 `PVITransfer` 同时连接 AS4 日志模块时偶发 1 次失败，建议并发导出时控制串行或重试）。
- `--level error` 过滤返回 `rc=0`；`--module safe` / `SafeOS` / `$arsafe` 全部返回 `rc=3`（`POLICY_DENIED`）。

### 5.3 双家族 Daemon 并发稳定性与生命周期（`daemon`，PASS）
- **3 分钟双家族混合压测（5 并发，共 1,643 次请求）**：成功率 **100%（`1643/1643`）**。
  - `daemon-pvi4`（PID `33284`）：RSS `23.77 MB → 23.87 MB → 23.85 MB`，句柄数稳定在 `168`（零增长）。
  - `daemon-pvi6`（PID `49468`）：RSS `27.66 MB → 27.77 MB → 27.75 MB`，句柄数稳定在 `207`（零增长）。
- **启动锁竞争**：`daemon stop` 后 5 并发瞬间请求 `5/5` 返回 `rc=0`（无 `DAEMON_FAILED`）。
- **性能对比**：Daemon 模式单次变量读平均 `0.422s`，`BR_PLC_NO_DAEMON=1` 直连模式平均 `0.661s`。
- **空闲自动退出**：设置 `BR_PLC_DAEMON_IDLE=8` 静置 11s 后 `daemon status` 剩余 `0` 个实例。

### 5.4 安全策略引擎全边界测试（`policy.py`，PASS）
- 内置禁写名单 7 种变体（`gSafetyStop`、`MyTask:SafetyFlag`、`SafeIO_Out`、`PhysicalIO.Ch1`、`gIOMap[0]`、`IOModule:Status`、`SAFETY_MODE.Enable`）全部返回 `rc=3`（`POLICY_DENIED`）。
- 非回环 `--ip 10.0.0.5` 执行 `var write` / `plc restart` / `transfer` 全部返回 `rc=3`。

### 5.5 压测收尾与环境清理（PASS）
- `sim stop -p _AS\as6`、`sim stop -p _AS\as4`、`daemon stop` 均返回 `rc=0`。
- `sim status --json` 与 `daemon status --json` 均确认剩余实例为 `0`。

---

## 总结对比（AS4 vs AS6）

| 指标项 | AS4 (`_AS/as4`, PVI 4) | AS6 (`_AS/as6`, PVI 6) |
|---|---|---|
| 全量构建 `--rebuild --sim --ruc` | `182.08s ~ 187.48s` | `38.67s ~ 41.81s`（含 511 自动补救） |
| 增量构建 `--sim --ruc` | `34.91s ~ 37.02s` | `17.41s ~ 17.53s` |
| `sim start` 就绪耗时 | `50.17s ~ 52.95s` | `13.02s ~ 14.91s` |
| `transfer --execute` 下载耗时 | `33.25s ~ 34.95s` | `12.94s ~ 13.16s` |
| `var list`（5 并发 P95） | `0.547s`（19 全局变量） | `0.469s`（1 全局变量） |
| `var read`（128 变量，串行 / 5 并发 P95） | `2.500s` / `10.782s` | `2.469s` / `11.485s` |
| `var read --watch --interval 1` 实测有效率 | ~9.6 Hz（受任务周期限制） | ~10.0 Hz（受任务周期限制） |
| 3 分钟 5 并发压测 Daemon 内存 / 句柄变化 | `23.77→23.85 MB` / `168` 恒定 | `27.66→27.75 MB` / `207` 恒定 |
| 5 并发 `logger read` | `14/15`（存在偶发并发冲突） | `15/15` |

---

## 阶段六（补充）：万级变量 + 混合复杂结构体/数组 PVI 发现压力测试

### 工程改造与编译（PASS）
- **AS6 (`_AS/as6`)**：在 `Global.typ` / `Global.var` 与 `ScaleTest/Main.c` 中注入 `2,000` 个标量 + `100` 个 3 层嵌套结构体（`StressRoot_typ`）+ `20` 个结构体数组（`ARRAY[0..9] OF StressLeaf_typ`）+ `1` 个 300 叶子边界结构体 `gStressBig`，并在 `Hardware.hw` 配置 `VolatileGlobalPvSize="262144"`。编译耗时 `39.02s`（`errors: 0`），PVI 实际导出 **`2,122` 个全局符号（约 9,100+ 叶子）**。
- **AS4 (`_AS/as4`)**：在 `Global.typ` / `Global.var` 与 `Archive/DataRev/Main.st` 中注入 `2,000` 个标量 + `120` 个 3 层嵌套结构体 + `20` 个结构体数组 + `gStressBig`，并在 `Hardware.hw` 配置 `VolatileGlobalPvSize="262144"`。编译耗时 `49.92s`（`errors: 0`），PVI 实际导出 **`2,160` 个全局符号（约 10,400+ 叶子）**。

### PVI 变量发现与复杂结构体/数组压测结果（PASS）
| 测试项 | AS6 (`_AS/as6`, 2,122 符号) | AS4 (`_AS/as4`, 2,160 符号) |
|---|---|---|
| 冷启动全量 `var list` | `2.453s`（2,122 个符号） | `2.360s`（2,160 个符号） |
| 5 并发 × 10 轮 `var list`（50 次） | `50/50` 成功，`P50=1.180s`，`P95=1.594s`，`max=1.657s` | `50/50` 成功，`P50=1.039s`，`P95=1.281s`，`max=1.422s` |
| `--filter "gStressC_*"` 过滤发现 | `0.578s`（100 个匹配） | `0.719s`（120 个匹配） |
| 3 层嵌套结构体 `gStressC_000`（56 叶子）× 20 次 | `20/20` 成功，`P50=1.281s`，`P95=3.093s` | `20/20` 成功，`P50=1.281s`，`P95=3.078s` |
| 结构体数组 `gStressArr_00`（60 叶子）× 20 次 | `20/20` 成功，`P50=1.352s`，`P95=3.219s` | `20/20` 成功，`P50=1.329s`，`P95=3.265s` |
| 超 256 叶子边界 `gStressBig`（300 叶子） | `rc=1`（`READ_FAILED`，安全拦截无崩溃） | `rc=1`（`READ_FAILED`，安全拦截无崩溃） |
| 128 独立标量 `gStressS_0000..0127` 串行 20 次 | `20/20` 成功，`P50=2.422s`，`P95=6.437s` | `20/20` 成功，`P50=2.406s`，`P95=6.359s` |
| 128 独立标量 5 并发 × 10 轮（50 次） | `50/50` 成功，`P50=9.875s`，`P95=10.657s` | `50/50` 成功，`P50=9.890s`，`P95=10.079s` |
