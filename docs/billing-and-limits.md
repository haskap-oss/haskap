# Billing and limits

This page says how Haskap bills model use and which limits hold a run, a
conversation and a task: the API spending limit, request limits, token
limits, time limits and plan-limit pauses. It also says what Haskap cannot
limit. How to connect each provider is in [providers.md](providers.md). How a
paused run continues, and what a resume reuses, is in
[workflows.md](workflows.md#stopping-pausing-and-resuming).

## Subscription and API billing

Billing follows the connection, not the credential. Each connection on
**Settings → Models & usage → Model providers** is one of two kinds, recorded in the model
registry (`harness/catalog/models.yaml`, `routes.<id>.billing`):

* **Subscription connections**: Claude subscription, ChatGPT plan, GLM Coding
  Plan and Kimi Code. The provider counts use against the plan's quota.
  Haskap counts it in model requests and tokens, never in dollars, and never
  bills it per token or against an API spending limit. The GLM Coding Plan
  key looks like an API key, but the connection is a subscription. Kimi Code
  can be used by every agent ([providers.md](providers.md#kimi-code)).
* **Paid API connections**: Anthropic API, OpenAI API and Kimi Platform. Each
  request is billed per token to the provider account. Every request goes
  through Haskap's egress proxy and is counted against the
  [API spending limit](#api-spending-limit).

A run uses a paid API only when both of these are true:

1. A paid API connection is in an agent's saved chain (as the primary or as a
   backup), or paid Kimi Platform search is selected for the run
   ([research.md](research.md#search-routes)).
2. The owner set an API spending limit for the run before **Start run**.

Nothing else is an approval to spend. A saved key, a connection that is
turned on, a saved agent profile and a subscription that reached its limit
never approve paid use. Haskap decides this again for each request as it
leaves (`harness/runtime/dispatch_gate.py`): a paid entry of a run, primary or
backup, with no limit set is refused ("No API spending limit was set for this
run.") and the agent uses its next subscription entry or pauses. A team whose chains hold no paid API
connection has no API spending section, no dollar figure and nothing to
approve.

The conversation with Haskap has its own API spending limit, separate from
any run. It is the `spec` stage figure in `config/pipeline.yaml`
(`budget.stage_usd.spec`, $2.00 by default), shown before the first message:

* With a subscription primary, nothing is billed per token. A paid backup takes
  over only after the owner selects **Allow paid backups for this
  conversation**, and only up to the conversation's limit.
* With a paid API primary, the conversation is billed per token up to that
  limit. The conversation shows a note when it has used 80% of it.
* The conversation counts its calls by the same rules as a run (see
  **Calculated cost** and **After the answer** below). A call whose usage has
  no known price stays counted in full, as held. A turn that ends early keeps
  what its calls counted.

The run page header says **Subscriptions only: no API spending** for a run
with no paid route, or "API spend so far: $X of $Y limit" for a run with a
limit. **Usage details** on the run page shows API spend apart from
subscription use (requests and tokens). Each API connection the run used has
its own line (calls, requests, tokens and calculated cost), so every request
in the run's count is on a connection's line.

## API spending limit

The API spending limit is one dollar cap for every paid call of a run:
agents on API keys from the start, backups that take over, helpers at any
depth, retries, rounds, reviews, image reading on an API model, paid web
searches and calls made at the same time. Inside this cap, every paid call
also has its own hold, and a helper gets at most half of what its parent call
has left.

### Set the API spending limit for a run

The **API spending limit** section is in the run setup, below the task in the
conversation. It is shown only when the team has a paid API route, and it
lists each paid route with the agents that can use it.

1. Type an amount in **API spending limit for this run (USD)**. An earlier
   amount is never filled in for you.
2. In **When the limit is reached**, select **Pause and ask me** or **Stop the
   run**.
3. Select **Start run**.

**Start run** waits until an amount is set ("Start waits for a spending
limit."). The most you can type is `budget.run_usd` in `config/pipeline.yaml`
($40 by default; the field says "At most $40 on this setup.").

From a terminal, give the amount with the run:
the removed harness run command. Without it, a team with a
paid API route is not started ("Set the API spending limit before starting").
`budget.run_usd` is the most you can give; it is never an approval itself.
If the Start check cannot be made, the run is not started.

### What the limit caps

The limit caps Haskap's calculated cost, not the provider's invoice.

* **Calculated cost.** Token counts reported by the provider, multiplied by
  the run's price table. The table comes from `config/prices.yaml`, then from
  the litellm table installed with Haskap (labelled as not checked). A model
  with no known price cannot be put in a team, and the proxy does not send a
  request for it. An unknown price is never counted as $0.
* **Pinned prices.** A run writes its price table to
  `runs/<run_id>/prices.json` when it starts. Every cost in the run uses that
  file. A resume uses the table of the run it continues, so a later change to
  `config/prices.yaml` does not reprice work under way.
* **Reservation before sending.** Before the egress proxy forwards a request,
  it reserves the request's worst case against the limit: an input bound (one
  token per byte of the request text, each image at the tokens its measured
  size gives under its provider's rule (an image whose size cannot be read
  counts at the most one image can count), and 1,500 tokens for the provider's framing) at the highest
  input rate, plus the output limit at the output rate. The proxy lowers the
  request's output limit to what the limit has left and writes it into the
  request, so the provider enforces it. A request that cannot get at least
  4,096 output tokens waits up to 60 seconds for requests in flight to end,
  then is refused with the figures. Reservations are made one at a time, so
  calls running at the same time cannot pass the limit together.
* **After the answer.** The calculated cost replaces the reservation. A
  request with no answer, or an answer with no usage report (for example an
  error), stays counted at its reservation against the limit. Haskap shows
  that amount apart from the confirmed spend, as held, never as money
  charged. An answer that
  cost more than its reservation (a provider that counts more input tokens
  than the bound) is recorded as an excess and listed on the run page.
* **Unpriced features.** A request that asks for pricing the table does not
  model (for example a priority tier) is refused, because its cost cannot be
  bounded.
* **Paid web search.** A billed search reserves its maximum cost against the
  same limit before it is sent.

The reservation code is `harness/record/budget.py` (`reserve_request`) and
`harness/runtime/proxy.py`. Haskap shows no price forecast for a run.

### Reserve and threshold

With **Pause and ask me**, 10% of the limit is a reserve. The run's work uses
the other 90% (the working limit). When the working limit is used, the run
pauses at the next safe point with the status **Paused at the spending
threshold**. The reserve pays for requests already running at that moment; it
never pays for a new call. The proxy never reserves past the whole limit.

With **Stop the run**, there is no reserve: the working limit is the whole
limit, and the run stops when it is reached.

Stages also have dollar thresholds (`budget.stage_usd` in
`config/pipeline.yaml`). A stage that reaches its threshold pauses or stops
the run in the same way.

Before each round, Haskap compares the round's expected cost with what is
left of the working limit. The expected cost is the cost of the most
expensive completed round. When no round is complete, it is an equal share of
what is left for the rounds that are still allowed, so the first round always
starts. When the expected cost is more than what is left, the run pauses (or
stops) before it sends a request for that round. Activity then shows
**Paused before sending** with the two amounts.

### Approve more at a spending checkpoint

When a run is **Paused at the spending threshold**, its page shows **Spent so
far, and your decision**, with the spend by stage.

1. Open the run.
2. Type an amount in **Add to this run's API spending limit (USD)**. The
   suggested amount comes from what each round has cost so far.
3. Select **Approve and continue**. To end the run instead, select **End and
   keep the work**.

Until you decide, the run stays paused and spends nothing. One approval adds
at most the run's starting limit, and the limit can reach at most three times
the starting limit. An approval raises the limit, and the working limit and
each stage threshold rise in proportion. It does not change the rounds, the
time limit, the team, the gate or the owner's approval of a candidate. Each
approval is recorded once in `runs/<run_id>/authorisations.jsonl`, bound to
the checkpoint it answers. The resumed run reuses completed calls.

These figures mean the same wherever they appear (the run header, the pause
panels, the checkpoint and the report):

* **API spending limit**: the limit for the run, approvals included.
* **API spend so far**: its calculated cost. When some requests had no usage
  report, it says the confirmed part and what is held for them apart, for
  example "$0.42 spent (confirmed) · up to $1.64 more held for calls whose
  usage was not reported". The held part counts against the limit in full.
* **Left**: what is left to start new calls with. An amount kept back for
  requests already running is named, not counted.
* **Needed to retry this step**: what one call of the paused step needs to be
  admitted.

## Request limits

Request limits count model requests, not money. They apply to every
connection, subscriptions included. Each request is written to the run's
`request_ledger.jsonl` before it is sent, so a crash, a resume or several
processes of one run cannot lose a request or count it twice. A turn that
stopped before it reported its requests counts at the most it could have
sent. A run with no ledger shows **Unknown**. It shows 0 only when its
records show that it sent no model request.

### Run request limit

Every run has a request limit: the model requests that all its agents,
helpers, searches and retries may make together. The line above **Start
run** shows it, for example "Request limit: 160 (about 102 expected + 50%;
change…)".

* **Initial allowance.** The workflow's expected requests
  (`harness/workflow/estimate.py`, calibrated on recorded runs) plus the
  safety margin, rounded up to tens, at least 30. When Haskap cannot list the
  workflow's calls, the allowance is the fallback (100).
* **Most a run can be given.** 500 by default. Nothing, not even your
  approval, gives one run more.
* **Larger limits.** Up to the allowance plus 100% is your choice. More needs
  **Approve the larger budget**, which is recorded with the run.
* **Worst case.** Under **change…** the page says how many requests the
  workflow could need if every loop ran to its bound. The worst case is
  shown, not given.
* **Resume.** A resume gets what is left of what its task was allowed, never a
  fresh allowance. With nothing left, it does not start until you approve a
  larger budget.

At the limit the run pauses before it sends the next request ("Paused at its
request limit"). The paused run shows two budgets apart. **Now** is what is
left under the current limit: the task's allowance less what all its runs
used, with requests that are reserved and not yet settled. A resume without
your approval gets no more than this. **If you approve** is the proposal:
the resume gets twice the limit it paused at (or the number you set) as more
requests of its own, on top of what the task used. **Approve the larger
budget** gives that; **Keep it stopped** ends the run with its work kept.

Agents that run at the same time (for example the two blind reviewers) share
what is left of the limit. Before each turn, Haskap reserves that turn's
requests. A turn gets at most an equal share of the free requests, divided
between it and the other running agents that have no reservation at that
time. A turn that stops at its share continues in the same session when
requests are free again. The run pauses only when no request is free. A
reserved request that a turn does not use becomes free again when the turn
ends.

The pause message says why the run paused. It gives no count, because agents
that run at the pause can use more requests after it. The run page reads the
run's request count from its request ledger when you open the page: **Now**
on the paused run, and **Model requests** in **Details**. Requests reserved
by agents that still run are shown apart ("held for turns still running").
A resume continues the count of the runs it resumes: **Model requests, whole
task** adds them together.

How each connection holds the limit
(`harness/subscription/request_enforcement.py`):

* **Hard** on paid API connections: the egress proxy counts each request and
  refuses one past the limit before it is sent.
* **Hard** on Claude Code (Claude subscription and GLM Coding Plan): each turn
  gets its share as Claude Code's `--max-turns`.
* **Hard** on the Kimi Code CLI: each turn gets its share as the CLI's own step
  limit, which the CLI checks before each request.
* **Best effort** on Codex (ChatGPT plan): Codex has no request limit of its
  own. Haskap interrupts the turn at its share, and up to 2 more requests can
  already be on their way. Each Codex turn reserves those 2, so the run's
  limit still holds; when only that reserve is left, the run pauses before
  sending. The text under **change…** says so for a team that can use
  Codex.
* **Best effort, never late** on the GitHub Copilot CLI: the CLI has no
  request limit of its own. Its MCP bridge reaches Haskap's tools only through
  a gate of the session's own: at the turn's share the gate holds the tool's
  result (never passed on) and Haskap ends the process, so no request past the
  share follows one of Haskap's tools. A call the CLI answers itself (a tool
  the model was not given, or one of the CLI's own, denied) has no step of
  Haskap's in between: Haskap ends the process as soon as such a call starts
  at the share, and the 1 request that can already be on its way is reserved
  with each turn. The run's limit is never passed; it can stop 1 request
  early.

**Settings → Models & usage → Usage limits** shows the same per-connection table in its **Token
usage** card.

### Change the request limit for one run

1. Before **Start run**, select **change…** on the request limit line.
2. Type a number in **Model requests for this run**.
3. If the number is above what the run is given without asking, select
   **Approve the larger budget**.
4. Select **Start run**.

From a terminal, the removed harness run command
does the same for a limit of 300.

### Change the request settings

1. Open **Settings → Models & usage → Usage limits**.
2. In the **Model requests per run** card, change one or more fields. Each
   field saves when you leave it:
   * **Most a run can be given** (default 500; 10 to 10000).
   * **Safety margin over the expected use (%)** (default 50; 0 to 1000).
   * **Allowance when there is no reliable estimate** (default 100; 10 to
     10000).
   * **Ask before more than the allowance plus (%)** (default 100; 0 to 1000).
   * **Model requests per conversation (Haskap)** (default 100; 5 to
     1000).
   * **Revisions per task (Request changes)** (default 5; 1 to 50). Each
     revision run started after **Request changes** counts.

Saving a setting approves nothing and sends nothing to a provider.

### Revision requests

A revision after **Request changes** is a new run of the same task. It uses
what is left of the task's request allowance, counted over all runs of the
task. It needs at least one build and its reviews (and the documentation
step when the team has one). If fewer requests are left, the revision does
not start: the **Approve** tab shows the request limit line, and **Start the
revision** with **Approve the larger budget** gives it more, for this
revision only. That approval never approves a publication. Haskap's
revision turn counts against its conversation's allowance
([Haskap requests](#haskap-requests)).

### Requests per agent call

Each step of one agent call (its first message, the reminder to answer in
the required form, and a follow-up) may make at most
`max_iterations_per_agent` model requests (40 in `config/pipeline.yaml`).
The run's request limit always holds. A call on a subscription makes no more requests than the
same call on an API key. Browser roles (browser acceptance, visual
inspection) spend one request per page action, so their bound
is 120 unless their profile sets its own (at most 400).

An agent that uses all its requests without answering pauses the run with
its work saved ("Paused: an agent used all its requests"). It never moves to a
backup or a paid connection because of this.

1. Open the run.
2. Type a number in **Requests to add (this run only)**.
3. Select **Continue with N more requests**. The new bound applies to every
   agent call of the resumed run; saved settings and other runs do not change.

**Resume at 40 requests per call** is offered instead only when it would not
stop at the same bound again.

### Haskap requests

A conversation with Haskap has its own request allowance (**Model requests
per conversation (Haskap)**, 100 by default). Every turn, retry, helper
search and picture reading of the conversation counts. Planning requests do
not count against the run's limit. At the allowance the turn pauses before
sending; **Approve the larger budget** gives the conversation twice the limit
and retries the saved message, and **Keep it stopped** sends nothing more.

One message may take at most 4 Haskap calls. A second call happens only
when the task check sends a drafted task back.

[Project context](workflows.md#project-context) is found on this computer and
costs no request. Haskap gets the `project_context` tool only when
project context was found for the turn and the conversation has at least 3
requests left; each model step after a call counts as a request. Haskap never uses a model or a paid service to index a
project.

### Commit message drafting requests

The commit message and pull request text on the **Approve** tab are drafted
once for each candidate, the first time the tab asks for them, and again only
when you click **Regenerate**. One draft sends one model request, at most two
(the second only when the first reply has no answer). The requests count
against what the run's request limit has left; with nothing left, no request
is sent. The draft uses one of the run's own models, subscription connections
first. A paid API model is used only while the run's approved API allowance
has money left. A connection that is turned off is not used, and the call has
no tools and no web search. Each draft has its own record (audit log, proxy
log and `request_ledger.jsonl`) in the run's publication folder, not in the
runs folder. When no model can draft, Haskap writes the text from the run's
records, and you can edit it in the same way. Until a model's draft arrives,
the page shows the text from the records. If you edit or approve that text
first, the model's draft is discarded when it arrives.

### Sessions at the same time

Haskap runs at most 2 sessions at the same time on each subscription account,
across every run on the execution computer. A session that finds no free
place waits and says so on the run's record. Another computer, and the
provider's own apps used with the same account, are not counted.

### Retries

* **Paid API connections.** A request that gets a 429 or a 5xx is retried by
  the model client. Builders, reviewers and the dependency check make at most
  5 attempts in all, and the escalation summary at most 2. Other agents make at
  most 3 on the Anthropic API and the OpenAI API, and 2 on the Kimi Platform.
  Each attempt passes the proxy and is reserved.
* **Subscriptions.** After a rate limit, an outage or a dropped connection,
  Haskap retries twice (after 60 and 180 seconds), then moves to the next
  backup or pauses.
* **Runtimes.** Claude Code retries a request at most 2 times
  (`CLAUDE_CODE_MAX_RETRIES=2`) and never re-sends a broken stream without
  streaming. Codex makes no retries of its own. The Kimi Code CLI makes one
  attempt per step.

### Environment variables

These variables are read from the environment that Haskap starts in. Set one
in the shell, then start Haskap again (for example with
`./setup.sh --restart`).

| Variable | Default | Effect |
|---|---|---|
| `HASKAP_PLAN_MAX_REQUESTS` | unset | Model requests per agent call on a subscription connection, exactly, in place of the per-call bound above. |
| `HASKAP_PLAN_MAX_CONCURRENT` | 2 | Sessions at the same time per subscription account (1 to 16). |
| `HASKAP_PLAN_RETRIES` | unset | `0`: no Haskap retry on a subscription after a limit or an outage. |
| `HASKAP_API_RETRIES` | unset | `n`: `n` retries after a 429 or a 5xx on a paid API (`0`: one attempt). Unset: the connection's own setting. |
| `HASKAP_MAX_OUTPUT_TOKENS` | unset | The most output tokens one request may ask for ([Output tokens](#output-tokens)). |

## Token limits

### Task token limit

The **Task token usage limit** caps the input tokens that all model requests
of one task carry together: a run and every resume that continues it. Each
request re-sends its conversation, so this measures use better than a request
count. A resume gets what is left. The default is 8,000,000 input tokens.

1. Open **Settings → Models & usage → Usage limits**.
2. In the **Token usage** card, type a number in **Task token usage limit**
   (500,000 to 200,000,000).
3. Leave the field to save it.

How each connection holds it (`harness/subscription/token_enforcement.py`):

* **Hard** on paid API connections. The egress proxy measures each request
  before it is sent (text at four characters a token, plus each image) and
  does not send one that would pass the limit. Each request sent holds its
  measured input until its answer is counted, so requests sent at the same
  time cannot pass the limit together. The provider's own count can differ a
  little.
* **Best effort** on Claude Code, Codex and the Kimi Code CLI. Haskap checks
  the limit before each turn, from what the runtime reported. A turn already
  running is not cut, so a task can pass the limit by what one turn sends.

Usage that was not reported counts as unknown, never as 0, and the limit
then holds on what is known ("at least"). At the limit the run pauses with
its work saved ("Paused: the task's token usage limit is reached"). Raise the
limit, then resume.

This limit never restricts a model's context. How much of its window each
agent uses is its profile's
[Context management](agents.md#context-management). A request is never cut
to fit: on an API key the proxy does not send a request too large for its
model's window with room for its answer, and the run pauses ("Paused: a
request is too large for its model").

### Output tokens

Each answer's output limit is its model's own, unless the owner sets
`HASKAP_MAX_OUTPUT_TOKENS`. Where that bound applies depends on the runtime:

* **Paid API connections**: the request is sent with the smallest of the
  model's limit, `HASKAP_MAX_OUTPUT_TOKENS` and what the API spending limit
  still covers. The provider enforces it. The proxy records it in
  `requests.jsonl` (`output_bound`, `forwarded_output`).
* **Claude Code** (Claude subscription, GLM Coding Plan): given as
  `CLAUDE_CODE_MAX_OUTPUT_TOKENS`. Claude Code documents that it applies to
  most requests, so its own background requests may not take it.
* **Kimi Code CLI**: given as `KIMI_MODEL_MAX_COMPLETION_TOKENS`, together
  with the model's own maximum.
* **ChatGPT plan (Codex)**: Haskap cannot bound output. Codex documents no
  output-limit setting, so the bound is not applied and the call records
  `max_output_tokens: null`.

## Time limits

* **Per run**: 4 hours of working time (`run_timeout_seconds`, 14400).
  Time spent paused between runs does not count, and a resume continues the
  same clock. A run that used all its time resumes only with more: select
  **Resume with more time** and type **More time (minutes)** (1 to 600).
* **Per agent call**: 90 minutes (`role_timeout_seconds`, 5400).
* **Silent provider**: a turn on the ChatGPT plan or the Kimi Code CLI that
  receives nothing for `plan_stream_idle_seconds` (600 in
  `config/pipeline.yaml`; 60 to 1800) is ended as a dropped connection,
  retried, then paused with its work saved. The run page says that this is
  not a usage limit. Time while one of Haskap's tools runs does not count.
  Claude Code uses its own stream watchdog.

## Plan-limit pauses

When a subscription refuses a call at a usage limit, Haskap records the limit
for that connection, with the provider's reset time if it gave one. The
connection reads **Unavailable** everywhere until then, in one sentence (for
example "Kimi Code is at its usage limit; resets at 14:05."). The agent
moves to the next entry of its chain that passes its checks. A paid API backup
is used only inside the run's API spending limit. On the Claude subscription,
a run also pauses as soon as Claude Code reports that a request used usage
credits.

When an agent's whole chain is used up, the run pauses with its work saved.
Before **Start run**, the **Limits** section of the run setup has **When every
route an agent may use has been used up**:

* **Pause and ask me**: the run waits for you.
* **Save the work and resume when the provider says the limit resets**: the
  run resumes by itself one minute after the earliest reset time among the
  chain's limited connections. With no reset time, it waits for you.

Haskap never sends a request to find out whether a limit has passed or a key
works. A key the provider refused, an ended sign-in, an expired plan or a
connection not made is not a limit: the panel offers **Update <connection>
credentials** for it, and **Resume** becomes available when a connection of
the chain works.

### Continue a paused run

The pause panel names the agent that stopped and each connection of its
chain, in order, with what stopped it. It offers only the actions that can
do what they say:

* **Retry now** (**Resume** after a credential problem) continues the work in
  a new run of the same conversation (**Continued from Run 1**), from the
  checkpoint, on the connections that can be used. The paused run keeps its
  record and shows **Continued in Run 2**.
* When a resume would not start (for example, its record was made by another
  version), the panel says why and the controls that start a resume are not
  available. When Haskap refuses a request, the refusal and what to do are
  shown beside the controls. Nothing is started or recorded.
* **Wait for the reset** resumes the run by itself after the earliest reset
  time. It is offered only when a connection of the chain is at a limit with a
  reset time.
* **Try again** lets a connection that is at a limit with no reset time take
  exactly one real attempt, then resumes the run. The click sends nothing; the
  resumed run's next call is the attempt. After three refused tries in a row,
  Try again returns after 15 minutes.
* **Raise the API spending limit…** adds an amount to the run's limit for the
  paid connections of this chain. It is offered only when the limit is what
  keeps a paid connection from being used, with the same bounds as a
  [spending checkpoint](#approve-more-at-a-spending-checkpoint). The hint says
  about how much more the paused step needs. When the most this run may be
  approved for cannot cover that step, the button is off and says so. A run
  started without a limit cannot get one here.
* **End and keep the work** ends the run with its records kept.

Try again is also on the connection's card in **Settings → Models & usage → Model providers**,
on a saved choice in **Agent profiles** and in Haskap's failed turn.
It never changes the chain's order, the other entries' checks or the API
spending limit.

## What Haskap cannot limit

* **Provider charges past a plan.** Each subscription card shows a
  **Warning** for its provider's own way of charging past the plan. Haskap
  does not read or change these settings, and the API spending limit does not
  cover them:
  * Claude subscription: usage credits, billed at API rates. Use goes on
    until the monthly spend limit, or until the prepaid balance is used when
    auto-reload is off. With the limit set to unlimited and auto-reload on,
    there is no cap. Haskap pauses a run when Claude Code reports that a request used them; that
    request is already billed. Haskap does not run Fable models on the
    subscription: in non-interactive mode, Claude Code bills a Fable request
    to usage credits without asking when the plan does not cover it.
  * ChatGPT plan: when the plan's limits are used, use draws on the account's
    credits. If automatic reload is on, OpenAI buys more credits, up to any
    maximum monthly spend you set. Codex does not report which turns used
    credits, so Haskap cannot stop a turn that uses them. In ChatGPT,
    **Settings > Usage**, you can see the use and adjust the limits.
  * Kimi Code: Extra Usage, if it is on in the Kimi account. Kimi charges it
    in RMB after the plan's quota is used, up to the monthly spending cap if
    one is set (Kimi: "without it, there is no cap"). Kimi lets the last model
    call finish even when it goes past the cap. Kimi on the web and Kimi Code
    use the same Extra Usage balance.
  * GLM Coding Plan: Z.ai says that calls in supported tools use only the
    plan's quota and that at the limit "The system will not deduct from your
    account balance." Z.ai documents no charge past the plan.

  To avoid these charges, turn the setting off in the provider's account.
* **Provider spend limits and auto-reload on API accounts.** The API
  spending limit caps Haskap's calculated cost only. Set the provider's own
  spend limit as a second guard.
* **Invoices.** A provider's invoice can differ from the calculated cost where
  its prices or its token counting differ from the pinned table. A request
  that Haskap ends, or whose connection drops, can still be charged.
* **Background runtime requests.** Claude Code's background jobs (for example
  conversation summaries on its smaller model), automatic compaction in
  Claude Code, Codex and the Kimi Code CLI, and runtime retries are not
  bounded by Haskap's request bound. They count against the plan. Haskap
  records them where the runtime reports them.
* **Requests already sent.** Turning a connection off, **Stop run** or a move to
  another connection stops the next request. A request already sent is not
  recalled, and the provider may still process and bill it.
* **Other use of the same account.** Plan quotas are shared with every
  device and app on the account. Haskap's own count shows only what Haskap
  sent ([providers.md](providers.md#usage-and-plan-tier)).
