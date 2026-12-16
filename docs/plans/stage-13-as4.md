# 阶段 13：AS4 全流程 — 成果

- 日期：2026-12-16
- 状态：完成
- 提交说明：`refactor(lean): stage 13 as4`

## 1. 完成内容

1. **修改 `_AS/as4` 仿真 IP**：在 `_AS/as4/Physical/cp1586/Hardware.hw` 的 `5APC3100_KBU2_000` 模块中，`<Parameter ID="Simulation" Value="1" />` 旁新增 `<Parameter ID="SimulationIPAddress" Value="127.0.0.3" />`（`_AS/` 已被 `.gitignore` 忽略）。
2. **AS4 构建与仿真启动**：
   - `.\plc-cli.cmd build -p _AS\as4 --sim --ruc --json` 增量构建成功（0 error，2 warning，耗时 `38.14s`），生成 RUC 包；
   - `.\plc-cli.cmd sim start -p _AS\as4 --json` 成功启动 AS4 ARsim 并监听 `127.0.0.3:11169`；
   - `.\plc-cli.cmd plc info -p _AS\as4 --json` 通过 `pvi: 4` 返回 `5APC3100.KBU2-000` / `J4.93` / `RUN` 及 13 个任务。
3. **变量列举与结构体展开**：
   - `var list -p _AS\as4` 返回 19 个全局变量（含 `gSmaPart11Ctrl`、`guiDBHeartBeat` 等）；
   - `var read gSmaPart11Ctrl -p _AS\as4` 成功展开含 `History[0..19]` 结构体数组在内的全部 139 个叶子成员（`Enable=true`、`AutoAck=true`、`ExtErrorId=0`）。
4. **周期变化变量 watch**：
   - 通过 `var list LoadCtrl` / `DataGen` / `TimeSt` 与 3 秒订阅探测，选定 `LoadCtrl:uiTick`（每 10 ms 递增、0..99 循环，3 s 内收到 21–25 个样本）作为 AS4 watch 验证变量。
5. **变量写入与回读**：
   - 对 `gSmaPart11Ctrl.ExtErrorId` 执行预演（`executed: false`）、`--execute` 写入 `42`（`readback: 42`, `verified: true`）并写回 `0`（`verified: true`）。
6. **Logger 与 Transfer**：
   - `logger read -p _AS\as4` 成功读取 `$arlogsys`（4 条）与 `$arlogusr`（1 条），共 5 条；
   - `transfer -p _AS\as4` 预演通过，`transfer --execute -p _AS\as4` 真实下载成功，下载后 `var read gSmaPart11Ctrl.ExtErrorId` 自动重连读取成功。
7. **pvi4 + pvi6 双 daemon 共存**：
   - 同时启动 AS4（`127.0.0.3`）与 AS6（`127.0.0.2`）ARsim，分别读取 `gSmaPart11Ctrl.Enable` 与 `gScaleTest.CycleCount` 均成功；
   - `daemon status` 同时列出 `family: 4`（连接 `127.0.0.3:11169`）与 `family: 6`（连接 `127.0.0.2:11169`）两个 daemon。
8. **端到端脚本扩展**：在 `tests/e2e_local.py` 中新增 `run_as4()` 套件并支持 `as4` 命令行参数。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `tests/e2e_local.py` | 修改（新增 `run_as4()`） | 199 |
| `docs/plans/stage-13-as4.md` | 新增（更新为完成态） | 72 |
| `docs/plans/plan.md` | 修改（阶段 13 状态更新、补充附录 I.2） | 1331 |

## 3. 验收记录

- **双 daemon 共存验证**（同时启动 AS4 + AS6 ARsim，分别读变量后查 `daemon status`）
  - 输出摘录：`{"daemons": [{"family": 4, "pid": 9088, ..., "connected_targets": ["127.0.0.3:11169"]}, {"family": 6, "pid": 42132, ..., "connected_targets": ["127.0.0.2:11169"]}]}`
  - 结论：PASS
- **`.\.venv\Scripts\python.exe tests\e2e_local.py as4`**
  - 输出摘录：
    ```text
    [as4] plc info OK: 5APC3100.KBU2-000 J4.93 RUN
    [as4] var list OK: 19 globals
    [as4] var read gSmaPart11Ctrl OK: 139 leaves
    [as4] watch LoadCtrl:uiTick OK: 25 samples (10 distinct)
    [as4] var write gSmaPart11Ctrl.ExtErrorId OK
    [as4] logger read OK: 5 entries
    [as4] transfer + reconnect read OK
    [as4] ALL PASSED in 109.5s
    ```
  - 结论：PASS
- **`.\.venv\Scripts\python.exe tests\e2e_local.py as6`**
  - 输出摘录：`[as6] ALL PASSED in 34.8s`
  - 结论：PASS

## 4. 单元测试

- 命令：`.\.venv\Scripts\python.exe -m unittest discover -s tests`
- 结果：`Ran 50 tests in 8.836s` — `OK`

## 5. 偏差与发现

- 前一次执行阻塞原因为本机 PVI 4.12 试用版超过 2 小时自动锁定导致 `PviMan.exe` 对新客户端无响应（错误码 `12059`）；用户手动重启 `PviMan.exe` 后，PVI4 全链路恢复正常。
- AS4 工程 `_AS/as4` 实测 `gSmaPart11Ctrl` 展开为 139 个叶子成员（`Enable=true`、`AutoAck=true`、`ExtErrorId=0`），`LoadCtrl:uiTick` 以 10 ms 周期在 `0..99` 循环递增，适合用于 watch 验收；已同步补充到 `docs/plans/plan.md` 附录 I.2。

## 6. 清理检查

- `.\plc-cli.cmd sim status --json` 返回 `{"instances": [], "cleaned": 0}`。
- `.\plc-cli.cmd daemon status --json` 返回 `{"daemons": []}`（`pvi4` 与 `pvi6` 均已通过 `daemon stop` 停止）。
- 阶段 0 记录的 4 个外部 `ar000loader`（PID `6072`、`19008`、`33528`、`50064`）与本机 `PviMan` / `Pvi6Man` 均未受影响。

## 7. 遗留问题

无。
