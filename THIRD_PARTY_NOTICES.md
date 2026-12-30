# 第三方组件与许可声明

自 v0.18.2 起，ADOFAI GO 自有内容采用 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE)。软件免费使用，源码公开。许可第 2 条排除 Anthropic 及条款列明的相关主体，修改和再分发须保留相应限制。[v0.18.1 及更早版本的 MIT 授权](https://github.com/DeanClock/ADOFAI-GO/blob/v0.18.1/LICENSE) 以及其他已授予的 MIT 许可保持有效。
本项目依赖并分发下列第三方组件；它们在 `licenses/` 目录下的许可证全文随源码与发行包一同提供。

v0.17.34 沿用 v0.17.25（2026-11-28）实测锁定的组件版本，与 [requirements.txt](requirements.txt)、[requirements-dev.txt](requirements-dev.txt) 一致。

## 运行时组件（随 exe 分发）

| 组件 | 版本 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [PySide6](https://pypi.org/project/PySide6/) | 6.12.0 | LGPL-3.0-only（本项目按 **LGPLv3** 使用） | Qt 界面绑定 |
| [shiboken6](https://pypi.org/project/shiboken6/) | 6.12.0 | LGPL-3.0-only | PySide6 的绑定运行时 |
| Qt 6.12（随 PySide6 分发） | 6.12 | LGPL-3.0-only / GPL / 商业 | GUI、网络、WebEngine 等运行库 |
| [FFmpeg](https://ffmpeg.org/)（随 Qt Multimedia 分发） | 9.0.1 | LGPL-2.1-or-later（本项目按 LGPLv3 使用） | 本地试听和视频取帧 |
| [Playwright](https://pypi.org/project/playwright/) | 1.65.2 | Apache-2.0 | 驱动本机浏览器完成 B 站 / TUF 操作 |
| Node.js（Playwright driver 内置） | 26.13.1 | MIT（附其内置组件声明） | Playwright 驱动运行时 |
| [greenlet](https://pypi.org/project/greenlet/) | 3.5.6 | MIT | Playwright 同步运行时 |
| [typing_extensions](https://pypi.org/project/typing-extensions/) | 4.16.0 | PSF-2.0 | 类型标注兼容层 |
| [setuptools](https://pypi.org/project/setuptools/) | 84.2.1 | MIT | PyInstaller 打包钩子的运行时依赖 |
| [packaging](https://pypi.org/project/packaging/) | 26.3 | Apache-2.0 OR BSD-2-Clause | 版本与元数据解析 |
| Microsoft Visual C++ 运行库（MSVCP140 / VCRUNTIME140） | 随 Python 3.11 分发 | Microsoft 可再发行组件许可 | C 运行时 |
| [requests](https://pypi.org/project/requests/) | 2.34.2 | Apache-2.0 | HTTP 请求 |
| [defusedxml](https://pypi.org/project/defusedxml/) | 0.7.1 | PSF-2.0 | 安全解析本地及下载的 UMM XML |
| [urllib3](https://pypi.org/project/urllib3/) | 2.8.0 | MIT | requests 的传输层 |
| [certifi](https://pypi.org/project/certifi/) | 2026.10.23 | MPL-2.0 | CA 根证书包 |
| [charset-normalizer](https://pypi.org/project/charset-normalizer/) | 3.5.2 | MIT | 响应编码识别 |
| [idna](https://pypi.org/project/idna/) | 3.20 | BSD-3-Clause | 国际化域名 |
| Python 3.11 | 3.11 | PSF-2.0 | 打包版内嵌的 Python 运行时 |
| OpenSSL / libffi / Mesa（随 Python 3.11、Qt 6.12 分发） | 随上游 | Apache-2.0 / MIT / MIT | TLS、ctypes 与软件 OpenGL（opengl32sw.dll） |
| [PyInstaller](https://pypi.org/project/pyinstaller/) | 6.22.3 | GPL-2.0-or-later，附打包引导器例外 | 仅用于生成 exe，见下 |

PyInstaller 的 GPL 只作用于其引导器（bootloader），其许可证附带例外，允许用它打包并分发非自由程序：
EXE 中的项目自有内容适用 MITNC-1.0，第三方组件仍适用各自的许可。

## 开发与测试组件（不随发行包分发）

| 组件 | 版本 | 许可证 |
| --- | --- | --- |
| [pytest](https://pypi.org/project/pytest/) | 9.2.0 | MIT |
| [pytest-timeout](https://pypi.org/project/pytest-timeout/) | 2.4.0 | MIT |
| [bandit](https://pypi.org/project/bandit/) | 1.9.4 | Apache-2.0 |
| [pip-audit](https://pypi.org/project/pip-audit/) | >=2.7 | Apache-2.0 |

## 许可证全文

以下文件均按上游原文保存（仅文件名不同），位于 [`licenses/`](licenses/)：

| 文件 | 许可证 | 覆盖组件 |
| --- | --- | --- |
| [LGPL-3.0.txt](licenses/LGPL-3.0.txt) | GNU Lesser General Public License v3 | PySide6、shiboken6、Qt 6.12 |
| [GPL-3.0.txt](licenses/GPL-3.0.txt) | GNU General Public License v3 | LGPLv3 所引用的基础条款 |
| [Apache-2.0.txt](licenses/Apache-2.0.txt) | Apache License 2.0 | Playwright、requests、OpenSSL |
| [requests-NOTICE.txt](licenses/requests-NOTICE.txt) | Apache-2.0 NOTICE | requests |
| [playwright-NOTICE.txt](licenses/playwright-NOTICE.txt) | Apache-2.0 NOTICE | Playwright |
| [playwright-ThirdPartyNotices.txt](licenses/playwright-ThirdPartyNotices.txt) | 第三方组件声明 | Playwright 内置 npm 组件 |
| [node-LICENSE.txt](licenses/node-LICENSE.txt) | MIT（Node.js 及其内置组件声明） | Node.js（Playwright driver） |
| [greenlet-LICENSE.txt](licenses/greenlet-LICENSE.txt) | MIT | greenlet |
| [typing_extensions-LICENSE.txt](licenses/typing_extensions-LICENSE.txt) | PSF-2.0 | typing_extensions |
| [setuptools-LICENSE.txt](licenses/setuptools-LICENSE.txt) | MIT | setuptools |
| [packaging-LICENSE.txt](licenses/packaging-LICENSE.txt)、[APACHE](licenses/packaging-LICENSE.APACHE.txt)、[BSD](licenses/packaging-LICENSE.BSD.txt) | Apache-2.0 OR BSD-2-Clause | packaging |
| [pytest-timeout-LICENSE.txt](licenses/pytest-timeout-LICENSE.txt) | MIT | pytest-timeout（仅开发） |
| [MPL-2.0.txt](licenses/MPL-2.0.txt) | Mozilla Public License 2.0 | certifi |
| [PSF-2.0.txt](licenses/PSF-2.0.txt) | Python Software Foundation License 2.0 | Python 3.11、typing_extensions |
| [defusedxml-LICENSE.txt](licenses/defusedxml-LICENSE.txt) | PSF-2.0 | defusedxml |
| [urllib3-LICENSE.txt](licenses/urllib3-LICENSE.txt) | MIT | urllib3 |
| [charset-normalizer-LICENSE.txt](licenses/charset-normalizer-LICENSE.txt) | MIT | charset-normalizer |
| [idna-LICENSE.txt](licenses/idna-LICENSE.txt) | BSD-3-Clause | idna |
| [certifi-LICENSE.txt](licenses/certifi-LICENSE.txt) | MPL-2.0 声明（全文见 [MPL-2.0.txt](licenses/MPL-2.0.txt)） | certifi |
| [pyinstaller-COPYING.txt](licenses/pyinstaller-COPYING.txt) | GPL-2.0-or-later + 引导器例外 | PyInstaller |
| [LicenseRef-Qt-Commercial.txt](licenses/LicenseRef-Qt-Commercial.txt) | Qt 商业许可引用 | 仅作说明，本项目不使用商业许可 |

> 说明：libffi 与 Mesa（`opengl32sw.dll`）以 MIT 发布，随 Python 3.11 / Qt 6.12 分发、未做修改，
> 完整文本见上游仓库（<https://github.com/libffi/libffi>、<https://www.mesa3d.org/>）。
> Playwright 内置 npm 组件的逐文件许可清单位于其 driver 包的 `lib/*.js.LICENSE` sidecar 文件，随 exe 一并分发。

## FFmpeg 多媒体运行库

本应用使用 FFmpeg 项目的代码，版权归 FFmpeg 开发者所有。Windows 发行包使用 Qt Multimedia 提供的动态库
avcodec-63、avformat-63、avutil-61、swresample-7、swscale-10。本项目未修改这些库。
许可全文见 [LGPLv3](licenses/LGPL-3.0.txt) 和 [GPLv3](licenses/GPL-3.0.txt)。
对应版本源码可从 [FFmpeg 9.0.1](https://ffmpeg.org/releases/ffmpeg-9.0.1.tar.xz) 获取。
可调用 avcodec_configuration() 查看随附库的构建参数。可在源码环境中使用 ABI 兼容的自行编译版本替换
PySide6 目录中的相应动态库，按下方说明运行或重新打包。允许为调试这些修改进行反向工程。

## PySide6 / Qt 的 LGPLv3 说明

本项目以 **LGPLv3**（`LGPL-3.0-only`）使用 PySide6 6.12.0 及其附带的 Qt 6.12 运行库，
**没有修改** PySide6 或 Qt 的源代码，也没有静态链接；PySide6 的扩展模块在运行时动态加载 Qt 动态库。
随 exe 分发的是 PyPI 上原样的 PySide6 / shiboken6 wheel 内容。

### 如何获取对应源码

- PySide6 6.12.0 源码（sdist）：<https://pypi.org/project/PySide6/6.12.0/#files>
- shiboken6 6.12.0 源码（sdist）：<https://pypi.org/project/shiboken6/6.12.0/#files>
- Qt 6.12 源码与版本归档：<https://download.qt.io/official_releases/qt/>
- Qt 源码在线浏览与克隆：<https://code.qt.io/>

如果上述上游地址不可用，可在本仓库提交 Issue 索取对应的第三方源码副本。

### 如何替换或重新链接 PySide6 / Qt

- **从源码运行**：按 [README](README.md#quickstart) 的源码步骤安装依赖后，用你自己的 PySide6 构建替换原有版本
  （例如 `python -m pip install <你的 PySide6 wheel>`），再执行 `python run.py`，即可以修改后的 Qt 运行本应用。
- **使用打包版**：exe 把 PySide6 / Qt 一并封装在单个文件中，无法原地替换其中的动态库。
  如需使用自己编译或修改的 PySide6 / Qt，请按 [开发指南](docs/DEVELOPMENT.md) 从源码重新打包（`.\build.ps1`）：
  先安装替换后的 PySide6，再重新构建即可。
- 本应用不校验、不锁定所加载的 PySide6 / Qt 动态库，允许替换或重新链接这些库，以及为调试这些修改而进行反向工程。MITNC-1.0 的限制不适用于第三方库，也不限制 LGPL 保障的上述权利。

Qt 同时提供商业许可，本项目不涉及，`licenses/LicenseRef-Qt-Commercial.txt` 仅用于保留 PySide6 wheel 中的原始引用。
