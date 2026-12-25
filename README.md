<div align="center">

<img src="docs/brand-banner.png" width="100%" alt="ADOFAI GO · 模块化工具箱与个性化工作台">

用 ADOFAI GO 管理《冰与火之舞》谱面，在线找新关卡，配置模组，录制和分享通关视频。<br>
只想玩谱？选「轻量游玩」，不用登录，也不用投稿。

**[国内下载 ZIP](https://cnb.cool/DeanClock/ADOFAI-GO/-/releases)**　·　**[GitHub 下载 EXE](https://github.com/DeanClock/ADOFAI-GO/releases/latest)**　·　[快速上手](docs/QUICKSTART.md)　·　[反馈问题](https://github.com/DeanClock/ADOFAI-GO/issues/new/choose)

Windows 10 / 11　·　**v0.18.3 Beta**　·　非官方项目　·　[许可](LICENSE)

</div>

![轻量游玩模式的浅色首页，侧栏只保留首页、谱面库和设置](docs/home-light.png)

[下载与安装](#download) · [选择常用功能](#features) · [第一次导入谱面](#quickstart) · [界面预览](#screenshots) · [常见问题](#faq) · [更新日志](CHANGELOG.md)

<a id="download"></a>
## 下载与安装

| 下载渠道 | 选哪个文件 | 如何运行 |
| --- | --- | --- |
| [国内 CNB](https://cnb.cool/DeanClock/ADOFAI-GO/-/releases) | 最新版本的 Windows 分发 ZIP，免登录下载 | 完整解压到可写目录，双击 `ADOFAI GO.exe` |
| [GitHub Releases](https://github.com/DeanClock/ADOFAI-GO/releases/latest) | 展开 **Assets**，选以 `.exe` 结尾的文件 | 直接双击，无需解压 |

两种方式都不用安装 Python。GitHub 上的 `licenses.zip` 是许可材料，`.sha256` 用于校验文件，`Source code` 是源码。

**已有旧版？** 建议先在「设置 → 数据安全」备份，再到「设置 → 更新与关于」检查更新。默认优先使用 CNB，必要时回退到 GitHub。使用 v0.17.x 或更早版本的玩家请先[升级到已修复压缩包扫描问题的版本](CHANGELOG.md)，再扫描谱面目录。

<a id="features"></a>
## 你想用它做什么？

首次打开时选择一组常用功能。之后随时可以在「设置 → 功能与个性化」调整。

| 我想…… | 选这个预设 | 可以从这里开始 |
| --- | --- | --- |
| 玩电脑里已有的谱面 | **轻量游玩** | 导入目录，按难度筛选，建合集或随机抽谱 |
| 找新谱、装模组 | **谱面探索** | 在「在线 TUF」搜索下载，或到「模组」管理 UMM 与模组 |
| 录制通关、准备文案 | **视频创作** | 联动 OBS 录制，在工作台添加视频和封面，预览文案 |
| 把通关记录分享出去 | **完整体验** | 开启全部功能，按需选择仅投 B 站或 B 站与 TUF 双投 |

### 按习惯安排首页

从本地谱面、在线找谱、模组管理、视频创作和投稿发布五组功能中按需选择。启用投稿时也需要视频创作。停用功能会保留已有数据。

把最常用的操作放到首页，最多六项。还可以调整侧栏顺序、排列或隐藏首页区块。只想玩谱时，让「启动游戏」和「本地谱面」排在最前面。经常录视频时，把「工作台」和「文案预览」加回来。

<details>
<summary>查看首次使用时的功能选择界面</summary>

![选择常用功能和排列首页操作](docs/choose.png)

</details>

<a id="quickstart"></a>
## 第一次导入谱面

1. 选择「轻量游玩」，点击「开始使用」。
2. 打开「谱面库 → 本地谱面」，点击「导入本地目录」，选择存放谱面的文件夹。
3. 扫描结束后，在列表中双击谱面或按 Enter 查看详情。

想直接从谱面库开打？先启用「模组管理」，在「模组 → UMM 与本地模组」检查 Bridge 状态。首次安装或更新后，完全重启游戏，再从谱面库选择「在游戏中打开」。

[更多操作指引](docs/QUICKSTART.md) · [完整使用指南](docs/GUIDE.md)

<a id="screenshots"></a>
## 界面预览

开启完整体验后，可以从首页继续处理草稿和下载任务。深浅主题与功能选择相互独立。以下界面及上方首页使用示例数据。

![完整体验的深色首页，显示常用操作、谱面统计和待续办](docs/home-dark.png)

| 本地谱面库 | 视频文案与发布 |
| :---: | :---: |
| [![按难度、合集和状态筛选谱面](docs/library-local-dark.png)](docs/library-local-dark.png) | [![核对封面、标题、简介与常用词条](docs/workspace-publish-dark.png)](docs/workspace-publish-dark.png) |
| 查看谱面信息、匹配 TUF 编号、预览磁盘整理计划 | 按模板生成文案，发布前逐项检查 |

<details>
<summary>找谱、游戏联动和投稿还能做什么？</summary>

- **在线找谱**　按关键词、难度、标签等筛选 TUF 谱面。下载任务可取消、重试，中断后可手动继续。
- **谱面分析**　读取 `.adofai`、`.ard`、`.zip` 和 `.adozip`，查看 BPM、物量和事件。
- **游戏联动**　管理 UMM 与本地模组，通过 Bridge 打开谱面，配置游戏内唤起快捷键。
- **创作与投稿**　依次准备视频与封面、谱面与成绩、文案与发布。录入判定后检查准度与物量，复用已有信息准备双投。预览不会自动发布。
- **投稿续办**　若已上传但缺少 BV 号，先在 B 站稿件管理核对，再回到工作台补填，避免重复上传。

</details>

<a id="faq"></a>
## 常见问题

**为什么找不到某个页面？**<br>
侧栏随启用的功能变化。到「设置 → 功能与个性化」检查对应功能。只使用本地谱面时无需登录，投稿时再登录相应平台。

**导入会移动原文件吗？**<br>
常规扫描建立本地索引。开启自动解压时会写出解压文件并保留原包。「磁盘整理」会移动文件，请先核对预览再确认。移除库内索引不会删除原谱面。

**设置、谱面库和草稿保存在哪里？**<br>
普通模式在 `%APPDATA%\AdofaiTufBridge\`。程序旁有 `portable.txt` 时，使用同目录下的 `ADOFAI GO 数据\`。更换下载渠道或移动程序前，请先确认数据目录并备份。个人备份不包含谱面媒体和登录态。

**Windows 阻止运行怎么办？**<br>
先核对下载来源、版本和校验值。来源不明或校验不一致时请勿运行。需要帮助时，提供拦截提示和软件版本，避免公开个人路径。

[更多常见问题与登录排查](docs/GUIDE.md#faq)

## 帮助与反馈

在遇到问题的页面按 **F1**，选择「反馈问题」或「功能建议」，复制模板后到 [GitHub Issues](https://github.com/DeanClock/ADOFAI-GO/issues) 搜索或提交。环境摘要默认关闭，软件不会代发。

公开前请检查截图与文字，移除账号、个人路径、登录信息和备份内容。安全漏洞请按[安全策略](SECURITY.md)处理。

## 开发与许可

从源码运行需要 Python 3.11+ 和 PySide6，详见[开发指南](docs/DEVELOPMENT.md)。本项目由 DeanClock 维护，与《冰与火之舞》（A Dance of Fire and Ice）、B 站及 TUF 官方无隶属关系。

自 v0.18.2 起，ADOFAI GO 自有内容采用 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE)。软件免费使用，源码公开。许可第 2 条排除 Anthropic 及条款列明的相关主体，修改和再分发须保留相应限制。[v0.18.1 及更早版本的 MIT 授权](https://github.com/DeanClock/ADOFAI-GO/blob/v0.18.1/LICENSE) 以及其他已授予的 MIT 许可保持有效。第三方组件分别适用各自的许可，详见[第三方组件与许可](THIRD_PARTY_NOTICES.md)。
