# Compliance

This document explains how Haskap handles licences, the AI subscriptions it connects to, and your
data. It summarises the rules Haskap's code enforces. The full assessment of each provider's terms,
with verbatim quotes, sources and the dates they were read, is in
[Provider terms for subscription connections](../models/providers-policy.md).

This document is not legal advice, and it is not a confirmation from any provider. You remain
responsible for following the terms of the services you connect.

## Licences

- Haskap is licensed under Apache-2.0. See [LICENSE](../../LICENSE).
- Every open-source project in the catalog is pinned to one commit and run unmodified. Its licence
  text ships word for word, and its credit appears wherever it is used. See
  [Third-party notices](../../THIRD_PARTY_NOTICES.md).
- Entries are classified the way Debian classifies packages:
  - **main**: free licence, and runs without anything non-free;
  - **contrib**: free licence, but needs a non-free program to run;
  - **non-free**: a licence that is not on Haskap's list of free licences, including licences for
    non-commercial use only.
- A written list in `harness/entries/areas.py` decides an entry's area. An entry cannot set its own.
- Non-free entries are labelled as such and are not part of Haskap. Nothing in Haskap requires them.
- Proprietary programs such as Claude Code are downloaded from their publisher at a pinned version
  and checked against a known digest. They are never redistributed in this repository.

## Subscriptions and AI providers

Haskap can use a subscription you already pay for (Claude, ChatGPT, Kimi Code, the GLM Coding Plan,
GitHub Copilot), your Google account's Antigravity quota, or an API key. In every case Haskap runs the provider's own client, as published,
for the one person who signed in.

### What Haskap does on every subscription

- **One owner.** An installation has one owner. Every sign-in and key is the owner's own. Haskap
  is not shared, resold or offered to other people.
- **The provider's own client.** Each client (Claude Code, Codex, the Kimi Code CLI, the GitHub
  Copilot CLI, the Antigravity CLI) is pinned, checked against its digest and run unmodified, with its own identity.
  Haskap sets no false user agent, client name or header.
- **The provider's own sign-in.** Sign-in always completes through the provider's own flow. Haskap
  never collects, relays or intermediates a password, sign-in code or session token. For Claude,
  you sign in to Claude Code in a terminal.
- **Separate from your own setup.** Each client runs in its own sandbox with its own empty home
  folder. Haskap never reads `~/.claude`, `~/.codex`, `~/.kimi-code` or `~/.gemini`.
- **Limits are respected.** Haskap never rotates accounts or keys to get around a limit. When a
  provider reports a limit, the work pauses or moves to the next connection you chose. At most two
  sessions per subscription account send requests at once on one computer.
- **You start the work.** Only the owner starts a run or a conversation turn. A run then continues
  without supervision until its result is ready, and the owner approves the result before anything
  is published.
- **Telemetry off.** Each client's update checks and telemetry are turned off through its own
  documented settings.

### Each provider

| Connection | Status | How Haskap uses it |
|---|---|---|
| Claude subscription | Supported, with conditions | Runs the unmodified Claude Code (`claude -p`), signed in by you in a terminal. Fable models are refused on this connection because Claude Code would bill them to usage credits without asking. |
| ChatGPT plan | Supported, with conditions | Uses OpenAI's documented Sign in with ChatGPT flow for locally hosted apps, and runs the pinned Codex app-server. Haskap never calls ChatGPT's private endpoints. |
| GitHub Copilot | Supported, with conditions | Runs the unmodified GitHub Copilot CLI, which GitHub documents for scripts and automation. |
| Antigravity (Google) | Supported, with conditions | Runs the unmodified Antigravity CLI over ACP, which Google's terms permit "calling it as a tool or subagent from another harness". You sign in to it in a terminal; Haskap never uses its credential, and its only way out is Google's API hosts, so its telemetry stays off. Linux only for now. |
| Kimi Code | Open question | Runs Kimi's own CLI. Kimi's terms say subscriptions are for interactive use and do not define the term. |
| GLM Coding Plan | Open question | Runs Claude Code, a tool Z.ai lists. The plan's terms may restrict SDK-based access. |
| Claude sign-in through Haskap's page | Not offered | Anthropic does not allow third parties to intermediate a Claude sign-in. |

"Open question" means the connection is available, but the provider's terms do not settle whether
they cover Haskap's use. Help says so where you connect it. Check the provider's terms for your own
use.

### What this means for you

- Use Haskap for yourself, on your own computer or a computer only you control.
- Do not offer a Haskap installation to other people on your subscription. Anthropic requires prior
  approval for that, OpenAI requires its interest form for a paid or remotely hosted app, and
  Google's Antigravity terms forbid "sharing, pooling, or reselling individual entitlements across
  multiple users". Haskap is for one person's own use, which is what these plans are sold for: it
  is not a way to serve other people on a personal plan in place of paying for an API.
- Keep use ordinary and individual. On a consumer plan, run one task at a time.
- An API key is always an option, billed by the provider, within the spending limit you set in
  Haskap.

## Approvals and risky actions

In every approval mode, Haskap asks for your approval before it pushes to your GitHub repository,
and before any action rated Very high risk: one that posts, pays or cannot be undone. Every catalog
entry runs inside the same sandbox, command check, limits and result checks, whichever entry it is.
See [Security](security.md).

## Your data

- Haskap runs on your computer. Conversations, runs, memory and settings stay in its data folder
  there.
- Requests go only to the model providers you connect, and to the services an approved step uses,
  such as GitHub. When a change adds or updates a package, Haskap also checks that package: its
  name goes to its public registry (PyPI, npm, crates.io, the Go module proxy, RubyGems or Maven
  Central). Once the registry has shown it is public, OSV-Scanner sends its name and version to
  [OSV](https://osv.dev), the open vulnerability database, and GuardDog downloads it to look for
  malware. Nothing else of the project is sent.
- Provider keys and sign-ins are stored privately in Haskap's data folder. Keys are held by Haskap's
  model proxy and are never given to an agent or a catalog entry.
- Haskap itself sends no analytics or telemetry.
- Crews is off unless you turn it on ([Crews](../guides/crews.md)). A crew's conversation is copied,
  end to end encrypted, to the Haskaps of the people in it, people you each added yourselves.
  Each person's Haskap runs on that person's own connections: no key, sign-in or subscription
  is ever shared with a teammate.

## Unresolved questions

Some provider terms leave questions open. Each is listed, with who can resolve it and what Haskap
does until then, in [What remains unresolved](../models/providers-policy.md#what-remains-unresolved).
When a provider changes its terms, the assessment is updated and enforced in
`harness/providers/route_policy.py`.
