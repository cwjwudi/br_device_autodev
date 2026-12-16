# 阶段 14：文档 — 成果

- 日期：2026-12-16
- 状态：完成
- 提交说明：`refactor(lean): stage 14 docs`

## 1. 完成内容

1. **重写 `README.md`**：包含一句话定位、环境要求、快速开始、全局选项与子命令总表、`br-auto-dev.json` 配置、安全规则摘要、文本/JSON 输出格式与退出码、全部环境变量，以及末尾的“迁移说明”（旧命令对照表 + 仓库外手动清理项）。
2. **编写 `docs/architecture.md`**：说明设计目标与取舍、目录分层结构、离线/在线请求生命周期、daemon 进程模型与状态目录、新增命令指南及 `ext/` 扩展编写方法。
3. **重写 `.agents/skills/br-plc-toolchain/SKILL.md`**：控制在 31 行（远低于 80 行上限），聚焦 6 条高频决策规则与排错速查。
4. **编写 Skill 参考文档**：
   - `.agents/skills/br-plc-toolchain/references/cli-commands.md`：完整命令参考（含 CoTrace 扩展）；
   - `.agents/skills/br-plc-toolchain/references/safety.md`：完整安全规则参考。

## 2. 文件变更

| 文件 | 新增/修改/删除 | 行数 |
|---|---|---|
| `README.md` | 修改 | 167 |
| `docs/architecture.md` | 新增 | 106 |
| `.agents/skills/br-plc-toolchain/SKILL.md` | 修改 | 44 |
| `.agents/skills/br-plc-toolchain/references/cli-commands.md` | 新增 | 132 |
| `.agents/skills/br-plc-toolchain/references/safety.md` | 新增 | 50 |
| `docs/plans/stage-14-docs.md` | 新增 | 64 |
| `docs/plans/plan.md` | 修改（阶段 14 状态更新） | 1331 |

## 3. 验收记录

- **文档命令逐条实测（在 AS6 ARsim 上执行）**：
  - `.\plc-cli.cmd --version` → 输出 `1.0.0a1` 及 AS4/AS6 全部路径 — PASS
  - `.\plc-cli.cmd build -p _AS\as6 --sim --ruc` → `0 error(s), 0 warning(s), 4 security risk(s)`，触发 511 自动补救并生成 RUC — PASS
  - `.\plc-cli.cmd sim start -p _AS\as6` → 启动 `127.0.0.2`（PID `45188`） — PASS
  - `.\plc-cli.cmd sim status` → 显示 `alive: True`, `listening: True` — PASS
  - `.\plc-cli.cmd plc info -p _AS\as6` → `1A4000.00` / `6.7.8` / `RUN` / `ScaleTest` — PASS
  - `.\plc-cli.cmd var list -p _AS\as6` → 返回 `gScaleTest` — PASS
  - `.\plc-cli.cmd var read gScaleTest -p _AS\as6` → 文本格式输出全部 15 个叶子 — PASS
  - `.\plc-cli.cmd var write gScaleTest.Enable=true gScaleTest.Input=50 -p _AS\as6` → 预演 `executed: False` — PASS
  - `.\plc-cli.cmd var write gScaleTest.Enable=true gScaleTest.Input=50 --execute -p _AS\as6` → 写入并回读 `verified: True` — PASS
  - `.\plc-cli.cmd var read gScaleTest.CycleCount --watch --interval 100 --duration 3 -p _AS\as6` → 流式输出 30 条样本（`24..53`） — PASS
  - `.\plc-cli.cmd plc restart warm --execute -p _AS\as6` → `before: RUN`, `after: RUN`, `elapsed_s: 4.56` — PASS
  - `.\plc-cli.cmd logger read -p _AS\as6 --count 5` → 输出 5 条倒序日志 — PASS
  - `.\plc-cli.cmd transfer -p _AS\as6` → 预演 `executed: False` 并输出 CPU mismatch 提示 — PASS
  - `.\plc-cli.cmd daemon status` → 显示 `pvi6` daemon（PID `26336`） — PASS
  - `.\plc-cli.cmd cotrace status --help` / `run --help` / `parse --help` → 均正常输出帮助 — PASS
  - `.\plc-cli.cmd sim stop -p _AS\as6` 与 `.\plc-cli.cmd daemon stop` → 均正常停止 — PASS
- **旧词残留检查**（等效于 `rg -n "mcp|pvipy|runtime read|trace start|install-skill" README.md .agents docs/architecture.md`）：
  - 使用 PowerShell `Select-String` 检查，全部命中（6 处）仅出现在 `README.md` 末尾“迁移说明”小节（L146–L166），其余文件 0 命中 — PASS

## 4. 单元测试

- 命令：`.\.venv\Scripts\python.exe -m unittest discover -s tests`
- 结果：`Ran 50 tests in 8.039s` — `OK`

## 5. 偏差与发现

- 本机 shell PATH 未安装 `rg` 可执行文件，使用 PowerShell 内置 `Select-String` 完成等效正则检查。

## 6. 清理检查

- 本阶段启动的 AS6 ARsim（PID `45188`）与 `daemon-pvi6`（PID `26336`）均已停止。
- 外部 `ar000loader` 与 `PviMan` / `Pvi6Man` 均未受影响。

## 7. 遗留问题

无。
