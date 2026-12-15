# 阶段 05：build — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 05 build`

## 1. 完成内容

1. 实现 `src/br_plc_toolchain/build.py`：
   - 全局构建锁 `%LOCALAPPDATA%\br-plc\build.lock`（`msvcrt.locking`），超时报 `BUILD_BUSY`；
   - 调用 `BR.AS.Build.exe "<apj>" -c <config>`，按需追加 `-buildMode Rebuild`、`-simulation`、`-buildRUCPackage`，后台线程读取输出、超时结束进程树；
   - 解码输出、解析汇总行和诊断信息（最多 50 行），完整日志写入 `<工程>/Temp/plc-cli/build-<config>.log`；
   - 实现 AS6 `error 511:Missing command line option '-C'` 自动补救（扫描 `Temp/Objects/<config>/**/Build.log` 提取 `BR.AS.RUCPackageCreator.exe` 调用、从 `PC_any.hwx` 解析 `HardwareID` 并重跑）。
2. 在 `cli.py` 接入 `build` handler。
3. 新建 `tests/test_build.py` 覆盖汇总行解析、511 条件判定、`Build.log` 调用提取与 `PC_any.hwx` 解析。
4. 从 AS6 与 AS4 构建生成的 RUC 包中导出 `tests/fixtures/ProjectInformation-as6.xml` 与 `tests/fixtures/ProjectInformation-as4.xml`。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/build.py` | 新增 | 288（超出 220 预算：含全局构建锁、后台读流/进程树终止及完整 511 补救逻辑） |
| `src/br_plc_toolchain/cli.py` | 修改（接入 `_handle_build`） | 361 |
| `tests/test_build.py` | 新增 | 85 |
| `tests/fixtures/ProjectInformation-as6.xml` | 新增 | 14 |
| `tests/fixtures/ProjectInformation-as4.xml` | 新增 | 14 |
| `docs/plans/plan.md` | 修改（阶段 5 状态改为完成、更新附录 D AS6 `RuntimeType` 实测值） | 1331 |
| `docs/plans/stage-05-build.md` | 新增 | — |

## 3. 验收记录

- `.\plc-cli.cmd build -p _AS\as6 --sim --ruc --json`：
  - `ok: true`，`config: "Config1"`，`cpu: "PC"`，`errors: 0`，`security_risks: 4`，`duration_s: 52.69`，`ruc` 指向生成的 `RUCPackage.zip` 且存在；
  - `warnings: ["AS6 error 511 remediated via BR.AS.RUCPackageCreator.exe -C \"1A4000.00\""]`，退出码 0。结论：PASS
- `.\plc-cli.cmd build -p _AS\as4 --sim --ruc --json`：
  - `ok: true`，`config: "cp1586"`，`cpu: "5APC3100_KBU2_000"`，`errors: 0`，`warnings: 34`，`duration_s: 183.25`，`ruc` 指向生成的 `RUCPackage.zip` 且存在，退出码 0。结论：PASS
- 导出 `tests/fixtures/ProjectInformation-as6.xml` 与 `tests/fixtures/ProjectInformation-as4.xml` 成功。结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -v`
- 结果：28 个用例全部通过（`Ran 28 tests in 0.196s OK`）。

## 5. 偏差与发现

- AS6 实测 `ProjectInformation.xml` 中的 `<RuntimeType>` 为 `AR Simulation`（而非命令行参数中的 `ARSim`），已同步修正计划附录 D 说明。

## 6. 清理检查

- 本阶段未启动任何 ARsim、daemon 或 PVITransfer；外部进程未受影响。

## 7. 遗留问题

无。
