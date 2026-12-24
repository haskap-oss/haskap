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
  An open-source software factory: the best open-source AI projects, each one used for the part
  of the job it does best, chained into one pipeline from your idea to a merged pull request.
  Run unmodified on your own computer, each in its own sandbox, all within your spending limit,
  and nothing kept until you approve it.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap runs on Linux and macOS. Expect bugs and changes.

## What it does

Building software well takes many steps: shaping the idea, planning, writing the code, testing
it, scanning it for security problems, reviewing it, and shipping it. All-in-one tools do some
of those steps well and the rest as an afterthought. Haskap gives each step to an open-source
project built for exactly that step, already used and tested by many people, and chains them
into one pipeline that you run from a conversation.

- **Talk it through before anything runs.** Start a conversation and @mention agents to test
  the idea first: the Critic, the Red team, the Assumption auditor, the Novelty analyst
  and the Reviewer, or agents you made yourself. Nothing starts until you say so
  ([Agents](docs/guides/agents.md)).
- **A plan built from the catalog.** Describe what you want. Haskap asks what it needs and
  proposes a workflow from 115 catalog entries: coding agents (OpenCode, Codex, OpenHands,
  Aider and more), security scanners (Trivy, Gitleaks, OSV-Scanner, Opengrep), research,
  documentation and media tools, and skill packs. Each one is pinned to a version and run
  exactly as its authors made it ([Catalog entries](docs/guides/entries.md)).
- **From the idea to the merged pull request.** A run builds the change, runs the tests,
  checks it, and has it reviewed by a model from another family. You approve it, Haskap opens
  the pull request and follows its checks and reviews until you merge. A failed check offers
  **Fix it** ([Workflows](docs/guides/workflows.md)).
- **The same controls for every tool.** Every entry runs in its own sandbox, on your
  connections, within one spending limit, with risky commands checked and what
  it made checked. Nothing is kept until you approve it ([Security](docs/reference/security.md)).
- **Your own agents and workflows.** Ask Haskap to make an agent for a job you do often, or
  save a workflow you like. @mention your agents in any conversation, use them as steps, and
  export or import agents and workflows to share them.
- **Your models, your machines.** Use a Claude, ChatGPT, GitHub Copilot, Kimi or GLM plan, an
  API key, OpenRouter, or a local model ([Model providers](docs/models/providers.md)). Run on
  this computer, a VM on it, or another machine you add ([Machines](docs/guides/machines.md)).
- **Anyone can add a project.** The catalog grows by pull request: an open-source project
  added as an entry gets the sandbox, the limits, model connections and workflows at once
  ([Contributing](.github/CONTRIBUTING.md)).

## Install

On Linux you need x86-64 with kernel 6.12 or later. ARM64 works from source but has not
been verified end to end. For the Mac app, see [macOS](docs/install/macos.md). Native Windows
support is experimental, with no Docker, WSL or virtual machine; see [Windows](docs/install/windows.md).

### Desktop app (.deb)

Download the `.deb` from [Releases](https://github.com/haskap-oss/haskap/releases), then:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Or build it yourself from a source checkout with `make deb`; see [Build the packages](docs/install/desktop-app.md#build-the-packages).

Open **Haskap OSS** from your application menu. On first start it checks this computer and
asks which size to install (**Light**, **Medium** or **Full**); nothing is installed until you
choose. Then it opens Haskap. To remove it: `sudo apt remove haskap-desktop`.

[Install sizes](docs/install/sizes.md) lists the entries in each size and the disk space each takes.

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
installation. `./setup.sh --required-only` skips the catalog entries,
`./setup.sh check` only checks this computer (the sandbox, system packages, memory and
free disk space) and installs nothing, and `./setup.sh status` shows what is installed
and whether Haskap is running. Details: [Getting started](docs/install/getting-started.md).

## First start

1. Press **Start on this computer**: no account is needed. To open Haskap from another device,
   add sign-in later in **Settings, Access & devices** ([Access](docs/install/access.md)).
2. Connect a model in **Settings, Models**.
3. Describe what you want in a new conversation.

## Approval modes

Haskap checks what a run made before anything is kept. The approval mode decides how much it
does without asking you. Choose it from the chip by the send button; **Ask** is the default.

| | **Ask** | **Checks pass** | **Full auto** |
|---|---|---|---|
| Keeping what a run made | asks you | keeps it if every check passed, else asks | keeps it and tells you what the checks found |
| Changing a run's plan while it runs | asks you | asks you | changes it and says so in the chat |
| Raising a run's spending limit or how many times its plan may change | asks you | asks you | raises it when the rest is worth it, and says so |
| Pushing to GitHub | asks you | asks you | asks you |
| An action rated **Very high** risk: one that posts, pays or cannot be undone | asks you | asks you | asks you |

In every mode the goal and the checks at the end stay as they are, and your daily spending cap
for API keys holds. A new mode applies to every run whose checks finish from then on
([How Haskap drives a run](docs/guides/workflows.md#haskap-drives-the-run)).

## Documentation

- [Getting started](docs/install/getting-started.md)
- [Catalog entries](docs/guides/entries.md)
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
and [Compliance](docs/reference/compliance.md).

Licence: Apache-2.0 ([LICENSE](LICENSE)). [Third-party notices](THIRD_PARTY_NOTICES.md).

## Contributing

Want to help? Read [Contributing to Haskap](.github/CONTRIBUTING.md) first: it says what Haskap is and the rules every change follows.
