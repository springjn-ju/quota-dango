# 额度团子

额度团子让你在 **Android 手机上查看 ChatGPT 与 Codex 的额度**：5 小时和每周还剩多少、什么时候恢复，以及接口返回的重置卡信息，一打开就能看到。

## 手机查看，电脑后台采集

### 📱 手机端：随时看额度

手机端通过飞书多维表格读取最近一次同步的数据。打开应用或点击「立即刷新」即可查看；停留在应用内时每分钟刷新。

### 💻 PC 端：负责采集和同步

Windows 电脑上的额度团子通过已登录的 Codex CLI 读取额度，保存本地历史，并按需同步到飞书。桌面窗口也可以查看当前额度、记录任务前后快照和调整设置；设置任务计划后，用户登录期间可以在后台自动运行。

**两端如何配合：** PC 采集 → 飞书多维表格 → Android 手机读取。手机不会直接从 Codex 采集，所以需要先在 PC 配置飞书同步，并让采集端保持更新；也可将命令行采集端部署到 NAS。只在电脑查看时，飞书和 Android 都是可选的。

## 整体架构与工作原理

额度团子由采集端、本地存储和可选的飞书、Android 端组成。只在 Windows 本机查看时，准备好 Python、Codex CLI 和已登录的 ChatGPT 账户即可；需要跨设备查看时，再配置飞书同步和相应的查看端。

```mermaid
flowchart LR
    account["已登录的 ChatGPT 账户"] --> server["Codex CLI<br/>App Server"]
    server -->|"额度和重置卡读数"| collector["额度团子采集与任务记录<br/>Windows 桌面 / 命令行"]
    user["使用者"] -->|"查看额度、开始 / 结束任务"| collector
    scheduler["Windows 任务计划<br/>可选：定时后台采集"] -.-> collector
    collector <-->|"快照、历史、任务及同步状态"| local[("本地 SQLite 数据库")]
    collector -->|"可选：通过飞书 API 同步"| base["飞书多维表格<br/>当前额度 / 额度历史记录 / 任务消耗记录"]
    base -->|"查看"| feishu["飞书手机端或网页端"]
    base -->|"HTTPS 读取当前额度"| android["额度团子 Android 客户端"]
    base -->|"经授权读取"| apps["其他应用"]
```

1. **采集与保存：** 采集端启动本机 Codex App Server，通过标准输入输出读取当前登录账户的额度及接口返回的重置卡信息，将快照和状态写入本地 SQLite。桌面窗口可手动采集；配置 Windows 任务计划后，也可在用户登录期间后台定时采集。
2. **任务记录：** 使用者手动开始和结束任务，程序分别保存前后快照，以剩余额度的差值估算观察变化，并根据窗口重置、并行活动和时间偏差等情况标注可信程度。这个数值是快照差，不是官方提供的单任务精确账单。
3. **可选同步：** 配置飞书应用和多维表格后，采集端把当前额度、历史和已完成任务同步到三张表。未配置飞书时仍可使用本地功能。飞书手机端、网页端及其他有权限的应用可以查看表格。
4. **可选 Android 客户端：** 手机应用通过飞书 API 读取「当前额度」表，展示最近同步的额度和恢复时间；它不会直接从 Codex 采集数据，因此需要采集端和飞书同步持续工作才能更新。

采集端也可按下文「NAS 迁移」以命令行方式部署到 NAS；Windows 桌面窗口与任务计划是 Windows 方案。配置和密钥分别保存在本地数据目录和平台的受保护凭据存储中，具体要求见下文。

## 给部署者和其他 Agent 的指引

这是一套源码直接运行的工具，不需要安装 Python 第三方依赖，也没有单独的服务端安装包。部署时先确定运行采集的账户和机器，再按需接入飞书和手机端。已有环境升级时，先确认数据目录并备份；不要覆盖已有配置、数据库或飞书表格。

### 部署顺序

