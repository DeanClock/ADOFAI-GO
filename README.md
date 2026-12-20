<div align="center">

<img src="adofai_publisher/assets/icons/app-logo.png" width="96" alt="ADOFAI GO">

# ADOFAI GO

面向《冰与火之舞》（A Dance of Fire and Ice）玩家的非官方 Windows 工具箱。
可以只用本地谱面库，也能在线找谱、管理模组、准备视频文案，或按需向 B 站和 TUF 投稿。

**v0.18.1 Beta** · Windows 10/11 · Python 3.11+ / PySide6 · MIT

[**下载最新版**](https://github.com/DeanClock/ADOFAI-GO/releases/latest) ·
[国内下载（CNB）](https://cnb.cool/DeanClock/ADOFAI-GO/-/releases) ·
[快速开始](#quickstart) ·
[操作指引](docs/QUICKSTART.md) ·
[问题反馈](https://github.com/DeanClock/ADOFAI-GO/issues) ·
[核心功能](#features) ·
[界面预览](#screenshots) ·
[常见问题](#faq) ·
[更新日志](CHANGELOG.md) ·
[开发指南](docs/DEVELOPMENT.md)

</div>

---

<a id="why"></a>
## 为什么用 ADOFAI GO

只想玩谱面时，首次打开选择「轻量游玩」，再去「谱面库 → 本地谱面」导入目录。无需先登录。以后可在「设置 → 功能与个性化」启用其他功能。

遇到问题时，按 F1 或点主窗口右上角的「帮助与反馈」。可以查看操作指引，也可以预览并复制问题或建议模板。附加环境摘要默认关闭，软件不会代为发送反馈。

需要向 B 站和 TUF 投稿时，传统流程要填两遍同样的数据：

1. 录好通关视频。
2. 打开 B 站投稿页，手写标题、简介、标签，上传视频。
3. 等审核 / 发布，复制 BV 号。
4. 打开 TUF 论坛，再手填一遍谱面、判定、准度、视频链接。

判定次数、准度、物量校验都容易抄错。ADOFAI GO 把流程压成一次录入、自动双投：

1. 拖入视频。
2. 输入 TUF 编号或关卡名，自动带出谱面信息。
3. 照游戏结算页填判定，准度与物量自动校验。
4. 一键生成 B 站标题 / 简介 / 标签并自动上传，抓取 BV 号。
5. 点「提交 TUF 记录」，复用登录态直接提交。

数据全部保存在本机，不上传任何第三方服务器（B 站与 TUF 本身除外）。

---

<a id="features"></a>
## 核心功能

### 投稿工作台

- **三阶段投稿**：视频与封面 → 谱面与成绩 → 文案预览与发布；顶部切换「双投（B 站 + TUF）」与「仅 B 站」，步骤条提供缺项提示与字段定位。
- **投稿前检查清单**：视频、封面、TUF 谱面、成绩、文案和登录态分项显示；必须项与建议项可直接跳到对应编辑位置，登录项可触发现有检查。
- **谱面自动带出**：输入关卡名或 TUF 编号，自动补齐曲名、曲师、谱师、难度、BPM、时长与可击中物量；支持 `song:`、`bpm:>`、`#123` 等 TUF 搜索语法。
- **判定与准度**：9 项判定按 TUF 权重实时计算 X-精准度，物量按「打击数」校验，与 TUF 前端同口径。
- **文案生成**：按模板生成标题 / 简介 / 标签，常用词条一键插入或直接新增；改判定会刷新未被手动改过的文案。
- **自动发布**：Playwright 驱动本机 Chrome / Edge 填表、选视频、上传并抓 BV；复用登录态提交 TUF，16:9 主图与 4:3 副图分别预览并进对应框。
- **发布进度提示**：执行发布卡片按 BV、TUF 记录与审核状态显示下一步；重新打开草稿后仍按已保存字段恢复。

### 谱面库与解析

- **在线 TUF**：按关键词、P/G/U 难度区间、Q 难度桶、特殊难度、标签与 Curation 筛选，排序、分页、下载一键入库。
- **下载任务中心**：最多 2 个并发，逐任务显示进度 / 解压 / 取消 / 重试；队列持久化，重开后点「继续下载」才继续。
- **本地谱面库**：已下载 / 未匹配 / 已投稿状态，合集管理、批量绑定、随机抽谱、批量删除（只移除索引，不动磁盘文件）。
- **谱面解析**：支持 `.adofai` / `.ard` / `.zip` / `.adozip`，读取 BPM、物量、中旋、自动砖与事件；容错旧版 `pathData`、缺失 / 多余逗号与裸控制字符。
- **磁盘整理**：按分类 / 难度 / 合集预览迁移，自动备份并生成可撤销历史，冲突项绝不覆盖。

### 模组与游戏联动

- **内置 UMM**：自动探测 Steam 游戏目录，一键安装 / 卸载 UMM 本体，识别 Doorstop 与 Assembly 两种注入方式。
- **模组管理**：8 个常用 ADOFAI mod 的安装、启停、卸载；ADOFAI Tools 在线资源浏览与安装。
- **Bridge 开打**：谱面库「在游戏中打开」通过 Bridge Mod 按绝对路径载入谱面，不移动、不复制原文件。
- **启动与热键**：一键启动 ADOFAI（Steam 版走 `steam://`），游戏内唤起热键默认 `Alt+X`。
- **OBS 录制**：自动查找并启动 OBS，通过 WebSocket 开始 / 停止录制，停止后给出保存路径。

### 本地优先与自动更新

- **数据在本机**：设置、历史、草稿与谱面库都在 `%APPDATA%\AdofaiTufBridge\`（便携版在 exe 同目录）。“设置 → 数据安全”支持个人备份导出、逐项受控恢复与脱敏诊断包导出，不自动上传资料。
- **凭证只复用 Cookie**：不保存账号密码，不读取浏览器密码库；日志统一脱敏，不记录 Cookie。
- **无遥测**：不收集、不上传使用数据；联网只发生在 B 站、TUF、GitHub 更新仓库，以及你手动使用的模组资源源。
- **软件更新**：默认仓库优先通过国内 CNB 检查更新，免登录。镜像未就绪时会查询 GitHub，自定义仓库仍走 GitHub。点击更新提示可前往设置页。国内分发包会校验 ZIP 和程序的 SHA256，只提取程序，保留原有的资料目录。下载后可在关闭窗口时选择安装、保留更新包或返回应用。确认安装后由独立助手替换程序，替换失败时尝试回滚。
- **外观设置**：默认暖色深色主题，可切换浅色或跟随系统；支持文字缩放、减少动画及本地静态图片背景，工作区域保持不透明。

---

<a id="screenshots"></a>
## 界面预览

| 首页 | 谱面与判定 | 文案预览 |
| :---: | :---: | :---: |
| <img src="docs/workbench.png" width="100%" alt="首页"> | <img src="docs/step2.png" width="100%" alt="谱面与判定"> | <img src="docs/preview.png" width="100%" alt="文案预览"> |
| 首页汇总谱面库、待投稿队列、最近投稿与快捷工具 | 绑定 TUF 谱面后录入 9 项判定 | 左侧 B 站效果，右侧 TUF 提交字段 |

---

<a id="quickstart"></a>
## 快速开始

### 普通用户

1. **下载并运行**：到 [Releases](https://github.com/DeanClock/ADOFAI-GO/releases/latest) 下载最新 `exe`，双击即可；默认把设置与数据放在 `%APPDATA%\AdofaiTufBridge\`。想做成便携版，就在 exe 同目录放一个 `portable.txt`（桌面分发 zip 里已自带），数据会改放 exe 同目录的 `ADOFAI GO 数据\`。升级时先完全退出旧版，再用新 exe 覆盖，登录态、谱面库、草稿都会保留。
2. **首次登录**：打开「设置 → 账号与浏览器」，点「打开浏览器登录双站」，在弹出的窗口里分别登录 B 站和 TUF，两个站点都登录后自动结束等待。工具不保存账号密码。
3. **开始投稿**：把视频拖进「工作台」，按三个阶段填完信息；在第三阶段的发布区域点「上传到 B 站」，拿到 BV 号后点「提交 TUF 记录」。这次投稿会写入「历史」。切换阶段或查看预览不会自动发布。

> 双击提示「应用程序控制策略已阻止此文件」是 Windows 智能应用控制（SAC）拦截了未签名程序，可在「Windows 安全中心 → 应用和浏览器控制 → 智能应用控制」中关闭；也可以先用源码版 `run.cmd`。

<details>
<summary><b>从源码运行（开发者）</b></summary>

需要 Python 3.11+、Windows 10/11：

```powershell
git clone https://github.com/DeanClock/ADOFAI-GO.git
cd ADOFAI-GO
python -m pip install -r requirements.txt
.\run.cmd
```

`run.cmd` 会自动选择仓库 `.venv` 里能导入 PySide6 的 Python，失败时按 `.venv\pyvenv.cfg` 回退，从任意目录运行都可以。排障时只打印将要执行的命令、不启动界面：

```powershell
.\run.cmd --print-command --page workspace --tab 4
```

常用页面直达参数：

```powershell
python run.py --page library        # 04 谱面库
python run.py --page analyzer       # 谱面分析器
python run.py --page umm            # 05 模组
python run.py --page styleguide     # 隐藏样张页
python run.py --selftest            # 运行自检，结果写入 selftest.log
.\run.cmd --page workspace --stage publish  # 第三阶段：文案预览与发布
.\run.cmd --page settings --tab appearance # 外观、背景与文字缩放
```

测试、打包与自检见[开发指南](docs/DEVELOPMENT.md)。

</details>

---

<a id="faq"></a>
## 常见问题

<details>
<summary><b>B 站页面没有自动填上，或遇到验证码 / 风控？</b></summary>

B 站投稿页改版时选择器可能失效，工具会写日志并保留浏览器窗口，这时在窗口里手动补填即可，工具仍会继续等待并尝试抓 BV 号。工具不会绕过验证码；建议使用日常活跃、频率正常的账号，不要短时间连续大量投稿。

</details>

<details>
<summary><b>TUF 提示未登录？</b></summary>

打开「设置 → 打开浏览器登录双站」重新登录 TUF。Cookie 失效后 TUF 接口返回未登录是正常的安全行为；工具通过浏览器上下文请求，刷新令牌会自动回写。

</details>

<details>
<summary><b>登录时报「工具浏览器窗口仍在运行」？</b></summary>

这是浏览器配置目录被占用，不是账号问题。关闭工具打开的 Edge / Chrome 窗口（不是你日常使用的那个），再点「检查登录」；仍然失败就打开「设置 → 清除登录数据」后重新登录一次。

</details>

<details>
<summary><b>提示找不到浏览器？</b></summary>

设置页可选 `Chrome`、`Edge` 或 `内置 Chromium`。三者都不可用时，先安装 Chrome / Edge，或执行：

```powershell
python -m playwright install chromium
```

</details>

<details>
<summary><b>界面中文显示成方块？</b></summary>

程序启动时会注册微软雅黑（`C:\Windows\Fonts\msyh.ttc`）。系统精简掉该字体时，请安装中文字体，或在设置里换用系统自带中文字体。

</details>

<details>
<summary><b>视频太大传不上去？</b></summary>

B 站网页投稿对大文件不友好，超过 8GB 时工具会提示。建议先压缩 / 剪辑，或改用 B 站客户端投稿后手动粘贴 BV 号。

</details>

完整 FAQ（TUF 字段、登录排查、数据兼容等）见[使用指南](docs/GUIDE.md#faq)。

---

<a id="docs"></a>
## 文档与许可

| 文档 | 内容 |
| --- | --- |
| [使用指南](docs/GUIDE.md) | 界面导览、第一次使用、判定与准度、文案模板、数据位置、完整 FAQ、已知边界与安全声明 |
| [开发指南](docs/DEVELOPMENT.md) | 仓库结构、测试、打包、自检与开源发布前检查 |
| [更新日志](CHANGELOG.md) | 从 v0.4.0 到当前版本的全部更新记录 |
| [安全策略](SECURITY.md) | 支持范围、漏洞报告方式与威胁模型 |
| [第三方组件与许可](THIRD_PARTY_NOTICES.md) | 依赖版本、许可证清单、许可证全文位置与 PySide6 / Qt 的 LGPLv3 说明 |
| [许可证](LICENSE) | MIT |

- 所有历史、草稿、设置都在本机；工具不发送遥测，也不保存账号密码。
- 本项目采用 **MIT** 许可证。PySide6 以 **LGPLv3** 使用（未修改、动态链接），其源码获取与替换 / 重新链接方式见[第三方组件与许可](THIRD_PARTY_NOTICES.md)。
- 作者：**DeanClock**
