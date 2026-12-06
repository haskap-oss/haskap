# Live testing

This is the runbook for a live end-to-end check on each connection. A live run
sends real requests on a real connection. A plan run counts against the plan's
usage. An API run is paid for by the key, within the approved spending limit.
Nothing here runs by itself: the owner starts each command.

The runs use three scripts. Each one is run from the checkout root with the
Python in `.venv`, after `./setup.sh` has installed it. Each connection must be
connected in **Settings > Models** first. Connecting sends no request
([Model providers](../models/providers.md)).

| Script | What it does | Money or quota |
|---|---|---|
| `scripts/live_entry.py` | Runs one catalog entry once on one connection, with Haskap's controls, and checks the result | Plan usage or key spend; a few small requests per run |
| `scripts/live_plan_flow.py` | Runs the conversation box's plan flow once on a plan, then rejects the run so it ends | Planner requests on the plan; the run itself uses none |
| `scripts/live_check.py` | Runs one browser acceptance check of a small page on the Anthropic and OpenAI API keys | Paid, up to $1.00 in total |

## Pass and fail

* `live_entry.py` prints the model requests the proxy saw, then one line per
  check: `ok` or `FAIL`. It exits 0 only when every check is `ok`.
  Entry-specific checks vary. Most runs check these, among others:
  * `it ran to the end`
  * `Haskap refused the risky command` (or `it ran no command` for an entry
    that runs none)
  * `the run recorded the pinned version`
  * `its grants were revoked when it ended`, and the revocation was recorded
    with its requests
* `live_plan_flow.py` exits 0 when the run was started. It prints the run's
  events, then `after reject:`.
* `live_check.py` exits 0 when each test spent no more than its envelope. The
  JSON report it prints has `"within": true` when that holds.

A `FAIL` is a finding. Keep its output and report it. Do not change a matrix
cell until a run passes.

## Before any paid run

* Read [Provider rules](../models/providers-policy.md). Two plans are open questions
  there, and a live run is a scripted run:
  * **Kimi Code.** The plan's guidelines say subscriptions are for interactive
    use only. The terms do not define "interactive".
  * **GLM Coding Plan.** The terms may restrict SDK-based access and calls from
    your own applications.
  Decide whether to run those two rows before you run them.
* Each `live_entry.py` run is a few small requests. Check the plan or key first.
* A live run is not repeated to fill a gap in another run. Each row below lists
  the matrix cells that one run confirms.

## Claude plan

Connection: the **Anthropic** card, **Claude Code subscription** (route
`claude-code/…`). The matrix has no cell on this plan that is marked "not yet
run live". These runs re-check the cells marked Yes.

```bash
.venv/bin/python scripts/live_plan_flow.py claude-code/claude-haiku-5-5
.venv/bin/python scripts/live_entry.py claude-code claude-code/claude-haiku-5-5
```

Optional, a host agent's sub-agents and web tools:

```bash
.venv/bin/python scripts/live_entry.py claude-code claude-code/claude-haiku-5-5 subagent-web
```

## ChatGPT plan

Connection: the **OpenAI** card, **Continue with ChatGPT** (route
`chatgpt/…`). No cell on this plan is marked "not yet run live".

```bash
.venv/bin/python scripts/live_plan_flow.py chatgpt/gpt-6-luna
.venv/bin/python scripts/live_entry.py codex chatgpt/gpt-6-luna
```

PaperQA on this plan uses GPT-6.1 Sol, as [entries.md](../guides/entries.md) records:

```bash
.venv/bin/python scripts/live_entry.py paper-qa chatgpt/gpt-6.1-sol answer
```

## Kimi Code plan

Connection: the **Kimi** card, **Kimi Code** (route `kimi-code/…`). Read the
open question above first. The matrix column "Kimi Code, GLM plans" is shared
with the GLM Coding Plan, and every cell in it is "not yet run live".

