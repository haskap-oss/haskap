# Support status

This page says which parts of Haskap 0.5.0-alpha.1 are supported, which are
experimental, which are not supported, and how far each was verified. Haskap is
an alpha: "supported" means the part is complete and tested, not that it is
proven on every provider and computer.

## How far it was verified

The original provider/workflow evidence below describes the Linux checkout.
For desktop packages, see [desktop-app.md](desktop-app.md) and the current
[Windows/Linux feature audit](windows-linux-features.md). Windows uses a local
Docker Linux backend, not native Windows agent execution. Desktop packaging and
backend health do not establish complete platform feature acceptance.

* **One computer.** Everything was run on Ubuntu 26.04.1 LTS, x86_64 (kernel
  7.0, bubblewrap 0.11.1, Landlock ABI 8), with headless Google Chrome. No other
  operating system, distribution or browser was tested
  ([security.md](security.md#platforms)).
* **Real providers.** Real requests were recorded on 2026-10-17 on an earlier
  revision, with the pinned runtimes. They were not re-run on this release's
  source, which has changed since, also in code that every connection uses
  (request limits, the spending approval, picture input).
  * Claude subscription (Claude Code) and ChatGPT plan (Codex): Haskap
    turns and full runs (builders, documentation, reviewers, coordinator).
    On the Claude subscription also one web search and a Stop during a turn.
  * Kimi Code (Kimi Code CLI): turns of Haskap, a run with the Builder, its
    resume, and a Stop during a turn.
  * GLM Coding Plan: one Haskap turn of 2 requests; the sandbox reached
    only Z.ai. Haskap then discarded the correct answer because of a fault in
    reading it. The fix was tested only against local stand-ins.
  * Kimi Platform API: one Haskap turn of 2 requests within its spending
    limit, and one turn refused before any request because the limit was too
    small.
  * Anthropic API: one Haskap turn of 2 requests, used when the first
    connection of the chain was turned off.
  * OpenAI API: one Haskap request refused by OpenAI (key rejected; no
    retry), then one request with a new key through Haskap's egress proxy,
    outside any conversation or run.

  Usage readings of the Claude subscription, Kimi Code and the GLM Coding Plan
  were read from the real accounts; ChatGPT gives no usage reading. The ChatGPT
  plan was used with a sign-in that already existed: the records do not show
  the **Continue with ChatGPT** sign-in flow itself done against the real
  OpenAI service. Web search other than Claude Code's, picture input and
  context compaction were not tried on a real provider. A request that worked
  does not show that a provider's terms permit it
  ([providers-policy.md](providers-policy.md)).
* **Local stand-ins only.** The emailed sign-in codes were exercised only
  against a local mail stand-in.
* **GitHub.** Connecting, listing and cloning repositories were used with real
  GitHub. One draft pull request was opened on a real GitHub repository with
  an earlier one-step publishing command (the removed harness publish command), now
  removed. The separate Git
  operations of the **Approve** tab (prepare commit, push to a branch, draft or
  ready pull request, mark ready, merge, direct commit) were tested only
  against a local GitHub stand-in, with real git repositories. Organization
  rules, branch protection and GitHub Enterprise were not tested on real
  GitHub.
* **Remote access.** The SSH tunnel and the HTTPS gateway were tested against
  real OpenSSH and Caddy in Docker on the same computer.

## Supported

* **Haskap and conversations**: a conversation with Haskap
  writes a checked task with acceptance criteria
  ([workflows.md](workflows.md#haskap)).
* **Workflows**: the **Workflows** page with every workflow; the task's workflow
  compiled into one plan; the workflows Plan a change,
  Build (with Write tests first) and Test in a browser, and the
  independent reviews of every change ([workflows.md](workflows.md)).
* **Execution**: builders, independent review (Blind by default), the
  coordinator, the dependency check, escalation, rounds, the gate,
  completeness of acceptance criteria, and integrity checks.
* **Delegation**: the `delegate` tool with admission and tree limits, on by
  default ([workflows.md](workflows.md#delegation)).
* **Stop, resume and recovery**: stop, resume with a work plan
  (the removed harness resume-preview command), take-up of finished calls, control of runs across
  UI restarts ([workflows.md](workflows.md#stopping-pausing-and-resuming)).
* **Approval and publishing**: candidate identity, re-assessment under current
  rules, then separate steps that you approve one at a time: prepare the
  commit, push it to a branch, open a draft or ready-for-review pull request
  ([workflows.md](workflows.md#publishing)).
* **Agent profiles**: a primary and up to five backups per agent, the
  recommended setup, saved teams ([agents.md](agents.md#agent-profiles)).
* **Connections**: Anthropic API and OpenAI API through the egress proxy; the
  Claude subscription through the pinned Claude Code; the ChatGPT plan through
  the pinned Codex with Sign in with ChatGPT (**Continue with ChatGPT**) ([providers.md](providers.md)).
* **Limits**: the API spending limit, request limits, the task token limit
  (hard on API keys), plan-limit pauses
  ([billing-and-limits.md](billing-and-limits.md)).
* **Web search**: per-profile, per-workflow-step and per-run permission, the
  per-run search limit with **Strict search limits** on, runtime-native search,
  the fallback connection ([research.md](research.md)).
* **Approved sources**: opt-in, checksum-pinned and licence-recorded outside
  material with an offline cache, revocation and removal ([sources.md](sources.md)).
* **Compute**: This PC limits, saved SSH execution machines, named or generic
  resource requests and run-bound results ([compute.md](compute.md)).
* **Sandbox and network**: bubblewrap, Landlock, the terminal network modes, the
  check-process network, the egress proxy, protected files, the path guard and
  record scope ([security.md](security.md)).
* **Access**: owner password and emailed code, the first-run setup link,
  recovery, signed-in browsers, Gmail SMTP for codes; the SSH tunnel
  ([access.md](access.md), [remote.md](remote.md#ssh-tunnel)).
* **GitHub**: token connect and disconnect, the repository picker.
* **Installation**: `./setup.sh` and the Makefile on Linux x86_64 with apt;
  pinned toolchains and hashed Python dependencies. The toolchain pins also
  cover Linux ARM64 (aarch64), which has not been verified.
* **Command line**: the removed harness run command, `resume`, `resume-preview`, `spec`, `ui`,
  `preflight`, `sandbox-check`, `diff`, `publish`, `audit`, `access`, `setup`,
  `models`, `profiles`, and the operator commands `metrics`, `prune` and
  `weekly`.
* **Run records and troubleshooting**: the records under `runs/<run_id>/` and
  the troubleshooting report ([artifacts.md](artifacts.md),
  [troubleshooting.md](troubleshooting.md)).

## Experimental

These work and are tested, but are less complete or less verified.

* **Loop workflows**: Research from sources, Build in milestones, Fix a bug,
  Improve a measured result, Refine against a rubric and Research by computation,
  and their composition and hand-offs
  ([workflows.md](workflows.md#composition)).
* **Workflow options**: Use helpers (Plan a change)
  and Check appearance (Test in a browser, advisory)
  ([workflows.md](workflows.md#options)).
* **Nested leads and live steering**: a Lead Reviewer, helpers that lead
  helpers, and instructions to a running run ([agents.md](agents.md#team-tree)).
* **The Documentation role.**
* **Kimi Code**, for every agent, through Kimi's own CLI signed in with
  **Continue with Kimi** ([providers.md](providers.md#kimi-code)).
* **Marking a pull request ready, merging it, and a direct commit to the
  default branch** (advanced), each a separate approval
  ([workflows.md](workflows.md#publishing)).
* **Feedback from GitHub**: failed checks, unresolved review comments and
  conflicts read from an open pull request, and a change request made from the
  chosen items ([workflows.md](workflows.md#feedback-from-github)). Tested
  against the local GitHub stand-in only.
* **Kimi Platform API** ([providers.md](providers.md#kimi)).
* **GLM API** (Z.ai, pay per use), through Haskap's egress proxy, with its
  models pinned from Z.ai's docs (Z.ai has no model list); tested against the
  local Z.ai stand-in only, no real request sent
  ([providers.md](providers.md#glm-api)).
* **GLM Coding Plan**, through Claude Code to Z.ai; one Haskap turn was
  sent to Z.ai on an earlier revision
  ([providers.md](providers.md#glm-coding-plan)).
* **Subscription usage and plan tier**: the usage snapshot on each card and
  `harness usage` ([providers.md](providers.md#usage-and-plan-tier)).
* **Context management** per agent profile ([agents.md](agents.md#context-management)).
* **Best-effort limits**: the task token limit on subscriptions, the request
  limit on the ChatGPT plan (Codex), and the search limit with **Strict search
  limits** off ([billing-and-limits.md](billing-and-limits.md)).
* **Paid Kimi Platform search**, off by default, only with the run's spending
  approval ([research.md](research.md#search-routes)).
* **The HTTPS gateway** for access from another device
  ([remote.md](remote.md#https-gateway)).
* **SSH hosts**: register, pin and test a host ([remote.md](remote.md#ssh-hosts)).
* **Mail services other than Gmail** for sign-in codes.
* **Reviewer exposure**: the observed tool use recorded on each verdict.
* **The demo** (`make demo-empty`, `make demo-empty`), which uses local stand-ins only.
* **A run from an objective** without a task (the removed harness run command without `--ticket`).
  The page does not offer it.
* **Catalog entries** ([entries.md](entries.md)): mini-swe-agent, run unmodified in
  its own jail through the model proxy on API keys and OpenRouter, verified with a
  scripted model (not yet with a real provider). Codex CLI's adapter is built and
  verified the same way but not yet listed. Entries on plans, local models and
  saved machines are not built yet.

## Unsupported

* **Native checkout platforms**: macOS, Windows and WSL are not supported by the
  Linux checkout installation path. This is not a rejection of the separate
  desktop adapters described above. Nix and Guix (unless
  `HASKAP_SANDBOX_WHOLE_ROOT` is set), and Linux kernels with Landlock below ABI 6
  are unsupported.
  Agent commands refuse to start where the confinement cannot be made
  ([security.md](security.md#platforms)).
* **Installation outside a checkout**: Haskap runs only from its checkout; a
  wheel installed elsewhere has no `config/`.
* **Running work on an SSH host**: hosts can be registered and tested, but every
  run executes on the execution computer.
* **Claude sign-in from Haskap's page**: Claude Code signs in through its own
  flow in a terminal.
* **Fable models on the Claude subscription**: in non-interactive use, Claude
  Code bills a Fable request to usage credits without asking when the plan does
  not cover it, so Haskap never offers them there.
* **Gemini**: removed; a configuration or saved workflow that names it is
  refused.
* **Records of unsupported development versions** (runs, definitions,
  conversations, task files and publication records of other formats): not shown,
  converted, resumed, approved or published; their files stay on disk.
* **Several users**: one owner per installation ([access.md](access.md)).
