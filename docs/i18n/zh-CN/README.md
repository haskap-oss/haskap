<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="../../../README.md">English</a> ·
  <b>简体中文</b> ·
  <a href="../es/README.md">Español</a> ·
  <a href="../hi/README.md">हिन्दी</a> ·
  <a href="../pt-BR/README.md">Português (Brasil)</a> ·
  <a href="../fr/README.md">Français</a> ·
  <a href="../ja/README.md">日本語</a> ·
  <a href="../ko/README.md">한국어</a> ·
  <a href="../de/README.md">Deutsch</a> ·
  <a href="../he/README.md">עברית</a> ·
  <a href="../ar/README.md">العربية</a> ·
  <a href="../id/README.md">Bahasa Indonesia</a> ·
  <a href="../ru/README.md">Русский</a> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">本文是英文文档 <a href="../../../README.md">README.md</a> 的译文；两者如有出入，以英文版为准。</p>

<p align="center">
  在你自己的 Linux 或 Mac 电脑上原样运行流行的开源 AI 智能体和工作流，
  每一个都处在同一套管控之下：独立的沙箱、你设定的消费上限，
  并且在你批准之前什么都不会保留。
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha 版。** Haskap 可在 Linux 和 macOS 上运行。请预期会有 bug 和变动。

## 它能做什么

- **一个开源项目目录。** 编程智能体、研究工具、安全扫描器、技能包等等，每一个都固定到某个版本，
  并完全按其作者的设计运行（[目录条目](../../guides/entries.md)）。
- **一场对话。** 描述你想要什么。Haskap 会询问它需要的信息，用已安装的内容提出一份计划，
  并在你按下 Start run（开始运行）时执行。
- **每个条目都受同一套管控。** 每次运行都在沙箱中进行，使用你的连接，不超出你的消费上限，
  有风险的命令会被检查，产出的内容也会被检查。在任何东西被保留之前，由你批准结果
  （[安全](security.md)）。
- **你自己的智能体和工作流。** 让 Haskap 为你经常做的某项工作创建一个智能体，
  然后在任何对话中 @提及 它，或者把它用作工作流中的一个步骤
  （[智能体](../../guides/agents.md)、[工作流](../../guides/workflows.md)）。
- **你的模型。** 在 Settings, Models 中连接 Claude、ChatGPT、Kimi 或 GLM 订阅套餐、GitHub Copilot（实验性）、OpenRouter、API 密钥，或者 Ollama、llama.cpp 这类本地模型服务器（[模型提供商](../../models/providers.md)）。
- **运行的地方。** 可以在这台电脑上、其上的 Linux 虚拟机里，或在 Settings, Machines 中添加的另一台电脑或服务器上运行一个步骤，处处使用同样的管控（[机器](../../guides/machines.md)）。
- **团队。** 与你信任的人共享一段对话，每个人使用各自的 Haskap；主持者的 Haskap 保存计划并执行它（[团队](../../guides/crews.md)）。
- **从你的其他设备。** 在家里或通过 Tailscale 这样的 VPN，用手机或另一台电脑打开 Haskap；工作仍在这台电脑上继续运行（[远程访问](../../install/remote.md)）。
- **每个页面都有帮助。** **?** 按钮根据 Haskap 自己的文档回答有关 Haskap 的问题（[帮助助手](../../guides/help-assistant.md)）。Haskap 的页面提供 16 种语言。

## 安装

在 Linux 上，你需要 x86-64 架构以及 6.12 或更高版本的内核。ARM64 可以从源码运行，但尚未经过端到端验证。
Mac 应用请参见 [macOS](../../install/macos.md)。原生 Windows 支持仍处于实验阶段，需要主动开启；
请参见 [Windows](../../install/windows.md)。

### 桌面应用（.deb）

从 [Releases](https://github.com/haskap-oss/haskap/releases) 下载 `.deb`，然后运行：

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

从应用程序菜单中打开 **Haskap OSS**。首次启动时，它会检查这台电脑，并询问要安装哪种规模
（**Light**、**Medium** 或 **Full**）；在你做出选择之前不会安装任何东西。随后它会请你设置所有者。
卸载方法：`sudo apt remove haskap-desktop`。

### Mac 应用

Mac 应用以原生方式运行，不需要虚拟机。从 [Releases](https://github.com/haskap-oss/haskap/releases)
下载，然后阅读 [macOS](../../install/macos.md)，了解首次打开、在 Mac 上能运行什么以及运行如何被约束。

### 从源码安装

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` 会安装缺少的组件，用固定的哈希值校验每一个下载，并在你的浏览器中打开 Haskap。
你可以随时再次运行它，以继续或修复一次安装。`./setup.sh --required-only` 会跳过目录条目，
`./setup.sh check` 会显示已安装的内容。详情：[入门](../../install/getting-started.md)。

## 首次启动

1. 成为所有者：填写你的 Gmail 地址、一个 Haskap 密码、一个 Gmail 应用专用密码，然后填写
   Haskap 通过电子邮件发给你的验证码（[登录](../../install/access.md)）。
2. 在 **Settings, Models** 中连接一个模型。
3. 在新对话中描述你想要什么。

## 文档

- [入门](../../install/getting-started.md)
- [目录条目](../../guides/entries.md)
- [智能体](../../guides/agents.md) 与 [工作流](../../guides/workflows.md)
- [机器](../../guides/machines.md) 与 [团队](../../guides/crews.md)
- [远程访问](../../install/remote.md)
- [模型提供商](../../models/providers.md) 与 [提供商规则](../../models/providers-policy.md)
- [计费与限额](../../models/billing-and-limits.md)
- [安全](security.md)
- [macOS](../../install/macos.md)
- [Windows（实验性）](../../install/windows.md)
- [故障排除](../../install/troubleshooting.md)
- [全部文档](../../README.md)

## 自由与非自由

Haskap 以及本仓库中 `nonfree_upstream/` 之外的所有内容都是开源的。
许可证不自由的条目（例如仅限非商业用途）放在 `nonfree_upstream/` 中，各自适用其许可证，
计划要使用其中某个条目之前，Haskap 会先征求你的同意。Haskap 的任何功能都不依赖它们。
请参见 [自由与非自由条目](../../guides/entries.md#free-and-non-free-entries)
和 [合规](../../../COMPLIANCE.md)。

许可证：Apache-2.0（[LICENSE](../../../LICENSE)）。[第三方声明](../../../THIRD_PARTY_NOTICES.md)。
