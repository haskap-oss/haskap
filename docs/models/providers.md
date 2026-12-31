# Model providers

Haskap runs its agents on the models of the providers you connect in
**Settings > Models**. Each way to use a provider is its own connection, with
its own credential, its own billing and its own **Use this connection** switch,
and one connection never changes another. A connection not made yet is a line
under **Connect another**: its **Connect** opens a short guide with the sign-in
or the key field. A connected one is a line under **Connected** that opens to
its models, usage, warnings and actions.

| Provider | Connection | Credential | Runs through | Status |
|---|---|---|---|---|
| Anthropic | Anthropic API | `ANTHROPIC_API_KEY` | Haskap's egress proxy | Supported |
| OpenRouter | API | `OPENROUTER_API_KEY` | Haskap's egress proxy | Supported, curated models |
| Anthropic | Claude subscription | Claude Code's own sign-in, in a terminal | Claude Code 2.1.332 | Supported |
| OpenAI | OpenAI API | `OPENAI_API_KEY` | Haskap's egress proxy | Supported |
| OpenAI | ChatGPT plan | **Continue with ChatGPT** (Sign in with ChatGPT) | Codex 0.171.0 | Supported |
| Kimi | Kimi Platform (API) | `KIMI_API_KEY` | Haskap's egress proxy | Experimental |
| Kimi | Kimi Code | **Continue with Kimi** | Kimi Code CLI 2.1.1 | Experimental |
| GLM (Z.ai) | GLM Coding Plan | `ZAI_CODING_API_KEY` | Claude Code 2.1.332 | Experimental |
| GLM (Z.ai) | GLM API (pay per use; International (z.ai) or China (bigmodel.cn)) | `ZAI_API_KEY` | Haskap's egress proxy | Experimental, no real request made yet |
| Qwen (Alibaba Cloud) | Qwen API (Model Studio, pay per use; International (Singapore) or China (Beijing)) | `DASHSCOPE_API_KEY` | Haskap's egress proxy | Experimental, no real request made yet |
| Gemini (Google) | Gemini API (AI Studio key, pay per use) | `GEMINI_API_KEY` | Haskap's egress proxy (chat through Google's OpenAI-compatible endpoint; an entry's own Gemini client through Haskap's Gemini route) | Experimental, no real request made yet |
| GitHub Copilot | Subscription | **Sign in with GitHub** (the CLI's own device-code sign-in) | GitHub Copilot CLI 1.0.119 | Experimental |
| Gemini (Google) | Google plan (Antigravity): your Google account's quota | **Sign in with Google** (the CLI's own `agy login`, in a terminal) | Antigravity CLI 1.6.1 | Experimental; Linux only |
| Local model | Your own server, or one Haskap runs for you | none, or `LOCAL_MODEL_API_KEY` when your server needs one | Haskap's egress proxy | Experimental |

The Qwen API's models are the Qwen models Model Studio's own list gives for the key's
region (`GET /api/v1/models?providers=qwen`), each with its window and its price from that
list (the highest of its input-length ranges, read as US dollars, so the spending cap never
prices a request below its cost). A key works only in the region it was made in. Not built
yet: the Qwen subscription (chat.qwen.ai Plus or Pro, through Qwen Code) and Alibaba Cloud's
Coding Plan (see the roadmap).

