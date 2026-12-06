# Security model

**English** · [简体中文](../i18n/zh-CN/security.md) · [Español](../i18n/es/security.md) · [हिन्दी](../i18n/hi/security.md) · [Português (Brasil)](../i18n/pt-BR/security.md) · [Français](../i18n/fr/security.md) · [日本語](../i18n/ja/security.md) · [한국어](../i18n/ko/security.md) · [Deutsch](../i18n/de/security.md)

This page says what Haskap enforces, how, and what it does not protect
against. The code is the authority: where this page and the code disagree, the
code is right. What was verified, and how far, is in
[capabilities.md](capabilities.md).

## What is enforced

**Your repository changes only by steps you approve.** A run copies the
repository (a clone of your GitHub repository, or a local checkout) into a
working copy and works there. Your local branches, remotes and files are not
changed. After review, each Git step on GitHub is a separate approval: push
the final commit to a branch, open a pull request (draft or ready), mark it
ready, merge it, or commit directly to the default branch (advanced). Haskap
does each step as approved, or refuses it. It never force-pushes, it updates
an existing branch only by a fast-forward, and it merges only when you
approve the merge. In an empty repository, the first push also creates the
default branch at an empty base commit. See
[Publishing](../guides/workflows.md#publishing).

When the data folder is inside the Haskap checkout (`<checkout>/haskap-data`),
Haskap writes a `pytest.ini` at the top of the folders of working copies,
worktrees, snapshots and projects there, and shows it inside the sandbox too.
pytest stops looking for settings at that file, so the tests of your project
never load Haskap's own `conftest.py` or its pytest settings.

**Installation is pinned.** `./setup.sh` checks the uv it downloads against a
pinned sha256, installs the Python packages from `requirements.lock` with every
package checked against its hash, and installs each runtime (Node, Codex,
Kimi Code CLI, Claude Code, GitHub Copilot CLI, pnpm) and each catalog entry
only after it checks the digests in
`config/toolchains.yaml`. Google Chrome comes from Google's apt repository,
whose signing key is pinned by fingerprint. Setup uses sudo only for apt.

**Agents work in a sandbox.** Every command that runs agents runs inside
bubblewrap. An agent's terminal, its file editor and archive reader, the
target's tests, Haskap's checks, documentation examples and git in a working
copy also run under Landlock and a seccomp filter. The browser checks and the
provider runtimes (Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI) each run in a bubblewrap
sandbox of their own, without Landlock or seccomp. The web tools
(`web_search`, `fetch_url`), the records reader, `delegate`, `think`, `finish`
and the task list run in Haskap's own process. Where the confinement cannot be
made, nothing starts. See [Sandbox](#sandbox).

**Catalog entries run under the same controls.** Each catalog entry is a
pinned, unmodified open-source project, started by the run's supervisor in a
jail of its own (`harness/entries/broker.py`). The broker, not the run, decides
what the jail may read and write: the entry's installation, its adapter folder
and the run's own writable places. The entry's model requests go through
Haskap's model proxy on a grant that expires unless kept alive and is revoked
when the entry ends, so the spending and request limits apply. Its commands go
through the same risky-command check as every agent's
(`harness/entries/risk_service.py`), which fails closed. An entry that must
reach hosts of its own gets exactly the hosts its manifest names, through one
allow-list way out (`harness/entries/way_out.py`); everything else is refused
and recorded. A login, payment or purchase that an entry's browser is about to
make stops the entry until you answer it, whatever the approval mode
(`harness/entries/browser_approval.py`). The request's body is read as its
Content-Type says, and a body that cannot be read counts as a login. An approval
covers the same kind of action to the same origin for 30 seconds. See
[entries.md](../guides/entries.md).

**Network access is a named permission.** Each process Haskap starts on code it
does not trust gets one network permission, decided by what the process is.
See [Network permissions](#network-permissions).

**Credentials never reach an agent.** Provider keys stay in the egress proxy,
subscription credentials stay with their runtime outside the sandbox, and the
GitHub token stays with the publisher. See [Credentials](#credentials).

**Build review is blind and independent by default.** Each reviewer works in a
snapshot with no git history, branch names or author, under an opaque candidate
id, and does not see the other reviewer's verdict. Its terminal and file editor
cannot read another reviewer's snapshot, a builder's working copy, another
call's scratch folder or the run's records: inside the run's sandbox Landlock
lets an agent's tools read only their own place, Haskap's program files and the
system's ([What the kernel enforces](#what-the-kernel-enforces)). A builder can
still read what other candidates of the run committed through the working
copy's shared git history. A workflow can set a review or judging step to a
non-Blind Communication value, but Haskap warns that the review is no longer
independent and records the warning. Model-family separation still applies: a
candidate is never reviewed by the family of its builder, or of any helper whose
work the builder took, at any depth. For a revision candidate, which holds code
that earlier builders wrote, a family that wrote no part of it is preferred;
when no such family is available, the reviewer is still never from the family
of the current builder. A reviewer's own helpers are evidence for its one
verdict and never count as more independent reviews.

**Every block counts.** A reviewer's block prevents approval of that candidate
for the round, whatever its evidence. Haskap runs the block's evidence again in
a clean snapshot and records the outcome (`reproduced`, `witness_passed` or
`inconclusive`), but the outcome does not change the decision.

**The final checks make no model calls.** Everything under `harness/decide/` is
plain code that imports no model SDK or HTTP client. The checks include the
test suite on the frozen candidate, the check that the candidate's new test
fails with the fix reverted, a secret scan, denylisted paths, size limits,
reviewer coverage and consensus. Every decision path fails closed: a timeout,
an error or output that cannot be parsed is a refusal.

**Settings and models are bound to the run.** Each run saves the workflow
definition it executes, with a digest of every setting it runs with. A run, or
a resume of one, refuses to start if a setting changed since the definition was
resolved. A run freezes, at Start, the model and connection of every agent with
its backups. A call changes model only along that list and only when its model
is unavailable or at a limit ([agents.md](../guides/agents.md#backups)).

**A run reaches its own records and nothing else.** See
[Record scope](#record-scope).

**Run records are checked before approval.** Post-run validation proves from the
run's own records that it ran as configured. See
[Integrity checks](#integrity-checks).

**Tool output is shown on request, redacted.** The run page's live view shows a
one-line summary of each tool call, never its output. A person who opens a
call in **Activity** fetches its output (`/api/run/<id>/tool-output`), redacted
by `harness/record/redaction.py` and cut at 12,000 characters, with the cut
stated. The troubleshooting report uses the same redaction
([troubleshooting.md](../install/troubleshooting.md)).

**Attached documents are data.** A PDF or text file attached to a conversation
is read by a worker under the same Landlock confinement as an agent's shell,
with no network, a time limit and an address-space limit. Haskap
receives its text labelled as reference material that cannot change its
instructions or permissions.

**The Documents tools read and query; they do not change files.** Each call of
Read documents, Query data or Make charts is a new process with the CAD tools'
confinement: no network, the agent's read scope, writes only in its own scratch
folder, and limits on CPU time, memory, time, output and file size. A file must
be in the agent's own copy. A SQLite database is opened read-only, and an
authorizer refuses every statement that writes, attaches a database or loads an
extension. Haskap writes a chart into the working copy only for an agent that
may change files there, and the path guard judges that path as a write.

**Custom agents and workflows get no more than built-in ones.** A custom agent
runs in the same sandbox as every agent, with the same path guard, protected
files, network permission, credentials handling and request accounting. It
gets only the tools it has, and in a step only those that the step's role
allows; its **Downloads** setting makes its commands Offline, limited to the
package registries or Open, with or without **Web access**. Its instructions are text after Haskap's own instructions: no
text sets a tool, a path, a network permission or a spending authorization. A
custom workflow is a list of steps: it cannot remove independent review, the
final checks or your approval, and it carries no authorization. An imported
file or a drafted workflow is checked by the same validator and never brings a
model chain, Web search, project context, paid API use or Git authorization.
See [Custom agents](../guides/agents.md#custom-agents) and
[Custom workflows](../guides/workflows.md#custom-workflows).

**Every request needs the owner's session.** Every route except the sign-in
steps needs the owner's session, on the execution computer, through an SSH
tunnel and through the HTTPS gateway alike. A session needs the owner's
password and a code emailed to the owner's address. See
[access.md](../install/access.md#signing-in).

## Sandbox

### The run sandbox

Every internal command that runs agents or repository code (a run, a
conversation turn, `sandbox-check` and the target checks; `SANDBOXED_COMMANDS`
in `harness/cli.py`) re-executes itself inside bubblewrap before it does
anything (`harness/runtime/sandbox.py`):

* **An empty, read-only root** that shows only the system places a run needs
  (`harness/runtime/host_view.py`): `/usr` and the links beside it, the `/etc`
  entries its tools read (each listed with its reason), the DNS resolver where
  there is a network, and Google Chrome's folder for the browser checks.
  `/etc/passwd` and `/etc/group` name only root, you and nobody. Nothing under
  `/opt`, `/srv`, `/mnt`, `/media`, `/var` or another person's home directory
  is shown.
* **Folders that hold credentials are denied whole.** Wherever the view would
  show one, `/root`, `/home`, `/run` (daemon sockets, `/run/user/<uid>` with
  D-Bus, keyrings and the SSH agent, mounted secrets), `/etc/ssl/private`, the
  private-key folders under `/etc/pki`, `/etc/ssh` and the container, cluster
  and credential folders under `/etc` and `/var/lib` are an empty read-only
  folder. What the run needs below one is bound back over it. A secret is
  hidden because of the folder it is in, not because its name is listed.
* **Your home directory is an empty tmpfs**, wherever `$HOME` points: both
  `$HOME` and the home directory the user database names are hidden.
* **Haskap's data folder is replaced by an empty one**, wherever it is, and only
  what the run needs is put back: its own run records, its working copy and
  worktrees, its own saved records ([Record scope](#record-scope)), its Python
  environment and the pinned toolchains. Other runs' records, settings,
  provider keys and sign-ins are not visible. A credential file that would
  still be visible is replaced by an empty file, and the sandbox refuses to
  start if one is readable.
* **The target repository is shown read-only**, with its top-level dotenv
  files and its secret-like files that git does not track (names that match
  `gate.secret_paths`, such as `certs/dev.key` or `config/.env.local`) shown as
  empty files. The working copy is made from tracked files only, so no check
  needs them. A tracked secret-like file is in the working copy, where only
  the path guard refuses to read it.
* **A private `/tmp` and a new PID namespace**, so no host process (the UI
  server, the publisher) is visible in `/proc`.
* **An allow-listed environment.** The run's process does not receive
  variables whose names mark or lead to a secret (`*_TOKEN`, `*_SECRET`,
  `*_PASSWORD`, `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` and others),
  `GITHUB_TOKEN`, `SSH_AUTH_SOCK` or `DBUS_SESSION_BUS_ADDRESS`. Agent tools
  and checks receive only the variables in `PASSED_ENV`
  (`harness/runtime/confine.py`). An agent cannot read another process's
  environment through `/proc`.

Inside, `sandbox.verify` checks all of this from the sandboxed process's own
side, and the command refuses to start if anything is still reachable.
`make sandbox-check` prints what is and is not reachable, and this machine's
platform beside the verified one.

**PATH.** The sandbox keeps only the PATH entries it shows. A relative entry, a
hidden folder or a snap's folder is dropped, and the run's first record lists
each with the reason (`run_start.path_dropped`). Snaps cannot run in a
sandbox: a basic tool (`sh`, `bash`, `git`, `env`) that is a snap is refused,
and any other snap's command is not found inside a run.

**Hosts the allow-list cannot hold.** On a computer whose basic tools are
installed outside `/usr` (Nix, Guix), runs are refused until
`HASKAP_SANDBOX_WHOLE_ROOT` is set to a reason. The sandbox then shows the whole
root read-only, with the credential folders still hidden, and the run's first
record says so (`run_start.host_view`). Haskap never chooses this by itself.

**Package indexes.** `/etc/pip.conf`, `/etc/uv` and your own pip and uv
settings are not shown in a run, because they can hold an index password. To
install from a mirror, set `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`
(space-separated) or `HASKAP_PYTHON_TRUSTED_HOST` in Haskap's environment.
Haskap gives them to uv and pip in every run. A URL that carries a user name or
password is not used (`harness/runtime/python_index.py`).

### Confinement of agent tools

Everything an agent controls starts through `harness/runtime/confine_check.py`
first: an agent's terminal, its file editor and archive reader, the target's
tests and Haskap's checks, documentation examples, git in a working copy, the
browser checks' sandbox and the provider runtimes' sandboxes. Delegated helpers
and helper searches use the same paths. Landlock and the seccomp filter below
apply to the terminal, the file editor, the archive reader, tests and checks,
documentation examples and git. The browser and runtime sandboxes are
bubblewrap only.

* **Landlock ABI 6 or later** limits writes to the process's own working copy
  or review snapshot and a scratch directory, and scopes signals and abstract
  Unix sockets to the same confinement. In a run's sandbox it also limits what
  an agent's terminal, file editor and documentation examples read: not the
  run's other working copies, snapshots and scratch folders, its records, its
  tasks folder or the run's private `/tmp`; only their own place, the git
  folder of their own worktree, the checkout, the interpreter, the toolchains
  and the system's files. The place of a role that only reads the repository
  (research, the planner, an Evaluator with no candidate) is the run's working
  copy. It cannot read the builders' worktrees in it (every candidate's
  working folder, uncommitted files included, of this run and of paused runs).
  It can list the names in them, because Landlock gives the right to list a
  folder to everything beneath it. It can read the commits in the copy's git
  history. A reviewer reads only the snapshot of the candidate it was given.
* **A seccomp filter with user notification** sends every `connect`, `bind`
  and `listen` to a supervisor outside the process
  ([What the kernel enforces](#what-the-kernel-enforces)).
* **Fail closed.** Where bubblewrap is missing or fails, Landlock is below ABI 6,
  there is no seccomp filter for the machine or no seccomp user notification,
  or the host view cannot be narrowed and no fallback is declared, the start is
  refused with the reason (`ConfinementRefused`) and nothing runs.
* **Checked after the start.** The confined process checks that `no_new_privs`
  is set and that its Landlock domain refuses it a signal to its starter, and
  refuses to run its command otherwise. An agent's terminal is checked from
  outside once its shell is up. The SDK's tmux terminal (whose pane is an
  unconfined `/bin/bash`) is replaced by Haskap's confined terminal
  (`harness/agents/confined_terminal.py`), which remakes every session as the
  confined shell.
* **A probe at every run start.** Each run starts a probe through each
  confinement (a check, and a terminal with no network, registry-only and
  open) and records the result as `run_start.confinement`. A run whose probe
  fails is refused, and the refusal is recorded.

A run whose records show a Landlock ABI below 6 (`run_start.tool_confinement`)
is not offered for approval: its agents could have written its log.

### Where Haskap starts processes

"Agent content" is anything an agent or the repository decides: its files, its
git configuration, a model's commands, a downloaded package.

| What starts | Agent content | Boundary |
|---|---|---|
| A run, a resume, a conversation turn, a commit message draft | starts agents | bubblewrap run sandbox (`--unshare-pid --unshare-ipc --die-with-parent --new-session`), then the run's probe |
| `sandbox-check` and the target checks | the target's code | the same run sandbox; they make no model call and get no provider key |
| An agent's terminal, at start and after every reset | yes | `confine.py` (Landlock, seccomp) under its connection supervisor; checked after start |
| The file editor and the archive reader | the files they read | `confine.py` with no network |
| The target's tests, Haskap's checks and re-runs, the run's Python installs, attachment readers (`harness/runtime/untrusted.py`) | yes | `confine.py` with the network of its kind |
| Documentation examples and documented `--help` | yes | `confine.py` with no network |
| git in a working copy or worktree | its config and attributes | `host_git.run_confined` (Landlock, no network), reads included. `host_git.run` (command settings off, no global configuration) is used only in repositories that Haskap made: managed clones, clean copies and the commit store |
| Browser checks: the application, its preparation, Chrome | yes | bubblewrap with no network but its own loopback (`--unshare-net`) |
| Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI | model output | each in its own bubblewrap sandbox (`--unshare-pid --unshare-ipc --die-with-parent --new-session`, home hidden), without Landlock or seccomp, on the computer's network (GLM: only `api.z.ai`) |
| A catalog entry | yes | its own jail, started by the run's entry broker outside the run's sandbox, with the risky-command check and the model proxy ([Catalog entries run under the same controls](#what-is-enforced)) |
| A Git step (push, pull request, merge) | no | your account; it holds the GitHub token |
| The OpenHands SDK inside a run | the workspace | its plugin and discovery mechanisms are switched off; its tmux terminal is replaced by the confined one |
| Setup: uv, the pinned runtimes, Chrome through `sudo apt-get` | no (pinned digests) | your shell, when you run `./setup.sh` |
| The UI server, the demo | no | your account |

### Record scope

Before a sandbox starts, its supervisor decides which saved records the command
is for (`harness/runtime/record_scope.py`). The sandbox shows a view of the
tickets folder that holds only those:

| Command | Tickets folder inside | Runs folder inside | Shared work places inside |
|---|---|---|---|
| a conversation turn | its own transcript, streamed replies and attachments; its task, if it has one | its own spec run | its target repository (or new project), read-only |
| a run | the task it was started from, the conversation that wrote it and its attachments, read-only | its own run | its target repository, read-only; its working copy, worktrees and snapshot folder, writable |
| a resume | the task its origin recorded, with that conversation and its attachments, read-only | its own run; the runs it continues, read-only | as a run, in the working copy its origin used |
| `sandbox-check` and the target checks | nothing | nothing | the target repository, read-only |

Every other run's working copies, worktrees, review snapshots, new projects and
managed clones are hidden.

**What the records reader shows to each agent.** Inside its own run, an agent
reads records only through the read-only `run_records` tool
(`harness/context/records_tool.py`), from an allow-list. Each scope belongs to
the caller's role:

* An agent that writes the change (anyone but a reviewer, the Evaluator and
  their helpers) never reads the reviewers' or the Evaluator's own records:
  their searches, answers, review verdicts and helpers' records show as a
  hidden line. A loop's producer still reads the Evaluator's scores and
  evidence in the loop's state, which are the loop's feedback.
* A security or architecture reviewer reads its own records and its helpers', never
  the other review's or the Evaluator's.
* The Evaluator reads all of them, except in a confirming evaluation (Refine
  against a rubric's confirmation), which gets no `run_records` and a brief without
  earlier scores.

These rules decide what the tool returns. Like the review blinding, they are
not a read boundary (Landlock limits writes, not reads). Inside, a lookup by id (a conversation, an
attachment) is also checked against the command's list: a known or guessed id
is refused and recorded in the run's `record_refusals.jsonl`. What a turn writes
that needs the whole folder (a new task's serial number, the checked transcript)
is done by the supervisor outside the sandbox. The UI's history, outside every
sandbox and behind the owner's session, still lists every conversation.

**Project context.** A conversation turn cannot open the project index or
another conversation. Its supervisor answers the turn's requests for
[project context](../guides/workflows.md#project-context) outside the sandbox, only for
the turn's own conversation, and checks at that time that the conversation
and each source are in the same project, not in Trash, not deleted and still
shared. A turn cannot name another conversation or project. The items are
quoted text with secrets removed. They give no permission: tools, providers,
spending, web search, approvals and Git authorization are decided by code that
does not read them.

### Protected files

Files and folders the task lists under *Protected files* are mounted read-only
in every workspace where they appear (builders' and helpers' worktrees, the
test engineer's, reviewers' snapshots, the trees the candidate's checks run in)
before an agent's shell, its file editor or a check starts there. The folders
above a protected path are made mount points, so they cannot be renamed. No
process can change, truncate, replace, rename or delete a protected file: the
write fails with "Read-only file system" or "Device or resource busy". The
mounts are made by the sandbox's supervisor from outside; no process inside
has the rights to make or undo them (`harness/runtime/protected_fs.py`,
`protect_mounts.py`). Where they cannot be made, the agent is not started.
The sandbox can show one host folder at two paths (a data folder reached
through a symbolic link that the sandbox does not show is bound as written and
as resolved). The supervisor then mounts the file read-only at each path: it
finds them by device and inode number, not by name. In a loop workflow the
evaluator's files and tests and the rubric are protected inputs too.

The path guard's refusals and the final check `protected_files` (which refuses
a candidate whose diff touches a protected path) stay as backstops. The run's
**Activity** shows each attempt in plain words.

Limits: the supervisor must be allowed to join the sandbox's namespaces (a host
policy that denies it stops the agents of a task with protected files); a
rename across one of these mount points fails with EXDEV, so `mv` and `git mv`
into a protected file's folder copy or fail; a protected path that is a
symbolic link protects its target, but the link can be replaced (the final
check catches it); and the browser checks' throwaway copy of the application is
not covered. Lockfiles, CI files and the other denylisted paths are not
read-only in a workspace: the path guard refuses a tool call that names one,
and the final check `denylist_paths` refuses a candidate that changes one. A
change that git records without a change on disk (for example
`git update-index` with `--skip-worktree`) is refused by the final check
`protected_files`. The masks for untracked secret-like files in the target
repository cover only names in `gate.secret_paths`; they do not cover a
symbolic link, a file in a nested git repository that is not tracked, or
Haskap's own checkout when it is the target.

### Path guard

The path guard (`harness/runtime/pathguard.py`) is a hook on every tool call.
For a reviewer, a read-only role and a helper with reader or reviewer
permissions, it refuses calls that name a path outside the agent's own
workspace. It does not hold a builder or a builder's helper to its worktree:
Landlock limits where they can write, not what they can name or read. For
every agent, it refuses calls that name a path on the denylist (CI
configuration, deployment manifests, secrets, lockfiles, Haskap's own decision
code), and calls that read a file that holds credentials
(`gate.secret_paths` in `config/pipeline.yaml`: `.env*`, keys, certificates,
`*.tfvars`, `secrets/` folders and the like). An agent may read CI workflows,
Dockerfiles and deployment definitions. Every decision is a row in the run's
`hooks.jsonl`. The SDK's hook executor fails open, so the gate checks the
denylist again against the final diff.

### The run's Python environment

Each run has its own Python environment, made with the pinned uv in
`haskap-data/run-envs/<run>/` (a resume continues in its first run's). Only that
run's sandbox mounts it (`harness/runtime/run_python.py`). Agents with a
terminal have it first on their PATH and can install into it (`uv pip install`,
or `pip`, which is uv's pip there). Haskap installs what a tree declares into it
before the first agent and before each candidate's checks, confined like any
other run of the target's code. Each candidate has its own environment
(`run-envs/<run>/candidates/<candidate>/venv`), so candidates built at the same
time cannot change each other's packages. The checks see their environment
read-only, and every check records the environment it ran on. A Python lockfile
in the tree is installed at its exact versions; at a hand-off Haskap rebuilds the
handed candidate's environment from its tree and blocks on a dependency that is
used but not declared, or declared but not installed. Delete `run-envs/<run>`
to reclaim the space once the run is finished.

### Browser checks

The application under test and a headless Chrome run together in a bubblewrap
sandbox with no network but its own loopback (`--unshare-net`), started by the
run's supervisor from outside the run's sandbox. The browser starts from an
empty profile, and a request filter records anything the page tried to load
from elsewhere. The launch commands run only in that sandbox, on a copy of the
candidate, on ports Haskap picks. When the session ends, every service's process
group is ended, then each other process shown to be the session's (started from
it, or carrying its token). Each signal goes through a pidfd opened before the
process is checked (a service's when it starts), so a process that took a
reused pid is never signalled.
Anything else left in the sandbox's PID namespace ends with the namespace.

A Node preparation that installs what its lockfile pins reaches npm packages
only while that step runs, through a relay outside the sandbox
(`harness/specialists/deps.py`). The relay answers package and tarball requests
from the execution computer's cache, fetches what is missing from one upstream
registry, and forwards no header the client sent. npm runs with empty user and
global configuration and install scripts off, and checks each tarball against
the lockfile's integrity hash. pnpm is the pinned version, run with
`--ignore-scripts --ignore-pnpmfile`; it installs lockfile version 9.0, and an
older lockfile or a workspace layout that would install other than declared is
refused in words before anything runs.

### Process lifetime

Everything in a run's sandbox ends with the run: the sandbox's PID namespace
dies with its supervisor. A check's process group, and any process that
carries its token, is killed when the check ends. A check and confined git also
end, with everything they started, once the process that started them is gone
(`confine.py --parent`). An agent terminal's background jobs end when its shell
ends. A provider runtime's sandbox dies with the process that started it.

**Stop** sends a run SIGTERM, so it can write its record, and kills whatever
still runs five minutes later. A run outlives the UI that started it. The UI
records each run's process identity (pid, the kernel's start time for that pid,
the boot id and a token only that process holds) and holds a lock on it
(`harness/runtime/run_control.py`); a later UI takes over control of a run whose
UI has gone (`control_reattached`), and a run whose process is gone without its
`run_end` is recorded as `run_orphaned` and offered **Resume**. A run, resume
or continuation that the UI starts runs under a keeper process
(`harness/runtime/run_keeper.py`). The keeper leads the run's own session and
is its child subreaper, so every process of the run stays its descendant. When
the run ends, the keeper ends what the run left. While the run lives, the
keeper writes a list of the run's processes (pid and start time) when the list
changes, checked every half second. If the keeper itself is killed, a later UI
uses that list and the recorded session to end what is left. A process that
started less than half a second before that, or any process when the list is
missing or damaged, is not signalled. A process that no record proves to be the
run's is not signalled. A conversation turn and a Git step
have a control record but no keeper. A commit message draft has neither; it
ends with the UI that started it. Haskap signals a run's
process only after it checks the process's identity through a pidfd. On a
kernel without pidfd group signals, it signals the group by number only while
the checked process still runs.
The UI reaps the children it starts as soon as they exit
(`harness/runtime/child_reaper.py`).

## Network permissions

### Network by process

Every process Haskap starts on code it does not trust gets one permission from
a fixed set, decided by what the process is (`harness/runtime/untrusted.py`,
`NETWORK` and `permissions()`). Where it runs gives it nothing more.

* **none**: no internet socket at all (no TCP, UDP or raw), and Unix sockets
  only in its own places.
* **registries**: the package registries, by name, through Haskap's
  allow-listing proxy (`terminal_net.AllowListProxy`): PyPI and
  `files.pythonhosted.org`, the npm registry, and the indexes that
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` and
  `UV_DEFAULT_INDEX` name. A configured index on loopback is reached directly,
  and on loopback the process reaches what it listens on itself. No UDP and no
  DNS of its own: the proxy resolves the registries' names.
* **browser-app**: a network namespace of its own: the application and Chrome on
  their own loopback, and for a Node preparation the npm relay on a Unix
  socket.
* **app**: only the given addresses of an application Haskap started on this
  computer (`terminal_net.TARGETS`, `confine_net` app allow-list); every other
  address is refused, and with no address given it reaches nothing. The Attacker
  agent of the Test security workflow is given this mode, inside a sealed
  network namespace (see "The sealed target" below) that makes it the whole of
  the terminal's reach. Because a process in the run sandbox cannot join a
  namespace, that terminal's shell runs on the supervisor side (the run's
  broker), sandboxed and joined to the sealed namespace.
* **open**: the run sandbox's network, with the limits below. Only the
  terminal of an agent whose effective **Downloads** setting is **Open** gets it.
* **loopback**: only the loopback ports its own process tree listens on (it may
  listen on loopback, and its helper processes may talk to each other there);
  no internet address, no LAN address, no other service of this computer. Only
  the model server of a local model Haskap runs gets it
  (`harness/local_llm/server.py`), which also writes only its scratch folder,
  reads nothing of Haskap's but its runtime's and model's folders, and runs in a
  systemd scope held to the model's memory. Haskap's model proxy is its only
  client: every request still goes through the proxy's limits and records.

| What runs | Permission |
|---|---|
| The target's test suite, a reviewer's witness, and Haskap's re-runs of either (efficacy, evidence, measurement, completeness, test report) | registries |
| Haskap's installs of what a tree declares | registries |
| Making the run's Python environment, a runner's `--version`, reading an attachment | none |
| Documentation examples and documented `--help` | none |
| git in a working copy (and any filter it names), the file editor, the archive reader | none |
| Browser checks | browser-app |
| An agent's terminal | none (Downloads Offline), registries (Downloads Registries only), open (Downloads Open) |

The run's web search setting decides none of these rows: web search and the
page reader are Haskap's own tools ([research.md](../guides/research.md#who-may-search)),
and **Downloads** alone opens an agent's terminal. Turned off, web
search takes no install or browser check away; turned on, it gives no check or
terminal more. No allow-list contains a
model provider or a search provider, and no check receives a provider key or a
session secret. A cloud metadata address (`169.254.169.254`, `169.254.170.2`,
`fd00:ec2::254`, `100.100.100.200`) is refused in every mode, an open
terminal's too. A start that names no network, or a kind of process Haskap has
no entry for, is refused before anything runs.

A refused connection is reported on the process's own error output, once per
address, for example: `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`. A run's start records the table and the
registries it reaches (`run_start.network`, `run_start.network_hosts`), read
again at every start, a resume's too. Each agent call records its terminal's
mode and what it allows (`role_started.terminal_network`, `terminal_hosts`,
`terminal_private_hosts`, `terminal_notes`).

Model requests do not go through a terminal. Requests on a paid API go through
the egress proxy, which holds the key. Subscription runtimes call their
provider directly from their own sandbox ([Credentials](#credentials)).

### The sealed target

Test security tests the copy of an application Haskap starts on this
computer. It runs that copy, and the testing agents' terminals, inside a sealed
network namespace: one private network namespace per run
(`harness/runtime/sealed_net.py`). Because a process in a run's own sandbox
cannot make or join a namespace, the namespace is created on the supervisor side,
and the shells that join it run there too: the started application (through the
one app-start path browser validation uses), each proof re-run's confined
process, and each Attacker's live terminal are started by the run's broker,
sandboxed and joined to the one namespace.

What the sealed target allows: the started application binds its loopback, and a
testing terminal (or a proof) reaches that application's address. Nothing else is
reachable, from a terminal or from the application itself:

* no internet: the namespace has no route off loopback, so a public host is
  refused before any packet is sent;
* no host loopback: Haskap's own services (the UI and its ports) and every other
  service on this computer's loopback are in a different namespace, so they are
  unreachable;
* no local network, no DNS, and no cloud metadata address;
* a second port inside the namespace, not the application's, is refused by the
  app rule (defence in depth: the namespace alone would let its members reach
  each other, so the terminal also runs in app mode, `confine_net` app allow-list,
  which allows only the started application's address).

Why: the testing agents drive arbitrary input at an application being tested for
weaknesses. The sealed namespace guarantees that whatever they or the
application do cannot reach a third party, the person's other services, or
Haskap itself: there is nothing to reach but the started copy. An Attacker's
terminal shell is given the run's own filesystem isolation too (its working copy
read-only, Haskap's data and the home folder hidden, writing only its scratch),
the same bubblewrap sandbox the started application gets, so it can read data
folders or home secrets no more than the application can. If the namespace
cannot be created or joined, the step is refused as a blocker rather than run
without containment. Teardown ends every shell, the application and the
namespace with no process, namespace or thread left.

An Attacker reads the application's code and probes the started copy live from
its terminal; it changes no file. Haskap re-runs each proof it returns against a
fresh sealed copy, the ground truth that decides which findings go on.

### Agent terminals

* **none**: an agent whose effective **Downloads** is **Offline**.
* **registries**: an agent whose effective **Downloads** is **Registries only**,
  whatever its **Web access**, the run's web search and Settings allow, and a
  terminal that no decided call set (its call's record says so). `pip`, `uv`
  and `npm` installs work; `curl` to a web page does not, and neither does a
  connection to another program on this computer.
* **open**: an agent whose effective **Downloads** is **Open** in that step
  (`terminal_net.decide`, `network_of`; a custom agent's run copy is read).
  The run keeps the value it had at Start. `pip`, `git` and `curl` work, and so does UDP. This is within its policy; it is not an egress
  boundary. On loopback it still reaches only what its own processes listen on,
  and port 53 on any loopback address (name lookups), and Unix sockets only in
  its own places and the system resolver's folder, so never
  Haskap's orchestrator, the model proxy or Haskap's sockets. Raw, SCTP and
  UDP-Lite sockets are refused.

A helper's terminal never gets more than its lead's. In every mode a server the
terminal starts listens on loopback only. A UDP socket may still bind port 0 on
any address.

### What the kernel enforces

`harness/runtime/confine_net.py` installs a seccomp filter on the process tree
and runs a supervisor outside it:

* The supervisor decides every `connect`, `bind` and `listen`. It copies the
  socket and the address and makes the call itself on its copy, so a thread
  that changes the address after the check gains nothing.
* For a registry-only process, an internet connection is made only to the
  proxy's exact address and port, or to a loopback address where every
  listening socket that could take it belongs to a process of this terminal or
  check. Not another loopback port, the local resolver (`127.0.0.53`), Haskap's own services, another agent's
  servers, or a private, link-local, CGNAT or public address. A process with
  no network makes no internet connection at all.
* A `bind` to `0.0.0.0` or `::` is made to loopback instead, so an application
  works by `127.0.0.1` and `localhost` and no other computer reaches it. A
  `bind` to a LAN or public address of this computer is refused (EACCES).
* A Unix socket is connected to only when its file lies beneath a place the
  process may write. The supervisor opens the file and connects through that
  open file, so a path changed after the check reaches nothing else.
* Registry-only and no-network processes: no UDP, raw or other socket families,
  no Unix datagram sockets, netlink for routing information only. Every mode:
  no io_uring and no TCP Fast Open.
* Proxy settings are set by Haskap and inherited ones are dropped. A process that
  removes them, or points them at another proxy, reaches nothing more: the
  filter, not the setting, is the boundary.
* If the supervisor fails, the call is refused. If the supervisor is killed,
  the shell goes with it. Without seccomp user notification the process does
  not start; it never falls back to open.

### What the allow-list proxy enforces

`terminal_net.AllowListProxy`, in the orchestrator, serves registry-only
terminals and checks:

* The `CONNECT` target, or the host of a plain-HTTP request, is matched by name
  against the allow-list after normalization (case, one trailing dot, IDNA). An
  address literal in any form is refused unless a configured index is named by
  that literal.
* The proxy resolves the name once and refuses it when any address is loopback,
  private, link-local, CGNAT, multicast, reserved or unspecified. It connects to
  the address it checked, so DNS rebinding gains nothing. A company mirror at a
  private address is reached only when `HASKAP_PRIVATE_INDEXES` names it.
* Port 443 for the public registries; a configured index on the port its URL
  names.
* A tunnel must carry TLS whose ClientHello names the tunnel's own host (SNI)
  exactly once and does not ask for an encrypted ClientHello (ECH or ESNI).
  Otherwise the proxy closes the tunnel and the registry receives nothing. This
  stops domain fronting by SNI.
* A redirect is passed back to the client, never followed.

### What is not guaranteed

* Inside a tunnel only the first ClientHello is read. Haskap does not decrypt
  TLS, so a CDN that routes by the encrypted HTTP `Host` can still serve
  another of its sites. The client, not the proxy, checks the server's
  certificate.
* An allowed registry can serve any package it hosts, and an install runs the
  package's own code inside the confined process.
* An agent's loopback server is kept from other agents' terminals, not from
  programs outside Haskap's confinement on the same computer.
* Loopback ownership is checked at `connect` time: a socket handed to another
  process, or a port shared with `SO_REUSEPORT` after the check, is not told
  apart.
* A Unix socket that something else creates beneath the process's own places is
  reachable.
* In an open terminal, UDP datagrams are not checked (`sendto` needs no
  `connect`), and private and LAN addresses are reachable. A service of another
  program bound to all interfaces is reachable through this computer's network
  address.
* Looking up an interface by name (`if_nametoindex`, a scoped IPv6 literal)
  needs a datagram socket and fails in registry-only and no-network processes.

### Crews

Crews ([crews.md](../guides/crews.md), `harness/crews/`) is off unless the owner turns it on, which
takes the owner's password and a code emailed to the owner's address (the same check as a
password change; a code started for one is never accepted for the other). Haskap then listens
with Iroh (QUIC with TLS 1.3, each Haskap identified by an Ed25519 key kept in the settings
folder, mode 600, which every sandbox hides). Nothing a run starts can reach it.

* **Who may connect.** Every request on a connection is checked against the key that made it
  (`node.authorize`): a person the owner added ("trusted"); for a crew, its host on a member's
  Haskap and its members on the host's ("crew"), or someone a trusted person introduced to a
  crew; or, only while a link is open or an adding is under way, the adding messages and
  nothing else. Any other key's connection is closed before a message is read. Removing a
  person from your people leaves only the crews you share; someone taken out of a crew, or who
  left it, or whose crew ended, is no longer let in for it, and a member's Haskap that left
  takes nothing more of the crew even before its host hears.
* **Adding a person.** A link carries a one-time 128-bit secret and stops working after 10
  minutes or one use; the secret is compared in constant time, and a key that sends five wrong
  ones within an hour is refused for the rest of it. Both people compare six emoji (36 bits)
  derived from both keys, the secret and a random value from each Haskap before either adds the
  other, so someone who changed the link on its way is seen. The joiner's Haskap sends only a
  hash of its value (a commitment) and reveals the value after it has the inviter's, which is
  checked against the commitment (`harness/crews/invite.py`): neither side's value can be
  chosen once the other's is known, so someone in between cannot search for a key or a value
  that makes both sides' emoji agree, and has one guess in 2^36. Both Haskaps need this version
  (links are version 2); an older one is refused in words that say to update.
* **What crosses.** Messages are length-prefixed JSON of at most 2 MiB with checked fields; a
  file sent along is at most 512 MiB and checked against its SHA-256; only a step's copy and
  its result may carry one, at most two at a time from one Haskap (eight in all), and only
  when 1 GiB stays free on the disk. A member's Haskap keeps at most 20 of a crew's steps
  waiting for a decision, and removes a finished step's copies after an hour and its record
  after a week. Only the host's Haskap
  sends a crew's conversation, and a member's Haskap takes it only from that host. A member's
  message is said on the host's Haskap as theirs (marked with their key and name), and Haskap
  is told who said it. No key, sign-in, subscription or file of the owner's goes to a
  teammate. What a teammate's Haskap says it can run reaches the planner only as names of the
  shapes a catalog entry and a connection have; a refusal sent back carries its words only for
  a refusal (not allowed, not well formed), never an error's text, which can name this
  computer's files; and another Haskap's refusal is shown marked as theirs, on one line.
* **A teammate's step.** A step offered to a member's Haskap comes only from that crew's host,
  with checked fields and a copy of the run's working copy as a tar of regular files and folders
  (never `.git`, a link or a special file; each path checked before it is written, at most
  50,000 files). It runs there as any run does, in that Haskap's sandbox, on that person's own
  connections. An entry that asks to be confirmed before it runs is never started without the
  person's confirmation, whatever their Crew work. On the host's Haskap a result is taken only
  from the Haskap the step was offered to, and only the first one. Its change is a Git patch
  checked before `git apply` runs (confined, as every Git call of a run): no absolute path, no
  `..`, nothing in `.git`, no link made. Its outputs are regular files at checked names, and
  Haskap's checks then check the step as they check any step.
* **Installing for a teammate's step.** A step offered to a member's Haskap whose entry is not
  installed there never installs anything by itself: the person chooses **Install and run** (or
  **Yes, and install**), unless they turned on **Install what this crew's steps need** for that
  crew, off by default. Either way it is the Catalog's own install of a catalog entry (the same
  checks, the same installer), never anything the host sends; a licence, a sign-in or an entry's
  confirmation still asks the person. A step that waits too long for its owner runs on the host's
  Haskap only through the host's own run, as any of its steps (its own sandbox and connections).
  A coding agent that stands in for another (the crew's default rule, so nobody installs) is a
  catalog entry already installed on that member's Haskap, chosen from what their Haskap said it
  has, and offered to it as any step: their Haskap checks the offer and runs it under their own
  Crew work, approval mode and connections.
* **A teammate's agent.** A saved agent's definition goes with the crew's conversation so its
  members can **Save a copy**; the copy is imported as any agent file is
  (`custom.import_agent`), so it gains no project context, Web access, model chain or
  authorization.
* **Relays.** When two Haskaps cannot reach each other directly, n0's public relays carry the
  encrypted traffic; they see the two keys and the traffic's size and timing, not its content.

## Credentials

**Provider keys.** Paid API requests go through the egress proxy
(`harness/runtime/proxy.py`), which holds the keys. An agent gets a per-run
grant that means nothing outside the process that issued it. Every request
the proxy forwards is logged in `proxy.jsonl` and reconciled against the run's
spans. Work started from the page uses the key saved in **Settings > Models**
(`haskap-data/config/provider-keys.json`, mode 600, hidden from the sandbox),
never a key exported in a shell.
The page never receives
a key back, only its first characters and last four, and saving a key sends
nothing to the provider. A disconnected connection is not revived by a key
exported in the shell until a key is saved or the account signs in again
([providers.md](../models/providers.md)).

**Subscription runtimes.** Claude Code, Codex, Kimi Code CLI and GitHub Copilot CLI run outside the
run's sandbox, started by its supervisor, each in a bubblewrap sandbox of its
own with an empty home. Their sign-ins are kept in files and folders that every
run sandbox hides, and the run reaches a runtime only through a socket with a
per-run key its agents' tools do not have. Claude Code keeps the Claude sign-in
in its own configuration folder; Haskap never reads it.
The runtime's own tools are turned off: the role's tools are Haskap's, served
over MCP from inside the run's sandbox through the same executors, path guard
and confinement. Haskap writes the runtime's configuration and ignores
instructions, hooks, skills and plugins planted in its home or working
directory. The page receives the account's email, plan and status, never a
token. Organization-managed Claude Code settings still apply inside Claude
Code's own sandbox.

**GLM Coding Plan key.** The key is held by the run's supervisor and given to one
Claude Code process only, as `ANTHROPIC_AUTH_TOKEN`, never to a run, a tool or
the MCP bridge. That process has its own configuration folder, never reads the
Claude sign-in, and runs in a sandbox whose only way out connects to `api.z.ai`.

**GitHub token.** The token is never visible in a sandbox. **Disconnect** deletes
the stored token and records the disconnection, so neither that token nor an
exported `GITHUB_TOKEN` is used again until you connect. Every holder re-checks
before it sends the token (`harness.github.auth.require_current`), so
publishing, fetching, cloning and the repository list are refused without a
request reaching GitHub. Haskap does not revoke the token on GitHub; delete it
in GitHub's token settings.

## Integrity checks

The gate says whether a change passed its tests, required checks and reviews.
Post-run validation (`harness/decide/postrun.py`) says whether the run's own
records show it was produced as configured: every model call accounted for
(grants, charges, proxy log), every tool call guarded (a path-guard record per
call), every model call with its role's instructions, every subscription
call matching its plan record, every configured stage and gate rule present,
and the archive complete. A failure is recorded as `postrun_failed`.

The run records its result last (`postrun_result`), bound to a digest of the
audit log before it, `spans.jsonl`, `hooks.jsonl`, `proxy.jsonl` and
`workflow.json`, and to the identity of the candidate the gate judged. The result is one of four
states (`harness/decide/integrity.py`):

| State | Meaning |
|---|---|
| Pending | the run has not finished, or its validation is still running |
| Passed | no required finding, and the result still matches the evidence and the candidate |
| Failed | a required check found a violation |
| Indeterminate | required evidence is missing: a check could not be established, the validation never completed, the evidence or the candidate changed after it, or the result binds no candidate commit and tree |

Only Passed permits approval and publication, and nothing overrides the other
states. Informational findings (a call the egress proxy refused) are shown as
warnings and do not block. A resume is a new run with its own validation.
Records are never rewritten: re-assessment under the current rules is worked out
from the records each time they are read. How approval uses these results is in
[workflows.md](../guides/workflows.md#review-and-approval).

## Limitations

### Platforms

Verified on one computer: Ubuntu 26.04.1 LTS, x86_64, kernel 7.0, bubblewrap
0.11.1, Landlock ABI 8, with seccomp user notification and unprivileged user
namespaces. `make sandbox-check` prints this machine's versions beside the
verified ones.

Supported but not verified: other Linux x86_64 systems, and Linux ARM64
(aarch64) systems, with kernel 6.12 or later (Landlock ABI 6), bubblewrap and unprivileged user namespaces. On such a
host a tool may need an `/etc` entry the allow-list lacks; setting
`HASKAP_SANDBOX_WHOLE_ROOT=<reason>` shows the whole root read-only, recorded
in each run.

Refused rather than run with weaker confinement:

* macOS and Windows: not supported. Haskap's confinement is Linux's
  (Landlock, seccomp, namespaces).
* Kernels with Landlock below ABI 6 or without seccomp user notification, and
  hosts that forbid unprivileged user namespaces (bubblewrap cannot start).
* Nix and Guix, unless `HASKAP_SANDBOX_WHOLE_ROOT` is set.

Unsupported and not tested: WSL, containers that run Haskap, and processor
architectures other than x86-64 and ARM64. The sandbox has aarch64 syscall numbers, but it has
not been run on ARM64.

Known restrictions: snap-installed commands do not run in a run, and the host's
pip and uv configuration is not read.

### Git

Haskap's git (`harness/runtime/host_git.py`) needs git 2.45.1 or later. It
relies on settings that keep a repository from naming a command to run:
`core.hooksPath` and an empty `credential.helper` (git 2.9),
`protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false`
read as off (2.36), `GIT_NO_LAZY_FETCH` (2.45.0), and upload-pack's refusal to
lazily fetch with the local-clone ownership check (CVE-2024-32004, 2.45.1). A
git that reports an older version, or none, is not run: git calls fail with the
reason, and a run is refused at its start check. A distribution's older git with
the fixes backported is refused as well. Ubuntu 26.04's git (2.53) is recent
enough. Where the computer's git is older (Ubuntu 24.04 has 2.43), `./setup.sh`
builds git 2.53.0 from its source tarball, checked against the sha256 in
kernel.org's signed `sha256sums.asc`, into its own folder under the toolchains
folder (`harness/runtime/own_git.py`). Haskap's git calls then run that build,
which is version-checked as any git is, and https remotes use libcurl with the
system's CA certificates. The build is bound read-only into the sandboxes. Sources: git's release notes (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1,
2.39.4) and the git, git-config and git-upload-pack manuals on git-scm.com.

**Submodules.** Every git call of Haskap's pins `diff.submodule=short` and
`status.submoduleSummary=false`, so reading a change never starts git inside a
submodule, and a diff driver or other command that a submodule's own
configuration names does not run. A moved submodule shows as its old and new
commit ids (`tests/security/test_git_submodule_diff.py`). Haskap's fetches
into its own repositories use `--no-recurse-submodules`, and Haskap never asks
git to fetch or update a submodule. What a submodule contains is not reviewed
or checked.

**Git authorizations.** A recorded authorization's digest is not keyed: the
authorization is protected only by the file permissions of the run's
publication record, outside every agent-writable folder. The candidate,
repository and remote checks are run again when it is carried out.

### Other limitations

**The sandbox reduces risk; it is not absolute isolation.** This applies to
built-in and custom agents alike. A custom agent cannot get more access than
its base, but its instructions can make it use that access badly, for
example to write poor code in its own copy or to give a wrong account. The
checks, the independent review and your approval are there for that.

**The path guard judges what a tool call names, not what a program does.** Once
a command is allowed, a script it writes or runs can compute other paths.
Landlock still limits where it can write; it does not limit what it can read.

**Retrieved content is untrusted.** A dependency's README or a remote error
message can contain instructions. The path guard and Landlock bound what an
injected instruction can reach on disk. Nothing bounds what a builder can be
persuaded to write inside its own working copy, which then goes to review like
any other change. Agents report suspected injection attempts, and the UI shows
them, but these are the agents' own claims, not a detector.

**Reviewers from two model families correlate.** With Anthropic and OpenAI as
the only reviewing families, both reviewers of a candidate come from the family
that did not build it, so their verdicts correlate. A reviewer's evidence often
does not reproduce when Haskap runs it again; the re-run is a record, not a
filter.

**A provider outage removes reviewers.** If the reviewing family's provider is
down and the reviewer's backups are exhausted, the review is partial, the final
checks refuse, and the run escalates to you.

**Spending and request limits have edges.** What Haskap cannot limit is in
[billing-and-limits.md](../models/billing-and-limits.md#what-haskap-cannot-limit).

**A stop waits for a running test suite.** A stop during a builder's test run
takes effect when the suite returns.

**Locks are local.** Run control uses `flock`, which does not coordinate two
computers that share one runs folder.

**The audit log is not tamper-evident.** `spans.jsonl` is hash-chained;
`audit.jsonl` is append-only with an fsync per line, which survives a crash but
not an edit.

**Remote use depends on your gateway.** The generated Caddy configuration serves
HTTPS with its own certificate authority and refuses non-private addresses after
the TLS handshake; the host firewall is the real perimeter. A device session is a
bearer credential in that browser's storage. Haskap is not meant to face the
internet ([remote.md](../install/remote.md#https-gateway)).

**Specialists judge, Haskap checks.** A browser failure blocks only when an
assertion Haskap executed fails again on replay without the model. A visual
finding never blocks. A simulated user is a model acting as a person, labelled
so; it is not evidence about real users.

**One owner.** The UI is designed for one person. The email code is only as
strong as the owner's mailbox and the mail account that sends the codes: protect
both ([access.md](../install/access.md)).
