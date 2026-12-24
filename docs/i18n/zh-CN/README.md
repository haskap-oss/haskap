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
  一座开源软件工厂：最好的开源 AI 项目，各自用在它最擅长的那部分工作上，
  串成一条从你的想法到已合并拉取请求的流水线。它们在你自己的电脑上原样运行，
  每一个都处在同一套管控之下：沙箱、你设定的消费上限，并且在你批准之前什么都不会保留。
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha 版。** Haskap 可在 Linux 和 macOS 上运行。请预期会有 bug 和变动。

## 它能做什么

把软件做好需要很多步骤：打磨想法、制定计划、编写代码、测试、扫描安全问题、评审，再到发布。
一体化工具能把其中几步做好，其余的只是顺带一做。Haskap 把每一步交给专为这一步打造、
已被许多人使用和检验过的开源项目，并把它们串成一条流水线，由你在一场对话中运行。

- **在运行任何东西之前先聊清楚。** 开启一场对话，@提及 智能体，先检验这个想法：Critic、**Red team**、
  **Assumption auditor**、**Novelty analyst** 和 Reviewer，或者你自己创建的智能体。
  在你开口之前，什么都不会开始（[智能体](../../guides/agents.md)）。
- **用目录搭出的计划。** 描述你想要什么。Haskap 会询问它需要的信息，并从 113 个目录条目中提出一个工作流：
  编程智能体（OpenCode、Codex、OpenHands、Aider 等）、安全扫描器（Trivy、Gitleaks、OSV-Scanner、Opengrep）、
  研究、文档和媒体工具，以及技能包。每一个都固定到某个版本，并完全按其作者的设计运行
  （[目录条目](../../guides/entries.md)）。
- **从想法到已合并的拉取请求。** 一次运行会构建改动、运行测试、检查它，并交给另一个模型家族的模型评审。
  你批准之后，Haskap 会打开拉取请求，并跟进它的检查和评审，直到你合并。检查失败时会提供
  **修复**（[工作流](../../guides/workflows.md)）。
- **每个工具都受同一套管控。** 每个条目都在自己的沙箱中运行，使用你的连接，不超出同一个消费上限，
  有风险的命令会被检查，产出的内容也会被检查。在你批准之前，什么都不会保留（[安全](security.md)）。
- **你自己的智能体和工作流。** 让 Haskap 为你经常做的某项工作创建一个智能体，或者保存一个你喜欢的工作流。
  在任何对话中 @提及 你的智能体，把它们用作步骤，并通过导出或导入智能体和工作流来分享它们。
- **你的模型，你的机器。** 使用 Claude、ChatGPT、GitHub Copilot、Kimi 或 GLM 订阅套餐、API 密钥、OpenRouter
  或本地模型（[模型提供商](../../models/providers.md)）。在这台电脑上、它上面的虚拟机（VM）中，
  或你添加的另一台机器上运行（[机器](../../guides/machines.md)）。
- **任何人都可以添加项目。** 目录通过拉取请求不断壮大：作为条目加入的开源项目会立即获得沙箱、限额、
  模型连接和工作流（[参与贡献](CONTRIBUTING.md)）。

## 安装

在 Linux 上，你需要 x86-64 架构以及 6.12 或更高版本的内核。ARM64 可以从源码运行，但尚未经过端到端验证。
Mac 应用请参见 [macOS](../../install/macos.md)。原生 Windows 支持仍处于实验阶段，无需 Docker、WSL 或虚拟机；
请参见 [Windows](../../install/windows.md)。

### 桌面应用（.deb）

从 [Releases](https://github.com/haskap-oss/haskap/releases) 下载 `.deb`，然后运行：

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

也可以在源代码检出目录中运行 `make deb` 自行构建；请参见[构建安装包](../../install/desktop-app.md#build-the-packages)。

从应用程序菜单中打开 **Haskap OSS**。首次启动时，它会检查这台电脑，并询问要安装哪种规模
（**Light**、**Medium** 或 **Full**）；在你做出选择之前不会安装任何东西。随后它会请你设置所有者。
卸载方法：`sudo apt remove haskap-desktop`。

[安装规模](../../install/sizes.md)列出了每种规模包含的条目和各自占用的磁盘空间。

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
`./setup.sh status` 会显示已安装的内容。详情：[入门](../../install/getting-started.md)。

## 首次启动

1. 成为所有者：填写你的 Gmail 地址、一个 Haskap 密码、一个 Gmail 应用专用密码，然后填写
   Haskap 通过电子邮件发给你的验证码（[登录](../../install/access.md)）。
2. 在 **Settings, Models** 中连接一个模型。
3. 在新对话中描述你想要什么。

## 批准模式

在保留任何东西之前，Haskap 会检查一次运行做出的结果。批准模式决定它在不问你的情况下能做多少。在发送按钮旁的标签中选择；默认是 **询问**。

| | **询问** | **检查通过** | **全自动** |
|---|---|---|---|
| 保留一次运行做出的结果 | 询问你 | 所有检查都通过就保留，否则询问 | 保留，并告诉你检查发现了什么 |
| 在运行过程中更改它的计划 | 询问你 | 询问你 | 直接更改，并在对话中说明 |
| 提高一次运行的消费上限，或它的计划可更改的次数 | 询问你 | 询问你 | 在剩余工作值得时提高，并说明 |
| 推送到 GitHub | 询问你 | 询问你 | 询问你 |
| 风险评级为 **极高** 的操作：会发布内容、付款或无法撤销的操作 | 询问你 | 询问你 | 询问你 |

在任何模式下，目标和最后的检查都保持不变，你每天的 API 密钥消费上限也照常有效。新模式适用于此后检查完成的每一次运行（[Haskap 如何推进一次运行](../../guides/workflows.md#haskap-drives-the-run)）。

## 文档

- [入门](../../install/getting-started.md)
- [目录条目](../../guides/entries.md)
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
和 [合规](../../reference/compliance.md)。

许可证：Apache-2.0（[LICENSE](../../../LICENSE)）。[第三方声明](../../../THIRD_PARTY_NOTICES.md)。

## 参与贡献

想要帮忙？请先阅读[为 Haskap 做贡献](CONTRIBUTING.md)：其中说明了 Haskap 是什么，以及每一项改动都要遵守的规则。