A subscription connection is billed by the provider's plan quota and a paid
API connection per token with your key
([Subscription and API billing](billing-and-limits.md#subscription-and-api-billing)).
The runtime versions are pinned in `config/toolchains.yaml`. Every connection
had real requests on 2026-10-17 on an earlier revision, not re-run on this
release's source ([How far it was verified](../reference/capabilities.md#how-far-it-was-verified)).

## Before you connect

* Sign in to Haskap as the owner ([Signing in](../install/access.md#signing-in)).
  Connecting a provider is separate from that sign-in.
* `./setup.sh` installs the runtimes of the subscription connections (Codex,
  the Kimi Code CLI, Claude Code, the GitHub Copilot CLI, the Antigravity CLI). It signs in to nothing, sends no model
  request and uses no quota. A connection whose runtime is missing says so and gives
  the `./setup.sh install …` command.
* Connecting sends no model request. Haskap never tests a key or a model by
  calling it ([Availability](#availability)).

### Keys

A key typed in Settings > Models is saved in the data folder (`config/provider-keys.json`,
mode 0600). Every sandbox hides that folder. Work started from the page uses
the saved key and never an exported key. A key exported in a shell applies
only to the `harness` commands started from that shell.
A new or replaced API key applies to the next conversation turn or run; a
run that is running keeps the API key it started with. Haskap reads the GLM
Coding Plan key again each time a session starts, so a replaced GLM key can
reach later sessions of a running run; the run's checks then report that it
used another key.

Saving a key sends nothing to the provider. **Replace key** saves another key.
**Disconnect** removes the saved key from this computer; it does not revoke the
key at the provider.

## OpenRouter

Open **Settings > Models**, choose **Connect** on **OpenRouter**, save your API
key, then check the connection. Make keys at
[OpenRouter](https://openrouter.ai/settings/keys). It needs no provider CLI.

Checking calls the authenticated `/api/v1/key` endpoint before reading the
public model list. It makes no inference request. A valid key does not prove
the account has credits or access to every listed model. Keys use the existing
private provider store and are withheld from agents and the renderer.

The models offered are a curated list in the model registry
(`openrouter/...` records in `harness/catalog/models.yaml`). Availability still
depends on OpenRouter. Haskap can suggest
models for each role and fill untouched profiles when this connection becomes
usable. Manually saved profiles stay saved. Model selection does not authorize
charges: paid requests retain the approved API allowance and request limits.

References retain the underlying model (`openrouter/<provider>/<model>`). Independent reviews still require a
different training family. Claude on OpenRouter cannot independently review
Claude on an Anthropic API or subscription connection. Automatic aliases and
server-side model fallback lists are refused; failover between hosts serving
the same explicit model is allowed.

Each request requires parameter support and caps provider prices using the
run's pinned price table. Non-token request/image fees are capped at zero.
Published long-context and cache-write rates are included conservatively;
cost estimates can therefore exceed the invoice. Paid server search/plugins,
audio/video/file processing and non-text output are not covered. Insufficient
credits pauses that connection instead of repeatedly retrying it.

Sources: [authentication](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-api-key),
[provider price limits](https://openrouter.ai/docs/guides/routing/provider-selection),
and [public model metadata](https://openrouter.ai/api/v1/models), checked 2026-10-29.

## Anthropic

### Anthropic API

1. Create an API key in the Claude Console and buy credits there. On a Max or
   Team plan, Anthropic also gives monthly API credits to one linked Console
   organization; a key from that organization uses them first.
2. In **Settings > Models**, choose **Connect** on **Anthropic API** and paste the key.
3. Optional: if the key is not scoped to one workspace, choose **Advanced** and
   type the **Workspace ID (optional)**.
4. Choose **Save key**.

Requests go through Haskap's egress proxy to `api.anthropic.com` only, with
the `anthropic-version` header and, if set, the `anthropic-workspace-id`
header. Each request counts against the API spending limit of the run or
conversation ([API spending limit](billing-and-limits.md#api-spending-limit)).

### Claude subscription

The Claude subscription runs through Claude Code, Anthropic's own program,
unmodified, on the execution computer. Haskap passes it only the command-line
flags and environment variables Claude Code documents.

1. Make sure Claude Code is installed: `./setup.sh install claude-code`.
2. In **Settings > Models**, choose **Connect** on **Claude**, then **Sign in with Claude**.
   It shows a command for a terminal on the execution computer, with
   **Copy command**.
3. Run that command in a terminal on the execution computer. It is Claude
   Code's own `claude auth login --claudeai`, in an empty folder of Haskap's
   that only this sign-in uses.
4. Sign in on Anthropic's page. If the page shows a code, paste it into Claude
   Code in that terminal.
5. Choose **Check sign-in**. **Claude** moves to **Connected** and shows
   **Signed in as** your account and plan.

Haskap's page does not start the sign-in or take the code. Anthropic does not
permit other apps to offer Claude sign-in or to collect Claude sign-in codes
([Provider restrictions](#provider-restrictions)).

The sign-in is kept in Haskap's own folder for it (`state/claude-code/signin`
in the data folder), not in your `~/.claude`. Haskap moves it there from the
folder of the terminal sign-in and keeps only what belongs to a Claude account
sign-in. The one agent sandbox that can see it is that of Claude Code itself
when it runs from the Catalog on your Claude plan. A sign-in through a company
gateway, an Anthropic Console account or a cloud provider is not used on this
connection. No API key reaches Claude Code: with one in sight, Claude Code would
bill the API instead of the plan. Use the Anthropic API connection for API
billing.

**Sign out** runs `claude auth logout`: Claude Code removes its sign-in and
asks Anthropic to end it.

What the connection can say:

* "Claude ended the sign-in": a request was refused and Claude Code could not
  renew the sign-in. Sign in again.
* Signed in another way: Claude Code in Haskap's directory holds an API key or
  another method. Sign out, then sign in with Claude.

Models: the Claude models of the [model registry](#model-registry), except
Fable. Fable models on the Claude subscription are not supported: in the mode
Haskap runs it, Claude Code bills a Fable request to usage credits without
asking when the plan does not cover it. Use Fable on the Anthropic API. Claude Sonnet 4.6 has a 200,000-token window on
the subscription (its 1M window needs usage credits).

Usage credits are a setting in your Claude account. When they are on, use
past the plan's limits is billed at API rates from a prepaid balance. The
connection's **Warning** says so; Haskap cannot change the setting
([What Haskap cannot limit](billing-and-limits.md#what-haskap-cannot-limit)).

## OpenAI

### OpenAI API

1. Create an API key in the OpenAI platform and buy prepaid credits. OpenAI
   turns auto-reload on by default when you buy credits; turn it off if you do
   not want automatic purchases.
2. In **Settings > Models**, choose **Connect** on **OpenAI API** and paste the key.
3. Optional: choose **Advanced** and type the **Organization ID (optional)**
   and **Project ID (optional)**. They are needed only if you belong to
   several organizations or use a legacy user key; usage is billed to them.
4. Choose **Save key**.

Requests go through Haskap's egress proxy to `api.openai.com` only. Some models
need OpenAI's organization verification first. Projects with data residency
(regional API domains) are not supported.

### ChatGPT plan

The ChatGPT plan runs through Codex, OpenAI's runtime, with OpenAI's
**Sign in with ChatGPT**.

1. Make sure Codex is installed: `./setup.sh install codex`.
2. Open Haskap in a browser **on the execution computer**.
3. In **Settings > Models**, choose **Connect** on **ChatGPT**, then **Continue with
   ChatGPT**. OpenAI's page opens in a new tab.
4. Sign in there and allow ChatGPT plan usage. The first sign-in registers the
   app as **Haskap**; you can edit that name on OpenAI's page before you
   approve.
5. Wait until **ChatGPT** moves to **Connected** with the account. Haskap then
   reads the account's model list (free, no model request).

OpenAI returns the browser to `127.0.0.1`, so the sign-in works only from a
browser on the execution computer. Another device shows why. After the
sign-in, runs started from any signed-in browser can use the plan.

Haskap keeps the tokens in its own file (mode 0600) and gives the access token
to Codex in its environment only. It never reads Codex's own `auth.json`.

**Disconnect** asks OpenAI to end the sign-in and removes the tokens. The app
registration stays, so **Sign in again** signs the same account in again. To
connect another ChatGPT account, choose **Use another ChatGPT account**.

Models: the OpenAI models the account's model list names and the pinned Codex
runs. GPT-5.4 is on the OpenAI API only. On the plan, the GPT models have the
272,000-token window of the pinned Codex's catalogue, not the 1,050,000 of the
API. OpenAI's help centre gives GPT-6.1 Sol a default window of 500,000 in
Codex; the pinned Codex does not use it.

## Kimi

Kimi Code and the Kimi Platform are separate products, with separate keys,
consoles and billing: a key for one does not work on the other.

### Kimi Platform (API)

The Kimi Platform connection is experimental.

1. Create a key on the Kimi Platform (`platform.kimi.ai`, or `platform.kimi.com`
   for China) and recharge it (at least $1).
2. In **Settings > Models**, choose **Connect** on **Kimi Platform** and paste the key.
3. Choose the **Region** the key was made on: **International
   (platform.kimi.ai)** or **China (platform.kimi.com)**.
4. Choose **Save key**.

Haskap sends the requests of an International key to `api.moonshot.ai/v1`
and those of a China key to `api.moonshot.cn/v1`.

The China platform bills in CNY at its own prices. Haskap's spending limits use
the international USD prices, so they are approximate for a China key;
Haskap says so when China is chosen.

### Kimi Code

Kimi Code is experimental. It can be used by every agent: **Haskap** and a run's roles. A person starts every
conversation and every run. Haskap never puts the Kimi Platform in its place
when Kimi Code is unavailable: a run moves to the next entry of the agent's
profile.

1. Make sure the Kimi Code CLI and its Node are installed:
   `./setup.sh install node kimi-code`.
2. In **Settings > Models**, choose **Connect** on **Kimi Code**, then the account's
   service: **kimi.ai account** or **kimi.com account (China)**.
3. Choose **Continue with Kimi**. Kimi's page opens and shows the same code as
   Haskap.
4. Sign in on Kimi's page and approve. This works from a browser on any device.
5. Wait until **Kimi Code** moves to **Connected** with **Signed in as** your
   Kimi account.

Haskap runs its own Kimi Code CLI server (`kimi web`) on `127.0.0.1`, in a
sandbox, with its data in the data folder (`state/kimi-code/`), not your
`~/.kimi-code`. Before it sends anything, Haskap compares the server's version
and served schema with the pinned 2.1.1. If they differ, nothing is signed in
or sent, and the connection says to run `./setup.sh install kimi-code`.

Haskap uses Kimi Code through Kimi's own CLI, signed in with **Continue with
Kimi**. Haskap never sends a Kimi Code membership key from its own client, and
the page does not ask for one. A key saved earlier is kept and shown as "kept
but not used".

**Disconnect** signs the CLI out and removes any saved membership key. Kimi may
still list the computer under Device Management in your Kimi account; remove
it there to end the sign-in on Kimi's side.

Models: `k3.1-pro`, `k3.1-pro-highspeed`, `k3`, `k3-256k`, `kimi-for-coding`
and `kimi-for-coding-highspeed`, Kimi Code's own ids (not the Platform's). Some need a minimum membership tier
([Usage and plan tier](#usage-and-plan-tier)). Kimi retires `k3` and `k3-256k` from the plan on
18 December 2026 and names `k3.1-pro` in their place: from that day they are unavailable here,
and a recommended setup no longer proposes them.

Extra Usage is a setting in your Kimi account that can charge use past the
membership limit. The connection's **Warning** says so; Haskap cannot read or change
the setting.

## GLM API

The GLM API is Z.ai's pay-per-use API: every request is billed per token to
your Z.ai balance (a usage bundle, where you bought one, is used first), and
Haskap admits a request only within your spending cap. It is experimental: no
real request to Z.ai has been made from this release.

1. Create a **Standard API Key** where your account is: `z.ai/manage-apikey/apikey-list`
   (International) or `bigmodel.cn/usercenter/proj-mgmt/apikeys` (China), and
   top up the balance.
2. In **Settings > Models**, under **Connect another**, choose **Connect** on
   **GLM API**.
3. Choose the **Region** the key was made on: **International (z.ai)** or
   **China (bigmodel.cn)**.
4. Paste the key and choose **Save key**.

Haskap sends the requests of an International key to `api.z.ai/api/paas/v4`
and those of a China key to `open.bigmodel.cn/api/paas/v4`, the endpoints
docs.z.ai and docs.bigmodel.cn give. The China platform bills in CNY at its
own prices; Haskap's spending limits use the international USD prices, so they
are approximate for a China key, and the pop-up says so when China is chosen.

A GLM Coding Plan key is a different key. Z.ai manages Standard API Keys and
Coding Plan keys separately, and a plan key may not be used for direct API
calls. Haskap does not save the key saved for one connection as the other's.

Z.ai documents no model list, so nothing is read when you save a key. The
models are the ones Haskap pins from Z.ai's model pages (read 2026-11-20):
`glm-5.3`, `glm-5.3-flash`, `glm-5.3-flashx` and `glm-5.2` (1M window), and
`glm-5.1`, `glm-5` and `glm-4.7` (200K window), each with a 128K output limit
sent as `max_tokens`. Their prices are those on Z.ai's pricing page
(`docs.z.ai/guides/overview/pricing`, in USD), in `config/prices.yaml`.
An international key can search the web through Z.ai's Web Search API once Paid
web search is on ([research.md](../guides/research.md#paid-search)). Haskap records no image input for GLM.

**Disconnect** removes the saved key.

## GLM Coding Plan

The GLM Coding Plan is experimental. Real requests to Z.ai (one Haskap
turn) were recorded on 2026-10-17 on an earlier revision; they were not re-run
on this release's source. It runs through the pinned Claude Code against Z.ai's Anthropic-compatible coding
endpoint, as Z.ai documents it for Claude Code. Z.ai has no sign-in to run.

1. Make sure Claude Code is installed: `./setup.sh install claude-code`.
2. Create a key for your GLM Coding Plan on Z.ai: a **Personal Coding Plan**
   key at `z.ai/manage-apikey/apikey-list`. A Team Plan member uses the Team
   Plan key from **Team Coding Plan → My Plan**. Not a **Standard** key: Z.ai
   bills a Standard key to your balance even through Claude Code, and Haskap
   cannot tell the two apart from the key.
3. In **Settings > Models**, choose **Connect** on **GLM Coding Plan** and paste the
   key.
4. Choose the **Region**: **International (z.ai)** or **China
   (bigmodel.cn)**. Haskap sends the requests to `api.z.ai` or
   `open.bigmodel.cn`.
5. Choose **Save key**.

Saving sends nothing. Z.ai documents no free way to check a key, so the
connection shows as connected until Z.ai refuses the key in a request.

When Z.ai answers `1113` (Insufficient balance or no resource package), the key
works but the plan has no active package or balance for this region. Haskap
says so, treats it as a usage limit and moves the work to the agent's backup.
Check the plan on z.ai, or choose the other region.

The plan's Claude Code is kept apart from the Claude subscription:

* It has its own configuration directory (`state/glm-coding/config` in the data
  folder) and never reads the Anthropic sign-in or your `~/.claude`.
* It gets the Z.ai key as `ANTHROPIC_AUTH_TOKEN` and Z.ai's endpoint as
  `ANTHROPIC_BASE_URL`, in its environment only.
* Its sandbox has one way out: an allow-list that connects to the region's host
  on port 443 and to nothing else. A request to any other host, Anthropic's
  included, is refused and recorded.

Models: `glm-5.3` and `glm-5.3-flash`, the two the plan serves, with their 1M
window (Z.ai's `[1m]` suffix). Haskap records no image input for GLM, so a role
that reads pictures uses another model. GLM models are their own model family
for reviewer independence.

**Disconnect** removes the saved key.

## GitHub Copilot

GitHub Copilot is experimental. It runs through the pinned GitHub Copilot CLI,
unmodified, in a sandbox of its own.

1. Make sure the CLI is installed: `./setup.sh install copilot`.
2. In **Settings > Models**, choose **Connect** on **GitHub Copilot**, then **Sign in
   with GitHub**. It shows a one-time code.
3. Enter it at `github.com/login/device` in any browser and approve.
4. **GitHub Copilot** moves to **Connected** with your plan and its models.

The sign-in is the CLI's own device-code login. The CLI keeps the credential
in its own configuration folder in Haskap's data folder; Haskap never reads,
asks for or shows it. The plan, the models and the premium-request or AI-credit
usage come from the CLI. If paid usage past the plan is allowed for your
account or organization, GitHub bills it; the connection's **Warning** says so.

## Antigravity

Antigravity is experimental, and Linux only for now. It runs through Google's own Antigravity CLI,
unmodified, as `agy acp`, in a sandbox of its own whose one way out is a gate to Google's API
hosts, with Haskap's tools only: its own tools are off, and so is its telemetry
([Provider terms](providers-policy.md#antigravity-through-the-antigravity-cli)).

1. Make sure the CLI is installed: `./setup.sh install antigravity`.
2. In **Settings**, **Models**, choose **Connect** on **Google plan (Antigravity)**, then
   **Sign in with Google**. It shows a command.
3. Run it in a terminal on the computer Haskap runs on, sign in on Google's page and paste the
   code it shows into the terminal.
4. Choose **Check sign-in**. **Google plan (Antigravity)** moves to **Connected** with the
   models your account may use.

The sign-in is the CLI's own. The CLI keeps the credential in a file in its own folder in Haskap's
data folder; Haskap never reads, asks for or shows it. Each turn uses your Google account's
Antigravity quota, and each new conversation also makes one small request for its title, which
Haskap counts. Google's terms allow running the unmodified CLI from another tool, for your own
use: one account's quota is never shared between people.

## Local model

A local model is an OpenAI-compatible model server on this computer or your
network. In **Settings > Models**, choose **Connect** on **Local model**, then
one of two ways:

* **Your own server**: give its address and the names of the models it serves
  (llama.cpp's server, Ollama, vLLM), and a key only when the server was
  started with one.
* **Haskap runs it for you**: install one of the pinned runtimes and download
  one of its pinned models; each shows its size, the memory it needs and its
  licence. Haskap starts the server when a request needs it.

Requests go through Haskap's model proxy like every connection's, counted
against the run's limits and priced at $0. A local model's family is the family
of the weights it runs, for reviewer independence.

A local server renders each request with its model's own chat template, and runs
on your hardware, so the proxy adjusts these requests for it:

* **One system message, first.** Qwen3.5's template refuses a second system
  message or a later one. The proxy joins the leading system messages into one
  and sends any later one as a user message in the same place.
* **Time to answer.** A request that is not streamed gets nothing back until the
  whole answer is written, so the proxy waits up to an hour for a local server
  (five minutes for a hosted API). The run's time limit and **Stop** still end it.
* **The model's window.** Claude Code and Codex are told the context the server
  runs with, as Haskap starts it or as your server reports it (vLLM's
  `max_model_len`, llama.cpp's `n_ctx`), so they compact their conversation
  before the server refuses it. A prompt that is still too long is refused in
  each client's own words, which it reads to compact.
* **Room to answer.** A model that thinks first could spend a request's whole
  output limit thinking and answer with nothing. On a server that takes a cap on
  thinking (llama.cpp's; vLLM's for the Qwen models Haskap runs), thinking is
  capped at half the request's limit, unless the request sets its own reasoning
  controls.
* **Agents that take turns.** Steps that run at the same time share one local server, which
  answers one request at a time. llama.cpp keeps the other agents' conversations in memory
  meanwhile, so none is read again from the start: up to 4 GB beyond what the model needs where
  this computer has it, and at least 256 MB.
* **The safety check.** Its verdict is asked for without thinking first
  (`reasoning_effort` `none`, else `low` for a server that refuses it), so a
  model that thinks before it answers still gives one in time.

## Turning off and disconnecting

**Use this connection** is on by default. Turning it off:

* keeps the key or sign-in and every agent profile entry that names the
  connection;
* makes the connection Unavailable ("Turned off in Model providers.")
  everywhere at once, and each agent uses the next eligible entry of its own
  profile ([Backups](../guides/agents.md#backups));
* stops new requests through it in every Haskap process. A request already sent
  is not recalled, and the provider may still process and bill it.

The connection then shows the switch off. Turning it on again makes the connection
eligible again; it resumes nothing and sends nothing. Saving a new key or
signing in again does not change the switch.

**Disconnect** (**Sign out** for the Claude subscription) removes what Haskap
holds for that one connection: the saved key, or the sign-in through the
runtime's own sign-out. While a connection is disconnected, a key exported in
a shell does not make it usable. Saving a key or signing in again connects
it again; nothing held before the Disconnect is used again. A run paused
because its connection was disconnected continues only when you resume it
([Stopping, pausing and resuming](../guides/workflows.md#stopping-pausing-and-resuming)).

A connection that a run uses can be switched for another in the agent's profile
([Agent profiles](../guides/agents.md#agent-profiles)). Haskap never changes a primary or
backup that you saved, applied or restored. When a new subscription connects,
Haskap fills empty profiles, and it can update profiles that it filled itself
earlier and that you did not change.

## Availability

Wherever a model is shown on a connection it is **Available** or
**Unavailable**, with one short reason when it is not. Available means eligible
under what Haskap knows. It does not mean that a request was sent or answered:
Haskap sends nothing to find out.

The answer comes from local records only (`harness/providers/availability.py`):

* the connection: connected, turned on, not restricted, key not refused,
  sign-in not ended, its runtime installed, no usage limit that has not reset;
* the model: the connection serves it in the [model registry](#model-registry),
  the account's model list names it (where there is a list), the pinned runtime
  is new enough, the provider has not retired it, and the account's plan tier
  includes it;
* the agent, where one is chosen: the model has what the role needs (tool
  calls, image input), the connection allows the way the role runs
  (interactive or unattended), and for a reviewer the model is of another family than the candidate.

A connection asks about no agent: its models are Available or Unavailable for
connection reasons alone. What an agent needs is checked in the model
pickers on **Agents & workflows**, in run setup and before each call. A choice that becomes
Unavailable stays saved and says why.

Each connection under **Connected** also shows **Last used successfully** with the time and model
of the last request that completed on it, or **Not yet used by Haskap**. A
sign-in, a saved key or a model list never counts as a request that worked.

From a terminal: `.venv/bin/harness models status --route ROUTE` prints each
model of a connection as Available or Unavailable from the same records.

### Model lists

Haskap reads an account's model list only where the provider documents one.
Each read is free and sends no model request.

| Connection | When the model list is read |
|---|---|
| Anthropic API, OpenAI API, Kimi Platform | **Refresh model list** and **Refresh availability**; never when you save a key |
| ChatGPT plan | after **Continue with ChatGPT**, on **Refresh model list** and **Refresh availability** |
| Kimi Code | after **Continue with Kimi**, on **Refresh model list** and **Refresh availability** (with the tier) |
| Claude subscription, GLM Coding Plan, GLM API | never: none documents a list, so Haskap lists the registry's models |

A model the list does not name is Unavailable ("does not list this model for
your account").

### Refresh availability

**Refresh availability** on **Agents & workflows** checks every connection that is
connected and turned on (`harness/providers/catalog_refresh.py`):

* it reads the model list where the table above says there is one;
* it checks each catalogue model of the connection against the runtime Haskap
  pins and the provider's retirement dates, on this computer.

It sends no model request and uses no plan quota. The requests it sends:

| Connection | Requests per refresh |
|---|---|
| Anthropic API, OpenAI API, Kimi Platform | 1 model list GET each |
| ChatGPT plan | 1 model list GET (1 more when the sign-in token is renewed) |
| Kimi Code | 1 model list read and 1 tier read, through the Kimi Code CLI |
| Claude subscription, GLM Coding Plan, GLM API | none |

A connection that is not connected, turned off, disconnected or restricted is
not read. A refresh never turns a connection on or off, never approves
spending and never changes a profile.

A model that a provider lists and that Haskap's catalogue does not have is
shown as not supported by Haskap yet. It is never offered and never proposed:
only models in the [model registry](#model-registry) can be chosen.

Haskap reads a connection when you select **Refresh availability**. When
**Agents & workflows** opens, it reads only the connections that are due: last
checked more than 24 hours ago, key saved or connected again since, or a
different pinned runtime. Two refreshes of one connection within 10 minutes
give the first answer again. Nothing polls in the background. The last results are kept in
`<state>/catalog-refresh.json` (mode 600), without keys.

### Usage limits and Try again

When a subscription refuses a request at its usage limit, Haskap records it for
the connection with the provider's reset time, if the provider gave one.
Settings > Models, every picker, Haskap and run setup then say the same sentence, for
example "Kimi Code is at its usage limit; resets at 14:05."

* With a reset time, the connection is Unavailable until that time. Haskap does
  not poll: the next real request shows whether the provider agrees.
* With no reset time, the connection is Unavailable and offers **Try again**.
  Try again sends nothing itself: it lets the next real request on that
  connection through. If that request completes, the limit ends everywhere. If
  it is refused, the connection is Unavailable again. After 3 refused tries in a
  row, Try again returns only 15 minutes after the last refusal.
* Try again changes nothing else: the profile order, the other checks and the
  API spending limit stay as they were.

A provider that refuses one model for the account's plan makes that model
Unavailable, not the connection. A refused key, an ended sign-in, an expired
plan or a missing runtime is not a limit: the connection says what fixes it.

What a run does at a limit is in
[Plan-limit pauses](billing-and-limits.md#plan-limit-pauses).

### Refused API keys

An API key keeps what its provider answered a real request, by the key's
fingerprint (no key is stored in the record):

| Refusal | Result |
|---|---|
| Wrong key, or a key from the other region (Kimi, Z.ai answer both alike) | Key rejected: replace it, and check its region |
| OpenAI organization or project refused; Anthropic workspace needed or not found | Key rejected: correct the ID under **Advanced** and save the key again |
| Model not given to the account, or organization not verified | That model only is Unavailable |
| Balance used up, or the provider's own spend limit reached | The key is Unavailable until you add credit or raise the limit, then choose **Try again** |
| Rate limit | Until the provider's reset time, or **Try again** when it gave none |

Replacing or removing the key starts afresh. Reaching the run's API spending
limit is Haskap's own limit and is never recorded here.

## Usage and plan tier

Usage reads are experimental. Each connected subscription has a **Usage** block:
the plan tier, each window's share used and left with its reset time, balances
and settings apart, when it was read, and **Refresh**. Haskap's own count of the
requests its runs sent is shown apart and is never the provider's figure: every
device and tool on the account counts toward the same quota.

* Haskap reads usage when you select **Refresh**, when you run
  `.venv/bin/harness usage refresh`, after **Continue with Kimi**, and once
  after a provider refuses a request at a usage limit and gives no reset time.
  A read is never a model request. Haskap reads only a connection that is
  connected, turned on and not restricted.
* One read at a time per connection; a refresh within 30 seconds of the last
  attempt answers from the last reading.
* A failed refresh keeps the last reading, marked as old. A reading is old after
  15 minutes or once a reset time has passed. A value the provider did not give
  is "not reported", never 0.

| Connection | What is read | Shown |
|---|---|---|
| Claude subscription | `claude auth status --json`, and Claude Code's own `/usage` read (`get_usage`, which Claude Code marks experimental) | tier; 5-hour, weekly and per-model weekly windows; usage credits used against their monthly limit |
| ChatGPT plan | the renewed sign-in's plan type | tier only. OpenAI offers no usage read for Sign in with ChatGPT, so Haskap shows the windows Codex reported with Haskap's last request and links ChatGPT's usage page |
| Kimi Code | the Kimi Code CLI server's usage and account reads | tier; 5-hour and monthly windows, and the weekly window on plans that have one (Kimi removed it for new members); the Extra Usage wallet |
| GLM Coding Plan | Z.ai's quota read, as Z.ai's `glm-plan-usage` plugin makes it (Personal plan only) | tier; 5-hour and weekly windows; monthly tool calls |

`.venv/bin/harness usage show` prints the last reading without reading again.
`.venv/bin/harness usage endpoints` lists exactly what a refresh calls.

**Plan tier.** The provider's word decides the tier. Where no read reports it,
or the provider's name for it is not on the registry's list of tiers, the
connection offers a plan choice, kept for that account only and shown as your choice.
Haskap never infers a tier from quota size. The tier decides what the plan
includes:

* a model the provider documents for higher tiers only is Unavailable ("Not
  included in your Kimi Code plan (…)");
* while the tier is not known, such a model is Unavailable until you choose
  the plan;
* a window documented by tier is the tier's: Kimi Code's `k3` and `k3.1-pro`
  have 1M on Pro and Allegretto. Kimi no longer states a Plus or Moderato
  window for either, so Haskap holds both to 256K there. That figure is
  provisional, and the account's model list replaces it once Kimi reports one
  (see "Limits as the account's client reports them" below).
  Each source is in [plan-evidence.md](plan-evidence.md).

Kimi Code minimum tiers: `kimi-for-coding` Plus or Andante; `k3.1-pro`, `k3`
and `k3-256k` Plus or Moderato; `k3.1-pro-highspeed` and
`kimi-for-coding-highspeed` Pro or Allegretto. Kimi's Chinese pages, for
accounts in mainland China, name the tiers in the same words (Go, Plus, Pro,
Max, Ultra; the older Andante, Moderato, Allegretto, Allegro), so they are the
same tiers here.

**Plan names.** The composer's model picker lists every connection's models in
one searchable list, a section per plan, named for the provider and the tier
the plan's own client reports (`harness/providers/plan_names.py`). These are
the fields each client gives, read with sign-in and status reads only:

| Connection | Field | Example | Shown as |
|---|---|---|---|
| Claude subscription | `claude auth status --json` `subscriptionType` and `planTier`; Claude Code's `initialize` `account.subscriptionType` | `max`, `max_5x`; `Claude Max` | Claude Max 5x |
| ChatGPT plan | the Sign in with ChatGPT ID token's `chatgpt_plan_type`. Codex's `account/read` answers `{"account": null}`, because Haskap's Codex holds no ChatGPT login of its own | `pro` | ChatGPT Pro |
| Kimi Code | `userLevelName` | `Allegretto` | Kimi Code · Allegretto |
| GLM Coding Plan | Z.ai's quota read `data.level` | `max` | GLM Coding Max |
| GitHub Copilot | `copilot_plan` and `access_type_sku` | `individual`, `plus_monthly_subscriber_quota`; `individual_max`; `individual`, `free_educational_quota` | GitHub Copilot Pro+; GitHub Copilot Max; GitHub Copilot Student |
| API keys, OpenRouter | none | | Anthropic API, OpenRouter |

GitHub documents none of the Copilot strings. They are the ones GitHub's VS
Code client reads (Free, Student, Pro, Pro+, Max, Business, Enterprise), and
independent clients and people's own reads agree with them
([plan-evidence.md](plan-evidence.md)). The SKU `no_access` (an account without
Copilot) names no plan. A tier
word Haskap has not seen is shown title-cased as it is
(`enterprise_gold_2027` is "Enterprise Gold 2027"). It is a name only: an
unknown tier never makes a model Unavailable. With no tier reported (a ChatGPT
sign-in whose token named none), the section is the provider's name alone
until you choose the plan on the connection in Settings > Models.

## Model registry

`harness/catalog/models.yaml` is the model registry: the one record of what
each connection and each model on it can do. Haskap reads it through
`harness.catalog.capabilities`. It holds no default model for any role, ranks
nothing, and adding a model to it changes no saved agent profile.

**Connections** (`routes:`), one record each:

* `billing`: `subscription` (counted against a plan's quota) or
  `pay_as_you_go` (per token);
* `family`: the model family, used for reviewer independence (GLM through
  Claude Code is `zai`, not `anthropic`);
* `runtime`: the pinned runtime, or `haskap` for Haskap's own client through
  the egress proxy;
* `images`: how image input reaches the model there (empty for none);
* `modes`: whether Haskap offers the connection for `interactive` use (a
  person types each turn) and `unattended` use (a run's roles). A mode that is
  not `eligible` holds the reason. At present every connection is eligible in
  both modes;
* `compaction`, `output`, `effort`, `request_bound`: how the runtime keeps a
  conversation inside its window, its output limit, its reasoning setting, and
  how a turn is held to its request grant;
* `sources`: where each fact was read, with the date.

**Models** (`models:`), by reference `<connection>/<model id>`: name,
capabilities (`tool_calls`, `vision`), `context`, `max_output`, `reasoning`, and
`served_on`, the connections that serve the model, each with what differs there.
A model a connection does not list under `served_on` is not served there.
Optional fields: `runtime_min` (the oldest runtime the provider documents for
the model on a connection), `retired` (the day the provider retires it),
`plan_min` and `plan_context` (minimum tier and window by tier), `lifecycle:
legacy`.

Every figure has a `status`: `verified` (read from a pinned runtime),
`documented` (the provider's page), `provisional` (a secondary source) or
`unknown` (no source; the field is null).

**Limits as the account's client reports them.** A model's window and output
limit on a connection come first from what that connection's own client or
provider reported for this account, then from `models.yaml` ("Haskap's
notes", with `plan_context` by tier), then from the pinned models.dev
snapshot, never from models.dev for a figure `models.yaml` marks `unknown`
(`harness.catalog.capabilities.limits`). A reported figure has the status
`reported`. The same figures size requests, set compaction, check a context
need and show in the model picker's details with their source: "as Kimi
reported", "Haskap's notes" (", until Kimi reports it" for a provisional one),
"models.dev". What each client reports:

| Connection | Reported | Fields |
|---|---|---|
| Kimi Code | window | the CLI's `GET /api/v1/models` `max_context_size`, its copy of Kimi's `GET /models` `context_length` for the signed-in account (CLI 2.1.1 `toModelInfo$1`, `toManagedModelAlias`); no output limit |
| GitHub Copilot | window, output | `models.list` `capabilities.limits.max_context_window_tokens`, `max_output_tokens` (and `max_prompt_tokens`) |
| Claude subscription | window, output | `initialize` gives no window field; an id Haskap runs ending in `[1m]` is 1,000,000. A session's `result.modelUsage[model].contextWindow` and `maxOutputTokens` |
| ChatGPT plan | window | `model/list` gives none (Codex 0.171.0's app-server schema); a session's `thread/tokenUsage/updated` `tokenUsage.modelContextWindow` |
| OpenRouter | window, output | `/api/v1/models` `context_length`, `top_provider.max_completion_tokens` |
| Anthropic API | window, output | `/v1/models` `max_input_tokens`, `max_tokens` |
| Kimi Platform | window | `/v1/models` `context_length` |
| OpenAI API | none | `/v1/models` has `id`, `object`, `created`, `owned_by` only |

A session's report is kept with the connection's list for that sign-in. The
GLM Coding Plan's is not used: there Claude Code reports a window of its own
table for whichever suffix was asked for. So Kimi Code Plus's provisional 256K
for `k3.1-pro` is used only until a Plus account's list reports its window.

Points that affect a choice:

* The same Claude ids are served on the Anthropic API and the Claude
  subscription; Fable only on the API.
* The same GPT ids are served on the OpenAI API and the ChatGPT plan, except
  GPT-5.4 (API only).
* The Kimi Platform ids (`kimi-k3`, `kimi-k2.7-code`, …) and the Kimi Code ids
  (`k3`, `kimi-for-coding`, …) are separate.
* The GLM Coding Plan serves `glm-5.3` and `glm-5.3-flash` only. The GLM API
  serves every `glm/…` record.
* Prices for the paid connections are in `config/prices.yaml`. A model with no
  known price is never admitted under an API spending limit.

## Provider restrictions

Haskap does not offer a way of using a connection that it reads its
provider's rules as prohibiting (`harness/providers/route_policy.py`). Such a
way is restricted:

* the connection or model is Unavailable with "Not available in Haskap: …" and
  the reason;
* the pickers do not offer it, and a saved profile entry on it stays saved but
  is never eligible;
* no runtime is started and no request is sent on it;
* keys, sign-ins and profiles are kept.

No setting, checkbox or environment variable lifts a restriction.

| Restricted | What to use instead |
|---|---|
| The Claude sign-in relayed through Haskap's page | Claude Code's own sign-in in a terminal ([Claude subscription](#claude-subscription)) |

Kimi Code works through Kimi's own CLI in every mode, so Haskap's own client
never sends a Kimi Code membership key ([Kimi Code](#kimi-code)). Kimi's
terms do not say whether such a client may use the key
([providers-policy.md](providers-policy.md#kimi-code)).

Where a provider's rules leave Haskap's use open but do not prohibit it (the
GLM Coding Plan through Claude Code), the connection is usable and nothing is
asked of you. The provider statements, sources and open questions are in
[providers-policy.md](providers-policy.md).
