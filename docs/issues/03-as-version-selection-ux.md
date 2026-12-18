# 3. Issue: AS 版本选择的提示、输入校验与结果输出不完善

- **状态**：Open
- **记录日期**：2026-12-18
- **来源**：AS4.10 支持测试 2.2 / 4.4 / 4.5 / 4.6（`docs/as410_test/as410-test-results.md`，问题 P2、P4、P5、P6）
- **影响范围**：`plc-cli build` 的 AS 版本选择（`--as-version`、`br-auto-dev.json` 的 `as_version`、`.apj` 版本）

以下四点都在 `resolve_build_exe` / `run_build` 一带，建议一起修。

## 1. hint 固定建议最高已装版本（P4，优先级最高）

- **位置**：`src/br_plc_toolchain/toolchain.py` 第 446–452 行（`resolve_build_exe`）
- **现象**：请求的版本未安装时，hint 为 `... or pass --as-version 4.12 to override.`，即使工程 `.apj` 是 4.10 且 4.10 已安装。
- **风险**：用 4.12 构建 4.10 工程会尝试升级工程（测试中在副本上得到错误 9225）。hint 等于引导用户走一条会改动/打不开工程的路。
- **根因**：hint 取 `installed[-1]`。
- **建议**：hint 优先建议工程 `.apj` 版本（已安装时）；否则列出已装版本，并提示跨次版本构建可能升级工程。需要把 `.apj` 版本传入 `resolve_build_exe`，或在 `run_build` 中捕获后改写 hint。

## 2. 只给主版本时 hint 措辞错误（P2）

- **位置**：同上，第 449 行
- **现象**：`--as-version 4`（或 `AS4`）→ `TOOLCHAIN_NOT_FOUND`，hint 为 `Install AS 4 or pass --as-version 4.12 ...`。"Install AS 4" 无意义，AS4 已安装。
- **根因**：`normalize_as_version("4")` 返回 `4`，hint 直接拼接。
- **建议**：AS4 请求不含次版本时直接报 `USAGE`："AS4 需要指定次版本，如 4.10 / 4.12"。

## 3. 非字符串 `as_version` 被静默忽略（P6）

- **位置**：`src/br_plc_toolchain/build.py` 第 231–232 行（`run_build`）
- **现象**：`br-auto-dev.json` 中写 `"as_version": 410`（整数）时不报错，静默回落到 `.apj` 版本。
- **根因**：只接受 `str` 类型。
- **建议**：非字符串时报 `USAGE`（指明期望 `"4.10"` 这样的字符串），或转成字符串后交给 `normalize_as_version`，归一化失败再报错。

## 4. 构建结果不含实际使用的 `BR.AS.Build.exe`（P5）

- **位置**：`src/br_plc_toolchain/build.py` 第 266 行起（`run_build` 的 `result`）
- **现象**：多版本并存时，无法从构建结果 JSON 判断用的是哪个 AS 版本，测试中只能靠进程监控核对。
- **建议**：在结果中增加 `build_exe`（路径）与 `as_version`（解析后的目标版本）。

## 测试补充

- `resolve_build_exe` 未命中时，hint 建议 `.apj` 版本而非最高版本。
- `--as-version 4` → `USAGE`。
- `as_version` 为整数时的行为（报错或归一化）。
- `run_build` 结果包含 `build_exe` 与 `as_version`。
