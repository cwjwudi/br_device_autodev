# plc-cli 安全规则参考

所有策略校验在 `src/br_plc_toolchain/policy.py` 中以纯函数实现，在任何网络或目标操作前执行；被拒绝时返回错误码 `POLICY_DENIED` 与退出码 `3`。

## 1. 目标角色与权限矩阵

角色仅允许 `arsim`、`test`、`production` 三种；配置中出现其他值一律按 `unknown` 处理。使用 `--ip` 构造的临时目标：回环地址（`127.0.0.0/8`）判为 `arsim`，其余地址判为 `unknown`。

| 操作 | `arsim` | `test` | `production` | `unknown` |
|---|---|---|---|---|
| 只读：`plc info`、`var list`、`var read`、`logger read` | 允许 | 允许 | 允许 | 允许 |
| 写变量：`var write`、`cotrace run` | 允许 | 需 `allow_write: true` | 拒绝 | 拒绝 |
| 重启：`plc restart` | 允许 | 需 `allow_write: true` | 拒绝 | 拒绝 |
| 下载：`transfer` | 仅接受仿真包 | 需 `allow_download: true` 且仅接受实机包 | 拒绝 | 拒绝 |
| 仿真控制：`sim start` / `sim stop` | 允许 | 拒绝 | 拒绝 | 拒绝 |

## 2. 变量写入附加规则

对每个待写变量依次检查，全部通过才允许进入执行：

1. **内置禁写名单（不可配置、不可被白名单覆盖）**：对小写全名（`task:var.member` 或 `var.member`）做 fnmatch 匹配，命中以下任一模式即拒绝：
   - `*safety*`
   - `*safeio*`
   - `*physicalio*`
   - `*iomap*`
   - `iomodule:*`
2. **黑名单**：合并 `br-auto-dev.json` 顶层与目标级 `write_blacklist`，命中即拒绝。
3. **白名单**：合并后的 `write_whitelist` 非空时，仅允许命中的变量。
4. **匹配方式**：不区分大小写的 fnmatch；此外，规则条目本身作为变量前缀且其后紧跟 `.` 或 `[` 时也视为命中（例如黑名单含 `gMotor` 时，`gMotor.Speed` 与 `gMotor[0]` 均会被拦截）。

## 3. 下载兼容性检查

`transfer` 对比 RUC 包内 `ProjectInformation.xml` 与 PIL 探测结果：

- **仿真包判定**：`CPUType == "AR000"` 或 `RuntimeType` 包含 `sim`（不区分大小写）。
- **包与角色匹配**：仿真包下载到非 `arsim` 目标，或实机包下载到 `arsim` 目标，一律拒绝。
- **CPU 型号比对**：比较包的 `OrderNumber` / `CompatibleCpuCode` 与探测到的 `CPUType`。
- **AR 版本比对**：比较包的 `ARVersion` 与探测到的 `SSWVersion`。
- **不一致处理**：`arsim` 目标给出警告，`test` 目标直接拒绝。

## 4. 仿真启动与停止检查

- `sim start`：目标 IP 必须在 `127.0.0.0/8` 内；AS4 工程额外要求 `Hardware.hw` 中的仿真 IP（默认 `127.0.0.1`）等于目标 IP，且 RUC 包比 `Hardware.hw` 新。仿真 IP 一般取 CPU 的 `SimulationIPAddress`；`PC_any`（AR Simulation）没有该参数，ARsim 实际绑定的是 `IF3` 接口的 `InternetAddress`，以它为准。
- `sim start` 端口冲突：若 `<ip>:11169` 已被占用，仅当占用者是 `plc-cli` 自己记录且通过 PID/路径校验的实例时才会重启替换，否则报 `SIM_IP_OCCUPIED`（退出码 `4`）。
- `sim stop`：只停止记录在案且通过 PID 与可执行文件路径校验的实例。

## 5. Logger 读取检查

- `logger read`：模块名包含 `safe`（不区分大小写）一律拒绝。

## 6. `--execute` 统一预演语义

`var write`、`plc restart`、`transfer`、`cotrace run` 不加 `--execute` 时仅做预检并输出 `executed: false`；检查通过退出码为 `0`，策略拒绝退出码为 `3`。只有显式传入 `--execute` 才会真正修改控制器状态。
