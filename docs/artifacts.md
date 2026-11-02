# Run records and evidence

Every run writes into `runs/<run_id>/` in the data folder (`haskap-data/` in the
checkout, or `$HASKAP_HOME`) as it goes, and is copied to `runs-archive/<run_id>/`
when it ends. This page says what each file is, which to open first, how the
files join, and how a candidate is identified.

The shapes are code: audit events are the classes in `harness/record/events.py`,
spans are `Span` in `harness/record/observability.py`, proxy rows are
`CallRecord` in `harness/runtime/proxy.py`, and path-guard rows are `hook_line`
in `harness/runtime/pathguard.py`. Where this page and those disagree, the code
is right.

## Run records

| File | One row is | Answers | Written by |
|---|---|---|---|
| `audit.jsonl` | one typed decision or fact | what happened, and why | the orchestrator |
| `spans.jsonl` | one model call (a role's whole agent loop), or one tool call inside it | what a role was told, what it said, what it ran, what it cost | the tracer |
| `proxy.jsonl` | one HTTP request to a model provider through the egress proxy | provider errors and retries; whether every call belongs to a span; whether it carried its role's instructions (`instructions`) | the egress proxy |
| `billing.jsonl` | one change of where work is billed, or one `chain_transition` or `chain_exhausted` | where each agent's work was billed, which backup took over and why | the run's billing (`harness.subscription.policy`) |
| `request_ledger.jsonl` | one model request, written before it is sent | how many requests the run used, against its request limit ([billing-and-limits.md](billing-and-limits.md#request-limits)) | the request ledger |
| `workflow.json` | one object | the definition the run started with ([The workflow definition](#the-workflow-definition)) | the run, once at start |
| `hooks.jsonl` | one path-guard decision on one tool call | whether the guard ran for each role that holds tools, and what it refused | the path guard, as a subprocess |
| `record_refusals.jsonl` | one refused lookup of a record outside the run's scope | which conversation or attachment ids the run asked for and was refused ([security.md](security.md#record-scope)) | the record scope check |
| `heartbeat.json` | one object, rewritten every 10 s | whether the run's process is alive: its pid, its last beat, and `ended` once it exits | a thread in the run's process |
| `spec_session.jsonl` | a header, then one conversation turn | the conversation that produced the task | copied from `tickets/sessions/` at run start |
| `research.jsonl` | one search, page read, refused or failed request, or finding | which searches each agent ran and what they cost, which pages it read, which findings rest on which pages | the research tools |
| `delegations/` | `tree.json`, then one object per ended helper | what each helper was asked, by whom, its status, result and commits | the delegation tree |
| `evidence_reruns.jsonl` | one evidence re-run that started a runner | the bounded, redacted output, argv, interpreter, exit status and how the runner ended; the `evidence_rerun` event names its row by `log_id` | the orchestrator |
| `steering.jsonl` | one instruction a person gave the running run | what was asked of the run while it worked; each applied one is also a `steering_applied` event | the page |
| `artifacts.jsonl` | one artifact version | its kind, exact store, producer, source version and commit/tree where relevant | the orchestrator and Haskap's checks |
| `annotations.jsonl` | one annotation state | the author, text, status and every exact-version anchor, including parts, marks, crops and resolved elements | Preview and Person review |
| `person-review.jsonl` | one pending, approved or sent-back review | who decided, which notes it carried and which revision or resumed run answers it | Preview and Person review |
| `conversations/<conversation_id>/` | the SDK's saved conversation | exactly what a role saw turn by turn; what `harness resume` replays | the SDK |
| `runtime_records.json` | one object (a resumed run only, mode 600) | for each subscription call the resumed run ended without a usable answer, the runtime's own session record and whether it holds a final answer | the run's supervisor |
| `archive.json` | one object, in the archive only | that the copy happened, and a summary for listing | the archiver |

When a run ends, the archiver scans every file at the top of its folder, in
`delegations/`, and the immutable snapshots named by `artifacts.jsonl` for
stored credential values, refuses to archive if it finds one, and copies them
to `runs-archive/<run_id>/` (`harness/decide/archive.py`). Other `loop/`
contents are not copied. `conversations/` is a folder of the SDK's and stays
in `runs/`, not scanned. Everything a later reader needs is in the JSONL files
and recorded snapshots; `conversations/` is for resuming and for looking below
the span.

### Conventions

* **Envelope.** Each row of `audit.jsonl` opens with `ts` and `run_id`.
  `billing.jsonl`, `steering.jsonl`, `request_ledger.jsonl` and
  `research.jsonl` carry their time as `at`, and not every row carries
  `run_id`: the file is in the run's folder. `spec_session.jsonl` lists
  `run_ids` in its header, because a session outlives its runs, and each turn
  carries `ts`.
* **`ts` is when it happened.** A build's `ts` is when the build and its checks
  finished; a verdict's is when its reviewer returned. Parallel work is written
  after it is gathered, so write time would give everything the slowest
  sibling's time.
* **One name per concept.** `ticket_id`, `candidate_id` (the opaque
  `candidate-a` label), `builder_id`, `role` (a `Role` value: `builder`,
  `security_reviewer`, ...), `stage` (a `Stage` value: `spec`, `plan`,
  `compare`, `build`, `review`, `dependency_check`, `synthesize`, `escalate`,
  and the specialist and loop stages), `round`, `grant_id`, `conversation_id`.
* **One fact, one place.** A block's evidence is on `verdict`; how its witness
  fared when run again (`reproduced`, `witness_passed` or `inconclusive`) is on
  `evidence_rerun`; that the block counted is on `consensus`, which repeats
  each blocking role with its evidence outcome. A reviewer's observed tool use
  (`exposure`) is on its `verdict`.
* **Versioned and strict.** `run_start` (or `spec_start`) carries
  `schema_version` (7) and the run's in-run behaviours (`features`). A run of
  another schema or with other behaviours, an unknown event, or a field an event
  does not declare was made by an unsupported development version. Haskap does
  not convert it and does not guess: it shows only that the record is
  unsupported, keeps the files, and never resumes, approves or publishes it.
* **Tamper evidence is spans only.** `spans.jsonl` is hash-chained (`_prev`,
  `_hash`), and `make weekly` verifies the chain. `audit.jsonl` is plain
  append with an fsync per line: it survives a crash, not an edit.

### What the first record says

`run_start` records how the run was set up, read at that start (a resume's
too):

* `resumed_from` and `root_run`: the run it continues and the first run of its
  lineage.
* `tool_confinement`: the Landlock ABI of the agents' tools. Below 6, the run's
  records are not offered for approval.
* `host_view`, `confinement`, `path_dropped`: what of the host the sandbox
  showed, what the run's confinement probe found, and the PATH entries it
  dropped ([security.md](security.md#sandbox)).
* `network`, `network_hosts`: each kind of process's network permission and
  the registries "registries" reaches
  ([security.md](security.md#network-by-process)).
* `workflow_sha256`, `ticket_sha256`: the digests a resume must find again.
* `role_instructions`: `"agent-context"`, how the role instructions reached the
  model ([architecture.md](architecture.md#role-instructions)).
* `features`: the in-run behaviours of the build that made it. A run that
  records other features is not resumed by this build
  (`harness/record/run_build.py`).

### The workflow definition

`workflow.json` is the version 4 definition (`harness/workflow/v4.py`). Its keys:

* `id` (`coding/pipeline`), `version` (4), `mode`;
* `workflow`: `{id, version, kind}`, where `kind` is `build`, `investigate` or
  `loop`;
* `parameters`: what the setup page sent, including `stack` (the task's
  workflow, in order), `agents` (every agent's frozen chain and lead), the API
  spending limit when the team has a paid connection, `delegation`, and the
  search and request settings;
* `steps`, `slots`, `budget`, `communication`, `completion`, `stop`;
* `catalog.sha256` and `settings` (`sha256`, `prices_sha256`, `covers`): the
  digests that bind the run to its profiles, workflows, settings and prices;
* `stack`: `{components, plan, plan_sha256}`, the compiled plan and its digest.

The start record and kept permissions record each step's effective **Web
search**, **Communication** and **Interrupts** values. The run page shows those
recorded values, not later edits to an agent profile or workflow. A non-Blind
review or judging step also has its independence warning recorded and shown on
**Review**. Old permission records remain readable; a recorded `global_on`
value from the removed global search switch is treated as true.

A definition of another version (or without a stack or the agents' chains) was
made by an unsupported development version. Haskap does not read it, and its run
is not shown, resumed, approved or published.

### Other record formats

* **Interruptions** (`runs/<id>/interruptions.jsonl`) is the append-only journal
  of person notices, questions and typed approval requests, their exact-request
  digests, decisions and one-time consumption. Decisions are idempotent and
  locked, and revision lineage carries the history. Tool answers route to the
  conversation that asked; legacy step questions keep their state-machine
  behavior.
* **A conversation file** (`tickets/sessions/<id>.jsonl`, format 4; a file of
  another format is not listed or opened, and stays on disk) records in its header the mode it was opened in, the request
  id that opened it, the repository's test command, `planner` (the Task
  Planner's chain and billing when the conversation opened), `recommendation`
  (the setup proposed with the accepted task), and `operation`: its latest
  agent turn (running, completed, failed or interrupted; when; the error and
  what to do). Each human turn carries the id of the request that sent it.
  Haskap's feedback on a rejected task is a `system` turn. A turn written
  after the model answered with [project context](workflows.md#project-context)
  has `context`: the pack id, the project, the index state, the budget, how
  many items were found and how many were left out for the budget, the items
  supplied (each with `ref`, source, kind, status, excerpt, why and `via`:
  `prompt` or `tool`), the refs the Task Planner cited and its tool calls.
* **Project context** (`tickets/context/index.sqlite3`) is a derived index of
  the conversation and run records, rebuilt when it is damaged.
  `tickets/project_knowledge.json` holds your corrections, exclusions,
  outdated marks and removals, keyed by item. The turn's own run records a
  `project_context_supplied` event for each way items were supplied (`via`
  prompt or tool): the refs and keys, the source conversations, the
  characters, the budget, the index state and whether the model answered.
* **A turn's draft** (`tickets/sessions/streams/<session id>/<turn id>.jsonl`)
  is the user-facing text of the reply, written as the model streams it
  ([architecture.md](architecture.md#conversation-stream)).
* **The Trash journal** (`tickets/conversation-trash.jsonl`) has one line per
  move to Trash, restore and permanent deletion of a conversation: `event`
  (`trashed`, `restored` or `deleted`), `id`, `at` (UTC), `by` (`you`,
  `automatic cleanup` or `retention`) and `runs` (the runs kept). See
  [workflows.md](workflows.md#deleting-conversations-and-trash).
* **A task file** is format 2: `Expected files` lists existing files only, and
  `New files`, `New symbols` and `External names` are separate sections.
  A file of another format is refused.
* **A conversation run is shorter.** One `harness spec`, or one turn in the UI,
  is its own run through the same egress proxy: `spec_start` (naming the
  session), the Task Planner's spans, then one of `spec_ticket`, `spec_refused`,
  `spec_no_ticket` or `spec_paused`, then `run_end` with what that run spent.

## Evidence

### Open these first

1. **`audit.jsonl`, from the bottom.** `ticket_outcome` gives the status. If
   the run escalated, `escalated` gives the reason. `run_end.spend` is where
   the money went, by stage, role and builder.
2. **`gate`**: every rule the change was held to, pass or fail, with detail. A
   run can have one per round: a `gate_sent_back` after a failed `gate` says
   the refusal was only the dependency check's and went back to the builders
   as the next round's revision.
3. **`synthesis`**: which branch was chosen and the coordinator's rationale.
   `build` maps a branch to its candidate, builder and model.
4. **Per candidate, per round:** `build` (what changed, tests, efficacy), then
   its `verdict` events, `evidence_rerun` events and `consensus`.
5. **`spans.jsonl`**, entered by `span_id` from a verdict, or filtered by
   `builder_id`, `candidate_id` or `round`.
6. **`proxy.jsonl` and `hooks.jsonl`** when something looks wrong: provider
   failures and refusals in the first, guard denials in the second.

`make audit RUN=<run_id>` (or `.venv/bin/harness audit <run_id>`) prints the
audit log as written, names any damaged line and writes nothing.
`.venv/bin/harness audit <run_id> --summary` prints the redacted summary that
the run's troubleshooting entry shows ([troubleshooting.md](troubleshooting.md)).

**Backups.** When an agent's call leaves a model for the next saved one,
`chain_transition` records the agent, role, the connection and model it left
and took, the failure that caused it, the result of each check (capability,
availability, permission, independence, spending) and whether the API spending
limit admitted an API call. An entry ruled out before it ran is a
`chain_transition` with outcome `skipped`. When no entry is left,
`chain_exhausted` names the agent and each entry's reason and says whether the
run paused or the call failed.

**Progress records.** `check_started` and `check_ended` bracket each
deterministic check on a candidate (`tests`, `efficacy`, `evidence_rerun`),
with its result, duration, the environment it ran on and, in
`check_ended.detail`, what it reported (at most 4,000 characters). No decision,
replay or approval reads them. `heartbeat.json` says whether the process is
alive: a reader calls an unfinished run *quiet* when its beat is late and
*lost* when it stopped without an outcome.

**Environments and dependencies.** `run_python`, `run_python_install`,
`run_python_changed` and `run_python_superseded` record the run's and each
candidate's Python environment, what Haskap installed, what changed after each
call, and which checks ran on an earlier package set. `dependency_set` and
`dependency_handoff` record a candidate's declared and installed dependencies,
and what changed at a hand-off (`hidden`, `missing`, `drift`).

### Acceptance criteria

```bash
jq -c 'select(.event=="completeness") | {covered, total, incomplete, blocking, criteria: [.criteria[] | {id, status, basis, verified_by}]}' audit.jsonl
```

`status` is `covered` (a passing test, measured check, the run's records or an
objective check: `verified_by` `haskap:tests`, `haskap:measure`,
`haskap:records` or `haskap:check`), `failing`, `unverified` (an acceptance
test that names it has no result on this candidate), `not_applicable` (its
stated condition does not hold), `review_only` (only a reviewer's account, or
`basis` `person` for a criterion the task states only a person can judge: you
judge it on Approve; never met by Haskap, and a loop does not wait for it) or
`uncovered`. A covered criterion with `basis` `cad_review` (the CAD Reviewer's
3D statement) or `dispute` (a CAD check failure the builder disputes, for you
to decide) is reviewer-supported, never verified. `state` is the evidence state the run page shows
(`verified_by_check`, `supported_by_execution`, `reviewer_only`, `unverified`,
`failed`, `not_applicable`), with `reason`. Targeted checks run later from the
run page are in `criterion_checks.jsonl`, one line per check, for the commit
they ran on. In a loop, a rubric criterion can show `verified_by`
`evaluator:<agent>@<model>`: the Evaluator scored it.
`blocking` lists the criteria a required check did not pass on. With one, or a
failing acceptance test, the gate fails `required_check:acceptance_criteria`
and the run never ends ready. Each criterion also records `verify_by` (what
shows it met), `verify_source` (`task` when the task states it, `inferred` from
the criterion's words), `unshown` (the parts not shown) and `evidence_path`
(false when no Haskap record can show it). A plan that cannot produce a
criterion's evidence is refused at Start (`harness/decide/criteria_plan.py`).

### How the ids join

| From | To | On |
|---|---|---|
| `build`, `verdict`, `evidence_rerun`, `consensus`, `scrub_verified`, `masking`, `commit_failed` | each other | `(ticket_id, round, candidate_id)`; add `role` for verdict to evidence_rerun |
| `build.branch` | `synthesis.branches`, `gate.branch` | branch name |
| `verdict.span_id` | `spans.span_id` | equality |
| a role's span | its tool spans | `parent_span_id` |
| build and review spans | `build` and `verdict` events | `(round, candidate_id)`, and `builder_id` on build spans |
| a span | `proxy.jsonl` rows | `grant_id` |
| a span | `hooks.jsonl` rows | `conversation_id` |
| a span or hook row | `conversations/<conversation_id>/` | folder name, under the run's own folder; a resumed run copies each conversation it replays into its own store |
| `builder_id` | `build`, spans, proxy rows, `run_end.spend.usd_by_builder` | equality |
| a conversation run | its session | `spec_start.session_id` and the session header's `run_ids` |
| a run | the session that wrote its task | `spec_session_linked.session_id` |
| a resumed run | the run it continues | `run_start.resumed_from` |

Reviewers see `candidate_id` and nothing else. Attribution (candidate to
builder to model) is on `build` and on build spans, outside every agent's
workspace.

### Common questions

Run these in the run's folder (`haskap-data/runs/<run_id>/`, or
`haskap-data/runs-archive/<run_id>/` once it has ended). They need `jq`.

Why this branch:

```bash
jq -c 'select(.event=="synthesis") | {action, branches, rationale}' audit.jsonl
jq -r 'select(.event=="build") | "\(.branch) \(.candidate_id) \(.builder_id) \(.model)"' audit.jsonl
```

What a reviewer saw and did:

```bash
S=$(jq -r 'select(.event=="verdict" and .candidate_id=="candidate-b" and .role=="security_reviewer") | .span_id' audit.jsonl)
jq -r --arg s "$S" 'select(.span_id==$s) | .prompt' spans.jsonl
jq -r --arg s "$S" 'select(.parent_span_id==$s) | .tool_name + " " + .tool_input' spans.jsonl
```

Where the money went:

```bash
jq 'select(.event=="run_end") | .spend' audit.jsonl
jq -r 'select(.tool_name==null) | "\(.role) \(.builder_id // .candidate_id // "") $\(.cost_usd) in=\(.tokens_in) cached=\(.tokens_cache_read)"' spans.jsonl
```

What a builder did, with provider failures:

```bash
jq -r 'select(.builder_id=="builder-anthropic" and .tool_name) | "\(.ts) \(.tool_name) \(.tool_input[:80])"' spans.jsonl
G=$(jq -r 'select(.builder_id=="builder-anthropic" and .tool_name==null) | .grant_id' spans.jsonl)
jq -c --arg g "$G" 'select(.grant_id==$g and .status!=200)' proxy.jsonl
```

### Post-run validation

`harness/decide/postrun.py` reads the records a run produced and fails the run
when they do not match its configuration: a configured stage that never
charged, a model slot with no span, a gate rule with no finding, a role with
tools whose guard left no record, a reviewer with no recorded scrub, a proxy
call no span claims, tokens the proxy forwarded that no span charged, a call
without its role's instructions, or an archive that is missing or incomplete.
Its report is printed at the end of `harness run`, a failure is recorded as
`postrun_failed`, and its result is `postrun_result`. What the result's states
mean for approval is in [security.md](security.md#integrity-checks).

## Candidate identity

A candidate is one finished change a builder produced. Its records name it by
an opaque id (`candidate-a`); a loop's build of it adds a serial
(`candidate-a-b7`, `harness.record.taken_up_candidate.loop_id`). What makes it
*that* candidate is its commit and tree:

* **The commit examined is the build's own.** Reviews and checks examine the
  commit the build recorded. A candidate with no recorded commit is not
  reviewed; Haskap never falls back to the working copy's `HEAD`.
* **The tree is checked before anything examines it.** The tree given to a
  review or check is compared with that commit's tree first
  (`harness/review/tree_binding.py`). A mismatch is a `tree_mismatch`, recorded
  as a Haskap defect, never as the work's failure. Two reviews of one commit
  with different trees are refused.
* **One resolver.** `taken_up_candidate.judged` reads which candidate the run's
  last gate judged: its round, branch, ids, commit, tree, `diff_sha256` and
  `base_sha`, and whether it was built in the run or taken up from a run it
  continues (`candidate_taken_up`). Integrity, publishing, re-assessment and
  every page use it. An unknown value (`""`) is never equal to anything.
* **Validation binds the identity.** `postrun_result.gated_candidate` records
  `{identity: "2", branch, diff_sha256, base_sha, commit, tree}`. The publisher
  compares every field with the candidate it is about to publish. A result
  without `identity` `"2"` binds no commit or tree, so its integrity is
  indeterminate and it is never approved.
* **Check results belong to a revision.** A check's result (`specialist_checked`)
  counts for the judged candidate only when its round, candidate and revision
  match (`taken_up_candidate.belongs`). A result that names no revision does not
  count for a candidate whose reviews examined a commit.

When the page and the publisher disagree with these records, approval is not
offered: the page shows "Checks don't match this candidate. Approval
unavailable." How approval and publishing use the identity is in
[workflows.md](workflows.md#review-and-approval).

## Artifact kinds

An artifact is a concrete output of a step. Each has a **kind**
(`KINDS` in `harness/workflow/artifacts.py`), which says where Haskap keeps
it and who may make it. Every kind is kept in a store that the run already
has:

| Carrier | Where | Identity |
|---|---|---|
| candidate | files in the candidate commit | its commit and tree |
| record | JSON under `loop/artifacts/` in the run folder | its sha256 |
| evidence | made by Haskap's own checks (measurements, check results, rendered views) | the commit and tree it is about |
| task | the checked task | the task file |

The kinds that agent steps add to the built-in workflows' artifacts:

| Kind | Carrier | Made by |
|---|---|---|
| `files` (Files) | candidate | an agent step |
| `document` (Document) | record | an agent step |
| `data` (Data) | record | an agent step |
| `review-findings` (Review findings) | record | a review step |
| CAD source, CAD model and assembly | candidate or record | an agent step |
| rendered views, validation results | evidence | Haskap only |
| LaTeX, Graphviz, Mermaid and figure sources | candidate | an agent step |
| papers, diagrams and data figures | evidence | Haskap's offline render checks |

Rules:

* Steps connect by kind, never by name. A few kinds accept others: `files`
  and `candidate` accept the CAD file kinds, and `document` accepts a report,
  plan, analysis or assessment. The list of kinds is `KINDS`; the editor
  offers it under **Change outputs**.
* An agent step cannot declare a kind that only Haskap makes, or the task.
* When a step finishes, Haskap checks what it says it made before a later
  step uses it: each file is in the step's commit and has the kind's format,
  and each record is in the answer. A required output that is missing fails
  the step with a sentence that names it.
* A kind also declares its media format, annotation anchor, whether it has
  live versions, its source kind, whether versions follow that source, its
  element map, and any Haskap check or reviewer. Viewers and review policy
  read these declarations; workflow identity does not choose them. A known
  media format gets the shared viewer automatically; an unknown format stays
  under Files.
* `artifacts.jsonl` records exact source-artifact links and source versions.
  Resumed runs continue version numbers rather than starting again at 1.
  Annotations are themselves a versioned artifact and can be handed to later
  steps. Person-review decisions and annotations remain readable through run
  lineage, so a durable resume consumes the original decision and every
  anchor.

### Author and Illustrator artifacts

`latex-source`, `diagram-source` and `figure-source` are candidate files. Their
declared checks make `paper`, `diagram` and `figure` as evidence, never from
an agent-supplied rendered file. Tectonic writes PDF with SyncTeX; Graphviz
and Mermaid write SVG/PDF with node and edge source maps; the figure writer
keeps each point's run or measurement id, series, x and value. Every output
follows its source's exact version and is viewable and markable in Preview.

### CAD review

The CAD Reviewer looks at the model with one tool (`cad_view`): standard views,
turning, zoom and pan, parts isolated or hidden, a section plane, picking a
point (the part and face there), exact measurements by the CAD kernel
(distance, radius, bounding box, volume, area; never from the picture) and
checks run again on the export. Every change of view gives the reviewer a new
picture. Captures and measurements are kept with the candidate's id, commit and
tree and the export's digest. The tool cannot change the model or its
evidence. A model that cannot read images is refused: it cannot do the visual
review.


## Library and storage

The main **Library** page lists recorded run outputs, uploads and recorded downloads, including known-source caches. The index is built from `artifacts.jsonl`, attachment records and `downloads.jsonl`; bytes are never copied a second time. Items with the same SHA-256 appear once with every run, conversation or source use. Search covers names, runs, conversations and projects. Recent and Biggest are the only sorts, and grid and list views use the same records.

Deleting selected items permanently removes their bytes and records a tombstone with name, SHA-256, size and deletion time. A file used by an active run cannot be deleted. Old records and citations stay, and Preview says **File deleted** where the content used to be. The storage bar counts Library items only; journals, toolchains and per-run environments are separate **Other Haskap data**.

The optional storage limit is in **Settings → System & storage**, in GB, and defaults to no limit. Haskap checks it before keeping an artifact, each download, each upload and each hand-off. An approval-capable step pauses durably so the owner can raise the limit or free space and retry; other steps end with **Storage limit reached** and can resume after space is freed. Uploads are refused with the same reason. Checks happen at boundaries, so a single large command write can briefly overshoot the limit.