1. **确认环境和账户。** Windows 桌面端需要 Python 3.10+（包含 Tk）以及可用的 Codex CLI；在实际运行任务计划的 Windows 用户下执行 `python --version`、`codex --version` 和 `codex login status`。确认登录的 ChatGPT 账户就是要监测的账户。不要代用户登录或索取登录凭据。
2. **先验收本地采集。** 在本项目目录执行 `python monitor.py collect --local`，再执行 `python monitor.py status` 查看状态；也可运行 `python monitor.py gui` 打开窗口。确认读数和恢复时间与同一账户的 ChatGPT 用量页面相符。`collect --local` 仍会写入本地数据库，但不会同步飞书。
3. **按需配置飞书。** 仅需本地使用时跳过。需要手机或其他应用读取时，由用户提供独立多维表格及应用授权，按下方「飞书设置」操作；交互式执行 `python monitor.py configure-feishu`，再执行 `python monitor.py setup-feishu`、`python monitor.py collect` 和 `python monitor.py check-feishu`。在表格中核对记录；读取权限检查成功不代表写入已经验收。
4. **按需启用后台采集。** 在上述同一 Windows 用户的 PowerShell 中执行 `powershell.exe -ExecutionPolicy Bypass -File .\schedule.ps1 -RunNow`。确认 `Get-ScheduledTaskInfo -TaskName CodexQuotaMonitor` 的运行结果以及 `python monitor.py status` 中的采集时间。任务计划会在该用户登录时运行 `watch`，不是开机后无用户登录即运行的系统服务。
5. **按需构建 Android 应用。** 按下方「Android 手机端」准备工具链并构建，在手机上配置有权读取同一飞书表的应用。手机只读取飞书中最近同步的数据，不能替代采集端。
6. **交付时说明。** 向使用者报告运行账户、数据目录、是否启用了任务计划和飞书同步、本地采集及远端核对结果；未经实际验证的部分明确标为未验证。

### 配置、数据与操作边界

- 默认数据目录是 Windows 的 `%LOCALAPPDATA%\CodexQuotaMonitor`；非 Windows 为 `~/.local/state/codex-quota-monitor`。环境变量 `QUOTA_MONITOR_HOME` 可覆盖目录。`config.json` 不存在时程序使用仓库中的 `config.example.json` 默认值；需要手动配置时，先创建数据目录，再复制模板并编辑副本。不同账户使用独立的数据目录和飞书表。
- 数据目录的 `monitor.sqlite` 保存本地状态、任务及待同步记录，`monitor.log` 保存运行日志；配置与数据目录均应作为用户数据保留。迁移或备份前先停止所有采集和同步进程，再备份整个目录。Windows 凭据库中的飞书密钥不包含在目录备份中，迁移到其他用户或设备后需要重新配置。
- `config.json` 的 `account_name` 是记录用的账户标签；`codex_executable` 和 `codex_home` 分别指定 CLI 路径及其数据目录，留空使用默认查找。`interval_seconds` 是后台循环间隔；`history_interval_minutes`、`history_retention_days`、`stale_after_minutes` 和 `task_read_tolerance_seconds` 分别控制历史采样、保留、过期标记与任务读数时间容差。数值均须为正整数。`feishu.app_id` 和 `feishu.base` 是应用及目标表标识，密钥不写入配置文件。
- Windows 的飞书密钥保存在当前用户的凭据库；非 Windows 运行时通过受保护的 `QUOTA_FEISHU_APP_SECRET` 环境变量提供。不要将密钥写入仓库、命令行参数、日志或交付说明。`configure-feishu` 需要交互式终端，且保存密钥使用 Windows 凭据库。
- `python monitor.py collect` 采集并尝试同步；`sync` 只同步待发送记录；`watch` 持续采集和同步；`status` 查看本地状态；`interval [秒数]` 查看或修改后台间隔。`python monitor.py --help` 可查看入口，`python monitor.py start --help` 和 `python monitor.py end --help` 可查看任务记录参数。
- 不要把不同账户的记录混用，也不要擅自删除已有表或数据库。程序的飞书同步会按配置的历史保留期清理本程序同步的过期历史记录，部署到已有表前应先确认目标和保留策略。

## Windows 启动

1. 安装 Python 3.10 或更新版本（含 Tcl/Tk）和可运行 `codex app-server` 的 Codex CLI。项目只使用 Python 标准库。
2. 在日常使用的 Windows 用户下运行 `codex login status`。如尚未登录，运行 `codex login` 并在浏览器中选择同一个 ChatGPT 账户。
3. 双击 [open-monitor.cmd](open-monitor.cmd)，或在项目目录运行 `python monitor.py gui`。点「立即采集」。主界面顶部显示后台采集与同步间隔、重置卡张数和到期时间。
4. 如需修改设置，把 [config.example.json](config.example.json) 复制到 `%LOCALAPPDATA%\CodexQuotaMonitor\config.json` 后编辑。无需配置飞书即可使用本地功能。