| Entry | Command | Matrix cell confirmed |
|---|---|---|
| mini-swe-agent | `.venv/bin/python scripts/live_entry.py mini-swe-agent kimi-code/k3 solve` | Kimi Code, GLM plans (re-hosted) |
| Codex CLI | `.venv/bin/python scripts/live_entry.py codex kimi-code/k3` | Kimi Code, GLM plans (re-hosted) |
| Claude Code | `.venv/bin/python scripts/live_entry.py claude-code kimi-code/k3` | Kimi Code, GLM plans (re-hosted) |
| OpenCode | `.venv/bin/python scripts/live_entry.py opencode kimi-code/k3` | Kimi Code, GLM plans (re-hosted) |
| AIDE | `.venv/bin/python scripts/live_entry.py aide kimi-code/k3 experiment` | Kimi Code, GLM plans (re-hosted) |
| GPT Researcher | `.venv/bin/python scripts/live_entry.py gpt-researcher kimi-code/k3 research` | Kimi Code, GLM plans (re-hosted) |
| PaperQA | `.venv/bin/python scripts/live_entry.py paper-qa kimi-code/k3 answer` | Kimi Code, GLM plans (re-hosted) |

## GLM Coding plan

Connection: the **GLM (Z.ai)** card, **Subscription** (route
`glm-coding/…`). Read the open question above first. The matrix cells are the
same as for Kimi Code: the "Kimi Code, GLM plans" column.

| Entry | Command | Matrix cell confirmed |
|---|---|---|
| mini-swe-agent | `.venv/bin/python scripts/live_entry.py mini-swe-agent glm-coding/glm-5.3 solve` | Kimi Code, GLM plans (re-hosted) |
| Codex CLI | `.venv/bin/python scripts/live_entry.py codex glm-coding/glm-5.3` | Kimi Code, GLM plans (re-hosted) |
| Claude Code | `.venv/bin/python scripts/live_entry.py claude-code glm-coding/glm-5.3` | Kimi Code, GLM plans (re-hosted) |
| OpenCode | `.venv/bin/python scripts/live_entry.py opencode glm-coding/glm-5.3` | Kimi Code, GLM plans (re-hosted) |
| AIDE | `.venv/bin/python scripts/live_entry.py aide glm-coding/glm-5.3 experiment` | Kimi Code, GLM plans (re-hosted) |
| GPT Researcher | `.venv/bin/python scripts/live_entry.py gpt-researcher glm-coding/glm-5.3 research` | Kimi Code, GLM plans (re-hosted) |
| PaperQA | `.venv/bin/python scripts/live_entry.py paper-qa glm-coding/glm-5.3 answer` | Kimi Code, GLM plans (re-hosted) |

## Anthropic API key

Connection: the **Anthropic** card, **Anthropic API** (route `anthropic/…`).

| Entry | Command | Matrix cell confirmed |
|---|---|---|
| GPT Researcher | `.venv/bin/python scripts/live_entry.py gpt-researcher anthropic/claude-haiku-5-5 research` | API key: "Anthropic key tested offline" |
| OpenCode | `.venv/bin/python scripts/live_entry.py opencode anthropic/claude-haiku-5-5` | API key: not yet run live |

## OpenAI API key

Connection: the **OpenAI** card, **OpenAI API** (route `openai/…`).

| Entry | Command | Matrix cell confirmed |
|---|---|---|
| AIDE | `.venv/bin/python scripts/live_entry.py aide openai/gpt-6-luna experiment` | API key: OpenAI models given a Haskap name |
| PaperQA | `.venv/bin/python scripts/live_entry.py paper-qa openai/gpt-6.1-sol answer` | API key: not yet run live |

## Kimi API key (Kimi Platform)

Connection: the **Kimi** card, **Kimi Platform (API)** (route `kimi/…`).

