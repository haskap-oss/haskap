# Support status

This page says which parts of Haskap 0.7.0-alpha.1 are supported, which are
experimental, which are not supported, and how far each was verified. Haskap is
an alpha: "supported" means the part is complete and tested, not that it is
proven on every provider and computer.

## How far it was verified

* **One computer.** Everything was run on Ubuntu 26.04.1 LTS, x86-64 (kernel
  7.0, bubblewrap 0.11.1, Landlock ABI 8), with headless Google Chrome. No other
  distribution, processor architecture or browser was tested
  ([security.md](security.md#platforms)). The desktop app was built and run
  as a Linux x86-64 package ([desktop-app.md](../install/desktop-app.md)).
* **Real providers.** Real requests were recorded on 2026-10-17 on an earlier
  revision, before the catalog replaced Haskap's own workflows, with the pinned
  clients. They were not re-run on this release's source, which has changed
  since, also in code that every connection uses (request limits, the spending
  approval, picture input).
  * Claude subscription (Claude Code) and ChatGPT plan (Codex): conversation
    turns and full runs. On the Claude subscription also one web search and a
    Stop during a turn.
  * Kimi Code (Kimi Code CLI): conversation turns, a run, its resume, and a
    Stop during a turn.
  * GLM Coding Plan: one turn of 2 requests; the sandbox reached only Z.ai.
    Haskap then discarded the correct answer because of a fault in reading it.
    The fix was tested only against local stand-ins.
  * Kimi Platform API: one turn of 2 requests within its spending limit, and
    one turn refused before any request because the limit was too small.
  * Anthropic API: one turn of 2 requests, used when the first connection of
    the chain was turned off.
  * OpenAI API: one request refused by OpenAI (key rejected; no retry), then
    one request with a new key through Haskap's egress proxy, outside any
    conversation or run.

  Usage readings of the Claude subscription, Kimi Code and the GLM Coding Plan
  were read from the real accounts; ChatGPT gives no usage reading. The ChatGPT
  plan was used with a sign-in that already existed: the records do not show
  the **Continue with ChatGPT** sign-in flow itself done against the real
  OpenAI service. A request that worked does not show that a provider's terms
  permit it ([providers-policy.md](../models/providers-policy.md)).
* **Local stand-ins only.** The emailed sign-in codes were exercised only
  against a local mail stand-in. Catalog entries are verified with scripted
  models and local stand-ins; see each entry's record in
  [entries.md](../guides/entries.md) for what was run against a real provider.
* **GitHub.** Connecting, listing and cloning repositories were used with real
  GitHub. Pushing a branch, opening, marking ready and merging a pull request
  were tested only against a local GitHub stand-in, with real git
  repositories. Organization rules, branch protection and GitHub Enterprise
  were not tested on real GitHub.
* **Remote access.** Off for everyone until it is tested on real phones
  ([remote.md](../install/remote.md#https-gateway)). The HTTPS gateway was tested against real Caddy in Docker
  on the same computer. The gateway's device
  certificates were tested with curl and Chrome on Linux against Caddy 2.11, also
  through real Tailscale clients; a real phone was not tested.

## Supported

* **Haskap's planner**: one conversation in which Haskap's own planner agent
  plans the task and proposes a workflow of catalog entries
  ([workflows.md](../guides/workflows.md)).
* **Catalog entries**: pinned, unmodified open-source projects, each run
  through an adapter with the same controls: sandbox, connections, spending
  limit, risky-command check, result checks and approval
  ([entries.md](../guides/entries.md)). `.venv/bin/harness entries list` lists them.
* **Connections**: the Anthropic, OpenAI and OpenRouter APIs through the egress
  proxy; the Claude subscription through the pinned Claude Code; the ChatGPT
  plan through the pinned Codex with **Continue with ChatGPT**
  ([providers.md](../models/providers.md)).
* **Limits**: the API spending limit, request limits, token limits and
  plan-limit pauses ([billing-and-limits.md](../models/billing-and-limits.md)).
* **Sandbox and network**: each entry's and agent's bubblewrap jail, Landlock
  and seccomp for Haskap's own processes, the network permissions and the
  egress proxy ([security.md](security.md)).
* **Access**: starting without an account on this computer, owner password
  and emailed code (another device needs them), the setup link, recovery (on
  a computer without a screen, through an SSH tunnel), signed-in browsers,
  Gmail SMTP for codes
  ([access.md](../install/access.md), [remote.md](../install/remote.md#limits)).
* **GitHub**: token connect and disconnect, the repository picker.
* **Installation**: `./setup.sh` and the Makefile on Linux x86-64 with apt,
  and the desktop app's `.deb` package; pinned toolchains and hashed Python
  dependencies.
* **Command line**: `.venv/bin/harness` with `access`, `setup`, `models`,
  `profiles`, `usage`, `ui`, `sandbox-check`, `entries`, `host` and `machines`
  (each has `--help`).
* **Run records**: the records under `host-runs/<run_id>/`
  ([artifacts.md](artifacts.md)).

## Experimental

These work and are tested, but are less complete or less verified.

* **Kimi Code**, through Kimi's own CLI signed in with **Continue with Kimi**
  ([providers.md](../models/providers.md#kimi-code)).
* **Kimi Platform API** ([providers.md](../models/providers.md#kimi)).
* **GLM API** (Z.ai, pay per use) and **Qwen API** and **Gemini API**, through
  Haskap's egress proxy; no real request sent from this release
  ([providers.md](../models/providers.md)).
* **GLM Coding Plan**, through Claude Code to Z.ai
  ([providers.md](../models/providers.md#glm-coding-plan)).
* **GitHub Copilot**, through the pinned GitHub Copilot CLI with **Sign in with
  GitHub** ([providers.md](../models/providers.md#github-copilot)).
* **Local models**: a model server you run, or one Haskap runs for you
  ([providers.md](../models/providers.md#local-model)).
* **Subscription usage and plan tier**: the usage block on each card and
  `harness usage` ([providers.md](../models/providers.md#usage-and-plan-tier)).
* **Machines**: other computers a step runs on, in an Incus instance there
  ([machines.md](../guides/machines.md)).
* **The HTTPS gateway** for access from another device, off until it is ready
  ([remote.md](../install/remote.md#https-gateway)).
* **Mail services other than Gmail** for sign-in codes.
* **The demo** (`make demo-empty`), which uses local stand-ins only.

## Unsupported

* **Other platforms**: macOS, Windows and WSL are not supported. Nix and Guix
  (unless `HASKAP_SANDBOX_WHOLE_ROOT` is set) and Linux kernels with Landlock
  below ABI 6 are unsupported. Agent commands refuse to start where the
  confinement cannot be made ([security.md](security.md#platforms)).
* **Installation outside a checkout**: Haskap runs from its checkout or the
  desktop app's staged copy of it; a wheel installed elsewhere has no
  `config/`.
* **Claude sign-in from Haskap's page**: Claude Code signs in through its own
  flow in a terminal.
* **Fable models on the Claude subscription**: in non-interactive use, Claude
  Code bills a Fable request to usage credits without asking when the plan does
  not cover it, so Haskap never offers them there.
* **Records of unsupported development versions** (runs, definitions,
  conversations, task files and publication records of other formats): not shown,
  converted, resumed, approved or published; their files stay on disk.
* **Several users**: one owner per installation ([access.md](../install/access.md)).
