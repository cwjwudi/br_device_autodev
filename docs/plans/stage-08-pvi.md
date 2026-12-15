# 阶段 08：PVI 层（进程内） — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 08 pvi`

## 1. 完成内容

1. **8.1 实测探测**（临时脚本 `var/pvi_probe.py`、`var/pvi_probe2.py`，已 git 忽略）：
   - 验证 `PviXInitialize` + 全局事件后必达 `PVI_CONNECT (240)` 与 `PVI_ARRANGE (242)`；
   - 验证 Line/Device/CPU 连接均触发 `nType=3, ErrCode=0`；
   - 验证 `CPU_INFO` 返回 `CT=1A4000.00`、`VERSION` 返回 `6.7.8`、`STATUS` 返回 `ST=WarmStart`、`LIST_TASK` 返回 `ScaleTest`、`LIST_PVAR` 返回 `gScaleTest SC=g ...`；
   - 验证 `TYPE (13)` 会省略成员名，必须组合 `TYPE_EXTERN (14)` + `TYPE_INTERN (19)`；创建后即可直接同步读 `DATA`；
   - 验证 `RF=100, EV=ed` 在初始推送后**仅在值变化时按刷新周期推送**（2 s 内 `CycleCount` 14 次，静态 `InMax` 1 次）；
   - 验证 `WarmStart` 后约 1.1 s 收到 `ErrCode=11022`、约 4.1 s 收到 `ErrCode=0` 恢复；
   - 已将全部实测结论更新回 `docs/plans/plan.md` 附录 A。
2. **8.2 `pvi/dll.py` 与 `pvi/types.py`**：实现 ctypes 原型、常量、错误码映射、类型串解析、全类型编解码、结构体/结构体数组叶子展开（上限 256），新增 `tests/test_types.py`。
3. **8.3 `pvi/host.py` 与 CLI 接入**：实现单线程 `PviHost`（Win32 auto-reset event 唤醒、命令队列 + Future、事件泵、CPU/Task/Var 缓存、自动重连、`info/list/read/write/restart/watch/invalidate`）；接入 `cli.py`（`BR_PLC_NO_DAEMON=1` 模式）；新增 `tests/e2e_local.py`。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `src/br_plc_toolchain/pvi/__init__.py` | 新增 | 1 |
| `src/br_plc_toolchain/pvi/dll.py` | 新增 | 127 |
| `src/br_plc_toolchain/pvi/types.py` | 新增 | 228（略超 200 预算：含全 VT 校验与数组/字符串边界检查） |
| `src/br_plc_toolchain/pvi/host.py` | 新增 | 448 |
| `src/br_plc_toolchain/cli.py` | 修改（接入 `plc`、`var` 在线命令） | 469 |
| `tests/test_types.py` | 新增 | 115 |
| `tests/e2e_local.py` | 新增 | 126 |
| `docs/plans/plan.md` | 修改（阶段 8 状态改为完成、更新附录 A 全部实测项） | 1331 |
| `docs/plans/stage-08-pvi.md` | 新增 | — |

## 3. 验收记录

在 `$env:BR_PLC_NO_DAEMON="1"` 下执行 `python tests/e2e_local.py as6`（覆盖阶段 8 验收第 1–11 项）：
- `[as6] plc info OK: 1A4000.00 6.7.8 RUN`（`ScaleTest` 在 `tasks` 中）
- `[as6] var list OK: ['gScaleTest']`
- `[as6] var read gScaleTest OK: 15 leaves, CycleCount= 16`（`InMax=100.0`）
- `[as6] var write dry-run OK`（`executed=false`，PLC 值未变）
- `[as6] var write Input=50 -> Output=5.0 OK`（`verified=true`，`Active=true`）
- `[as6] var write Input=150 -> Output=10.0, Clamped=True OK`
- `[as6] watch OK: 29 samples (83..110)`（单调递增，末行为结束信封）
- `[as6] error cases OK`（`gScaleTest=1` 返回 `STRUCT_WRITE_UNSUPPORTED` 退出码 2；`NoSuchVar` 返回退出码 1 且在 `errors` 中）
- `[as6] warm restart OK (CycleCount 134 -> 0)`
- `[as6] stopping ARsim...` → `[as6] ALL PASSED in 36.7s`
- 结论：PASS

## 4. 单元测试

- 命令：`$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m unittest discover -s tests -q`
- 结果：40 个用例全部通过（`Ran 40 tests in 5.737s OK`）。

## 5. 偏差与发现

- 附录 A 所有 7 处【待探测】项均已通过实测确认并写入附录 A。
- ARsim 刚打开 11169 端口时约需 2–3 秒完成启动初始化，之后循环任务 `ScaleTest` 才开始递增 `CycleCount`；`e2e_local.py` 已在启动后短暂轮询等待 `CycleCount > 0`。

## 6. 清理检查

- `e2e_local.py` 结束时已自动执行 `plc-cli sim stop -p _AS\as6` 停掉本阶段 ARsim；未启动 daemon；阶段 0 记录的外部进程未受影响。

## 7. 遗留问题

无。
