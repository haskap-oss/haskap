# Provider terms for subscription connections

This document assesses each subscription connection against its provider's
published rules. It describes what Haskap does, as read from its code, and the
provider statements that apply, with short verbatim quotes and the date each
source was read. It is not legal advice and not a provider's confirmation.

`harness/providers/route_policy.py` enforces the result. What a restriction
does in the product is in [Provider restrictions](providers.md#provider-restrictions).

Each provider statement has one category:

* **Permission**: the provider's text allows what Haskap does.
* **Restriction**: the provider's text forbids or limits it.
* **Unresolved**: the text does not settle whether it covers what Haskap does.

Each connection has one status:

* **Supported with conditions**: usable; the conditions below apply.
* **Open question**: usable; what the provider leaves open is stated here and
  in Help. Nothing is asked of the owner, because a click does not establish a
  provider's permission.
* **Restricted**: not used. Lifting a restriction is a code change, with its
  evidence recorded here.
* **Not used**: Haskap reaches the same subscription another way, and does not
  use this one.

A request that worked is never evidence that the terms permit it.

## Summary

| Connection | Status | Reason |
|---|---|---|
| Claude subscription through Claude Code | Supported with conditions | Anthropic permits an end user's own sign-in to the unmodified Claude Code, "including where a platform hosts Claude Code", and `claude -p` on subscription limits. Anthropic does not say whether a local app that runs Claude Code is a "third-party tool". |
| Claude sign-in relayed through Haskap's page | Restricted | Developers "may not collect, store, or intermediate Claude.ai credentials". The owner signs in to Claude Code in a terminal. |
| ChatGPT plan through Codex | Supported with conditions | OpenAI documents this setup for locally hosted apps: personal, local, unpaid use. |
| Kimi Code sign-in, every agent | Open question | Haskap offers Kimi Code in every mode. Kimi's guidelines say subscriptions are "for interactive use only"; Kimi's CLI documentation describes scripted, unattended and orchestrated use. The terms do not define "interactive". |
| Kimi Code membership key from Haskap's own client | Not used | Haskap uses Kimi Code through Kimi's own CLI. Kimi's terms do not say whether Haskap's own client may use the key. |
| GLM Coding Plan through Claude Code | Open question | Claude Code is a listed tool, but the plan may restrict "SDK-based access" and forbids calls "from your own applications". |
| GitHub Copilot through the GitHub Copilot CLI | Supported with conditions | GitHub documents `copilot -p` for "scripts, CI/CD pipelines, and automation workflows" and its SDK for embedding Copilot's agent "into your own applications, services, and developer tools"; the CLI's licence allows installing and running unmodified copies. |
| Antigravity through the Antigravity CLI | Supported with conditions | Google's terms permit "running the unmodified Antigravity harness through its supported interfaces", named as wrapping it "via agent client protocol" and "calling it as a tool or subagent from another harness"; they forbid using its credentials outside its runtime, using it as "a raw model proxy", and sharing one person's entitlements. |

## What Haskap does on every subscription connection

These facts are the basis of the assessments below.

* **Own use.** One owner per installation. Every sign-in and key is the
  owner's own. Haskap is not shared, resold or served to other people.
* **Who starts work.** Only the owner starts a run or a conversation turn,
  from the page.
* **Unattended once started.** A run's research, builders, checks, blind
  reviews and revisions go on without a person until the result is ready. The
  owner approves the result before anything is published.
* **Sessions per account.** At most 4 steps of runs use one subscription
  account at once on this computer; the owner chooses another number, 1 to 16,
  in **Settings, Models**. The conversation the owner is in is not counted, and
  web searches have as many places of their own
  ([Steps at once on each plan](billing-and-limits.md#steps-at-once-on-each-plan)).
  Another computer and the provider's own apps on the same account are not
  counted.
* **Bounded requests.** Each call has a request limit that the runtime
  enforces itself (Claude Code `--max-turns`, the Kimi Code CLI's step limit) or
  that Haskap enforces by interrupting the turn (Codex)
  ([Request limits](billing-and-limits.md#request-limits)). The runtimes' own
  retries are capped: Claude Code 2 (`CLAUDE_CODE_MAX_RETRIES`), Codex 0, the
  Kimi Code CLI 1 attempt per step.
* **Limits.** Haskap never rotates accounts or keys. A limit the provider
  reports pauses the work or moves it to the next entry of the agent's profile.
  Paid API use follows only within the API spending limit the owner set
  ([API spending limit](billing-and-limits.md#api-spending-limit)).
* **Runtimes as published.** Each runtime is the pinned version
  (`config/toolchains.yaml`), checked against its digests and run unmodified,
  with its update checks and telemetry off through its own documented settings.
  Each runs in its own sandbox with an empty home and a directory of Haskap's,
  never the owner's `~/.claude`, `~/.codex` or `~/.kimi-code`. Its own tools are
  off; Haskap's tools reach it only through MCP.
* **Background traffic.** Haskap's own requests to a subscription provider are
  the sign-in, model-list, tier and quota reads. Haskap makes them when the
  owner asks, after a sign-in, and once after a refusal at a usage limit that
  gives no reset time ([Usage and plan tier](providers.md#usage-and-plan-tier)). Requests a
  runtime makes by itself are not fully capped
  ([What Haskap cannot limit](billing-and-limits.md#what-haskap-cannot-limit)).

## Claude subscription through Claude Code

**Status: Supported with conditions.**

What Haskap does:

* Runs the pinned Claude Code, unmodified, as one `claude -p` process per turn
  (stream-json input and output, with its documented `--include-partial-messages`
  so a reply can be shown as it is written; it changes what Claude Code prints,
  not what it sends), with its built-in tools off (`--tools ""`;
  only `WebSearch` for a session granted search), `--disallowedTools Agent`,
  no settings files (`--setting-sources ""`), hooks disabled, and Haskap's MCP
  server only (`--strict-mcp-config`).
* Sets no entry point, client app, header, user agent or base URL. In `-p`
  mode Claude Code identifies itself as
  `claude-cli/<version> (external, sdk-cli)`.
* Sign-in is Claude Code's own `claude auth login --claudeai`, run by the
  owner in a terminal on the execution computer. Claude Code keeps and renews
  the credential in Haskap's directory for it. Haskap moves it once, from the
  folder of the terminal sign-in to the folder where Claude Code renews it, and
  before a start takes out what is no Claude account sign-in (a run could have
  written it there). Its access token is used by Haskap in one case only (below:
  Claude Code as an entry on a machine), sent by Haskap's proxy on this computer.
* Before each session, `claude auth status` must report a Claude account
  sign-in with no API key in use. Every credential variable is removed from
  Claude Code's environment.
* Fable models are refused on this connection. In `-p` mode, when a Fable
  request would bill to usage credits, Claude Code "bills it without asking"
  (on Pro, Fable always runs on usage credits). A run stops when Claude Code
  reports usage credits in use.

| Category | Quote | Source (read 2026-10-18) |
|---|---|---|
| Permission | "Nor does it prevent an end user from signing in to the unmodified Claude Code binary with their own Claude subscription, including where a platform hosts Claude Code" | [Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance) |
| Permission | "You can still use the Claude Agent SDK, claude -p, and third-party apps with your subscription limits." | [Support 15036540](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan) |
| Note | Max and Team plans include monthly API credits. When Claude Code is signed in with the plan, `claude -p` uses the plan's limits, not these credits. | [Support 17154008](https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-and-team-plans) |
| Permission | "It's available as a CLI for scripts and CI/CD" | [Headless](https://code.claude.com/docs/en/headless) |
| Restriction | "The Claude Code binary must not be modified. Claude Code must be installed and run as published by Anthropic" | Legal and compliance |
| Restriction | "preinstalling or running Claude Code in your products or services (e.g. in hosted sandboxes or other agent infrastructure) requires agreeing to our Commercial Terms of Service" | Legal and compliance |
| Restriction | "Except when you are accessing our Services via an Anthropic API Key or where we otherwise explicitly permit it, to access the Services through automated or non-human means, whether through a bot, script, or otherwise." | [Consumer Terms](https://www.anthropic.com/legal/consumer-terms) |
| Unresolved | "Anthropic does not permit third-party developers to offer Claude.ai login into their own applications, or to route requests through Free, Pro, or Max plan credentials on behalf of their users." | Legal and compliance |
| Restriction | "Unless previously approved, Anthropic does not allow third party developers to offer claude.ai login or rate limits for their products, including agents built on the Claude Agent SDK." | [Agent SDK overview](https://code.claude.com/docs/en/agent-sdk/overview) |
| Restriction | "Use of third-party tools that misrepresent their identity to Anthropic's servers ... is prohibited"; Anthropic "reserves the right to draw use of such third-party tools from usage credits rather than subscription limits" | [Support 13189465](https://support.claude.com/en/articles/13189465-log-in-to-your-claude-account) |
| Unresolved | "The preferred way to access Anthropic services using third-party software, tools, or services ("third-party tools"), including open-source projects, is through API key authentication"; Anthropic "may at its discretion allow paid subscribers who have enabled usage credits to use certain third-party tools" | Support 13189465 |
| Unresolved | "Advertised usage limits for Pro and Max plans assume ordinary, individual usage of Claude Code and the Agent SDK." | Legal and compliance |
| Unresolved | "Resell, proxy, or otherwise provide access to Claude through unauthorized means, including services that route requests through consumer subscriptions" (in the Usage Policy version effective 12 Nov 2026) | [Usage Policy](https://www.anthropic.com/legal/aup) |
| Note | "--bare is the recommended mode for scripted and SDK calls, and will become the default for -p in a future release." Bare mode does not use the subscription sign-in. | Headless |

**Assessment.** The Consumer Terms forbid automated access unless Anthropic
"otherwise explicitly permit[s] it". Anthropic's current pages permit
`claude -p` on subscription limits, scripted `-p` use, and an end user's own
sign-in to the unmodified binary. Haskap runs Claude Code in that way, for the
person who signed in. The terms do not settle two points. Anthropic does not
say whether a local app that runs Claude Code is a "third-party tool", which
Anthropic may bill to usage credits. Anthropic also does not define
"ordinary, individual usage". Offering Haskap to other people on claude.ai
limits needs Anthropic's prior approval.

Conditions:

* The binary stays unmodified, with its own identity.
* The owner signs in through Anthropic's own flow, in a terminal.
* Own use only. Running Claude Code in a product offered to others needs the
  Commercial Terms and, for claude.ai limits, Anthropic's prior approval.
* Use stays ordinary and individual: avoid many concurrent runs on one plan.
* Each new pin of Claude Code is checked again for the `--bare` default.

### Claude sign-in relayed through Haskap's page

**Status: Restricted.**

Starting `claude auth login` from Haskap's page and passing the code
Anthropic's page shows into Claude Code's input would put Haskap in the
sign-in: "developers may not collect, store, or intermediate Claude.ai
credentials or session tokens"; "sign-in to a Claude account must complete
through Anthropic's own flow" (Legal and compliance, read 2026-10-17).
**Sign in with Claude** shows the terminal command instead; no process starts
and no code is accepted from the page. The Claude subscription connection
itself is unaffected.

## ChatGPT plan through Codex

**Status: Supported with conditions.**

What Haskap does:

* Signs in with OpenAI's documented Sign in with ChatGPT flow: PKCE on a
  `127.0.0.1` callback, first registration with `dynamic_agent_client` and the
  name hint "Haskap", a persistent `urn:uuid` host ID, the documented
  scopes. A sign-in without `chatgpt.tokens.use.direct` is refused.
* Keeps the tokens in its own file (mode 0600), refreshes them under a lock,
  and revokes the refresh token on Disconnect. It never reads Codex's
  `auth.json` and never calls ChatGPT's `backend-api`.
* Runs the pinned Codex as `codex app-server` over stdio, with OpenAI's
  documented provider settings and the access token only as `ACCESS_TOKEN` in
  its environment. `clientInfo` is `haskap` / "Haskap OSS"; no originator
  override is set.
* Turns Codex's own tools and features off (approval `never`, sandbox
  read-only, multi-agent off; web search only for a session granted search),
  and declines every approval or input request Codex makes.

| Category | Quote | Source (read 2026-10-18) |
|---|---|---|
| Permission | "These docs explain ChatGPT plan usage for open-source and locally hosted apps. If you're interested in offering it in a paid or remotely hosted app, complete the interest form" | [Sign in with ChatGPT for open-source apps](https://developers.openai.com/siwc/token-sharing-open-source) |
| Permission | "Set `ACCESS_TOKEN` in the app-server child process's environment" | [Codex app-server setup](https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server) |
| Permission | "ChatGPT plan usage is available to open-source projects, personal projects that run locally, and selected private apps" | [Cookbook](https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt) |
| Permission | "Requests must be for the authenticated user and arise from their activity or expressly authorized automations or background processes. Obtain express consent before background use." | [Sign in with ChatGPT terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) (through a reader proxy) |
| Note | "App-server authentication has never been permitted for commercial or hosted services." This is about Codex's own sign-in, which Haskap does not use. | [Codex app-server](https://learn.chatgpt.com/docs/app-server) |
| Restriction | "Do not impersonate OpenAI, another application, or another open-source project."; "Requests must originate from the user's local runtime or a remote runtime only that user controls."; "Pooling, transferring, reselling, gifting, or sharing ChatGPT plan usage or Authentication Tokens" (prohibited) | Sign in with ChatGPT terms (through a reader proxy) |
| Restriction | "For ChatGPT Plus users, the five-hour usage limit is shared across all apps" | [Profiles and sessions](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions) |
| Unresolved | "Interfere with or disrupt our Services, including circumvent any rate limits" (prohibited) | [Terms of Use](https://openai.com/policies/terms-of-use/) (through a reader proxy) |
| Unresolved | "Automatically or programmatically extract data or Output" (prohibited). The Sign in with ChatGPT terms, which are more specific, permit "expressly authorized automations or background processes". | Terms of Use (through a reader proxy) |

OpenAI's policy pages answered direct requests with HTTP 403 and were read
through a reader proxy.

**Assessment.** OpenAI's Sign in with ChatGPT pages permit plan usage in
"open-source and locally hosted apps" and "personal projects that run
locally". Haskap runs on the computer of the person who signed in, for that
person, with no charge for plan usage. OpenAI's terms permit requests from
"expressly authorized automations or background processes" and say "Obtain
express consent before background use". Haskap treats the start of a run as
that consent; the automatic resume at a reset time is a separate choice for
each run. OpenAI does not say what form the consent must take, so the terms do
not settle this. Haskap does not circumvent rate limits: it pauses at them.

Conditions:

* Locally hosted by the owner, for the owner. No charge for plan usage.
* A paid or remotely hosted Haskap needs OpenAI's interest form first.
* Haskap's own app name; no impersonation.
* The person who signed in starts each run, and so consents to the work that
  follows without a person.

## Kimi Code

Kimi Code has two ways in: the Kimi Code CLI signed in with Continue with Kimi,
and a membership key. Sources:

| Category | Quote | Source |
|---|---|---|
| Restriction | "Kimi Code subscriptions are for interactive use only." (Scope of Use); "Kimi Code subscriptions are for personal interactive use only."; non-interactive purposes, "such as scripted batch execution or data annotation pipelines", go "beyond normal use"; "Don't use Kimi Code for non-interactive automation" | [Community guidelines](https://www.kimi.com/code/docs/en/kimi-code/community-guidelines.html) (read 2026-10-18) |
| Restriction | "Writing or using any automated scripts, programs, or tools (including but not limited to bots, crawlers, scheduled tasks, etc.) to simulate manual operations, so as to achieve automated or bulk use" (§4.6(e)) | [Kimi terms](https://www.kimi.com/user/agreement/en/modelUse?version=v2) (effective 31 Aug 2026; read 2026-10-17) |
| Restriction | "Tampering with the client identifier (User-Agent) is considered a violation"; "Please maintain the tool's real identity identifier when using." | [Kimi Code docs](https://www.kimi.com/code/docs/en/) (read 2026-10-17) |
| Restriction | "Kimi Code membership benefits are designed specifically for programming scenarios. If you need to call large model capabilities in your own product ... please visit the Kimi Platform." | Kimi Code docs (read 2026-10-17) |
| Permission | "letting the IDE directly drive kimi's sessions, prompts, and tool calls" | [kimi acp](https://www.kimi.com/code/docs/en/kimi-code-cli/reference/kimi-acp.html) (read 2026-10-17) |
| Permission | "Paseo is a self-hosted orchestrator that runs and supervises agent CLIs from your desktop, web, and mobile. It connects to Kimi Code CLI over ACP, the same way an IDE does." | [IDE guide](https://www.kimi.com/code/docs/en/kimi-code-cli/guides/ides.html) (read 2026-10-17) |
| Permission | "When running a single prompt in a script or CI environment, use -p" | [kimi command](https://www.kimi.com/code/docs/en/kimi-code-cli/reference/kimi-command.html) (read 2026-10-17) |
| Permission | "Using Kimi Code to support your own work is completely fine." | Community guidelines (read 2026-10-17) |
| Permission | "Subscribers can also obtain an API Key to integrate Kimi Code's model capabilities into third-party development tools and platforms."; "Compatible with Kimi Code CLI, Claude Code, VS Code, and other mainstream agent tools" | Kimi Code docs (read 2026-10-17) |
| Permission | "/auto permission mode ... Good for unattended runs"; "Scheduled tasks ... Kimi executes automatically at the right time without you having to watch." | [What's New](https://www.kimi.com/code/docs/en/kimi-code/whats-new.html), CLI v0.5.0 (read 2026-10-18) |
| Note | "Requests from the CLI, VS Code, Desktop, and third-party tools all count toward that quota." | [Membership Benefits](https://www.kimi.com/code/docs/en/kimi-code/membership.html) (read 2026-10-18) |
| Unresolved | Concurrency: Kimi may act "such as limiting concurrent access"; no figure is given. | Community guidelines (read 2026-10-17) |

### Sign-in through the Kimi Code CLI

**Status: Open question. Offered in every mode: Haskap, the Picture
reader and a run's roles.**

What Haskap does:

* Runs the pinned Kimi Code CLI over ACP (`kimi acp`) in its own sandbox, one
  process per session, with `clientInfo` "haskap". Its configuration is
  rewritten at every start: its own tools, MCP servers, hooks, plugins, skills
  and the `[identity]` table are removed, telemetry is off, and only Haskap's
  MCP tools (`mcp__haskap__*`) are enabled; the session's agent sets
  `subagents: []`.
* Signs in with the CLI's own device-code login through its local server. The
  CLI writes and renews the credential in Haskap's directory for it; Haskap
  never reads it.
* Sends no identity of its own: the CLI keeps its own.

**Assessment.** Kimi's guidelines say Kimi Code subscriptions are "for
interactive use only" and ask users not to use Kimi Code "for non-interactive
automation", such as "scripted batch execution or data annotation pipelines".
Kimi's general terms forbid tools that "simulate manual operations, so as to
achieve automated or bulk use". Kimi's own CLI documentation describes `-p`
"in a script or CI environment", an `/auto` mode "Good for unattended runs",
and a self-hosted orchestrator that drives the CLI over ACP. Kimi does not
define "interactive", and does not say whether a run that a person starts and
that then continues without a person is interactive use. The terms do not
settle this. Kimi says it reviews use first and can then limit it, "such as
limiting concurrent access".

Haskap offers Kimi Code in every mode: Haskap and a run's
roles (`harness/catalog/models.yaml`, `routes.kimi-code.modes`:
both modes eligible). Read Kimi's
[Community Guidelines](https://www.kimi.com/code/docs/en/kimi-code/community-guidelines.html)
and [Terms of Service](https://www.kimi.com/user/agreement/en/modelUse?version=v2)
and decide whether they permit your use. To keep Kimi Code for conversations
only, put another connection first in the profiles of a run's roles
([Agent profiles](../guides/agents.md#agent-profiles)).

Conditions: own use; the CLI unmodified and with its own identity; at most 4
steps at the same time per account on this computer, unless the owner chooses
another number.

### Membership key from Haskap's own client

**Status: Not used.** Haskap uses Kimi Code through Kimi's own CLI, signed in
with Continue with Kimi, in every mode. It does not send a membership key from
its own client.

With a membership key and no sign-in, Haskap's own client would send the key to
`https://api.kimi.ai/coding/v1` with its honest identity,
`User-Agent: Haskap/0.7.0-alpha.1`. That makes Haskap itself the model
client. Kimi permits a key in "third-party development tools and platforms",
and sends calls "in your own product" to the Kimi Platform. Kimi does not say
which of the two Haskap's own client is, so the terms do not settle it. Users
report that the endpoint refuses other
clients ("Kimi For Coding is currently only available for Coding Agents such as
Kimi CLI, Claude Code, Roo Code, Kilo Code, etc.",
[kimi-cli#1947](https://github.com/MoonshotAI/kimi-cli/issues/1947), not
official, read 2026-10-10), and posing as a listed agent is a stated violation.

A saved key is kept and shown as not used. The egress proxy refuses a request
on it unsent (`haskap_route_restricted`).

## GLM Coding Plan through Claude Code

**Status: Open question.**

What Haskap does:

* Runs the same pinned, unmodified Claude Code, with the same flags and tool
  boundary as the Claude subscription, in a separate configuration directory.
* Sets Z.ai's documented environment: `ANTHROPIC_BASE_URL` at Z.ai's coding
  endpoint, the Z.ai key as `ANTHROPIC_AUTH_TOKEN` in that process's
  environment only, `ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL` and
  `API_TIMEOUT_MS`.
* Lets the sandbox reach only the endpoint's host, through an allow-list.
* Never sends a model request with the key from its own client: the
  connection has no egress proxy route. Haskap's own client sends the key only
  on the quota read, the same read that Z.ai's `glm-plan-usage` plugin makes.
* Claude Code reports `claude-cli/<version> (external, sdk-cli)`; Haskap does
  not change it.

| Category | Quote | Source (read 2026-10-17) |
|---|---|---|
| Permission | "The GLM Coding Plan is limited to use within the following officially supported tools and product environments" (Claude Code listed) | [Supported tools](https://docs.z.ai/devpack/tool/others) |
| Permission | `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `API_TIMEOUT_MS` settings for Claude Code (the guide shows interactive `claude` only) | [Claude Code guide](https://docs.z.ai/devpack/tool/claude) |
| Permission | "agents can participate continuously in code quality workflows, whether in a local development environment or in CI pipelines" | [Best practice](https://docs.z.ai/devpack/resources/best-practice) |
| Permission | "For each project, you can use methods like Subagent to make concurrent model calls." | [Usage policy](https://docs.z.ai/devpack/usage-policy) |
| Restriction | "If the system detects usage through unauthorized or unsupported tools (such as SDK-based access or other third-party integrations), some subscription benefits may be restricted" | [Subscription terms §4.2](https://docs.z.ai/legal-agreement/subscription-terms) |
| Restriction | "You shall not use the GLM Coding Plan quota for general-purpose API access or any scenarios outside such tools, including but not limited to directly invoking model APIs from your own applications, bots, websites, SaaS products or other systems" | Subscription terms §4.2 |
| Restriction | "licensed only to the individual natural person associated with such account" | Subscription terms §4.3 |
| Restriction | "Violations of the Usage Rules may trigger risk control measures, including rate limiting, account freezing, or other restrictions." | Usage policy |
| Unresolved | Z.ai may act if it "reasonably suspects ... bulk or automated usage on behalf of others" | Subscription terms §4.3 |
| Unresolved | "SDK-based access" is not defined, and how it is detected is not stated. No Z.ai page mentions `claude -p`, headless mode or stream-json. | Subscription terms; docs.z.ai |

**Assessment.** Z.ai lists Claude Code and describes automated, multi-agent
coding, but may restrict "SDK-based access" and forbids calls from "your own
applications". Haskap never calls the API itself; Claude Code does. Whether
headless Claude Code started by a local orchestrator counts as "Claude Code"
or as "SDK-based access" is not stated, and Z.ai's risk control may treat the
`sdk-cli` identity as SDK access. This is not confirmed compliance, and Haskap
will not alter the identity to avoid the question. The connection is usable.
Real requests to Z.ai were recorded on 2026-10-17 on an earlier revision and
were not re-run on this release's source. That they worked does not answer
this question.

Conditions: own use on the owner's own plan; Claude Code unmodified.

## GitHub Copilot through the GitHub Copilot CLI

**Status: Supported with conditions.**

What Haskap does:

* Runs the pinned GitHub Copilot CLI (`config/toolchains.yaml`, `copilot`), unmodified, as
  one `copilot -p` process per turn with `--output-format json`, in a bubblewrap sandbox of its
  own: an empty home and only Haskap's folder for it writable. When it answers a catalog
  entry's requests on Linux, it runs in an empty folder at the path the entry works in, so the
  working directory it tells the model is the entry's; it is given nothing of the project.
  (Elsewhere its instructions name that path.) Updates (`--no-auto-update`,
  `COPILOT_AUTO_UPDATE=false`), plugins, its telemetry (`--disable-client-telemetry`), its
  history sync (`--sync-session=off`, `remoteExport: false`), its built-in MCP servers
  (`--disable-builtin-mcps`, including GitHub's web search) and the working folder's
  instructions (`--no-custom-instructions`) are off.
* Gives Haskap's tools through MCP only (`--additional-mcp-config`, `--allow-tool haskap`) and
  denies the CLI's own (`--deny-tool` for shell, write, read, url and memory; "Deny rules win
  over every allow"). The role's instructions are a custom agent of the session's own whose
  `tools` list names Haskap's MCP server only. A tool of the CLI's own that ran ends the turn
  as a broken boundary.
* Sign-in is the CLI's own `copilot login --device-code`: the page shows GitHub's page and
  the one-time code. The CLI keeps the credential in its own configuration folder (its
  documented `storeTokenPlaintext` setting, since no keyring reaches its sandbox), which Haskap
  never reads, copies or sends. No GitHub token variable reaches the CLI.
* The plan (`copilot_plan`, `access_type_sku`), the model list and the quota are read from the
  CLI's own SDK server (`copilot --headless --stdio`: `account.getCurrentAuth`, `models.list`,
  `account.getQuota`), as GitHub reports them; Haskap keeps no plan ladder of its own.
  `account.getAllUsers`, whose answer can carry a token, is never called.
* Bounded requests: the CLI has no per-turn request limit. Haskap counts each model request
  the CLI reports (`assistant.turn_start`) and ends the process at the turn's grant once a tool
  call completes, before its result could go back (best effort, at most one request over).

| Category | Quote | Source (read 2026-11-18) |
|---|---|---|
| Permission | "You can pass a prompt directly to Copilot CLI in a single command, without entering an interactive session." The page describes this for use "in scripts, CI/CD pipelines, and automation workflows". | [Running GitHub Copilot CLI programmatically](https://docs.github.com/en/copilot/how-tos/copilot-cli/automate-copilot-cli/run-cli-programmatically) |
| Condition | "Always give minimal permissions"; "Avoid using overly permissive options (such as `--allow-all`) unless you are working in a sandbox environment." | Same page |
| Permission | "You can embed GitHub Copilot's agentic engine into your own applications, services, and developer tools"; available "to all existing GitHub Copilot subscribers, including Copilot Free for personal use". | [Copilot SDK is now generally available](https://github.blog/changelog/2026-06-02-copilot-sdk-is-now-generally-available/) |
| Permission | The licence grants "a non-exclusive, non-transferable, royalty-free license to install and run copies of the GitHub Copilot CLI". | [GitHub Copilot CLI License](https://github.com/github/copilot-cli/blob/main/LICENSE.md) |
| Restriction | The licence does not grant the right to "Modify, adapt, translate, or create derivative works of the Software". | Same licence |
| Note | "Each prompt to Copilot CLI uses one premium request with the default model. For other models, this is multiplied by the model's rate." "Requests to the included models may be subject to rate limiting." | [Requests in GitHub Copilot](https://docs.github.com/en/copilot/concepts/copilot-billing/understanding-and-managing-requests-in-copilot) |
| Note | Copilot moved to usage-based billing (AI credits) on 2026-06-01; annual plans stay on premium requests until they renew. The CLI reports whichever the account uses. | [GitHub Copilot is moving to usage-based billing](https://github.blog/news-insights/company-news/github-copilot-is-moving-to-usage-based-billing/) |
| Note | Copilot Business and Enterprise bought from GitHub are governed by the GitHub Generative AI Services Terms; other users by section J of the GitHub Terms of Service. Neither addresses third-party programs that drive the CLI. | [GitHub Terms for Additional Products and Features](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features) |
| Note | GitHub also officially supports a paid Copilot plan in OpenCode ("GitHub Copilot now supports OpenCode"). Haskap uses GitHub's own client instead. | [GitHub Changelog, 2026-01-16](https://github.blog/changelog/2026-01-16-github-copilot-now-supports-opencode/) |

Conditions: a Business or Enterprise organization's policies (models, MCP servers, content
exclusion) apply to the CLI as GitHub enforces them; an organization that blocks MCP servers
other than its registry's blocks Haskap's tools.

## Antigravity through the Antigravity CLI

**Status: Supported with conditions.**

What Haskap does:

* Runs the pinned Antigravity CLI (`config/toolchains.yaml`, `antigravity`: Google's release build,
  checked by sha512, sha256 and the program's own sha256), unmodified, as one `agy acp` process per
  session, in a bubblewrap sandbox of its own: Haskap's folder for it as its home, writable, and
  nothing of the person's (`~/.gemini` is never read). Its updates are off
  (`AGY_CLI_DISABLE_AUTO_UPDATE`) and so is its telemetry (`telemetryEnabled: false`); its sandbox
  has no network of its own, and its one way out is an allow-list gate to Google's API hosts, on
  which Google's telemetry host is not, so telemetry cannot leave whatever its settings say.
* Gives Haskap's tools through MCP only (in `session/new`, offered at once with
  `_meta.antigravity.eagerMcpServers`). The role's instructions are a custom agent of the session's
  own (`excludeDefaultComponents: true`, `tools: []`): it is the whole system prompt, and the
  model is offered no tool of the CLI's own that acts (checked against a local stand-in model:
  only Haskap's tools and the CLI's `list_resources`, `read_resource` and `manage_task`, which
  nothing can start a task for). Every permission the CLI asks for is answered by Haskap: Haskap's
  tools approved once, any other rejected; a tool of the CLI's own that ran ends the turn as a
  broken boundary.
* Sign-in is the CLI's own `agy login`, which the owner runs in a terminal with the command the
  page shows: Google's page and its code are the owner's and the CLI's alone. The CLI keeps the
  credential in a file in its own folder (`AGY_CLI_FORCE_FILE_TOKEN_STORAGE`, since no keyring
  reaches its sandbox), which Haskap never reads, copies or sends. Haskap asks the CLI only
  whether it is signed in (`agy login --status`) and which models it may use (`agy models`).
* Run live on 2026-12-21 with a Google AI Pro account: the CLI listed the plan's models, a Haskap
  agent's turn called a Haskap tool and completed in three requests (two and the title), and the
  gate refused the CLI's telemetry (`play.googleapis.com`) and profile picture
  (`lh3.googleusercontent.com`) hosts while its model requests went to `daily-cloudcode-pa` and
  `aicode.googleapis.com`.
* Bounded requests: the CLI reports each model request's tokens as it ends and asks Haskap's
  permission before each of Haskap's tools; at the turn's grant Haskap answers that permission
  "cancelled" and cancels the turn, so no request follows (hard, no overshoot). A new session's
  first turn counts one more request: the title the CLI asks a small model for itself.

| Category | Quote | Source (read 2026-12-21) |
|---|---|---|
| Permission | "However, running the unmodified Antigravity harness through its supported interfaces" is permitted, including "wrapping it with a third-party user interface (e.g., via agent client protocol)", "calling it as a tool or subagent from another harness" and "using the Antigravity CLI in headless mode". | [Google Antigravity Additional Terms of Service](https://antigravity.google/terms), section 6 |
| Permission | "Yes, running the unmodified Antigravity CLI in headless mode (agy -p)—including calling it as a tool or subagent from another harness—is permitted under our Terms of Service." | [Antigravity FAQ](https://antigravity.google/docs/faq) |
| Restriction | Not permitted: "using entitlements or credentials (such as OAuth tokens) directly within third-party software, tools, or services outside the official Antigravity runtime", "modifying or bypassing the Antigravity runtime", "repurposing the Antigravity harness to act as a raw model proxy for an external agent loop or inference backend", and "sharing, pooling, or reselling individual entitlements across multiple users". | Terms, section 6 |
| Note | "Violations may result in suspension of your Antigravity access with an appeal path for re-enablement. This will have no impact on your broader Google account." | Terms, section 6 |
| Note | "Your editor launches `agy acp` as a subprocess and talks to it with JSON-RPC over `stdin` and `stdout`." | [Antigravity CLI: ACP](https://antigravity.google/docs/cli/acp) |
| Note | The CLI's telemetry: "By using Antigravity CLI, you agree to help improve the product by allowing Google to collect and use your Interactions data"; "You can choose to opt out at any time via your settings." Some third-party models "require logging and retention" (terms, section 5): Haskap offers only the models the CLI lists for the account, with telemetry off. | [Antigravity CLI](https://antigravity.google/docs/cli/using/), terms section 5 |
| Note | The CLI publishes no licence; it is Google's program, used under these terms. Haskap downloads Google's own release build for each platform and never redistributes it. | [google-antigravity/antigravity-cli](https://github.com/google-antigravity/antigravity-cli) |

How Haskap keeps to the restrictions: it runs the unmodified CLI through ACP, never reads or
uses its credential, never sends a request of its own on the account (the CLI runs its own agent
loop, with Haskap's role and tools), and is one person's installation: one owner, whose own Google
account is signed in, never shared ([Compliance](../reference/compliance.md)). Not built on macOS
or Windows yet (their sandboxes are still to be made).

## Catalog entries on a plan

A catalog entry ([entries.md](../guides/entries.md)) uses a plan only in the ways the sections above
already rely on: the plan's own client makes every request, signed in as above. There are
three ways, and Haskap's controls are the same in each (the entry's sandbox, its command
check, its limits and the checks on its results).

* **The plan's own client as the entry, ChatGPT.** Codex CLI as an entry runs the same
  pinned, unmodified Codex as `codex exec`. Its requests go to Haskap's proxy on the run's
  grant, and the proxy sends them to the Responses API with the access token from the Sign
  in with ChatGPT session above, read when each request is sent. The token is never in
  Codex's environment or its sandbox. The requests carry Haskap's own user agent, which is
  the app the person signed in to. Only an entry that is Codex may use the plan this way
  (`harness.entries.support.NATIVE_CLIENTS`).
* **The plan's own client as the entry, Claude.** Claude Code as an entry runs the same
  pinned, unmodified Claude Code binary, signed in with Claude Code's own sign-in in its
  own folder. Haskap binds that folder into the entry's sandbox and never reads it. The
  sandbox has no network except an allow-list gate to Anthropic's hosts on port 443, a
  `CONNECT` proxy whose TLS session is Claude Code's own. Haskap sets no base URL, header or
  user agent. Usage is read from what Claude Code reports.
* **The plan's own client as the entry, Claude, on a machine.** Claude Code runs unmodified on
  the machine with its API base at Haskap's proxy on this computer, holding only the run's
  grant as its OAuth token, so it sends its requests as it does signed in. The proxy accepts
  only Claude Code's own Messages API requests (its paths, User-Agent, headers, betas and
  system prompt opening), and sends each to Anthropic with the access token of Claude Code's
  own sign-in on this computer (never its refresh token; Claude Code renews it itself). The
  sign-in never leaves this computer. This is Haskap's proxy sending a request with the plan's
  credential, which the "route requests through ... plan credentials" and Usage Policy
  "proxy" passages above leave unresolved; the owner chose it, the client being Claude Code
  itself.
* **Re-hosting, either plan.** An entry whose model client is not the plan's own
  (mini-swe-agent, Codex on Claude, Claude Code on ChatGPT) is answered by the plan
  sessions Haskap's own roles already use: `claude -p` on the Claude subscription, and the
  Codex app-server on the ChatGPT plan. Neither session has any tools of its own. The
  entry's tools are served to it over MCP, as Haskap's tools are to its own roles. The
  entry's system prompt is the session's instructions, and each request's new messages are
  the turn. The plan's own client makes every request; the entry's client talks only to
  Haskap's proxy.

Fable models stay refused on the Claude subscription. The person starting the run consents
to the work, as above.

## Haskap's own agents on an API key

On an API key or OpenRouter, Haskap and a planning chat's guests run
on the same pinned, unmodified Claude Code as on the Claude plan, set up as Claude Code
documents for an LLM gateway: `ANTHROPIC_BASE_URL` at Haskap's model proxy and a grant token
as `ANTHROPIC_AUTH_TOKEN`, in a configuration folder with no sign-in. The key stays in the
proxy, which sends each request with Haskap's own user agent, as for any request on that key.
Requests are priced and held to the conversation's spending limit. Kimi Code's membership key
stays unused here, as above.

## What remains unresolved

| Open question | Who can resolve it | Until then |
|---|---|---|
| Is headless Claude Code (`claude -p`, `sdk-cli` identity), started by a local orchestrator, a supported tool on the GLM Coding Plan, or "SDK-based access"? | Z.ai | Usable; stated in Help. Z.ai's risk control may restrict benefits. |
| Is a run that a person starts, and that then continues without a person over ACP, "interactive use" of Kimi Code? | Moonshot AI | Offered in every mode. Check Kimi's terms for your use. |
| May Haskap's own client, with its honest User-Agent, use a Kimi Code membership key? | Moonshot AI (or by listing Haskap) | Not used: Haskap uses Kimi Code through Continue with Kimi. |
| Does Anthropic treat a local app that runs the unmodified Claude Code as a "third-party tool", whose use it may bill to usage credits? | Anthropic | Usable; stated here. |
| What form of "express consent before background use" does OpenAI expect? | OpenAI | The start of each run is taken as that consent. |
| May Haskap's page relay the sign-in code into an unmodified Claude Code? | Anthropic | Restricted. Sign in in a terminal. |
| May Haskap be offered to other people on claude.ai limits? | Anthropic ("Unless previously approved") | The owner's own installation only. |
| Does "route requests through Free, Pro, or Max plan credentials on behalf of their users" cover a self-hosted app that runs the owner's own Claude Code for the owner? | Anthropic | Usable for the owner's own use only. |
| Does the Usage Policy line effective 12 Nov 2026 ("services that route requests through consumer subscriptions") cover a self-hosted orchestrator running the owner's own Claude Code? | Anthropic | Re-checked 2026-11-22: in force since 12 Nov 2026 with that wording. It covers "individuals using our apps (such as Claude.ai and Claude Code)" and does not address a person's own self-hosted use. The owner decides; Haskap is unchanged meanwhile. |
| Is a paid or remotely hosted Haskap eligible for ChatGPT plan usage? | OpenAI (interest form) | Local, personal, unpaid use only. |
| Does a run's re-hosted catalog entry, answered by turns of the owner's own Antigravity CLI with that entry's tools, count as "calling it as a tool or subagent from another harness"? | Google | Usable for the owner's own runs; stated here. |
| Is there a limit on concurrent Antigravity sessions for one account? | Google | At most 4 steps at once per subscription account on this computer, or the number the owner chooses. |
| What is "ordinary, individual usage" (Anthropic), and what concurrency is acceptable (Z.ai, Kimi), for unattended multi-agent runs? | Each provider | At most 4 steps at once per subscription account on this computer, or the number the owner chooses. On a consumer plan, 1 is the careful choice. |
