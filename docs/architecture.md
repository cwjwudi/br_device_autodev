# plc-cli 架构设计

本文说明 `plc-cli` 的分层结构、请求路径、进程模型、关键设计取舍，以及如何新增命令和扩展。

## 1. 设计目标与取舍

- **零第三方依赖**：仅使用 Python 3.11+ 标准库，直接通过 `ctypes` 调用本机 `PviCom64.dll` / `Pvi6Com64.dll`，通过子进程调用 B&R 自带的 `BR.AS.Build.exe`、`PVITransfer.exe`、`ar000loader.exe`。
- **单入口、声明式命令表**：`plc-cli.cmd` 统一拉起 `python -m br_plc_toolchain`，所有命令共享全局选项、安全检查、JSON/文本信封和退出码映射。
- **daemon 只负责昂贵的 PVI 长连接**：离线命令（`build`、`sim`、`transfer`、`logger`、`cotrace parse`）直接在 CLI 进程内执行，避免把耗时或阻塞型工具塞进常驻进程。
- **按 PVI 家族隔离 daemon**：Windows 进程不能混用 PVI4 与 PVI6 DLL，因此最多运行两个独立 daemon（`pvi4` 与 `pvi6`），互不干扰且支持共存。
- **克制抽象**：只做实际需要的层次；扩展机制仅保留 `ext/` 目录自动发现，不引入额外插件框架。

## 2. 分层结构

```text
src/br_plc_toolchain/
  __main__.py          入口：普通 CLI 或内部子命令 __daemon__
  cli.py               命令表、参数解析、安全调用、文本/JSON 渲染
  errors.py            PlcError、错误码与退出码表
  project.py           .apj 探测、配置/目标解析、br-auto-dev.json 兼容
  toolchain.py         AS4/AS6 与 PVI4/PVI6 安装路径自动发现
  policy.py            纯函数安全策略（角色、禁写名单、下载兼容、仿真/日志检查）
  build.py             BR.AS.Build.exe 封装、全局构建锁、AS6 511 补救
  pvitransfer.py       PIL 生成与执行、完成判定与进程树清理、目标探测
  transfer.py          RUC ProjectInformation.xml 解析、下载检查与执行
  sim.py               ARsim 安装、分离启动、就绪检测、归属校验与停止
  logger.py            Logger PIL 导出与 .csvx 解析
  daemon.py            AF_PIPE 命名管道服务端/客户端、指纹热重启、空闲退出
  pvi/
    dll.py             ctypes 绑定与 PVI 常量、错误码映射
    types.py           TYPE_EXTERN/TYPE_INTERN 解析、值编解码、结构体叶子展开
    host.py            单线程 PVI 事件泵、对象生命周期、批量读、写入、重启、事件变量订阅
  ext/
    __init__.py        pkgutil 自动加载扩展模块
    cotrace.py         CoTrace 录制与 CSV 解析扩展
    cotrace_agent/     PLC 侧 CoTraceAgent 模板资产
```

## 3. 请求生命周期

### 离线命令（如 `plc-cli build` / `sim` / `transfer` / `logger`）

```text
plc-cli.cmd
  └─▶ cli.main()
        ├─ 解析全局与子命令参数
        ├─ project.py 解析工程 / 配置 / 目标
        ├─ policy.py 执行纯函数安全校验
        ├─ 直接调用业务模块（build / sim / transfer / logger）
        │    └─ 子进程执行 BR.AS.Build.exe / PVITransfer.exe / ar000loader.exe
        └─ 渲染文本或 JSON 信封，按 errors.EXIT_CODES 返回退出码
```

### 在线命令（如 `plc-cli var read gScaleTest`）

```text
plc-cli.cmd
  └─▶ cli.main()
        ├─ 解析参数、目标、PVI 家族（4 或 6）与安全策略
        ├─ daemon.request()（若 `.data/toolchain.json` 中 `daemon.no_daemon` 为 `true` 则在进程内临时起 PviHost）
        │    ├─ 检查 %LOCALAPPDATA%\br-plc\daemon-pvi<N>.json 与代码指纹
        │    ├─ 不存在或指纹变更时加锁拉起独立 daemon 进程
        │    └─ 通过 AF_PIPE 发送 UTF-8 JSON 请求（authkey 鉴权，禁用 pickle）
        ├─ daemon 主线程接受连接 → 连接线程将请求入队并唤醒 PVI 线程
        ├─ PviHost 单线程执行 PviX* 调用并泵事件（CreateEventW + PviXGetNextResponse）
        └─ 结果经命名管道返回 CLI → 渲染输出（watch 流式推送样本后返回结束信封）
```

### 启动开销约束

单次在线命令的耗时主要是进程启动，不是 PVI 读取，改动启动路径时需保持以下约定：

