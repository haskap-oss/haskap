# Billing and limits

This page says how Haskap bills model use, which limits hold a run, a
conversation and a pay-per-use key, and what Haskap cannot limit. How to
connect each provider is in [providers.md](providers.md).

## Subscription and API billing

Billing follows the connection, not the credential. Each connection in
**Settings > Models** is one of two kinds, recorded in the model registry
(`harness/catalog/models.yaml`, `routes.<id>.billing`):

* **Subscription connections**: Claude subscription, ChatGPT plan, GLM Coding
  Plan, Kimi Code and GitHub Copilot. The provider counts use against the
  plan's quota. Haskap does not cap a plan's use and never bills it per token
  or against a spending limit. The GLM Coding Plan key looks like an API key,
  but the connection is a subscription.
* **Paid API connections**: Anthropic, OpenAI, OpenRouter, Kimi Platform, GLM
  API, Qwen and Gemini. Each request is billed per token to the provider
  account. Every request goes through Haskap's model proxy and is counted
  against the [API spending limit](#api-spending-limit) and the
  [spending cap for pay-per-use keys](#spending-cap-for-pay-per-use-keys).
* **Local model**: priced at $0; requests still pass the proxy and its limits.

A saved key, a connection that is turned on, a saved agent profile and a
subscription that reached its limit never approve paid use. Haskap decides
this again for each request as it leaves (`harness/runtime/dispatch_gate.py`):
a paid request of a run with no spending limit set is refused ("No API
spending limit was set for this run.") and the agent uses its next
subscription entry or pauses.

## API spending limit

The API spending limit is one dollar cap for every paid call of a run:
agents on API keys from the start, backups that take over, helpers, retries,
image reading on an API model, paid web searches and calls made at the same
time. A run with paid API use needs an amount approved before it starts. The
most a run can be given is `budget.run_usd` in `config/pipeline.yaml` ($40 by
default); that figure is never an approval itself.

The conversation with Haskap has its own API spending limit, separate from
any run: `budget.stage_usd.spec` in `config/pipeline.yaml` ($2.00 by
default). With a subscription primary nothing is billed per token.

Cost is calculated from the token counts each answer reports, at the pinned
prices in `config/prices.yaml` (and the other `config/*-prices.*` files). A
model with no known price is never admitted under a spending limit. The
calculated cost is not an invoice ([What Haskap cannot limit](#what-haskap-cannot-limit)).

### Spending cap for pay-per-use keys

**Settings > Models** has **Spending cap for pay-per-use keys**: at most so
many US dollars a day across every request Haskap sends on an API key,
whichever run or conversation sends it (`harness/runtime/key_spend_cap.py`).
Nothing is capped until you set it. A request is refused before it is sent
when what was spent today plus the most it can cost would pass the cap.
Requests admitted at the same moment in different runs can together pass it
by at most their own bounds (paid web searches are counted at once, below). A cap
file that cannot be read caps at $0. Plans are never capped here.

### Paid web search

Off until you turn it on in **Settings > Models**. A web search is then billed to
an API key when no connected plan can search. It counts toward the run's spending
limit (or the conversation's) and the spending cap above. Each search holds an
estimate of its cost against both before it is sent, and is charged its real cost
once its answer reports it. A search already on its way can cost more than it held
and end slightly over a limit; no further search is sent then. The run's page says
how many searches ran, on which key, and what each cost
([research.md](../guides/research.md#paid-search)).

## Request limits

Every model request of a run passes Haskap's model proxy on the run's grant,
which counts and reserves it before it is forwarded. A grant expires unless
it is kept alive and is revoked when its run or catalog entry ends, so a
request outside a live grant is refused. On subscription clients that call
their provider directly, the client's own step or turn limit holds each turn
to its grant where the registry records one (`request_bound` in
`harness/catalog/models.yaml`).

### Model requests per run

How many model requests one run of a catalog entry may make. You choose between three:

* **Recommended**: the entry's own number, from its adapter. Claude Code, goose and OpenHands
  60, browser-use 25, crewAI 100, jcode 120, Gas City 250, and Ralph Orchestrator 40 for each
  turn of one of its agents. Every other entry recommends no limit of requests.
* **A number**, from 1 to 1,000,000.
* **No limit**. Haskap asks you to confirm it first, because scheduled and Full auto runs go on
  with nobody watching. A plan whose run has no limit says so.

Set it for every entry in **Settings > Models**, under **Usage and spending**, or for one entry in
**Catalog > View workflow** (which starts as **Default**, the one in Settings). A number in Settings
replaces every entry's recommended one; an entry's own choice wins over it. A step's own spending
cap wins over both, higher or lower, and may be "none". A skill pack uses its own choice, then its
host agent's. A saved agent's own limit only ever lowers the result. An adapter recommends a number
and never caps yours.

A number is held at Haskap's model proxy for every entry that calls a model, and by Haskap's own
count where an entry's requests go through Claude Code's sign-in (Claude Code, Gas City, Bernstein
and Ralph Orchestrator on a Claude plan). That count is the whole run's: every agent, in parallel
or resumed, with a resumed session's earlier messages counted once. Each session reports after a
tool call and when it ends, so a few requests already under way can pass the number before the run
stops. Bernstein and Ralph stop their own agents there and keep what they made: Bernstein each
attempt's change in its record (none is applied), Ralph's build its changes so far and its review
the reviews written. A run on two connections counts both together.

A run that stops at its limit names it and where to raise it. Time limits, the spending limit and
a step's dollar cap hold whatever you choose, as do limits that are part of how an entry works
(Gas City's 2 beads, Ralph's iterations).

The choice is kept in `run-requests.json` with the other request settings
(`harness/runtime/request_limit.py`) and handed to sandboxed runs. A saved value Haskap cannot
read counts as Recommended, never as no limit.

### Steps at once on each plan

At most 4 steps use the same subscription account at the same time on the
execution computer. Choose another number, 1 to 16, under **Settings, Models,
Steps at once on each plan**. More steps finish sooner, and reach the plan's own
usage limit sooner. `HASKAP_PLAN_MAX_CONCURRENT` sets it for the whole computer
instead, and the setting then says so.

A step that finds no free place waits, says so on the run's record, and starts
when one is free. A step on two plans waits until both have a place. A paused or
waiting step can still be stopped.

* Your conversations never wait and are not counted.
* Web searches made through a plan have as many places of their own, so a search
  never waits for the step that asked for it.
* When an agent leads a team, one member at a time may work on its leader's
  place, so a team cannot wait for itself.
* Another computer, and the provider's own apps used with the same account, are
  not counted.

## Token limits

A model's window and output limit on a connection come from what its client
reported for the account, then from the model registry
([Model registry](providers.md#model-registry)). Haskap sizes requests and
sets compaction from the same figures.

## Plan-limit pauses

When a subscription refuses a call at a usage limit, Haskap records the limit
for that connection, with the provider's reset time if it gave one. The
connection reads **Unavailable** everywhere until then, in one sentence (for
example "Kimi Code is at its usage limit; resets at 14:05."). The agent
moves to the next entry of its chain that passes its checks; a paid API backup
is used only inside the run's API spending limit. With no reset time, **Try
again** lets the next real request through
([Usage limits and Try again](providers.md#usage-limits-and-try-again)).

Haskap never sends a request to find out whether a limit has passed or a key
works. A key the provider refused, an ended sign-in, an expired plan or a
connection not made is not a limit: the connection says what fixes it.

## What Haskap cannot limit

* **Provider charges past a plan.** Each connected subscription shows a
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
* **Requests already sent.** Turning a connection off, stopping a run or a move to
  another connection stops the next request. A request already sent is not
  recalled, and the provider may still process and bill it.
* **Other use of the same account.** Plan quotas are shared with every
  device and app on the account. Haskap's own count shows only what Haskap
  sent ([providers.md](providers.md#usage-and-plan-tier)).
