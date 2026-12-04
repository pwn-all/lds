<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo-light.svg" alt="Local Device Studio" width="520">
  </picture>
</p>

<p align="center"><b>基于真实设备采集构建的浏览器配置文件。</b><br>
在你自己的机器上运行 Windows、macOS、Android 和 iPhone 身份，每个值都在引擎内部设置。</p>

<p align="center">
  <a href="LICENSE"><img alt="许可证：MIT" src="https://img.shields.io/badge/licence-MIT-2ea44f"></a>
  <a href="native/chromium/README.md"><img alt="LDS Chromium 158.0.8127.107" src="https://img.shields.io/badge/Chromium-158.0.8127.107-1a73e8"></a>
  <a href="native/webkit/README.md"><img alt="LDS WebKit 2.54.4" src="https://img.shields.io/badge/WebKit-2.54.4-7b3fe4"></a>
  <a href="#快速开始"><img alt="Linux、Windows 11+、Apple Silicon 上的 macOS" src="https://img.shields.io/badge/runs%20on-Linux%20%C2%B7%20Windows%2011%2B%20%C2%B7%20macOS%20arm64-555"></a>
  <img alt="无云端、无账号、无遥测" src="https://img.shields.io/badge/cloud-none-0a7f5a">
</p>

<p align="center"><a href="#快速开始">快速开始</a> · <a href="docs/GUIDE.md">指南</a> ·
<a href="docs/COMPARISON.md">对比</a> · <a href="https://github.com/pwn-all/lds-capture">lds-capture</a> ·
<a href="README.md">English</a> · <a href="README.ru.md">Русский</a> · <b>简体中文</b></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/profiles-dark.png">
    <img src="docs/screenshots/profiles.png" alt="LDS：Windows、macOS、Android 和 iPhone 配置文件列表，及其构建和网络" width="900">
  </picture>
</p>

**Local Device Studio（LDS）** 是一个本地浏览器配置文件工作室。用真实手机、平板或电脑自带的浏览器采集一次，LDS
就会构建出一个读起来就像那台设备的配置文件：Chrome 身份使用 **LDS Chromium 158.0.8127.107**，Safari 和 iPhone
身份使用 **LDS WebKit 2.54.4**。所有值都在引擎内部原生设置，不注入任何 JavaScript。每个配置文件都有自己的网络，
报告逐行说明哪些已应用、哪些无法应用。一切都在你的机器上运行：无需厂商账号，无云端，无遥测。

## 功能

<table>
<tr>
<td width="50%" valign="top">

### 📱 来自真实设备的身份
- **Windows** 和 **macOS** 上的 Chrome、**macOS Safari**、**Android** Chrome、**iPhone** 上的 Safari 和 iOS 版 Chrome
- 由设备采集构建：屏幕与窗口、触控、传感器、字体、编解码器、图形、音频、语音、键盘、媒体设备；也可以从模板创建
- 图形、声音和文字输出符合设备类别，而不只是字符串
- 你自己的 Apple 和 Microsoft 字体只用于对应操作系统的身份

</td>
<td width="50%" valign="top">

