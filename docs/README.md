# Haskap documentation

Haskap runs on Linux (x86-64; ARM64 from source, not verified). To install and
start it, see the [README](../README.md) and
[Getting started](install/getting-started.md). The terms used in these pages are
defined in the [glossary](reference/glossary.md).

Each folder below is one part of the documentation:

| Folder | What is in it |
| --- | --- |
| [install/](install/) | Installing and starting Haskap, signing in, remote access and troubleshooting |
| [models/](models/) | Model providers, their rules, plan limits and billing |
| [guides/](guides/) | Using Haskap: conversations and runs, the catalog, agents, crews, research and machines |
| [reference/](reference/) | How Haskap works: architecture, the security model, run records and support status |
| [testing/](testing/) | Beta testing and live end-to-end checks |
| [i18n/](i18n/) | The README and the security model in other languages, one folder per language |

## Install and start

- [Getting started](install/getting-started.md): requirements, installing the desktop
  app or from source with `./setup.sh`, and the first start.
- [Desktop app](install/desktop-app.md): the Linux desktop app (.deb).
- [Install sizes](install/sizes.md): Light, Medium and Full, the entries each holds, their
  disk space, and how an entry gets into the smaller two.
- [macOS](install/macos.md): the Mac app.
- [Windows](install/windows.md): native Windows support (experimental, off by default).
- [Signing in](install/access.md): the owner, the first run, signing in, recovery and
  signed-in browsers.
- [Help assistant](guides/help-assistant.md): the "?" chat in a lower corner.
- [Remote access](install/remote.md): opening Haskap from another device through the HTTPS gateway (not ready yet), and SSH hosts.
- [Troubleshooting](install/troubleshooting.md): installation, sign-in, providers,
  limits, the sandbox, runs and the commands from a terminal.

## Models

- [Model providers](models/providers.md): connecting each provider, availability,
  usage reads, the model registry and provider restrictions.
- [Provider rules](models/providers-policy.md): each subscription connection against
  its provider's terms.
- [Plan evidence](models/plan-evidence.md): the public sources for each plan tier
  string and per-tier limit Haskap reads, with their dates and confidence.
- [Billing and limits](models/billing-and-limits.md): subscription and API billing,
  the API spending limit, usage limits and plan-limit pauses.

## Guides

- [Conversations, workflows and runs](guides/workflows.md): Haskap and the proposed
  plan, saved workflows, projects and the conversation list, execution,
  stopping and resuming, review and approval, and publishing to GitHub.
- [Catalog entries](guides/entries.md): the open-source projects Haskap runs unmodified
  through tested adapters, with the same controls for every entry; where each
  works today; how an entry is added and verified.
- [Custom entries](guides/custom_entries.md): tools of your own as entries: making one,
  when to make one, what is checked, its folder, what it can access, sharing.
  One of the Experiments.
- [Agents](guides/agents.md): Haskap, its guests, the owner's own agents, agent
  profiles, backups and tools.
- [Crews](guides/crews.md): working with people you trust, each on their own Haskap:
  adding a person, a crew's conversation and its rules.
- [Experiments](guides/experiments.md): Haskap's features still being shaped (Crews, voice
  calls in a group chat and custom entries), installing them and turning them off, and why new features start there.
- [Web research](guides/research.md): the Researcher, who may search, search routes,
  search limits and paid search.
- [Safety checks and known sources](guides/sources.md): which commands the safety check
  stops or asks a model about, and the known sources.
- [Machines](guides/machines.md): other computers a step can run on.

## Reference

- [Architecture](reference/architecture.md): where each responsibility lives, and the
  conversation stream.
- [Security model](reference/security.md): what is enforced, the sandbox, network
  permissions and the limitations.
- [Run records](reference/artifacts.md): what a run writes, and the Library.
- [Support status](reference/capabilities.md): what is supported, experimental or not
  supported, and how far each part is verified.
- [Updates](reference/updates.md): how Haskap updates itself, what is verified, and how a
  release is signed.
- [Glossary](reference/glossary.md): the terms used in these pages.
- [Compliance](reference/compliance.md): licences, the AI subscriptions Haskap connects to,
  and your data.
- [Contributing](../.github/CONTRIBUTING.md): what Haskap is, and the rules every change
  follows.

## Testing

- [Beta testing](testing/beta-testing.md): who the beta is for, what to install, the
  tasks to try, and how to report what happened.
- [Live testing](testing/live-testing.md): the runbook for a live end-to-end check on
  each connection.

## Other languages

The README and the security model are translated into Simplified Chinese
([zh-CN](i18n/zh-CN/)), Spanish ([es](i18n/es/)), Hindi ([hi](i18n/hi/)),
Brazilian Portuguese ([pt-BR](i18n/pt-BR/)), French ([fr](i18n/fr/)), Japanese
([ja](i18n/ja/)), Korean ([ko](i18n/ko/)), German ([de](i18n/de/)), Hebrew ([he](i18n/he/)),
Arabic ([ar](i18n/ar/)) and Indonesian ([id](i18n/id/)). Where a
translation and the English page differ, the English page is the one that counts.
