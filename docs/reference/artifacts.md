# Run records

Every run of a plan writes its records into `host-runs/<run_id>/` in the data
folder (`haskap-data/` in a source checkout, `~/.config/Haskap/backend-data/` in
the desktop app, or `$HASKAP_HOME`). The run's **Activity** panel is read from
these files. This page says what each file is.

The shapes are code: audit events are the classes in `harness/record/events.py`,
proxy rows are `CallRecord` in `harness/runtime/proxy.py`, and the host run's
files are named in `harness/host/graph.py`. Where this page and the code
disagree, the code is right.

## Run records

| File | One row is | Answers |
|---|---|---|
| `audit.jsonl` | one typed event: `run_start`, then each step's `adapter_*` events (started, grant revoked, finished), Haskap's checks and the decisions | what happened, and why |
| `proxy.jsonl` | one model request through the run's proxy, on the step's grant | which model each step used, what it cost, provider errors |
| `searches.jsonl` | one search or page read through Haskap's search service (page text in `pages/<sha256>.txt`) | what each entry searched and read ([research.md](../guides/research.md)) |
| `risk-checks.jsonl` | one command checked by the risky-command check | which commands were allowed or refused |
| `execve-audit.jsonl` | one program started inside an entry's sandbox | what each entry ran |
| `hosts.jsonl` | one connection through the way out of an entry that reaches hosts of its own | which hosts an entry reached, and what was refused |
| `browser.jsonl` | one page a browser step visited, with its URL, time and status | where a browser step went |
| `host/workflow.json` | one object | the workflow the run started with |
| `host/run.json` | one object | the run's settings: goal, model, spending limit, machine, repository and base commit, test command, protected paths, reviewers |
| `host/checkpoint.json` | one object, rewritten after every step | where a paused, stopped or crashed run resumes |
| `host/status.json` | one object | the run's state |
| `host/live.json` | one object (`pid`, `since`), only while a process drives the run | whether the run's process is alive |
| `host/loop/journal.jsonl` | one finished step | lets a resume take up a finished step instead of running it again |
| `host/nodes/<step>/` | one folder per step: `inputs/`, `outputs/`, `workspace/`, `scratch/` | what each step was given and what it made |

`run_start` carries `schema_version` and the run's in-run behaviours
(`features`). A record of another schema was made by an unsupported development
version; Haskap shows that it is unsupported, keeps the files, and never
resumes, approves or publishes it.

## Evidence

Haskap's checks of each step's result (tests in the sandbox, fail-to-pass,
protected paths, secrets, dependencies, a review by another model family, the
quote check for a report, re-measuring a measured result) are recorded as
events in `audit.jsonl`, with what each check found. An approved code change is
put into the owner's repository as a branch only when Haskap's checks of
exactly that change passed ([workflows.md](../guides/workflows.md#review-and-approval)).

To read the events of a run, in the run's folder (needs `jq`):

```bash
jq -r .event audit.jsonl | sort | uniq -c
```

## Library and storage

The main **Library** page lists the files each step of a run ended with (the
latest of each of its outputs, linked to the run), uploads and known-source
caches. Items with the same SHA-256 appear once with every run, conversation or
source use. Search covers names, runs,
conversations and projects. **Recent** and **Biggest** are the only sorts, and
grid and list views use the same records.

Deleting selected items permanently removes their bytes. A file used by an
active run cannot be deleted. Old records and citations stay, and Preview says
**File deleted** where the content used to be. The storage bar counts Library
items only; journals, toolchains and per-run environments are separate **Other
Haskap data**.

The optional storage limit is in Settings, System, in GB, and defaults to no
limit. Haskap checks it before keeping an output, each download, each upload
and each hand-off. A step that would pass it pauses so the owner can raise the
limit or free space, or ends with **Storage limit reached** and can resume
later. Checks happen at boundaries, so a single large command write can briefly
overshoot the limit.