- **参数经环境变量传递**：`plc-cli.cmd` 用 `BR_PLC_ARGV` 把原始参数交给 `__main__.py`，不放在 Python 命令行上。实测 `cmd.exe` 以约 300 字符以上的命令行启动 Python 时，每次多花约 0.5 s（原因未证实）。`__main__.py` 按 C 运行库规则拆分，并立即从环境中删除该变量；直接运行 `python -m br_plc_toolchain` 仍使用 `sys.argv`。
- **优先用 `cmd` 内置功能查找 Python**：`where` 每次约 100 ms，只作为后备。
- **扩展模块按需导入**：`ext/` 下的模块每次启动都会加载，较重的标准库（如 `ftplib`、`statistics`）应在使用处导入。
- **`.cmd` 文件必须为 CRLF**（由 `.gitattributes` 固定）：LF 换行时 `cmd.exe` 可能找不到标签。`cmd.exe` 按字节位置边读边执行，因此不要在有 `plc-cli` 命令运行时修改 `plc-cli.cmd`。

## 4. 进程模型与状态目录

- **PVI 线程独占模型**：每个 daemon 内部有且仅有一个 PVI 线程，负责 `PviXInitialize`、对象缓存（Line → Device → CPU → Task → Var）、批量异步读、同步写和事件变量订阅（`AT=re` + `RF` + `EV=ed`）分发。多个并发客户端连接（包括并发 `watch` 与 `write`）通过队列串行进入 PVI 线程，避免多线程竞争 PVI 句柄。
- **批量异步读**：`var read`、变量类型查询与 watch 初始值统一走 `PviHost._read_batch()`：先发出全部 `PviXReadRequest`，再在同一事件泵里收取响应。读响应与数据事件的 `nType` 同为 11，只能靠 `lParam` 中的请求编号区分；单项失败或超时只影响该变量，迟到的响应直接丢弃。
- **watch 事件订阅**：变化检测由 PLC 在空闲时间完成，`--interval` 即 `RF`，是 PLC 侧的检查周期。ARsim（AR B4.91）实测下限约 11 ms；PLC 空闲时间不足时会变慢，每个事件变量在 PLC 上约占 400 字节加变量名与数据长度。订阅失败会直接报错结束，不回退到轮询。样本按“已到达的一起发”合并成一条管道消息。
- **自动恢复与清理**：
  - 代码指纹（基于 `__version__` 及 `src/br_plc_toolchain/**/*.py` 的路径、大小、mtime）变化时，客户端自动关闭旧 daemon 并拉起新实例。
  - 单个 PVI 调用超过 60 s 时，daemon 返回 `PVI_TIMEOUT` 并自我标记退出，下次请求自动拉起。
  - 无活动连接且空闲超过 `.data/toolchain.json` 中的 `daemon.idle_timeout`（默认 900 s）时，daemon 解除链接、反初始化并退出。
  - 全部运行时状态（daemon 状态/日志、构建锁、ARsim 实例登记、PIL 临时目录、Logger 导出）统一存放在 `%LOCALAPPDATA%\br-plc\`，不污染工作仓库。

## 5. 如何新增一条命令

1. 在对应的业务模块（或在 `src/br_plc_toolchain/` 下新建模块）实现核心逻辑；若涉及写操作或目标状态变更，必须在 `policy.py` 中通过检查，并在 handler 中支持 `--execute` 预演语义。
2. 如引入新错误码，在 `errors.py` 的 `EXIT_CODES` 中登记退出码映射。
3. 在 `cli.py` 的 `_build_parser()` 中注册子解析器（务必挂载 `parents=[common]` 以继承全局选项），绑定 `_cmd`、`_timeout` 与 `_handler`。
4. 如需专门的文本输出格式，在 `cli.py` 的文本渲染分支中添加对应规则；JSON 模式直接复用返回字典。
5. 在 `tests/` 下补充不依赖 AS/PVI 的单元测试，并在 `README.md` 与 `references/cli-commands.md` 中更新说明。

## 6. 如何编写扩展

`ext/__init__.py` 在构建 CLI 解析器时通过 `pkgutil.iter_modules` 自动扫描 `src/br_plc_toolchain/ext/` 下的所有模块。编写一个新扩展只需：

1. 在 `src/br_plc_toolchain/ext/` 下新建 `<name>.py`。
2. 导出 `register(subparsers, common_parents)` 函数，在其中注册子命令并设置 `_cmd`、`_timeout`、`_handler`。
3. 扩展可直接复用 `cli.py` 的目标解析与 `_online_request`，以及 `policy.py` 的策略校验。
4. 删掉或移走该扩展文件时，CLI 会自动不再暴露对应命令，主流程不受任何影响（参考 `src/br_plc_toolchain/ext/cotrace.py`）。

## 7. 已知限制

- **PVI 试用版 2 小时锁定**：本机 PVI 4.12 / PVI 6 试用版超过 2 小时无授权会自动锁定，导致新客户端超时（`12059`），需通过外部看门狗或手动重启 `PviMan.exe` / `Pvi6Man.exe`。
- **Job Object 子进程隔离**：在启用了不可 breakaway 的 Job Object 的自动化终端中，跨命令常驻的 ARsim / daemon 可能在单条命令结束时随 Job 被回收；自动化脚本应在单会话中编排或使用 `sim start --foreground`。
- **结构体写入**：`var write` 不直接支持写入整个结构体（返回 `STRUCT_WRITE_UNSUPPORTED`），需逐个写叶子成员；结构体读取展开上限为 256 个叶子。