后台采集默认每 300 秒运行一次。每 5 分钟最多记录每个池的一条历史，保留 30 天，超过 15 分钟没成功采集时标记过期。自动启动需要注册 Windows 任务。配置中的 `codex_executable` 可填绝对路径，留空时从 PATH 或本机 Codex 桌面安装目录查找。若 Codex 登录资料存放在自定义目录，设置 `codex_home`。程序会启动自己的 App Server 子进程，使用标准输入输出通信。

本地数据保存于 `%LOCALAPPDATA%\CodexQuotaMonitor`。可通过 `QUOTA_MONITOR_HOME` 指定其他目录。使用不同 Windows 用户或更换 ChatGPT 账户时，使用独立的本地数据目录及飞书专用表，确保前后读数来自同一账户。

## 记录任务

1. 点「开始任务」，填写任务名称、类型、模型、思考档位和入口。等程序确认前置读数已保存，再开始实际工作。
2. 完成实际工作后，在「任务记录」中选择任务，点「结束所选任务」。填写备注，并选择是否有其他活动。结束读数是此次真实采集结果。
3. 展开任务详情查看两个窗口的前后剩余、恢复时间、观察变化及可信程度。完成的任务会进入下次同步，也可点击「同步飞书」立即发送。

前后额度使用 **任务前剩余减任务后剩余**，单位为百分点。前后窗口连续且确认没有并行活动时标为「可比较」。本地任务重叠、其他活动未确认或时间偏差过大时标为「可能受干扰」。读数缺失、重置或额度池变化时标为「无法计算」。读数差为 0 仍可能受到取整或刷新延迟影响。模型、档位、入口由用户填写，结果按「额度快照差值」标记。

## 飞书设置

