# ADOFAI GO 开发指南

仓库结构、测试、打包与发布流程。
返回 [README](../README.md) · [使用指南](GUIDE.md) · [更新日志](../CHANGELOG.md)

---

## 环境要求

- Windows 10 / 11
- Python 3.11+（推荐 3.11）
- 依赖见 `requirements.txt`；开发、测试与打包依赖见 `requirements-dev.txt`

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\run.cmd
```

---

## 仓库结构

```text
adofai_publisher/
  main.py              # 入口、字体注册、日志、--selftest、--page / --tab / --stage 参数
  models.py            # Draft / LevelInfo / 判定字段与权重
  accuracy.py          # 精准度计算
  compliance.py        # 标题、简介、标签、物量等合规预检
  preflight.py         # 投稿前检查清单聚合与可定位动作
  publish_progress.py  # 从 BV、TUF 记录与审核状态推导下一步
  config.py            # 设置、默认值与数据目录
  histdb.py            # 历史记录 JSON 数据库
  levellookup.py       # TUF 谱面查询与谱面安装
  archive_extract.py   # 压缩包安全验证、staging 与无覆盖解压落位
  tuf_browse.py        # TUF 在线浏览、筛选与分页
  tuf_review.py        # TUF 投稿审核状态读取
  tuf_submitter.py     # TUF 提交接口
  submission_status.py # 投稿状态判定与状态迁移
  level_library.py     # 本地谱面库 JSON 数据库
  batch_match.py       # 批量绑定的数值匹配与 TUF 口径换算
  level_paths.py       # 分类、难度与合集目录规则
  level_organizer.py   # 磁盘整理预览、迁移、备份与撤销
  ard_parser.py        # .ard / .adozip 谱面解析
  chart_analyzer.py    # .adofai 文件分析（BPM、事件、变速等）
  sav.py               # ADOFAI 存档严格模式检查
  wizard_state.py      # 草稿、模板渲染、历史记录转换
  copy_snippets.py     # 工作台快捷词条的默认值与规范化
  text_utils.py        # 富文本清理
  difficulty_icons.py  # P/G/U 与 Q 难度评级图标
  thumbnails.py        # TUF 曲绘缩略图加载与磁盘缓存
  browser.py           # Playwright 持久化上下文与选择器辅助
  adofaitools.py       # ADOFAI Tools 令牌读写
  download_tasks.py    # 下载队列与任务状态
  game_bridge.py       # 通过 Bridge Mod 在游戏中打开谱面
  hotkey.py            # 全局热键解析与监听
  obs_launcher.py      # 查找并启动 OBS
  obs_ws.py            # OBS WebSocket v5 客户端
  umm.py               # UMM 本体安装 / 卸载与 mod 管理
  updates.py           # 官方双源更新检查及自定义 GitHub 仓库
  cnb_manifest.py      # 公开版本清单与固定附件地址
  cnb_http.py          # 无凭据请求和受限跳转
  cnb_update.py        # 国内下载、同版 GitHub 回退和程序复核
  tool_update_zip.py   # 流式核验分发 ZIP，只提取根目录程序
  self_update.py       # 应用内下载、SHA256 校验与退出后替换
  child_process.py     # 启动外部程序时的干净环境变量
  resources.py         # 图标等打包资源路径
  workers.py           # QThread 后台任务（查询、下载、登录、OBS、UMM 等）
  ui/
    main_window.py       # 导航、线程调度、快捷键、草稿保存
    shell.py             # 侧边栏、状态行与外壳
    theme.py             # 深色/浅色/跟随系统主题、字体角色与 QSS
    appearance.py        # 本地静态背景校验、缓存、保存与绘制
    design_tokens.py     # 配色、字号、间距与圆角度量
    interactions.py      # 光标、Toast、焦点框等全局交互层
    widgets.py           # 步骤条、拖拽区、判定格、Toast 等
    icons.py             # 侧边栏与状态图标
    home_page.py         # 首页：统计、待投稿、引导卡与快捷工具
    pages.py             # 工作台、文案预览、历史、设置
    chart_library.py     # 在线 TUF / 本地谱面卡片、筛选与详情面板
    chart_analyzer.py    # 谱面分析器对话框
    batch_bind.py        # 批量绑定谱面对话框
    collection_manager.py # 合集新建、改名与解散
    disk_organizer.py    # 磁盘整理预览与撤销界面
    organize_history.py  # 整理历史列表、明细与指定批次撤销
    download_center.py   # 下载任务中心对话框
    umm_page.py          # 「05 模组」页面
    window_placement.py  # 主窗口位置保存与恢复
    styleguide_page.py   # 隐藏样张页
