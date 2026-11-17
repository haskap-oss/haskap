# Architecture

Haskap is one Python package (`harness/`) and one page (`harness/ui/index.html`
with its scripts in `harness/ui/page/`). Each concern below has one home. A
change that crosses a boundary goes through the interface named here, not
around it.

## Where each responsibility lives

| Concern | Home | Interface | Rule that holds it |
|---|---|---|---|
| Provider adapters | `harness/providers/` (`__init__` the registry, `wire.py` protocols and usage, `limits.py`, `accounts.py`, `availability.py`, `connections.py`) | `Adapter`: endpoint, credential, protocols, card, billing units | A provider is added as an adapter; code asks the adapter, never a provider name |
| Subscription usage and plan tier | `harness/providers/quota.py` and `quota_claude.py`, `quota_codex.py`, `quota_kimi.py`, `quota_zai.py`; `harness usage` | `quota.refresh`, `accounts.plan_tier()` | Metadata reads only, never a model request; unknown is never shown as 0 % or full; one availability decision (`availability.of`) for cards, pickers, Task Planner, setup and execution |
| Model requests | `harness/agents/roles.py` (`build_llm`, `build_agent`), `harness/runtime/proxy.py` | An agent's model client points at the run's egress proxy with a per-run grant | Agents never hold a provider key; the proxy routes by the grant, reserves each request's worst case, streams answers through and counts them |
| Agent profiles | `harness/runtime/agent_profiles.py` (the store), `harness/catalog/models.yaml` (the model registry) | `get`, `save`, `validate`, `view`: `{route, model}` selections, a primary and up to five backups | Every profile is derived from a catalogue profile; the recommended setup comes from one engine (`harness/runtime/profile_defaults.py`); a choice you saved is replaced only by **Apply recommended setup** or a restore, each after a backup; an automatic fill can update only the profiles that it filled itself and that you did not change |
| A run's agents and models | `harness/workflow/agents.py`, `harness/workflow/resolve.py` | `build`, `check`, `team_view`; `parameters.agents` | A run's models are the saved profiles plus the person's run-only edits, frozen at Start; an edit never writes a profile |
| Credential storage | `harness/runtime/credentials.py`, `harness/runtime/provider_keys.py`, `harness/github/auth.py` | `secret_for(name)`; the provider key service | Keys are kept in Haskap's settings folder (by default `haskap-data/config/` in the checkout, mode 700, ignored by git), which every sandbox hides; never in a prompt, tool environment, log or record |
| Tools and execution environments | `harness/agents/confined_tools.py`, `harness/runtime/sandbox.py`, `confine.py`, `confine_net.py`, `pathguard.py`, `harness/specialists/browser.py` | A tool name in a profile; the executor decides what it is | Enforcement is in code: bubblewrap, Landlock, seccomp, the path guard, network namespaces ([security.md](security.md#sandbox)) |
| Agent library | `harness/catalog/` (data in `profiles/` and `blueprints/`, executors in `enforcement.py`) | `harness.catalog.catalog()`, `agent_profiles.PROFILES` | A profile cannot ask for more than its executor provides; restrictions are computed, not declared ([extending.md](extending.md)) |
| Workflows and the task's workflow | `harness/workflow/stack.py`, `blueprints.py` (data in `harness/catalog/blueprints/`) | `stack.compile_stack()`, `v4.canonical()` | Every role of an included workflow is required; order, requirements and exclusions are checked; the approved stack and its plan digest are saved in `workflow.json` |
| Task planning | `harness/agents/spec.py`, `harness/decide/spec_session.py`, `harness/decide/turn_stream.py` | A conversation's turns; its `planner` (the Task Planner's chain when the conversation opened, and its API spending limit) and `recommendation` (structure only, never a model) | The billing shown before the first turn is what the conversation runs on; a recommendation authorizes nothing and fills no profile |
| Workflow definitions | `harness/workflow/definition.py`, `v4.py` | `v4.resolve_parameters`, `validate`, `compile_config`, `team_of`; version 4 (the only version this build saves and runs) | What runs is a validated, saved definition; its digests bind the settings, team and prices; availability is checked again at Start |
| Backups | `harness/agents/chain.py`, `_chained_call` in `harness/agents/sdk_stages.py` | `chains_of`, `evaluate`, `routing_summary`; `chain_transition` and `chain_exhausted` events | A call leaves an entry only when it is unavailable or at a limit, never for a task failure, and only for the next entry that passes capability, connection, independence and spending |
| Billing and limits | `harness/subscription/policy.py`, `harness/record/budget.py`, `harness/record/prices.py`, `harness/runtime/dispatch_gate.py` | The run's one API spending limit, its ledger, the request ledger | Spending on API keys only inside the API spending limit, each request held at its worst case first; a subscription-only run spends nothing on API keys; an unknown price is unknown, never $0 ([billing-and-limits.md](billing-and-limits.md)) |
| Delegation and steering | `harness/delegation/` (tree, `agents.py`, `tool.py`, `workspaces.py`, `steering.py`) | The `delegate` tool; `steering.jsonl` | An agent asks; Haskap admits under the whole tree's limits, with the asking role's permissions or fewer, and runs the helper kind declared under its lead on that helper's own chain; no vendor sub-agent is used |
| Research | `harness/research/` (`fetch.py`, `search.py`, `records.py`, `tools.py`, `run.py`) | `web_search` and `fetch_url`, given only where a profile declares them | Public addresses only; content is untrusted; each billed search is admitted and charged to the ledger ([research.md](research.md)) |
| Installation and setup | `setup.sh`, `harness/install.py`, `harness/setup_cli.py`, `harness/runtime/toolchain_install.py` | `./setup.sh`, which hands over to `harness setup` | One source for what is installed; uv, the Python packages and each runtime checked against pinned digests before use |
| Sign-in | `harness/access/`, `harness/ui/setup_routes.py` | `web.authorize` on every request; `login.Logins` for the password and the emailed code; the setup grant for the setup page only; `harness access` | Every session needs the owner's password and an emailed code; a pending sign-in grants nothing ([access.md](access.md)) |
| Loops and run state | `harness/loop/` (the engine, `spec.py` the closed vocabulary, `state.py`, the ledger, detectors, measurements); previews in `harness/ui/loop_graph.py`; a run's graph in `harness/ui/process_graph.py` | A loop workflow's `loop:` state machine; the approved plan's `phases`; `loop_*`, `ledger_*` and `measurement` events | Haskap decides every transition from its records and refuses one the approved plan does not declare; every cycle is bounded; the Evaluator is of another family than the work it judges |
| Workflow execution | `harness/pipeline.py` (`run_ticket`), `harness/agents/sdk_stages.py`, `harness/specialists/` | `Stages` callables | The engine runs only what the definition names; rounds, thresholds and deadlines are enforced here |
| Run records and evidence | `harness/record/` (events in `events.py`, spans in `observability.py`), `runs/<run_id>/` | Append-only records | A reader shows what was recorded; nothing is reconstructed from a model's account ([artifacts.md](artifacts.md)) |
| Git publishing | `harness/github/stages.py` (the operations), `branches.py`, `drafts.py`, `client.py`, `record.py`, `feedback.py` (what GitHub reports on an open pull request, quoted as a change request); `harness/github/publish.py` (the candidate checks) | A host run's publishing: `/api/entry-runs/<id>/publish` on its run page and `harness host publish` (`harness/host/publish.py` through `harness/github/publishing.py`); the loop run's Approve tab and the removed harness publish command went with the old system (M13 S4, S5) | Each operation is a separate authorization that names the repository, branches, commits, texts and decisions; the final commit is the reviewed tree on the run's base; pushes are by commit id, never forced; every step is journaled so a retry makes nothing twice ([workflows.md](workflows.md#publishing)) |
| Where data lives | `harness/paths.py` (`haskap_home`, `layout`, `resolve`, `current_path`), `harness/runtime/storage.py`, `harness/runtime/root_move.py` | `paths.resolve(kind, configured)` | One data folder, `haskap-data/` in the checkout (or `$HASKAP_HOME`), found from the installed package, never the working directory; hidden from every sandbox; recorded paths are read through `current_path` |
| Troubleshooting | `harness/ui/troubleshooting.py`, `harness/record/redaction.py` | One builder for a conversation's troubleshooting entry and its report download | Only the conversation's own record, never today's settings; secrets removed by one module ([troubleshooting.md](troubleshooting.md)) |
| Decision policy | `harness/decide/` (gate, evidence, completeness, integrity, post-run validation) | Deterministic functions | No model call; profiles and recommendations cannot change it; a run is ready only when the gate passes and every acceptance criterion is linked to evidence |
| UI | `harness/ui/server.py`, `host_runs.py`, `entries_routes.py`, `result_view.py`, `team.py`, `index.html` | JSON endpoints | The page offers what the validator accepts; it never builds structure |

## Separations that are easy to break

* **Role, model, capability, severity and authority are separate fields.** A
  profile's class and role say what it does. Its model is the one saved for
  that agent in **Agent profiles**. A model's capabilities come from the model
  registry. A finding's severity is the agent's judgement. What a finding can
  do is its profile's authority, which an executor allows or refuses. No field
  is derived from another: a "major" visual finding still blocks nothing,
  because the visual inspector's authority is advisory.
* **Context is not containment.** Coordinator-mediated hand-off, independent
  contexts and explicit sharing decide what an agent is told. Filesystem and
  network limits are what the sandbox enforces. The definition records both,
  separately (`communication` and each profile's restrictions).
* **The API spending limit is set by a person.** One limit covers every paid
  call in a run: helpers, retries, reviews, picture reading and searches
  included. A subscription-only run has none.
* **Delegation is not escalation.** A helper works within the run's limits and
  its lead's permissions. Asking for more money, time or authority is a
  checkpoint a person decides.

## How a run is assembled

1. **Choose.** The setup page starts from `/api/setup` (the Task Planner's
   proposed structure, with each agent's saved chain) and sends version 4
   parameters to `/api/workflow/check`: the task's workflow, the agents with
   their chains and leads, the API spending limit (only with a paid
   connection), what happens when a chain runs out, rounds, delegation and
   specialist settings.
2. **Resolve.** `v4.resolve_parameters` checks every parameter, compiles the
   stack into one plan (`stack.compile_stack`), derives the steps, slots,
   budget and communication from it and its profiles, and returns the complete
   definition. A definition an unsupported development version saved (another
   version, no stack, a workflow this version does not have, no agents' chains,
   a plan from another compiler revision) is refused with that reason
   (`harness/record/run_build.py`). Its run is not shown, resumed, approved or
   published; its files stay on disk.
3. **Start.** The run validates the definition again against the configuration
   it loaded, saves it once as `workflow.json`, and records its sha256 on
   `run_start`.
4. **Execute.** `compile_config` gives the engine its settings. `team_of` gives
   it the specialists, each with its model, stage threshold and limits.
5. **Resume.** A resumed run validates the saved definition again. A changed
   setting, model choice or profile is refused, by digest.

## Role instructions

Each agent's role instructions (`harness/agents/prompts.py`: the trust
boundary around repository content, the rule to answer through `finish`, and
the role's own task and criteria) reach the model as the SDK's agent context:
`build_agent` in `harness/agents/roles.py` passes them as
`AgentContext(system_message_suffix=...)`, which the SDK renders into the system
message. Every SDK model Haskap builds goes through `roles.sdk()`, which raises
`TypeError` for an argument the model has no field for, so a misspelt or
removed field cannot drop the instructions silently. On a subscription the
runtime receives them as its own system instructions (Claude Code's
`--system-prompt`, Codex's `baseInstructions`).

For each request through the egress proxy, the proxy checks the body for the
full instructions of the role its grant names and logs only the verdict in
`proxy.jsonl`: `instructions` is `present`, `altered` (Haskap's instructions
begin there but the role's are not there whole) or `absent`. A run with any
call marked other than `present` fails its post-run check
`role-instructions-missing`, which names the roles. Runs and conversation turns
record `role_instructions: "agent-context"` in their first record
(`run_start`, `spec_start`).

## Conversation stream

A person's message is saved, then the Task Planner takes its turn in a
sandboxed child, the removed harness spec-turn command. Its reply streams to the page while it is
written. This section is the contract between the turn's process, the server
and the page.

### One turn, one identity

A turn is the session's `operation`, in the header of
`tickets/sessions/<session id>.jsonl`. The server gives it an id (`turn-...`)
when a message starts it. Every request that changes a conversation carries a
`request_id`. Resending it (a retry after a dropped connection, a second tab, a
double click) returns the same session and the same turn with
`duplicate: true`, never a second turn. The stream is keyed by the turn id, and
each of its events by a sequence number, so a page that reloads or reconnects
continues the same draft.

### Where the text comes from

The text comes from the provider as the model produces it; nothing is replayed
afterwards. The Task Planner's model client streams when its connection goes
through the egress proxy on a protocol the proxy passes on as it arrives
(Anthropic Messages, Chat Completions: `roles.streams_replies`). The proxy passes
each server-sent event on as it arrives, holds and limits the request as it does
for a whole answer, and works out the cost from the stream's own usage events.
The turn's token callback (`harness/agents/reply_stream.py`) writes the
user-facing text to the stream file.

User-facing text is the `reply` argument of the `finish` tool call, decoded
from its fragments as they arrive, plus any plain assistant text. Private
reasoning is never written: `reasoning_content`, thinking blocks and `<think>`
sections are dropped, and so are other tool calls and every other `finish`
field.

Some attempts do not stream, and the page shows only the working state until
the reply is saved: OpenAI models on the Responses API, and every subscription
(the runtime answers the turn whole).

### The stream file

The file is `tickets/sessions/streams/<session id>/<turn id>.jsonl`
(`harness/decide/turn_stream.py`). Only the turn's process writes it. Only the
latest turn's file is kept, because earlier replies are in the session. Each
line is one JSON object with `seq` (1, 2, 3, with no gaps), `turn` and `type`:

| type | fields | meaning |
|---|---|---|
| `start` | `v`, `session`, `ts` | the turn's process began |
| `attempt` | `streamed`, `reason`, `ts` | an agent attempt begins; discard the text so far |
| `delta` | `text` | user-facing text, in order |
| `end` | `outcome`, `ts` | the turn is over |

A turn has a second attempt when Haskap did not accept the first (for example,
the task failed validation, so the reply is not shown and the agent tries
again), or when a request failed part-way and the SDK sent it again
(`reason: "retry"`). The reasons an attempt does not stream are `route`,
`responses_api` and `plan`.

`outcome` is one of `answered` (the reply is saved as the session's last
`spec` turn; the session is saved before this line is written), `unanswered`
(the turn ended without a reply for the person), `failed` (the turn raised) or
`stopped` (the turn was interrupted).

### The endpoint

`GET /api/session/<sid>/stream?after=<seq>&turn=<turn id>`

The endpoint needs a signed-in browser's session (`X-Haskap-Session`), like
every `/api` route. Both parameters are optional: `turn` defaults to the
session's current turn and `after` to 0. The endpoint reads only what the file
gained since the last poll, plus the session's header line, so a page can poll
it several times a second.

```json
{
  "session_id": "spec-...",
  "turn": "turn-...",
  "seq": 12,
  "since": 2,
  "reset": false,
  "text": "Which file holds...",
  "deltas": [{"seq": 11, "text": "Which file "}, {"seq": 12, "text": "holds..."}],
  "streamed": true,
  "started": true,
  "done": false,
  "outcome": ""
}
```

| field | meaning |
|---|---|
| `seq` | the last event's number; pass it as `after` on the next poll |
| `since` | the `seq` of the current attempt's start |
| `text` | the current attempt's text so far |
| `deltas` | text events after `max(after, since)`, in order |
| `reset` | `after < since`: the page's text belongs to an earlier attempt, so replace it with `text` |
| `streamed` | whether this attempt streams; `false` (or no attempt yet) means show the working state only |
| `started` | whether the turn's file exists yet |
| `done` | the turn is over: from its `end` line, from the session's record if the process ended without one, or because a newer turn has started |
| `outcome` | the `end` line's outcome; when the server inferred the end, `answered`, `failed`, `stopped` or `ended` |

A session with no agent turn answers `"turn": null, "done": true`.

### Rendering draft and finished text

* When the message is sent (202), show the working state at once.
* Poll the stream with the turn id from the session view (`turn.id`). While
  `done` is false, `text` is a draft: render it in the working bubble, marked as
  still being written, and never add it to the transcript. Append `deltas`, or
  replace the text with `text` when `reset` is true.
* When `done` turns true, stop polling and reload the conversation
  (`GET /api/session/<sid>`). On `answered`, the reply is the session's last
  `spec` turn: show it and drop the draft, so the text never appears twice. On
  any other outcome, show the failure or retry state from the session's `turn`.
* On a reload or reconnect, read the session view first. If a turn is running
  (`in_flight`), call the stream with that `turn` and `after=0`, then continue
  with `after=seq`.