1. 在 [飞书开放平台](https://open.feishu.cn/app) 创建企业自建应用。开通「查看、评论、编辑和管理多维表格」（`bitable:app`），创建版本并发布。用途为读取表与字段、初始化三张表、查找和写入记录，以及删除本程序同步且超过配置保留期的历史记录。
2. 在飞书创建一个空白的独立多维表格。打开右上角「… → 更多 → 添加文档应用」，添加刚发布的应用并授予可管理权限。使用带 `/base/` 的链接。若使用知识库表格，填写实际 Base token。 [飞书权限说明](https://open.feishu.cn/document/docs/bitable-v1/faq?lang=zh-CN)
3. 在本地桌面程序点「飞书设置」，填写 App ID、表格链接和 App Secret。密钥以当前 Windows 用户的凭据保存，终端录入也支持不回显。保留「保存后初始化三张数据表」选项，程序会建立「当前额度」「额度历史记录」和「任务消耗记录」。若你已在同名表中建字段，程序会检查字段类型并补齐。
4. 点击「立即采集」，然后在手机飞书打开同一个表格。当前表可按额度池查看最近成功同步时间，历史按采集时间查看，任务表可按模型、档位和类型筛选。飞书时间列使用固定格式的北京时间文本，按文本排序等同于按时间排序。缺失百分比用空数值单元格表示，并配有状态或原因。
5. 为其他应用分别授权。通过飞书记录 API 读取时，另行配置读取身份和目标表访问权限。每个账户和额度池的当前记录有稳定记录键。任务与历史记录也带有稳定键，便于重试和查询。

「当前额度」和「额度历史记录」包含账户的重置卡可用张数、明细数据状态、已返回可用卡明细中的最近到期时间，以及卡片发放时间和状态。同一账户有多个额度池时，各池显示同一张数。接口未返回张数时留空，只有接口明确返回零时才显示 0。重置卡数据发生变化时会额外保留一条历史。对已建表的部署，运行 `python monitor.py setup-feishu` 补齐字段，再用 `python monitor.py collect` 推送新读数。

可在 PowerShell 中使用以下等价命令。

```powershell
python monitor.py configure-feishu
python monitor.py setup-feishu
python monitor.py collect
python monitor.py sync
```

## Android 手机端

Android 8.0（API 26）及以上可安装手机应用。应用直接通过 HTTPS 读取飞书多维表格的「当前额度」表。5 小时和每周卡片均显示剩余额度、恢复倒计时和北京时间恢复时刻。进度条越短，剩余额度越少，颜色也会随额度下降由冷变暖。打开应用时刷新，停留在应用内时每分钟刷新，也可以点「立即刷新」。

页面底部显示账户可用重置卡张数和已返回明细中最早的到期时间。展开可查看每张卡的状态、发放和到期时间。可用张数缺失时显示未知。

在手机的「飞书设置」里填写企业自建应用的 App ID、App Secret 和多维表格 Base 链接。知识库表格可填实际的 Base token。给该应用授予目标表的读取权限。凭据由 Android Keystore 保护，安装包内无需预置凭据。手机可以从飞书独立拉取最近一次同步的记录。生成新额度记录仍由现有 Codex 采集端负责，可运行在 Windows 或 NAS。

构建时提供包含 `jdk`、`sdk` 和 `build-tools` 子目录的 Android 工具目录。生成的 APK 在 `mobile/build/quota-indicator.apk`。

```powershell
./mobile/build.ps1 -ToolRoot 'C:/AndroidTools'
```

## Windows 任务计划

在普通 PowerShell 中执行，使用已能读取额度的同一个 Windows 用户。

```powershell
powershell.exe -ExecutionPolicy Bypass -File .\schedule.ps1 -RunNow
Get-ScheduledTaskInfo -TaskName CodexQuotaMonitor
```

Windows 登录后启动后台进程，锁屏和关闭监测窗口时继续运行，注销、关机或休眠期间暂停更新。可在主界面「自动采集与同步」区域点「修改间隔」修改秒数，或执行 `python monitor.py interval 60`。后台进程会自动读取新间隔。若一次采集或同步耗时超过设定间隔，下一轮会等这一轮完成。额度历史采样由独立的 `history_interval_minutes` 控制。

点击窗口右上角的关闭按钮会隐藏到 Windows 系统托盘。点击托盘图标可恢复窗口，右键可选择「退出桌面端」。后台采集由任务计划程序管理。

要立即停止并移除登录自启，执行 `powershell.exe -ExecutionPolicy Bypass -File .\schedule.ps1 -Remove`。也可在任务计划程序中先结束并禁用 `CodexQuotaMonitor`。

## 故障排查与验收

| 现象 | 检查 |
| --- | --- |
| Codex 找不到或提前退出 | 检查 `codex --version`、`codex login status` 和可执行文件路径。在当前用户的普通终端运行 `python monitor.py collect --local`，确认同一用户能启动 Codex。 |
| 额度读取失败 | 最近成功读数仍保留，界面标注失败及最后一次尝试。恢复网络或重新登录后手动采集。 |
| 飞书拒绝写入 | 运行 `python monitor.py check-feishu` 检查应用和目标表的读权限。遇到 `99991672` 时，按程序显示的权限项在飞书开放平台为应用申请并发布，之后重试。表格访问权限错误则在目标表的「添加文档应用」中处理。 |
| 飞书数据更新时间未变化 | 检查本机最近采集、最近同步、待发送条数及任务计划运行情况。日志在数据目录的 `monitor.log`。 |
| 日志或数据需要备份 | 停止采集后备份数据目录。日志会轮转，SQLite 中保留任务快照和同步状态。 |

真实验收时，在 ChatGPT「设置 → 用量」打开同一个账户，同时间查看 5 小时和每周读数与恢复时间。再手动记录一项任务并同步，确认手机端三张表均能看到数据。可运行 `python -m unittest -v` 验证窗口识别、窗口重置、并行干扰、零变化、采集失败保护、飞书重试和历史到期清理。

## NAS 迁移

在 NAS 上安装受支持的 Codex CLI，在服务用户下通过官方流程登录同一个 ChatGPT 账户。设置 `QUOTA_MONITOR_HOME` 为 NAS 本地持久目录，迁移已停止写入的 SQLite 数据及配置。通过 NAS 服务管理器的凭据或 Secret 注入 `QUOTA_FEISHU_APP_SECRET`，用计划任务或 systemd timer 定时执行 `python monitor.py collect`。迁移后可在 NAS 服务用户下运行 `monitor.py start` 和 `monitor.py end`。本版使用单机 SQLite，采集和任务记录应使用同一个本地数据库。
