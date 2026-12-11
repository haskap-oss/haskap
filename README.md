<p align="center">
  <img src="assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <b>English</b> ·
  <a href="docs/i18n/zh-CN/README.md">简体中文</a> ·
  <a href="docs/i18n/es/README.md">Español</a> ·
  <a href="docs/i18n/hi/README.md">हिन्दी</a> ·
  <a href="docs/i18n/pt-BR/README.md">Português (Brasil)</a> ·
  <a href="docs/i18n/fr/README.md">Français</a> ·
  <a href="docs/i18n/ja/README.md">日本語</a> ·
  <a href="docs/i18n/ko/README.md">한국어</a> ·
  <a href="docs/i18n/de/README.md">Deutsch</a> ·
  <a href="docs/i18n/he/README.md">עברית</a> ·
  <a href="docs/i18n/ar/README.md">العربية</a> ·
  <a href="docs/i18n/id/README.md">Bahasa Indonesia</a> ·
  <a href="docs/i18n/ru/README.md">Русский</a> ·
  <a href="docs/i18n/tr/README.md">Türkçe</a> ·
  <a href="docs/i18n/vi/README.md">Tiếng Việt</a> ·
  <a href="docs/i18n/pl/README.md">Polski</a>
</p>

<p align="center">
  Popular open-source AI agents and workflows, run unmodified on your own Linux or Mac computer,
  each inside the same controls: its own sandbox, your spending limit, and nothing kept
  until you approve it.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap runs on Linux and macOS. Expect bugs and changes.

## What it does

- **A catalog of open-source projects.** Coding agents, research tools, security scanners,
  skill packs and more, each pinned to a version and run exactly as its authors made it
  ([Catalog entries](docs/guides/entries.md)).
- **One conversation.** Describe what you want. Haskap asks what it needs, proposes a plan
  using what is installed, and runs it when you press Start run.
- **The same controls for every entry.** Each run is sandboxed, uses your connections,
  stays within your spending limit, has risky commands checked, and has what it made
  checked. You approve the result before anything is kept ([Security](docs/reference/security.md)).
- **Your own agents and workflows.** Ask Haskap to make an agent for a job you do often,
  then @mention it in any conversation or use it as a step in a workflow
  ([Agents](docs/guides/agents.md), [Workflows](docs/guides/workflows.md)).
- **Your models.** Connect a Claude, ChatGPT, Kimi or GLM plan, GitHub Copilot
  (experimental), OpenRouter, an API key, or a local model server such as Ollama or
  llama.cpp in Settings, Models ([Model providers](docs/models/providers.md)).
- **Places to run.** Run a step on this computer, on a Linux VM on it, or on another
  computer or server you add in Settings, Machines, each with the same controls
  ([Machines](docs/guides/machines.md)).
- **Crews.** Share a conversation with people you trust, each on their own Haskap; the
  host's Haskap keeps the plan and runs it ([Crews](docs/guides/crews.md)).
- **From your other devices.** Open Haskap from your phone or another computer, at home or
  through a VPN such as Tailscale; work keeps running on this computer
  ([Remote access](docs/install/remote.md)).
- **Help on every page.** The **?** button answers questions about Haskap from its own
  documentation ([Help assistant](docs/guides/help-assistant.md)). Haskap's pages are in
  16 languages.

## Install

On Linux you need x86-64 with kernel 6.12 or later. ARM64 works from source but has not
been verified end to end. For the Mac app, see [macOS](docs/install/macos.md). Native Windows
support is experimental and opt-in; see [Windows](docs/install/windows.md).

### Desktop app (.deb)

Download the `.deb` from [Releases](https://github.com/haskap-oss/haskap/releases), then:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Open **Haskap OSS** from your application menu. On first start it checks this computer and
asks which size to install (**Light**, **Medium** or **Full**); nothing is installed until you
choose. Then it asks you to set up the owner. To remove it: `sudo apt remove haskap-desktop`.

### Mac app

The Mac app runs natively, with no virtual machine. Download it from
[Releases](https://github.com/haskap-oss/haskap/releases), then read [macOS](docs/install/macos.md)
for the first open, what runs on a Mac and how runs are confined.

### From source

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` installs what is missing, checks every download against its pinned hash, and
opens Haskap in your browser. Run it again at any time to continue or repair an
installation. `./setup.sh --required-only` skips the catalog entries, and
`./setup.sh check` shows what is installed. Details: [Getting started](docs/install/getting-started.md).

## First start

1. Become the owner: your Gmail address, a Haskap password, a Gmail app password, then the
   code Haskap emails you ([Signing in](docs/install/access.md)).
2. Connect a model in **Settings, Models**.
3. Describe what you want in a new conversation.

## Documentation

- [Getting started](docs/install/getting-started.md)
- [Catalog entries](docs/guides/entries.md)
- [Agents](docs/guides/agents.md) and [workflows](docs/guides/workflows.md)
- [Machines](docs/guides/machines.md) and [crews](docs/guides/crews.md)
- [Remote access](docs/install/remote.md)
- [Model providers](docs/models/providers.md) and [provider rules](docs/models/providers-policy.md)
- [Billing and limits](docs/models/billing-and-limits.md)
- [Security](docs/reference/security.md)
- [macOS](docs/install/macos.md)
- [Windows (experimental)](docs/install/windows.md)
- [Troubleshooting](docs/install/troubleshooting.md)
- [All documentation](docs/README.md)

## Free and non-free

Haskap, and everything in this repository outside `nonfree_upstream/`, is open source.
Entries whose licence is not free (such as non-commercial only) live in
`nonfree_upstream/` under their own licences, and Haskap asks before a plan uses one.
Nothing in Haskap requires them. See [Free and non-free entries](docs/guides/entries.md#free-and-non-free-entries)
and [Compliance](COMPLIANCE.md).

Licence: Apache-2.0 ([LICENSE](LICENSE)). [Third-party notices](THIRD_PARTY_NOTICES.md).
