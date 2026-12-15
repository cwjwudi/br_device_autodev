# 阶段 00：基线与准备 — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 00 baseline`

## 1. 完成内容

1. **检查仓库初始状态**：执行 `git status --short`，确认仅包含 `.gitignore` 修改（新增 `_AS/` 和 `reference/`）、已暂存的 `docs/ -> docs/archive/` 重命名、未跟踪归档文件（`docs/archive/arsim-download-reliability-change-plan.md`、`docs/archive/arsim-download-return-investigation-20261118.md`）、`docs/plans/`、`.mcode/` 和 `bug_report/`，无其他意外变更。上一提交为 `1087f731a06341d66458954a1e1aafed9431794f`。
2. **删除 `bug_report/`**：按计划执行 `Remove-Item -Recurse -Force bug_report`，验证 `Test-Path bug_report` 返回 `False`；未触碰 `.mcode/`。
3. **停止旧 daemon**：执行 `.\plc-cli.cmd daemon stop --json`，返回 `{"ok": true, "stopped": false, "already_stopped": true, "command": "daemon stop", "exit_code": 0}`，确认旧 daemon 未在运行。
4. **记录本机环境与基线进程**：
   - **Python 版本**：`Python 3.12.10`（64-bit AMD64，`.\.venv\Scripts\python.exe`）
   - **4.10 工具链路径检查（`Test-Path`）**：

| 项目 | 路径 | 存在 |
|---|---|---|
| AS6 构建程序 | `C:\Program Files (x86)\BRAutomation\AS6\bin-en\BR.AS.Build.exe` | True |
| AS4 构建程序 | `C:\Program Files\BRAutomation4\AS412\bin-en\BR.AS.Build.exe` | True |
| PVI6 Bin | `C:\Program Files (x86)\BRAutomation\PVI6\Bin` | True |
| PVI6 DLL | `C:\Program Files (x86)\BRAutomation\PVI6\Bin\Pvi6Com64.dll` | True |
| PVI4 Bin | `C:\Program Files\BRAutomation4\PVI\V4.12\Bin` | True |
| PVI4 DLL | `C:\Program Files\BRAutomation4\PVI\V4.12\Bin\PviCom64.dll` | True |
| PVITransfer（PVI6） | `C:\Program Files (x86)\BRAutomation\PVI6\PVI\Tools\PVITransfer\PVITransfer.exe` | True |
| PVITransfer（PVI4） | `C:\Program Files\BRAutomation4\PVI\V4.12\PVI\Tools\PVITransfer\PVITransfer.exe` | True |
| Python | `.venv\Scripts\python.exe` | True |

   - **本机已有进程（后续阶段严禁触碰）**：

| Name | PID | Path |
|---|---|---|
| `ar000loader` | 6072 | `C:\Users\CNWECUI2\codex_ws\data_collector_runtime\_AS\Temp\Simulation\cp1586\5APC3100_KBU2_000\ar000loader.exe` |
| `ar000loader` | 19008 | `C:\Users\CNWECUI2\codex_ws\p000_wt_mappview_pwd\base_prj\Temp\Simulation\Config1\PC\ar000loader.exe` |
| `ar000loader` | 33528 | `C:\Users\CNWECUI2\codex_ws\data_collector_runtime_as\Temp\Simulation\cp1586\5APC3100_KBU2_000\ar000loader.exe` |
| `ar000loader` | 50064 | `C:\Users\CNWECUI2\codex_ws\p007_beizisuo_tension\base_prj\Temp\Simulation\Config1\PC\ar000loader.exe` |
| `Pvi6Man` | 37572 | `C:\Program Files (x86)\BRAutomation\PVI6\Bin\Pvi6Man.exe` |
| `PviMan` | 45624 | `C:\Program Files\BRAutomation4\PVI\V4.12\Bin\PviMan.exe` |

5. **提交基线与打 tag**：更新 `docs/plans/plan.md` 阶段 0 状态为"完成"，仅暂存 `.gitignore` 与 `docs/`（保留 `.mcode/` 未跟踪），以 `refactor(lean): stage 00 baseline` 提交，并在该提交上创建 tag `pre-lean`。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `.gitignore` | 修改（新增 `_AS/`、`reference/`） | 54 |
| `docs/archive/**` | 归档重命名（26 个文件）+ 新增（2 个原未跟踪文件） | — |
| `docs/plans/plan.md` | 新增（含阶段 0 状态更新） | 1331 |
| `docs/plans/stage-00-baseline.md` | 新增 | — |
| `bug_report/` | 删除（原未跟踪目录） | — |

## 3. 验收记录

- `Test-Path bug_report`
  - 输出：`False`
  - 结论：PASS
- `Get-ChildItem docs -Name`
  - 输出：`archive`、`plans`（仅此两个目录）
  - 结论：PASS
- 提交后验收（随 `git commit` 与 `git tag pre-lean` 执行并确认）：
  - `git tag --list pre-lean` 输出 `pre-lean`
  - `git show pre-lean --stat` 包含 `docs/plans/plan.md` 和 `docs/archive/` 下文件
  - `git status --short` 仅剩 `?? .mcode/`

## 4. 单元测试

阶段 0 不要求运行单元测试（计划第 0.1 节规定从阶段 2 起运行 `python -m unittest discover -s tests`）。

## 5. 偏差与发现

- 提交命令使用 `git add .gitignore docs` 而非 `git add -A`，以避免把工作区未忽略的 `.mcode/` 误提交进仓库，确保满足阶段 0 验收项"`git status --short` 只剩 `?? .mcode/`"。
- 本机实际存在 4 个外部 `ar000loader` 实例（PID 6072、19008、33528、50064）以及 `Pvi6Man`（37572）、`PviMan`（45624），已全部记录，后续阶段严格遵守安全红线不予干扰。

## 6. 清理检查

- 本阶段未启动任何 ARsim 或 daemon。
- 旧版 daemon 通过 `.\plc-cli.cmd daemon stop --json` 确认为已停止状态（`already_stopped: true`）。
- 4 个外部 `ar000loader` 与 `Pvi6Man`、`PviMan` 均未受影响。

## 7. 遗留问题

无。
