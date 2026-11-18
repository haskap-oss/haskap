# Extending Haskap

Haskap has two supported extension interfaces, both YAML files: **agent
profiles** (`profiles/<id>.yaml`) and **workflows** (`blueprints/<id>.yaml`, the
workflow blueprint format). Adding one that uses an existing execution path
needs no code: the validator, the engine and the pages read the same files.
A new execution path needs code ([When code is needed](#when-code-is-needed)).

The walk-through below adds an accessibility inspector and a workflow that uses
it. The profile is the one place the role is declared: it becomes an entry on
the **Agent profiles** page (its name, purpose, engine role, the capabilities
its model needs and its section, `group`), so its model chain is saved and
checked like any other.

## Without files: custom agents and workflows

For your own agents and workflows you do not need YAML. **Agent profiles**
has **New agent** (Haskap makes it in a conversation) and **Duplicate**: a custom agent has the tools you
choose from Haskap's list and runs on the executor of the role its step gives
it ([agents.md](agents.md#custom-agents)). Haskap makes the workflow that runs each
plan, in the same conversation; a custom workflow made earlier is a list of agent
steps, or of built-in workflows with the agent for each role
([workflows.md](workflows.md#custom-workflows)). Both are kept in the
configuration folder of this computer, not in the catalogue, and can be
exported and imported as JSON. They cannot add a tool, an executor or a new
kind of step: for that, write the YAML files below, in
`harness/catalog/` or in a folder listed in `HASKAP_CATALOG_PATH`, or the code
of [When code is needed](#when-code-is-needed).

## 1. Choose an executor

An executor is an engine path, listed in `harness/catalog/enforcement.py`. It
fixes the most a profile on it can have: tools, permissions, authority,
environment and budget stage.

The accessibility inspector looks at screenshots, as the visual inspector does,
so it uses `specialist.visual_inspector`. That executor allows:

* tools: `closer_view` and `finish` (Haskap takes the screenshots);
* permissions: `read_task` and `view_screenshots`;
* authority: `advisory` only;
* stage: `inspection`.

## 2. Write the profile

Save `profiles/accessibility-inspector.yaml` beside the built-in profiles in
`harness/catalog/profiles/`, or in a folder listed in `HASKAP_CATALOG_PATH`
(keep its `profiles/` and `blueprints/` subfolders). Use that variable to keep
your own profiles out of the checkout.

```yaml
id: accessibility-inspector        # must match the file name
version: 1                         # raise it when the profile changes meaning
name: Accessibility inspector
class: Inspect                     # Plan, Build, Inspect, Test or Decide
group: Checks                      # its section on the Agent profiles page
executor: specialist.visual_inspector
purpose: Looks at screenshots for contrast, focus and text-size problems.
useful_when: Before a release, to catch problems people using assistive settings hit.
runs: Once on the base in a review.
reads: [the task, screenshots]
changes: Nothing.
outputs:
  schema: VisualInspectionOut      # a class in harness/agents/schemas.py
  produces: Findings linked to screenshots.
tools: [finish]
model:
  slots: [accessibility-inspector] # the team slot it fills; its model comes from its agent profile
  needs: [tool_calls, vision]      # only models recorded with both can be saved for it
permissions: [read_task, view_screenshots]
web_search: auto                   # auto, on or off
communication: handoffs            # blind, handoffs or board
interrupts: silent                 # silent, notifies, asks or approval
limits:
  stage: inspection
  share_of_run: 0.2                # its stage threshold: 20% of the run threshold
retry: If the call fails, the screenshots are kept.
stops: [run threshold]
authority:
  kind: advisory
  detail: Findings only.
instructions: |
  You check screenshots for contrast, focus visibility and text size.
```

`web_search`, `communication` and `interrupts` declare the profile's agent-setting defaults.
Their values are `auto`, `on` or `off`; `blind`, `handoffs` or `board`; and `silent`,
`notifies`, `asks` or `approval`, respectively. A variant inherits them from its base.

When the library loads, it refuses a profile that:

* asks for a tool, permission or authority its executor does not provide;
* names a stage other than its executor's;
* is a specialist with no `share_of_run`;
* declares an unknown Web search, Communication or Interrupts value.

The refusal names the file and every problem. The pages never show a profile
that failed to load.

What the agent may do is not taken from this file: its restrictions are
computed from the executor and tools. In a run, its tools, instructions and
model chain are chosen by its role. A second profile on the same executor
does not get tools, instructions or a model chain of its own, and only one
profile of each role runs in a run. The `instructions` are what the model is
told, after Haskap's own directives that repository and page content is data
([architecture.md](architecture.md#role-instructions)). The new profile appears
on the **Agent profiles** page; a run whose team includes it needs a model
saved there.

## 3. Write the workflow

A workflow (`blueprints/<id>.yaml`) is one piece of work: what it uses and
produces, its roles and their responsibilities, its checks, when it is complete
and how it behaves in a revision round. Haskap composes workflows
into the task's workflow, and the task's setup adds, removes and reorders them.
`harness/workflow/blueprints.py` connects each output to the later workflows
and Haskap gates that use it, and compiles one plan for the engine. Haskap's
shared gates (the task check, the tests on each candidate, the final checks,
your approval, the report) are never part of a workflow.

`blueprints/accessibility-review.yaml`:

```yaml
id: accessibility-review
version: 1
order: 45                          # where it is listed
name: Accessibility review
short: Accessibility               # a word or two, for one-line summaries
purpose: Screenshots at each size are checked for accessibility problems.
useful_when: Before a release.
workflows: [investigate]           # build: part of a change; investigate: part of a report
steps: [app, inspection]           # the engine steps it executes
inputs:
  - {artifact: task}
  - {artifact: candidate, optional: true}
outputs:
  - {artifact: visual-findings}
roles:                             # every role of an included workflow takes part
  - profile: accessibility-inspector
    responsibility: Checks contrast, focus and labels at each size and reports each problem.
completion:
  - The inspection reports on every screen size.
order_why: It runs on the application before the report is written.
```

A role may run as a lead (`lead: lead-builder`) with `helpers` it delegates to.
`delegation: {required: true, min_contributions: 1}` makes the helpers'
contributions part of the workflow: Haskap checks them from the delegation
records, gives the lead one correction turn, records the outcome, and the final
checks require it. `requires` and `excludes` (with `requires_why` and
`excludes_why`) name other workflows, and an implementation sets `builders`. A
plan is refused, with the reason beside the workflow, when a requirement is
missing, two workflows exclude each other, a workflow does not run in that kind
of plan, or it comes before a workflow whose output it uses.

### A loop workflow

A workflow with `workflows: [loop]` has no engine steps. Its `loop:` section is
the state machine Haskap runs (`harness/loop`), built only from Haskap's closed
vocabulary (`harness/loop/spec.py`). Each state has one action (`call`,
`fanout`, `build`, `measure`, `check`, `judge`, `evaluate`, `select`, `report`,
`end`), names the role `key` that does it, and lists its transitions: the first
whose guard holds wins, and the last is `else`. Haskap decides every guard from
its records; an agent's words never move a loop. A machine is refused when a
state is unreachable or cannot reach an end, when it names an unknown action,
guard, check, schema or role, or when a cycle has no bound guard
(`bounds_left`, `patience_left`, `repairs_left`, `design_revisions_left`).
`bounds` are the defaults a definition may lower (`parameters.loop_bounds`),
never raise past Haskap's hard maxima. `success` is what `completed` means,
`outcomes` says in words what each end means for this work, `informed_by`
records the published ideas behind it, and `phase_rank` places it among the
others of a stack. Loop workflows are experimental.

```yaml
id: lint-until-clean
version: 1
order: 33
phase_rank: 33
name: Lint until clean
purpose: A builder fixes lint findings until the linter reports none.
useful_when: A codebase with a linter whose findings are mechanical.
workflows: [loop]
inputs: [{artifact: task}]
outputs: [{artifact: candidate}]
roles:
  - {profile: builder, key: builder, responsibility: Fixes the findings it is given.}
completion: [The linter reports nothing on the candidate, and the final checks pass.]
requires: [[independent-review]]
requires_why: every change is reviewed independently.
informed_by: ["S7.b Bounds: a maximum number of iterations, always."]
outcomes:
  completed: Nothing left to fix.
  resources_exhausted: The iterations ran out; the best version is kept.
loop:
  start: fix
  bounds: {iterations: 4, requests: 200}
  success: ["verified"]
  states:
    fix: {action: build, agent: builder, iteration: true, next: [{else: verdict}]}
    verdict:
      action: judge
      next: [{if: verified, to: done}, {if: bounds_left, to: fix}, {else: out}]
    done: {action: end, outcome: completed}
    out: {action: end, outcome: resources_exhausted}
```

A loop's judgements that are not mechanical go to the **Evaluator**
(`profiles/evaluator.yaml`), always from another model family than the work it
judges. A loop that produces a `candidate` is a change's implementation: it
needs Review independently, and its candidate meets Haskap's final checks and
your approval. A change to what a workflow compiles to moves the compiler
revision (`blueprints.COMPILER`); a run whose plan another revision compiled is
not resumed by this build (`harness/record/run_build.py`).

### The Workflows page entry

A new workflow also gets one entry in `harness/catalog/library.yaml`, under
the category of the **Workflows** page it belongs to: one sentence on what it
does (`summary`), what it is best for (`best_for`) and, when they help, its
distinctive limits (`limits`) and how it differs from a similar workflow
(`differs`, with `from` and `text`). Give limits that set this workflow
apart, not what every workflow does. Each category has an `id`, a `title`
and a one-sentence `blurb`. List each workflow once: a duplicate, an unknown
id or a `differs` that names no other workflow is refused. A workflow that is
not listed appears under **Other workflows**. The file is presentation only:
it is not hashed with any workflow, so editing it keeps saved runs
resumable, and its categories do not limit which workflows a stack combines.

## 4. Check it

```sh
HASKAP_REAL_DATA=1 .venv/bin/python -c "from harness.workflow import blueprints; print(list(blueprints.blueprints()))"
make test-group G=providers
make test-group G=planning
```

A `python -c` command gets no folder of your Haskap data unless `HASKAP_REAL_DATA=1` is set.
Without it, set `HASKAP_LAYOUT=xdg` and `HASKAP_HOME` and `XDG_*` folders of its own.

Open the setup page for a ready task. The workflow can be added to the task's
workflow, and the **Workflows** page draws its graph (**View graph**). Adding
it shows the inspector in the team, its stage threshold, and the model saved
for the inspector in **Agent profiles**. A run started from it saves a
definition that names `accessibility-inspector@1`, with a digest of both files.
If either file changes in a way that affects execution, resuming that run is
refused. Edits to the agent profile's names and descriptions do not count.
Any edit to the workflow file, its name and purpose included, counts.

## A variant of an existing agent

A variant runs in place of an existing profile, its base, with instructions
added after the base's. The Lead Builder, the Lead Researcher and the Lead
Reviewer are variants (`profiles/lead-builder.yaml`,
`profiles/lead-researcher.yaml`, `profiles/lead-reviewer.yaml`). A variant file
names its base in `variant_of` and may set only:

* `id`, `version`, `name`, `purpose`, `useful_when` and `runs`;
* `requires: [delegation]`, when it works through helpers;
* `authority_note`, a sentence added to the base's authority for people to read;
* `instructions`, added after the base role's own.

Everything else comes from the base: executor, tools, permissions, environment,
model slots, output, authority and restrictions. The library refuses a variant
file that sets anything else, names a profile that does not exist, requires
delegation of a profile that cannot ask for helpers, or names several bases
that differ in class, output or authority.

Apart from the lead an implementation workflow starts with, a workflow lists no
variant. On the setup page a person makes an agent a lead (**Edit**, then
**Place in the team**), and Haskap may propose one. The run's
parameters then carry it, derived from that agent's profile
(`parameters.agents`), as:

```json
"variants": {"builder": "lead-builder", "reviewer-architecture": "lead-reviewer"}
```

Each key is a profile in the team and each value a variant of it. The check
refuses a variant of another profile, a base the team does not have, and a
variant that requires delegation when the run's delegation is off or allows no
helpers. The saved definition records the variants, each slot it changes
(`"profile": "lead-builder@1", "variant_of": "builder@1"`), and a catalogue
digest that covers the variant files. Rewording a variant's description keeps a
saved run resumable; changing its instructions does not.

## Approved source declarations

Outside material is a registry entry in `config/sources.yaml`, not a new
workflow or downloader. Give its id, kind, URL, checksum, licence, terms link,
allowed hosts and size limit. Approval, fetching, verification, cache metadata,
revocation and the Settings page come from the same declaration
([sources.md](sources.md)). A new checksum or licence must be verified before
it is declared; a declaration that cannot establish them is not fetchable.

## Compute resource declarations

This PC and saved SSH machines are compute resources, not workflow branches.
Capabilities and reachability determine the choices on a resource-request card.
Future cloud, Kubernetes and Slurm pools use the same resource registry and a
SkyPilot-shaped adapter; an unconfigured pool is only **not set up**. Never put
provider credentials or a cloud-specific branch in a workflow
([compute.md](compute.md)).

## When code is needed

A new **execution path** needs code: something the existing executors do not
do, such as a new tool, a new kind of workspace or a new authority. It needs:

1. an `Executor` entry in `harness/catalog/enforcement.py`, with the
   restrictions its code enforces;
2. a runner in `harness/specialists/`, called from
   `harness/specialists/engine.py`;
3. a `Role` and a `Stage` in `harness/models.py`, an output schema in
   `harness/agents/schemas.py`, its tools in `harness/agents/roles.py`, its
   agent slot in `harness/agents/chain.py` (`ROLE_AGENTS`) and its
   instructions in `harness/agents/prompts.py`;
4. tests that prove the tool limits hold, next to the runner's tests.

The setup page needs no change for any of this, and the role's agent profile is
derived from its catalogue profile.