tools/                   # 开发与打包辅助脚本
tests/                   # pytest 测试
run.py                   # 源码入口（python run.py）
run.cmd                  # 推荐启动入口，自动选择可用的 Python
build.ps1 / build.spec   # 打包脚本与 PyInstaller 配置
```

---

## 运行与调试

推荐用仓库根的 `run.cmd`：它会自动选择 `.venv` 里能导入 PySide6 的 Python，
失败时按 `pyvenv.cfg` 的 `home` 回退并补齐依赖路径。

```powershell
.\run.cmd
.\run.cmd --page workspace --stage publish # 文案预览与发布
.\run.cmd --page settings --tab appearance # 外观设置
.\run.cmd --print-command --page library  # 只打印将执行的命令，不启动界面
```

`python run.py` 仍然可用，但要自己保证用的是 `.venv` 的解释器。

常用页面直达参数：

```powershell
python run.py --page library       # 04 谱面库
python run.py --page analyzer      # 谱面分析器
python run.py --page umm           # 05 模组
python run.py --page styleguide    # 隐藏样张页，集中展示全部控件状态
```

`--stage video|performance|publish` 可直达工作台的三个阶段；省略 `--page` 时默认进入工作台。
旧 `--page workspace --tab 1..5` 仍兼容，依次定位到发布方式、视频、成绩阶段、文案、发布检查区域；
`--tab` 也接受「文案」等旧步骤名。界面上的正常步骤门禁不受影响。

设置分组可用 `--page settings --tab appearance|publishing|accounts|game|obs|about` 直达。

### 隔离界面验收

以下入口用新的临时目录和合成草稿打开完整源码窗口，禁用登录、联网任务、投稿、游戏与 OBS 操作，
适合检查布局、键盘路径、主题与背景，不用于验证实际上传或设备连接：

```powershell
.\tools\preview_ui.cmd
.\tools\preview_ui.cmd --page workspace --stage publish
.\tools\preview_ui.cmd --page settings --tab appearance
.\tools\preview_ui.cmd --page settings --tab about
.\tools\preview_ui.cmd --page home --scenario help
.\tools\preview_ui.cmd --page home --modules
```

每次启动都会新建独立临时资料，保存外观只影响该次验收目录。可通过 `--theme light`、
`--text-scale 200`、`--size 960x640` 检查不同布局。正常日用启动继续使用根目录 `run.cmd`。

帮助预览使用真实模板和剪贴板，点复制会改写剪贴板内容，外部链接不会打开。「选择常用功能」预览仅保存合成资料，选择方案后可进入主窗口按 F1 核对当前页面标签。

反馈修复提供以下可交互的离线场景：

```powershell
.\tools\preview_ui.cmd --scenario upload-login-cancel
.\tools\preview_ui.cmd --scenario archive-import
.\tools\preview_ui.cmd --scenario batch-stop
.\tools\preview_ui.cmd --scenario disk-organize
.\tools\preview_ui.cmd --scenario binding-ambiguity
.\tools\preview_ui.cmd --scenario download-retry
.\tools\preview_ui.cmd --scenario beta-recovery
.\tools\preview_ui.cmd --scenario scan-cancel
.\tools\preview_ui.cmd --page workspace --stage publish --scenario preflight
.\tools\preview_data_backup.cmd
.\tools\preview_combo_popup.cmd
```

从窗口顶部的“离线合成验收”操作区开始。登录取消场景运行实际上传 worker 的登录等待和
收尾逻辑，但浏览器为合成窗口，不连接 B 站；关闭合成窗口或取消后，应恢复可重试状态。
导入场景使用实际扫描器：同名的 `The Last Page` 目录与 ZIP 内容不同，应保留两条，
`Identical Copy` 的相同内容只入库一次；再次导入不应增加条目。
批量场景使用实际搜索 worker 和本机 HTTP 服务，首个请求快速返回，后续请求故意延迟；
点击停止应中断当前请求，关闭、X、Esc 则应停止后自动关闭助手，重新打开不会收到旧进度。
磁盘整理场景先用真实扫描器导入并绑定 8 张合成谱面，再移除合成合集分类：
点击顶部「打开磁盘整理预览」，等待后台生成计划后，应有 6 项可移动、2 项嵌套目录冲突；独立、共父目录、
根目录及混合布局中的压缩包均按文件移动。点击「全选可移动 → 应用选中项」后应为
6 项已就位、2 项冲突，随后可撤销。关闭预览后点击「核对合成文件完整性」，检查文件内容
以及旁观文件原位置；撤销后还应全部回到原路径。所有文件均在该次新建临时目录。
歧义绑定场景点击顶部按钮打开助手并自动搜索：一条为数值唯一，两条分别为多评级歧义和
仅名称变体。后两条不预选、不自动勾选，须点击候选核对编号、完整变体名称及评级后选择；
最终确认可展开全部绑定明细。该场景的查询使用内存合成候选，不连接 TUF。
下载重试场景点击「添加合成失败任务」，在下载中心立即点击「重试」，等待旧线程退出后
再点「取消」：当前任务应能取消，「正在取消」时按钮应禁用。该场景只用合成 worker
与真实线程调度；重试后的合成下载约 30 秒才自行结束，给可见验收留出足够操作时间，
自动化回归会在旧线程退出后主动取消，不访问网络或下载文件。
数据恢复场景启动时放入三份合成坏数据，程序应能正常打开并提示原文件受到保护。
依次点击顶部「安全保存新草稿」「保存历史并核对原文」「核对坏谱面库保护」：
前两项应显示备份原文逐字节一致，最后一项应显示拒绝覆盖且原文字节一致。
该场景只读写本次新建临时目录，原文备份保留在同目录便于复核。
扫描取消场景点击「开始合成扫描」，在约 4 秒的扫描过程中点击「取消扫描」：
应显示单一取消终态、谱面库未写入部分结果、合成源文件字节与路径一致，实际线程退出后
恢复开始按钮。点击「核对合成资料」可重复核对，再次开始并等待完成应导入 96 项。
该场景运行真实 `LevelScanWorker` 和谱面扫描器，仅在当前预览进程为每张谱面增加 40ms
有界延时以便操作；72 张目录谱面和 24 个 ZIP 均在本次新建的临时目录中，不访问真实谱面。
也可直接双击 `tools\preview_scan_cancel.cmd` 打开该场景。
投稿前检查场景进入工作台第三阶段：合成视频与谱面已就绪，体感难度和标签故意留空。
应看到「成绩数据」必须项和「标题与文案」建议项；点「去处理」会跳到对应阶段或具体缺项输入框，
「账号登录」可触发离线提示。切换「仅 B 站」后，TUF 谱面与成绩两项应消失。
数据备份场景进入「设置 → 数据安全」，依次点击「预览备份内容」「导出数据备份…」。
确认后文件选择器固定到本次临时目录，导出后点击「核对已导出的合成备份」核对 ZIP、
敏感字段排除及跳过清单。输入均为合成资料，不读取真实 home 或登录 profile。
同一场景可点击「预览并恢复备份…」，勾选设置和谱面索引后确认：应切换浅色主题、载入空索引，
并在场景内核对恢复前设置逐字段一致。点击「导出脱敏诊断包…」会生成并核对隔离诊断 ZIP，
合成路径与令牌不得出现。预览控制器只用于隔离验收，不代替生产界面的普通文件选择与预览。
全局下拉场景打开含 40 个合成版本的资源详情，空间充足时展开版本列表应显示八项完整选项，
保留滚动条并留在窗口内，可用滚轮或方向键选择后续版本，不连接资源站或执行安装。
这些入口只验证合成控制流、线程收尾与 UI 状态，不验证真实平台页面、登录、投稿或用户谱面。

原作者与项目入口位于「设置 → 更新与关于」，可直接打开隔离源码页检查：

```powershell
.\tools\preview_ui.cmd --page settings --tab about
```

「DeanClock」后应有 B 站个人空间与 GitHub 项目链接，并支持键盘 Tab 选择、Enter 打开。
离线预览保留链接外观与键盘焦点，但阻止外部浏览器跳转；正常源码入口可打开链接。

磁盘整理执行会保留用户确认的预览快照；预览后分类、目标位置或源文件身份发生变化时，
应拒绝该项并要求重新预览，不能在执行时静默换用新计划。

### Windows 单实例

同一 Windows 用户、同一登录会话只允许一个 GUI 实例，源码入口和不同路径的程序副本
使用同一个限制。再次启动会立即退出，并通知已运行窗口恢复显示；Windows 若不允许
切换前台，则通过任务栏闪烁提示。已有模态对话框优先显示，不另外创建窗口或启动任务。
`--page` / `--tab` / `--stage` 用于首次启动；重复启动不改变已有窗口的页面。`--selftest` 不受 GUI
单实例限制。非 Windows 源码运行保留原行为，不提供这一限制。

限制由系统内核对象维护，不依赖 PID 或磁盘锁文件；取消关闭仍保持占用，实际进程退出
（包括崩溃）后自动释放。单实例指 GUI，不是进程数量：PyInstaller onefile 引导进程和
后台子进程仍可正常存在。

单实例只防止多个 GUI 同时运行，**不保证退出后立即重开时更新一定成功**：onefile
引导进程和新启动的引导进程都可能继续占用 exe，应用代码运行前无法阻止这种占用。
安装 helper 先以有界握手确认自身已启动、持有安装互斥量并保留父进程身份句柄；应用仅在收到
该确认后才允许退出。helper 校验父进程及可识别的 onefile 引导进程身份/退出状态，再等待目标文件
解锁，执行备份、原子替换与 SHA256 校验；失败时记录阶段、结果和回滚状态，保留更新包并尽力恢复
原文件。安装期间请等待安装完成再重开程序。onefile 在 Python 入口前的解包/进程占用仍无法被应用
代码拦截；其启动时长或文件锁来源不能仅凭日志文件时间推断，需结合 helper 的阶段耗时诊断。

### 更新交接诊断与离线验收

- 关闭窗口选择安装后先重新校验更新包，再显示「准备安装更新」。helper 启动/就绪握手最多
  15 秒，期间可取消；取消、助手提前退出或超时都不接受关闭、不提交安装，保留更新包。
- 应用日志先记录 `install-validation-start` / `install-validation-finished` 的整包校验耗时，
  再区分 `handoff-created`、`script-written`、`popen-start`、`popen-returned`
  （含 `popen_elapsed_ms`）、`helper-spawned` 与 `handoff-committed`。helper 日志的
  `helper-entered` / `ready` / `commit-received` / `parent-exited` / `bootloader-exited`
  / `waiting-for-target-unlock` / `target-replaced` / `complete` 各含自身的累计毫秒耗时。
  校验阶段与启动阶段分别记录；日志文件名中的时间不是 Popen 延迟证据。
- helper 在父进程/已验证引导进程退出后最多再等 60 秒解锁。不会按名称/PID 杀进程，
  也不会因超时跳过文件锁或 SHA256。结果写入数据目录 `update-install-result.json`，
  下次打开显示失败原因/日志；`rollback` 明确区分不需要、完成和失败。
- 结果发布以 `update-install-current.json` 的事务指针为准：GUI 在启动 helper 前先取得所有权，
  结果写入、启动确认与旧 helper 发布都持有同一把跨进程文件锁（`update-install-result.json.lock`），
  并核对指针后才原子替换。只有持有安装门、且事务仍为当前所有者的 helper 才能发布。
  每条结果带事务内递增的 `revision`；发版/重启结果更新时 revision 增加，启动确认只接受
  读取时快照的 revision 与 state，因此旧弹窗关闭不会误确认更新后的同事务结果。
- GUI 取消/交接失败时先以事务独占路径写入 abort 标记，并在数据目录写
  `update-install-abort.json`；这一步不依赖结果锁，锁被暂停的 helper 或慢 I/O 占住时也不会丢失。
  随后才在锁可用时写入权威 `handoff-failed` 结果；若锁超时，下次读取会从 abort 记录对账并
  提升为可见结果，而不是停在 `waiting-for-exit`。迟到的旧 helper 看到 abort 后不得发布或安装。
- helper 的终态（`complete` / `failed` / `restart-failed`）若在 5 秒内拿不到结果锁，会写
  `update-install-result.json.helper-<pid>-<nonce>.json` 回退记录（每次写独立路径，旧记录不会被
  覆盖）。revision 取 canonical、该事务所有回退记录以及 helper 进程内单调水位的最大值 +1；
  水位在每次成功写 canonical/回退后更新，因此即使 reader 在 helper 读取 canonical 与扫描回退
  之间完成提升并删除了旧回退，版本也不会回退。连续回退（如 `complete` 后 `restart-failed`）
  不会同号。读取时只在指针仍指向该事务时采纳更高 revision，并且只删除
  「自己读到且内容仍匹配」的回退文件；promotion 期间写入的更新回退会保留到下一次读取再提升。
  新事务接管时会清理旧事务的 abort/回退记录。非终态结果不使用回退，避免把中间状态当成终态。
- 若更新期间再次启动，Python 入口会请求完成后重新打开并及时退出，不新建 GUI；源码模式
  不自动执行假目标。打包版入口前的 onefile 占用仍需在获准出包后实机验收，离线测试不替代它。

只验收临时假目标（不是可运行 exe），先在当前源码目录生成新的独立演示目录：

```powershell
$demo = Join-Path $env:TEMP ("adofai-update-accept-" + [guid]::NewGuid().ToString("N"))
```

```powershell
python tools/update_demo.py --out "$demo"
```

```powershell
$env:ADOFAI_TUF_HOME = Join-Path $demo "profile"
```

```powershell
$env:ADOFAI_NO_AUTOLOGIN = "1"
```

```powershell
$env:ADOFAI_UPDATE_RELEASE_FILE = Join-Path $demo "release.json"
```

```powershell
$env:ADOFAI_UPDATE_INSTALL_TARGET = Join-Path $demo "target.exe"
```

```powershell
python run.py --page settings
```

在「设置 → 更新与关于 → 软件更新」点击「检查更新 → 下载并安装更新」。下载完成后关闭主窗口：
「取消」应返回应用，「否」应退出但保留包；重新打开后选择「是」应先校验，再等待助手
确认接管，之后才退出。安装后检查假目标：

```powershell
python tools/update_demo.py --out "$demo" --check
```

应显示「替换成功」，并保留 `target.exe.old`。再次运行源码入口应显示本次安装结果。
验收结束后关闭这个终端，避免将测试环境变量带入正常启动。不要将测试目标设为真实程序。

### 国内更新与同版回退的离线验收

在项目根目录分别运行以下命令。两个独立进程使用合成资料，禁用外部链接和真实网络传输。请勿设置真实安装目标。

```powershell
python tools/preview_ui.py --page settings --tab about --scenario cnb-update
python tools/preview_ui.py --page settings --tab about --scenario cnb-fallback
```

两种场景都会显示合成新版。点击「下载并安装更新」，进度出现后可以取消，再次下载应能通过校验。第一种场景从模拟 CNB 获取 ZIP，第二种模拟附件服务不可用，改从 GitHub 取得同版 EXE。核对完成提示中的来源。源码预览不会替换当前程序。

官方仓库使用 CNB 的 `main/update.json`。清单为不超过 64 KiB 的 UTF-8 JSON，对象字段为整数 `schema`（当前为 1）、三段数字字符串 `version`、中文纯文本 `notes`、ZIP 字节数 `size`、ZIP 摘要 `sha256` 及程序摘要 `exe_sha256`。两项摘要均为小写十六进制 SHA256。下载地址根据固定仓库及版本生成，不接受清单内指定的任意地址。

国内源没有可用新版时会核对 GitHub。已选择国内版本后，传输不可用才尝试同版 GitHub EXE。独立从 GitHub 检查到的官方版本须提供程序摘要或同名校验文件，两者都存在时必须一致，否则停止自动安装并保留手动下载入口。取消、非预期跳转、长度或摘要校验失败会停止下载。ZIP 内的 `portable.txt` 不会写入安装目录。自定义仓库和既有本地假目标入口不经过国内源。

---

## 测试

运行回归时使用新的隔离资料目录，禁用自动登录；无头回归设置 offscreen，正常可见验收
不要沿用该值。显式收集 `tests`，包括公测前新增的 `test_beta_*` 回归：

```powershell
$env:ADOFAI_TUF_HOME = Join-Path $env:TEMP ("adofai-tests-" + [guid]::NewGuid().ToString("N"))
$env:ADOFAI_NO_AUTOLOGIN = "1"
$env:QT_QPA_PLATFORM = "offscreen"
$env:PYTHONIOENCODING = "utf-8"
python -m pytest tests -q --timeout=120 --timeout-method=thread
```

下载传输在 GUI 中由所属 worker 线程的 QtNetwork 事件循环处理，连接、等响应和流式读取
均轮询取消；无 Qt 应用时保留 requests，正文读取可取消，但响应头前仍受 requests 原连接／
读取超时约束。连接和空闲超时独立于总预算；校验正文总预算为 70 秒、最多解码后 64 KiB，
谱面包与更新 EXE 默认总预算为 30 分钟。预算耗尽按失败收尾，主动取消按取消收尾。
浏览器导航取消与浏览器／驱动进程退出耗时分别记录，不能把合作取消扩大为任意驱动死锁
都有强制退出时限。下载中心按任务状态增量刷新，进度事件合并约 50ms，终态立即刷新；
队列内存和落盘均保留最近 100 个终态任务，不裁掉待处理或进行中的任务。

```powershell
python -m pytest -q
```

v0.17.25 时全量测试全部通过（含 1–2 项按本机资源自动跳过的用例）。测试覆盖：

- 9 项判定权重、精准度公式与 TUF 判定字段映射
- 标题/简介/标签/物量合规校验
- 历史记录兼容与增删改查
- TUF 关卡 JSON 解析、浏览参数、搜索语法、筛选与分页
- TUF 审核状态、投稿状态迁移与提交结果自检
- 本地谱面库元数据持久化与状态关联
- 合集归类、重命名、解散与筛选
- 分类目录规则、磁盘整理预览、勾选整理、整夹迁移、冲突保护、历史记录与指定批次撤销
- 文案模板渲染与工作台快捷词条
- 设置项默认值、旧版/未知键兼容与热键、发布模式迁移
- 下载队列状态、下载面板与谱面安装 / 解压 / 归类
- 压缩包安全解压：路径/类型/大小/CRC/压缩比校验、staging 原子落位、取消与清理归属
- 谱面解析容错：旧版 pathData、逗号修复、裸控制字符、变体与自动砖
- 批量绑定的数值匹配与保守兜底
- Bridge 谱面开打、UMM 安装与 mod 管理、OBS 录制辅助
- 软件更新检查、应用内下载与 SHA256 校验
- 工作台三阶段流程与旧步骤参数兼容、页面导航、`--page` / `--stage` 参数与 UI 构建
- 投稿前检查清单的分组、状态、定位动作与登录态同步
- 发布进度提示：BV → TUF → 审核状态与仅 B 站模式
- 交互层光标/Toast/步骤条、页面主题一致性与外壳（侧边栏、切页、状态行、样张页）

想看所有控件的状态，可运行 `python run.py --page styleguide` 打开隐藏的样张页。

---

## 打包

```powershell
.\build.ps1
```

手工调试时也可以直接调用 PyInstaller（**不会**写入 Windows 文件版本信息，也不会生成版本副本与 `.sha256`；正式出包请用 `build.ps1`）：

```powershell
python -m PyInstaller --noconfirm --clean build.spec
```

产物：

```text
dist\ADOFAI GO.exe
dist\ADOFAI GO_v<版本号>.exe
dist\ADOFAI GO_v<版本号>.exe.sha256
```

`build.ps1` 会先跑测试，再检查打包结果是否混入外部运行库，最后运行打包后的自检。
版本副本先写入临时文件、校验一致后再改名，避免留下写了一半的 exe。
构建使用干净 PATH，优先使用仓库根的 `.venv`。

---

## 自检

```powershell
$env:ADOFAI_NO_AUTOLOGIN = "1"
$env:ADOFAI_SELFTEST_OUT = "$env:TEMP\adofai_selftest.log"
dist\ADOFAI GO.exe --selftest
```

自检会验证 Qt 运行库、TUF 谱面查询与 Playwright 浏览器启动，结果写入日志。
若图形界面启动失败，详细信息会写入 `%APPDATA%\AdofaiTufBridge\logs\startup-error.log`。

---

## 公开发布前检查

自 v0.18.2 起，项目自有内容使用 [MITNC-1.0](../LICENSE)（`LicenseRef-MITNC-1.0`）。再分发时保留完整许可、版权声明和第 2 条限制。第三方组件保留各自许可，详见[第三方声明](../THIRD_PARTY_NOTICES.md)。

- 不要提交 `browser_profile/`、`records.json`、`draft.json`、日志、`.env`、证书或密钥。
- 截图和示例数据使用假账号、假 BV 号。
- 推送与 PR 会由 [GitHub Actions](../.github/workflows/tests.yml) 在 `windows-latest` / Python 3.11 上自动跑 `python -m pytest -q`，合并前确认 CI 通过。
- 运行 `python -m pytest -q`、`python -m pip_audit`、`python -m bandit -r adofai_publisher -ll`。
- 真实 UMM 0.33.3 安装包的端到端用例默认跳过；本机要跑的话，把安装包路径设进环境变量 `UMM_0333_ARCHIVE`（例如 `$env:UMM_0333_ARCHIVE = "D:\下载\UnityModManager.zip"`）后再执行 pytest。
- 依赖使用 `requirements.txt` / `requirements-dev.txt` 管理（v0.17.22 起为精确锁定版本），发布前审查升级。
- 分发 zip 必须带 `THIRD_PARTY_NOTICES.md` 与 `licenses/` 目录，许可证全文不可省略；升级依赖时同步更新两者。
- 发布的 exe 提供 SHA256；有条件时进行代码签名。
- 阅读 [SECURITY.md](../SECURITY.md)。