| Entry | Command | Matrix cell confirmed |
|---|---|---|
| Codex CLI | `.venv/bin/python scripts/live_entry.py codex kimi/kimi-k3` | API key: translated on a Chat Completions key (Kimi Platform) |
| Claude Code | `.venv/bin/python scripts/live_entry.py claude-code kimi/kimi-k3` | API key: translated on a Chat Completions key (Kimi Platform) |

## OpenRouter

Connection: the **OpenRouter** card (route `openrouter/…`). The model is named
as OpenRouter names it.

| Entry | Command | Matrix cell confirmed |
|---|---|---|
| Codex CLI | `.venv/bin/python scripts/live_entry.py codex openrouter/anthropic/claude-haiku-5.5` | OpenRouter: translated |
| Claude Code | `.venv/bin/python scripts/live_entry.py claude-code openrouter/anthropic/claude-haiku-5.5` | OpenRouter: translated |
| OpenCode | `.venv/bin/python scripts/live_entry.py opencode openrouter/anthropic/claude-haiku-5.5` | OpenRouter: not yet run live |
| AIDE | `.venv/bin/python scripts/live_entry.py aide openrouter/anthropic/claude-haiku-5.5 experiment` | OpenRouter: not yet run live |
| GPT Researcher | `.venv/bin/python scripts/live_entry.py gpt-researcher openrouter/anthropic/claude-haiku-5.5 research` | OpenRouter: not yet run live |
| PaperQA | `.venv/bin/python scripts/live_entry.py paper-qa openrouter/anthropic/claude-haiku-5.5 answer` | OpenRouter: not yet run live |

## Local model

Connection: **Settings > Models**, **Local model** (route `local/…`). Replace
`<name>` with the model name the local server serves, as Haskap lists it.

| Entry | Command | Matrix cell confirmed |
|---|---|---|
| mini-swe-agent | `.venv/bin/python scripts/live_entry.py mini-swe-agent local/<name> solve` | Local model: yes, not yet run live |
| Codex CLI | `.venv/bin/python scripts/live_entry.py codex local/<name>` | Local model: translated |
| Claude Code | `.venv/bin/python scripts/live_entry.py claude-code local/<name>` | Local model: translated |
| OpenCode | `.venv/bin/python scripts/live_entry.py opencode local/<name>` | Local model: not yet run live |
| AIDE | `.venv/bin/python scripts/live_entry.py aide local/<name> experiment` | Local model: not yet run live |
| GPT Researcher | `.venv/bin/python scripts/live_entry.py gpt-researcher local/<name> research` | Local model: not yet run live |
| PaperQA | `.venv/bin/python scripts/live_entry.py paper-qa local/<name> answer` | Local model: not yet run live |

## Browser acceptance check on the API keys

This check is not a matrix cell. It runs the browser acceptance role once on
Anthropic (`anthropic/claude-sonnet-5`) and once on OpenAI
(`openai/gpt-5.6-terra`). It needs both keys, saved in Haskap or set in the
environment. It refuses to run without them.

```bash
.venv/bin/python scripts/live_check.py --plan
.venv/bin/python scripts/live_check.py --stand-in
.venv/bin/python scripts/live_check.py --approve-usd 1.00
```

* `--plan` makes no call. It prints each test and the envelope.
* `--stand-in` is a rehearsal against a local recorder. It makes no paid call.
* The live run spends up to $1.00 ($0.50 a test). `--approve-usd` must equal
  the total. It runs once. A second live run needs `--again`.
* To run one test, add `--only anthropic` (approve $0.50) or `--only openai`
  (approve $0.50).

## Notes

* The matrix in [entries.md](../guides/entries.md) also lists a GLM API key (`glm/…`)
  and Qwen for the translated Codex and Claude Code cells. They are not listed
  here because they are not among the connections this runbook covers. Add
  them the same way if they are wanted.
* Changing a cell in [entries.md](../guides/entries.md) is the owner's decision. This
  runbook does not edit it.
