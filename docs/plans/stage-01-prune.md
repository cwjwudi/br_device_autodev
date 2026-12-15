# 阶段 01：清理 — 成果

- 日期：2026-12-15
- 状态：完成
- 提交说明：`refactor(lean): stage 01 prune`

## 1. 完成内容

1. **删除旧实现与旧参考文档**：
   - 执行 `git rm -r -q tools scripts config src tests requirements.txt`；
   - 执行 `git rm -q .agents/skills/br-plc-toolchain/references/pvi-sdk-recipes.md .agents/skills/br-plc-toolchain/references/cli-commands.md .agents/skills/br-plc-toolchain/references/safety-and-policy.md`。
2. **迁移 CoTrace 资产**：创建 `src/br_plc_toolchain/ext`，执行 `git mv docs/archive/examples/cotrace_agent src/br_plc_toolchain/ext/cotrace_agent`，将 `CoTraceAgent.st`、`CoTraceAgent.typ`、`CoTraceAgent.var` 迁移至扩展目录旁。
3. **更新 `pyproject.toml`**：版本号改为 `1.0.0a1`，`dependencies = []`，保留 `[project.scripts] plc-cli = "br_plc_toolchain.cli:main"`，删除 `[tool.pytest.ini_options]`。
4. **更新 `.gitignore`**：删除已不存在的条目（`tools/.generated/`、`tools/*.log`、`PrintDemo/Binaries/**/pvi_download_*.log`、`config/local/*`、`!config/local/.gitkeep`、`.br-auto-dev/`），保留 `var/`、`Temp/`、Python 相关条目、`_AS/`、`reference/`。
5. **替换占位文档**：将 `README.md` 和 `.agents/skills/br-plc-toolchain/SKILL.md` 替换为"重构进行中，见 docs/plans/plan.md"占位文本。
6. **`plc-cli.cmd`**：保持原样，留待阶段 2 重写。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `tools/**`、`scripts/**`、`config/**`、`src/**`、`tests/**`、`requirements.txt` | 删除（旧实现） | — |
| `.agents/skills/br-plc-toolchain/references/*`（3 个文件） | 删除 | — |
| `docs/archive/examples/cotrace_agent/*` -> `src/br_plc_toolchain/ext/cotrace_agent/*` | 重命名迁移（3 个文件） | — |
| `pyproject.toml` | 修改 | 16 |
| `.gitignore` | 修改 | 48 |
| `README.md` | 修改（占位） | 3 |
| `.agents/skills/br-plc-toolchain/SKILL.md` | 修改（占位） | 6 |
| `docs/plans/plan.md` | 修改（阶段 1 状态改为完成） | 1331 |
| `docs/plans/stage-01-prune.md` | 新增 | — |

## 3. 验收记录

- `git ls-files | Where-Object { $_ -notlike 'docs/archive/*' }`
  - 输出（成果文件纳入跟踪前为附录 I.1 全部 10 个文件，纳入 `docs/plans/stage-01-prune.md` 后共 11 个文件）：
    - `.agents/skills/br-plc-toolchain/SKILL.md`
    - `.gitignore`
    - `README.md`
    - `docs/plans/plan.md`
    - `docs/plans/stage-00-baseline.md`
    - `docs/plans/stage-01-prune.md`
    - `plc-cli.cmd`
    - `pyproject.toml`
    - `src/br_plc_toolchain/ext/cotrace_agent/CoTraceAgent.st`
    - `src/br_plc_toolchain/ext/cotrace_agent/CoTraceAgent.typ`
    - `src/br_plc_toolchain/ext/cotrace_agent/CoTraceAgent.var`
  - 结论：PASS（与附录 I.1 完全一致）
- 旧依赖关键字搜索（原计划命令为 `rg -l "pvipy|import pvi|from pvi|mcp|asyncua|opcua" --glob "!docs/archive/**" --glob "!docs/plans/**"`，因本机 PATH 无 `rg`，改用等价命令验证）：
  - `git grep -l -E "pvipy|import pvi|from pvi|mcp|asyncua|opcua" -- . ":!docs/archive" ":!docs/plans"`：退出码 1，无输出。
  - PowerShell `Select-String` 遍历所有非 `docs/archive/*`、非 `docs/plans/*` 跟踪文件：无输出。
  - 结论：PASS

## 4. 单元测试

阶段 1 不要求运行单元测试（计划第 0.1 节规定从阶段 2 起运行 `python -m unittest discover -s tests`；本阶段已删除旧 `tests/`）。

## 5. 偏差与发现

- 本机 PowerShell PATH 中未安装 `rg`（ripgrep），验收时改用等价的 `git grep -l -E` 和 `Select-String` 完成全文检索，均为空结果。
- 与阶段 0 相同，提交时使用 `git add -u` 加 `git add docs/plans/stage-01-prune.md`（而非 `git add -A`），避免把未忽略的 `.mcode/` 提交进仓库。

## 6. 清理检查

- 本阶段未启动任何 ARsim、daemon 或 PVITransfer。
- 检查阶段 0 记录的本机已有进程：4 个外部 `ar000loader`（PID 6072、19008、33528、50064）和 `PviMan`（PID 45624）均仍在运行；`Pvi6Man` 仍在运行（当前 PID 52148，本阶段未做任何进程操作）。

## 7. 遗留问题

无。