### 🔬 Device Lab
- 通过局域网、文件采集设备，或导入 [lds-capture](https://github.com/pwn-all/lds-capture)（独立应用形式的采集页）
  的导出
- 快照不会改变；更改的设置会成为新的配置文件
- 会话报告：请求了什么、页面观测到什么，有差异时标出 `MISMATCH` 或带原因的 `UNSUPPORTED`
- 与设备对比的基准测试，配置文件速度与设备匹配

</td>
</tr>
<tr>
<td valign="top">

### 🌐 每个配置文件一个网络
- 所有平台都支持 Direct、HTTP(S)、SOCKS4a、支持 UDP 的 SOCKS5、SSH；Linux 上支持带 kill switch 的 WireGuard 和
  OpenVPN
- WebRTC 和 QUIC 走配置文件的路由；不暴露本地地址
- 时区、语言和位置可以跟随代理出口
- 内置检查：出口 IP、IPv6、DNS 解析器、WebRTC 和时区

</td>
<td valign="top">

### 🛡️ 默认保护隐私
- 使用设备的图形身份，绝不使用主机的
- 可选的 canvas、WebGL 和音频导出的每配置文件噪声
- 跟踪器拦截、Global Privacy Control、Do Not Track、去除跟踪参数
- 第三方 Cookie 拦截、带密码的配置文件；受保护内容默认关闭，除非配置文件允许

</td>
</tr>
<tr>
<td valign="top">

### 🤖 为 AI 智能体而建
- MCP 服务器（HTTP 和 stdio），适用于 Claude Code、Codex、Qwen Code、Cursor；同样的工具以 OpenAI 风格函数提供给
  其他模型；Python、Node 和 Rust SDK，REST API 和 CLI
- 通过带认证的连接使用 Playwright 和 Puppeteer，不开放调试端口
- 可交接给人的 Live View、可分享的查看链接、流程录制
- 按设备类别以人的节奏输入和移动指针

</td>
<td valign="top">

### 🔍 诚实且开放
- 每个参数都说明是否已应用；不会悄悄丢弃任何内容
- 配置文件启动前校验引擎构建的校验和；从不使用原版 Chrome
- 全部开源：服务器、界面、引擎改动、构建脚本和测试
- 所有平台都有虚拟摄像头（照片、视频、测试图、直播流）、麦克风和扬声器

</td>
</tr>
</table>

<table>
<tr>
<td width="50%"><img src="docs/screenshots/profile-device.png" alt="配置文件编辑器：设备的屏幕、平台、CPU、内存、触控和位置"></td>
<td width="50%"><img src="docs/screenshots/live-view.png" alt="运行中配置文件的 Live View"></td>
</tr>
<tr>
<td align="center"><sub>配置文件编辑器：身份的设备值</sub></td>
<td align="center"><sub>Live View：观看、接管、交还给智能体</sub></td>
</tr>
</table>

更多截图（浅色和深色）：[docs/SCREENSHOTS.md](docs/SCREENSHOTS.md)。

## 工作原理

```mermaid
flowchart LR
  A["📱 你的设备<br/>采集页或 lds-capture"] --> B["快照"]
  B --> C["配置文件"]
  N["🌐 配置文件网络<br/>代理 · SSH · WireGuard · OpenVPN"] --> D
  N --> E
  C --> D["LDS Chromium 158"]
  C --> E["LDS WebKit 2.54"]
  D --> R["📋 报告<br/>请求 · 观测 · 已应用"]
  E --> R
```

Chrome 身份作为浏览器配置文件运行在 LDS Chromium 上。Safari 和 iPhone 身份作为 Device Lab 会话运行在 LDS WebKit
上，支持 Live View 和智能体控制。两个引擎都由你从本仓库构建：[native/chromium](native/chromium/README.md)、
[native/webkit](native/webkit/README.md)。

## 平台

| | Linux | Windows 11+ | macOS（Apple Silicon） |
|---|:---:|:---:|:---:|
| Chrome 身份：Windows、macOS、Android、iPhone 布局 | ✅ | ✅ | ✅ |
| Safari 和 iPhone 身份 | ✅ | ✅ | ✅ |
| Device Lab：采集、配置文件、会话、报告 | ✅ | ✅ | ✅ |
| Live View、智能体（MCP、REST、CLI、Playwright/Puppeteer） | ✅ | ✅ | ✅ |
| 代理和 SSH，经由它们的 WebRTC 和 QUIC，网络检查 | ✅ | ✅ | ✅ |
| 跟踪器拦截和隐私保护 | ✅ | ✅ | ✅ |
| 虚拟摄像头：照片、视频、测试图、直播流 | ✅ | ✅ | ✅ |
| 虚拟麦克风和扬声器 | ✅ | ✅ | ✅ |
| 每个身份使用自己的字体 | ✅ | ✅ | ✅ |
| 浏览器窗口显示在你的桌面上 | ✅ | ✅ | ✅ |
| 带 kill switch 的配置文件网络隔离、WireGuard、OpenVPN | ✅ | — | — |
| 其他应用可见的虚拟摄像头；在配置文件中使用主机自己的摄像头 | ✅ | — | — |
| Android Emulator 配置文件 | ✅（KVM） | 尚未测试 | 尚未测试 |

## 对比

2026-11-29 至 2026-12-02 在 Windows 和 macOS 主机上的实测：每个产品针对该设备类别的默认身份，在四个公开检测站点和
谎言探针上的结果。完整表格、方法和说明：[docs/COMPARISON.md](docs/COMPARISON.md)（英文）。

| 产品 | 引擎 | Windows | macOS | Android | iPhone | 谎言探针 | 源代码 |
|---|---|:---:|:---:|:---:|:---:|:---:|---|
| **LDS** | Chromium 158.0.8127.107、WebKit 2.54 | 🟢 🟢 100 | 🟢 🟢 100 | 🟢 🟢 100 | Safari 🟢 ⚪ 100、iOS 版 Chrome 🔴¹ ⚪ 100 | 所有身份均干净 | 开源，自行构建 |
| Multilogin X | Mimic 157.4 | 🔴 🟢 100 | 🔴 🔴 90² | 所测套餐不提供 | — | 有标记 | 闭源 |
| GoLogin | Orbita 157.0.8103.39 | 🟢 🟢 100 | 🟢 🔴 100 | 🟢 🔴 95 | — | 有标记 | 闭源 |
| AdsPower | SunBrowser 157.0.8103.15 | 🔴 🟢 100 | 🟢 🟢 100 | 🟢 ⚪ 100 | iOS 版 Chrome ⚪ 🔴 100 | 有标记 | 闭源 |
| Dolphin{anty} | Anty 158.0.8127.89 | 🔴 🔴 100 | 🟢 🔴 90² | — | — | 有标记 | 闭源 |
| Kameleo | Chroma 158.0.8127.37 | 🔴 🔴 95 | 🔴 🔴 90² | 🟢 🟢 95 | Safari 🟢 ⚪ 100 | 有标记 | 闭源 |
| Octo Browser | Octium 158.0.8127.37 | 🟢 🟢 95 | 🟢 🔴 90² | 🟢 🟢 95 | — | 桌面端干净 | 闭源 |
| Undetectable | Chromium 158.0.8127.37 | 🟢 🟢 90 | 🟢 🔴 100 | ⚪ 🟢 100 | iOS 版 Chrome 🟢 ⚪ 100 | 有标记 | 闭源 |
| Linken Sphere | ls.exe 158.0.8127.43 | 🟢 🟢 95 | 🟢 🔴 90² | 所测套餐不提供 | 所测套餐不提供 | 桌面端干净 | 闭源 |
| Fury | 158.0.8127.89 | 🟢 🟢 100 | 🟢 🔴 100 | 🟢 🟢 100 | — | 有标记（噪声） | 补丁开源，引擎为二进制 |
| Donut Browser | Wayfern 156.0.8078.86 | 🟢 🟢 100 | 所测套餐不提供 | 所测套餐不提供 | 所测套餐不提供 | 有标记 | 应用开源，引擎闭源 |

<sub>单元格：iphey · Pixelscan · BrowserScan 分数（%）。🟢 一致，🔴 被标记，⚪ 无结论，— 无此身份。谎言探针：页面读取的值
彼此是否一致。¹ 使用 iOS 版 Chrome 的真实 iPhone 得到相同的 iphey 结论。² 因竞品会话中途
更换出口被扣 5 分，属于该次运行的偶然结果。检测站点的结论说明不了太多；LDS 不承诺不可检测。</sub>

## 快速开始

LDS 没有安装程序或签名应用：你需要用本仓库中的构建脚本从源码构建两个引擎，然后用 pip 安装服务器。构建需要数小时
（仅 Chromium 在 8 核上约 4 小时、25 GB 磁盘），更新后的重新构建需要几分钟到一小时。

所有操作系统都需要：Python 3.12+、Node.js 20+（用于 Web 界面）、Git，以及下面对应系统的构建工具。

<details open>
<summary><b>Ubuntu 26.04</b>（参考平台）</summary>

```sh
git clone https://github.com/pwn-all/lds lds && cd lds
native/chromium/build.sh ~/chromium-build /opt/lds-chromium-158.0.8127.107      # 8 核约 4 小时
sudo native/webkit/build.sh        # Safari 和 iPhone 身份：下载 Debian 的 webkit2gtk 2.54.4，约 10 CPU 小时
sudo apt install python3-venv ffmpeg fontconfig xvfb wireguard-tools openvpn nftables iproute2
(cd frontend && npm ci && npm run build)
python3 -m venv ~/.local/share/lds-venv && ~/.local/share/lds-venv/bin/pip install '.[tls]'
~/.local/share/lds-venv/bin/lds doctor     # 检查构建、沙箱、网络工具、字体
~/.local/share/lds-venv/bin/lds serve      # http://127.0.0.1:8765，打印一次性设置链接
```

配置文件网络隔离、WireGuard、OpenVPN 和系统级虚拟摄像头需要特权助手；Ubuntu 上浏览器沙箱需要 AppArmor 配置：
[docs/INSTALL.md](docs/INSTALL.md)（英文）。

</details>

<details>
<summary><b>Fedora / Fedora Silverblue</b></summary>

Linux 构建脚本使用 Ubuntu 26.04 的库：请在 Ubuntu 26.04 的 `toolbox` 或 `distrobox` 中构建，然后在主机上从
`/var/opt` 和主目录运行 LDS（不提供其他应用可见的摄像头）。

```sh
toolbox create --distro ubuntu --release 26.04 lds-build && toolbox enter lds-build
# 在容器内：执行上面 Ubuntu 的步骤，直到 `lds serve`
```

</details>

<details>
<summary><b>Windows 11+</b></summary>

Visual Studio 2026（Build Tools），包含“使用 C++ 的桌面开发”和 ATL，Git、Python 3.12+ 和 Node.js；Chromium 源码约
30 GB。

```bat
git clone https://github.com/pwn-all/lds lds && cd lds
powershell -File native\chromium\win\setup.ps1 -Root C:\cr
native\chromium\win\build.cmd C:\cr 16 %ProgramData%\LDS\lds-chromium-158.0.8127.107
rem LDS WebKit：先完成辅助构建，见 native\webkit\README.md
powershell -File native\webkit\win\setup.ps1 -Src C:\wk\WebKit
native\webkit\win\build.cmd C:\wk\WebKit 16
py native\webkit\win\manifest.py C:\wk\WebKit
set LDS_WEBKIT_PREFIX=C:\wk\WebKit\WebKitBuild\Release
cd frontend && npm ci && npm run build && cd ..
py -3.12 -m venv %LOCALAPPDATA%\lds-venv && %LOCALAPPDATA%\lds-venv\Scripts\pip install .[tls]
%LOCALAPPDATA%\lds-venv\Scripts\lds serve
```

前提条件和构建结果位置：[native/chromium](native/chromium/README.md#windows-11)、
[native/webkit](native/webkit/README.md#windows-11)。

</details>

<details>
<summary><b>Apple Silicon 上的 macOS</b></summary>

Xcode（不仅是 Command Line Tools）、Python 3.12+ 和 Node.js。不支持 Intel Mac。

```sh
git clone https://github.com/pwn-all/lds lds && cd lds
native/chromium/mac/build.sh ~/cr 6 ~/Library/Application\ Support/LDS/lds-chromium-158.0.8127.107
(cd frontend && npm ci && npm run build)
python3 -m venv ~/.local/share/lds-venv && ~/.local/share/lds-venv/bin/pip install '.[tls]'
~/.local/share/lds-venv/bin/lds serve
```

macOS 上用于 Safari 身份的 LDS WebKit：[native/webkit](native/webkit/README.md#macos-apple-silicon)。

</details>

然后打开打印出的链接，创建管理员，在 **Device Lab → Capture** 中采集设备（或导入 lds-capture 的导出），并据此构建
配置文件。分步说明：[docs/GUIDE.md](docs/GUIDE.md)。

## 须知

- **不是隐身工具，也不是匿名工具。** 每个配置文件是一个一致的身份。LDS 复现它能测量的内容，并说明它做不到的部分；
  它从不声称自己*就是*那台物理设备。
- **由你构建。** 不发布二进制文件、安装程序或签名应用；构建脚本固定并校验每一个输入。
- **有些东西仍来自主机。** 主机没有的图形硬件以软件渲染；在 Mac 主机上无法准确复现 Windows 身份：请在 Linux 或
  Windows 上运行。报告会标出每一行此类情况。
- **字体需自备。** LDS 不提供 Apple 或 Microsoft 字体：`lds fonts import PATH...` 会复制你自己的文件（来自你的 Mac
  或 Windows 电脑）；其许可由你负责。在 macOS 26+ 上还请导入
  `/System/Library/PrivateFrameworks/FontServices.framework/Resources/Reserved/PingFangUI.ttc`（中文文字）。
- **文档**为英文；完整结果和说明见[对比](docs/COMPARISON.md)。

## 文档

| | |
|---|---|
| [安装](docs/INSTALL.md) · [指南](docs/GUIDE.md) · [配置](docs/CONFIGURATION.md) · [故障排除](docs/TROUBLESHOOTING.md) | 安装与日常任务 |
| [API](docs/API.md) · [AI 智能体](docs/AGENTS.md) | REST、MCP、SDK |
| [构建 Chromium](native/chromium/README.md) · [构建 WebKit](native/webkit/README.md) | 两个引擎，按平台 |
| [对比](docs/COMPARISON.md) · [截图](docs/SCREENSHOTS.md) | LDS 与其他工具；界面 |
| [安全](SECURITY.md) · [开发](docs/DEVELOPMENT.md) | 报告漏洞；测试与贡献 |
| [lds-capture](https://github.com/pwn-all/lds-capture) | 独立应用形式的采集页：GitHub Pages 或你自己的服务器 |

## 免责声明

LDS 仅用于合法的研究、测试、教育和隐私保护。它以源代码形式发布，不附带任何担保，你独自对如何构建和使用它负责；
第三方名称是其所有者的商标，测试结果仅描述特定日期的特定测试。如果你采集他人的设备数据，你就是这些数据的控制者。
使用前请阅读完整的 [DISCLAIMER.md](DISCLAIMER.md)（英文）。

## 许可证

MIT，见 [LICENSE](LICENSE)。第三方组件及其条款：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
