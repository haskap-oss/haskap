# Security model

**English** · [简体中文](../i18n/zh-CN/security.md) · [Español](../i18n/es/security.md) · [हिन्दी](../i18n/hi/security.md) · [Português (Brasil)](../i18n/pt-BR/security.md) · [Français](../i18n/fr/security.md) · [日本語](../i18n/ja/security.md) · [한국어](../i18n/ko/security.md) · [Deutsch](../i18n/de/security.md) · [עברית](../i18n/he/security.md) · [العربية](../i18n/ar/security.md) · [Bahasa Indonesia](../i18n/id/security.md) · [Русский](../i18n/ru/security.md) · [Türkçe](../i18n/tr/security.md) · [Tiếng Việt](../i18n/vi/security.md) · [Polski](../i18n/pl/security.md)

This page says what Haskap enforces, how, and what it does not protect
against. The code is the authority: where this page and the code disagree, the
code is right. What was verified, and how far, is in
[capabilities.md](capabilities.md).

## What is enforced

**Your repository changes only by steps you approve.** A run works in its own
copy of your repository, made in the run's folder (`harness/host/cli.py`): a
clone of its committed state, or a copy of a folder that is not a Git
repository. Your working tree, index and checked-out branch are never written.
A code change can be approved only when Haskap's checks of that exact change
passed and nothing in the copy changed since (`harness/host/apply.py`). An
approved change becomes a branch `haskap/<run>` in your repository, holding the
checked commit. For a project on GitHub, **Approve** also pushes that branch
and opens a pull request, unless **When you approve, open a pull request** is
off; **Merge** is a separate step. Haskap never force-pushes, never uses the
default branch as the head branch, updates an existing branch only by a
fast-forward (a follow-up round on the same pull request), and merges only when
GitHub reports every merge precondition met, only while the pull request's
head is still the approved commit, and with no administrator bypass
(`harness/host/publish.py`). The one exception to a press per step is a standing request you made in the
conversation, such as "merge it when it's green": Haskap then merges once those
preconditions hold (`harness/ui/run_finish.py`). See
[Publishing](../guides/workflows.md#publishing).

**Your approval mode never approves everything.** The mode (**Ask**, **Checks
pass** or **Full auto**) decides when Haskap asks you
(`harness/runtime/approval_settings.py`). Whatever the mode, Haskap asks you for
a run whose entries can act in the real world (risk tier R3), for a change that
no model of another family reviewed, and for a change to a project with a
GitHub origin. Approval never stands in for a check: a change whose checks did
not pass cannot be applied.

**Installation is pinned.** `./setup.sh` checks the uv it downloads against a
pinned sha256, installs the Python packages from `requirements.lock` with every
package checked against its hash, and installs each runtime (Node, Codex,
Kimi Code CLI, Claude Code, GitHub Copilot CLI) and each catalog entry
only after it checks the digests in `config/toolchains.yaml`. Google Chrome
comes from Google's apt repository, whose signing key is pinned by fingerprint.
Setup uses sudo only for system packages and for Incus's one-time setup.

**Why every program is pinned, and never updated on its own.** Each catalog
entry is pinned to an exact commit of its upstream project (checked by its tree
hash), each of its dependencies to an exact version and hash (its lockfiles),
and each runtime to its digests. Three reasons:

* What runs is exactly what was checked. A compromised release, a hijacked
  package or a changed download cannot reach your computer through an update,
  because nothing is installed unless its hash matches the pin.
* Haskap's controls are written for that exact version. An entry's adapter
  knows its options, its configuration, the hosts it reaches, the tools it
  offers and the hooks through which Haskap checks its commands. A newer
  release can rename an option, reach a new host, add a tool, change a hook's
  format or add a self-update or telemetry. Its jail, its allow-list and its
  checks would then be wrong for it: some features would stop working, and
  something new could go unchecked.
* It works the same everywhere. The same entry installs the same files on every
  computer, so what was tested is what you run.

So Haskap turns off every entry's own self-update (Typst's `typst update`, Godot
AI's plugin updater, an install script's update check), and a newer upstream
release reaches you as a new pin in a Haskap release: its adapter is checked
against it, its digests recorded and its tests run again. What a pin does not
protect against is under [Other limitations](#other-limitations).

**Every agent and catalog entry runs in a jail.** Each catalog entry, each turn
of a host agent (Claude Code, Codex and the others), each saved agent's turn
and each agent extracted from an entry runs in a jail of its own, started by
the run's entry broker (`harness/entries/broker.py`, `harness/runtime/jail.py`).
On Linux the jail is bubblewrap; on macOS a deny-by-default Seatbelt policy; on
Windows (experimental) an AppContainer in a job object.
Haskap's own agents (the planner and the guests of a conversation) run their
plan's client in a bubblewrap sandbox of its own, with only Haskap's tools.
Where a jail cannot be made, nothing starts. See [Sandbox](#sandbox).

**Catalog entries run under the same controls.** Each catalog entry is a pinned,
unmodified open-source project. The broker, not the run, decides what its jail
may read and write: the entry's installation, its adapter folder and the run's
own writable places. The entry's model requests go through Haskap's model proxy
on a grant that expires unless kept alive and is revoked when the entry ends, so
the spending and request limits apply. Its commands go through Haskap's
risky-command check (`harness/entries/risk_service.py`), which fails closed; an
entry with no hook for it is checked at the kernel, each program it starts
(`harness/runtime/execve_guard.py`; on Linux a small Rust program,
`harness/platform/linux/command-check`, does this as the jail's parent process, with no Python in
its way). An entry that must reach hosts of its own gets exactly the hosts its
manifest names, through one allow-list way out (`harness/entries/way_out.py`);
everything else is refused and recorded. A login, payment or purchase that an
entry's browser is about to make stops the entry until you answer it, whatever
the approval mode (`harness/entries/browser_approval.py`). The request's body is
read as its Content-Type says, and a body that cannot be read counts as a login.
An approval covers the same kind of action to the same origin for 30 seconds.
One entry can work in a browser of your own: browser-use, for a task whose first
lines say `browser: chrome`. Its jail still does not reach that browser: a relay on
your computer (`adapters/browser_use_adapter/person_chrome.py`) judges each command,
asks you before each change unless your approval mode is Full auto, and asks before a
login, a payment, a purchase or any use of the browser's cookies in every mode. It
can read every page open there, and what the page's own scripts can, so text on such a page can reach the run's model.
See [What every entry gets](../guides/entries.md#what-every-entry-gets).

**Network access is a named permission.** A jail has no network of its own,
only its one way out. Each process that Haskap starts itself on code it does
not trust gets one network permission, decided by what the process is. See
[Network permissions](#network-permissions).

**Provider keys and the GitHub token never reach an agent.** Provider keys stay
in the model proxy, which gives an entry only a grant token; the GitHub token
stays with publishing. One plan sign-in is an exception: Claude Code on the
Claude plan keeps its own sign-in in its jail. See [Credentials](#credentials).

**Spending and request limits hold at the proxy.** Every request on an API key
goes through Haskap's model proxy (`harness/runtime/proxy.py`), which holds the
request's worst case against the run's spending limit before it sends it and
charges what the answer reports. A daily cap on everything sent on your API
keys can be set (`harness/runtime/key_spend_cap.py`), and each entry run has a
limit of model requests (`harness/runtime/request_limit.py`). A request that
would pass a limit is refused unsent. See
[billing-and-limits.md](../models/billing-and-limits.md).

**A code change is checked before it can be approved.** A run's check step
commits the change and freezes it into a repository Haskap owns, then checks
that frozen commit (`harness/host/checks.py`): the test suite on its files, the
revert-and-rerun check that its tests fail without the change, the tests the
task names as failing before and passing after, a secret scan, the dependency
check ([what it looks up](../guides/workflows.md#packages-a-change-adds)), denylisted paths, protected paths, size limits, reviewer coverage and
consensus. Apart from the reviews below, the checks ask no model. The gate that decides
(`harness/checks/gate.py`) is plain code that imports no model SDK or HTTP
client (`tests/review_gate/test_gate_is_deterministic.py`). Every decision path
fails closed: a timeout, an error or output that cannot be parsed is a refusal.

**Review is by another model family, without who made the change.** Up to two
reviewers each read the change in a working copy of their own and write one
verdict. A reviewer is never of the model family of any model that worked on
the change (`harness/review/families.py`). It is shown the change with the
names of the models and entries that made it removed, and without the
denylisted files, which are named as withheld (`harness/review/blind.py`). It
does not see the other reviewer's verdict. When no model of another family is
connected, the change is marked not reviewed, and only you can approve it.
Results other than code (a document, a report) are also reviewed by a model of
another family, and a report's quotations are looked for in the sources they
cite (`harness/host/graph.py`).

**Every block counts.** A reviewer's block prevents approval of that change,
whatever its evidence.

**A run keeps its workflow.** A run saves the workflow it runs, with its
digest, and its model, limits and check settings (`host/run.json`); a resume
continues that saved workflow, not a later edit of it. Every loop in a
workflow is bounded, and so is the run's total number of steps
(`harness/host/workflow.py`).

**What Haskap shows and remembers is redacted.** Haskap's record of its own
tool calls keeps a short summary of each call's arguments, never a file's
contents, with secret-shaped strings removed (`harness/haskap_agents/activity.py`).
Project context is built from run records with the same redaction, and never
from request logs, keys, grants or the contents of outputs
(`harness/context/project_sources.py`). Both use `harness/record/redaction.py`.

**Attached documents are data.** A PDF, picture or text file attached to a
conversation is read by a worker confined with Landlock and seccomp, with no
network, writing only its own folder, with a time limit and an address-space
limit (`harness/documents/attach_worker.py`). Haskap receives its text labelled
as reference material that cannot change its instructions or permissions.

**Haskap's own file tools read and query.** Each call of `read_document` or
`query_data` is a new confined process: no network, reading only the
conversation's attachments and its workspace, writing only a scratch folder of
its own, with limits on
CPU time, memory, time, output and file size (`harness/documents/confined.py`).
A SQLite database is opened read-only, and an authorizer refuses every
statement that writes, attaches a database or loads an extension. A command in
Haskap's workspace passes the risky-command check first, then runs confined: it
writes only the workspace, has no network and cannot read Haskap's data,
settings or your home folder (`harness/haskap_agents/workspace.py`,
`harness/runtime/confined_driver.py`).

**Saved agents and workflows get no more than built-in ones.** A saved agent's
turn is a host agent's turn in the same jail, with the same controls. Its
capabilities, read from a closed list and never from text, only narrow the host
agent's tools, and its limits can lower a step's limits, never raise them
(`harness/host/saved_agents.py`). Without **Edit files** it works in a copy of
its own, not the run's. An imported agent never brings project context or Web
access (`harness/catalog/custom.py`). A saved workflow is a list of steps: it
carries no authorization, and a code change from it still reaches your
repository only through Haskap's checks and an approval. An import is checked
first and writes nothing until you choose **Import**. See
[Custom agents](../guides/agents.md#custom-agents) and
[Custom workflows](../guides/workflows.md#custom-workflows).

**Every request needs the owner's session.** Every route except the sign-in
steps needs the owner's session, on the execution computer, through an SSH
tunnel and through the HTTPS gateway alike. A session needs the owner's
password and a code emailed to the owner's address. A Haskap started without an
account gives its session to a browser that opens a link made in a terminal on
the execution computer, once; that session is refused through the gateway, which
cannot be turned on until sign-in is added. See
[access.md](../install/access.md).

**The gateway lets in only devices with a certificate.** The HTTPS gateway asks
every browser for a device certificate during the TLS handshake and accepts only
one that Haskap's own certificate authority signed and that is still on Haskap's
list. Without one the handshake fails and nothing of Haskap answers, not even
the sign-in page; the sign-in still applies on top. The authority's private key
stays in Haskap's settings folder (mode 0600), hidden from every agent. A
device's key goes once into a password-protected `.p12` file and is not kept.
Revoking a certificate takes effect at once: Haskap refuses it on the next
request, and the gateway is restarted with the new list. See
[remote.md](../install/remote.md#device-certificates).

## Sandbox

### Jails

On Linux a jail is a bubblewrap sandbox built by `harness/runtime/jail.py` and
checked by `confine_check.jailed` before it starts:

* **Its own namespaces.** It dies with its parent and has a session and PID,
  IPC and UTS namespaces of its own, with a fresh `/proc`, `/dev`, `/tmp` and
  `/run`, so no host process (the UI server, the run's supervisor) is visible in
  `/proc`.
* **Only the system places it needs, read-only**
  (`harness/runtime/host_view.py`): `/usr` and the links beside it and the `/etc`
  entries its tools read, each listed with its reason. In an entry's jail
  `/etc/passwd` and `/etc/group` name only root, you and nobody. Nothing under `/opt`, `/srv`,
  `/mnt`, `/media`, `/var` or another person's home directory is shown.
* **Folders that hold credentials are hidden whole.** Wherever the view would
  show one, `/root`, `/home`, `/run`, `/etc/ssl/private`, the private-key
  folders under `/etc/pki`, `/etc/ssh` and the container, cluster and
  credential folders under `/etc` and `/var/lib` are an empty folder. A secret
  is hidden because of the folder it is in, not because its name is listed.
* **Your home directory is an empty folder.** Haskap's data and settings
  folders are not shown; only the paths the broker names are bound in: the
  entry's installation, its pinned source and adapter, and the run's own places.
* **Installations are read-only, and never writable anywhere.** A file that
  several installations hold byte for byte is kept once
  ([entries.md](../guides/entries.md#installing-entries)): a copy-on-write clone
  where the file system has them (btrfs, XFS, APFS), a file of its own that
  shares blocks but no inode, so a write, a chmod or a change of its times
  never reaches past it; or on Linux without clones (ext4) a hard link, one
  file under several names. A link is made only between finished installations
  and pinned toolchains and the store beside them, only for a regular file of
  yours with no special mode bits or extended attributes, of the same mode, after
  a byte-for-byte comparison (`harness/entries/shared_files.py`). Nothing under
  the toolchains folder is ever given writable to a jailed or confined process
  but an entry's cache and its install's staging folders, and in a jail no
  folder holding it once files were shared: every launcher refuses it before
  it starts (`confine_check.jailed`, `confine.command`, `sandbox.bwrap_argv`,
  `macos_seatbelt.profile`). So the kernel refuses a write to a linked file
  everywhere. A jail also binds an installation read-only (a read-only mount),
  so there a chmod, a change of its times or of its extended attributes is
  refused too. Landlock does not cover a file's metadata: a process confined by
  Landlock alone (a check, a worker) that can read a linked file can still chmod
  it, change its times or add a user extended attribute, and every other name of
  that file shows the change; its bytes never change. A store file whose mode no
  longer matches its name is dropped from the store, and one with extended
  attributes is never linked to. macOS gets clones only and Windows neither:
  their sandboxes grant by path or by file.
* **No network of its own.** Its only way out is one Unix socket behind a
  forwarder (see [Network by process](#network-by-process)). With no network,
  the host's resolver is hidden too.
* **An environment Haskap writes.** The program gets its environment through
  an inherited file descriptor, so bubblewrap and the forwarder never carry a
  token in theirs. None of your shell's variables reach it unless the adapter
  names them.
* **No core dumps.** No process in the jail, and nothing Haskap starts for it,
  can write one, which would hold its memory and tokens.
* **What its manifest needs, or nothing.** A container's pinned image as its
  root, a GPU's device nodes, a display of its own or a browser are added from
  the manifest alone (`harness/entries/needs.py`). A need this computer cannot
  give refuses the entry; it is never left out.

The plan clients that run Haskap's own agents (`harness/subscription/claude_code.py`,
`codex_runtime.py` and the others) get a bubblewrap sandbox of the same kind,
with an empty home and their own folder. A client that calls its provider
itself (Claude Code on the Claude plan) has no network but an allow-list gate to
that provider's hosts; its own tools are off, so the model has no shell there.

On macOS the same jail is one deny-by-default Seatbelt policy started by
`sandbox-exec` as you (`harness/platform/macos/macos_jail.py`); on Windows it is an
AppContainer of the launch's own inside a job object
(`harness/platform/windows/windows_jail.py`). Neither has namespaces, so what bubblewrap
does by placing things is done by naming them, and what the platform has no
form for is refused before anything starts. See [macos.md](../install/macos.md)
and [windows.md](../install/windows.md).

A step placed on a machine runs in an Incus instance of its own there, with the
same controls ([machines.md](../guides/machines.md)).

**Checking it.** `make sandbox-check` (`harness sandbox-check`) starts a probe
in a jail built the way a catalog entry's jail is built (`harness/runtime/jail.py`)
and prints, for each credential path Haskap keeps out of reach
(`sandbox.secret_paths`: the GitHub token, saved keys and sign-ins, SSH, git,
gh, netrc, Docker, GnuPG, keyrings) and each daemon socket on this computer,
whether the jail can reach it. It then starts a probe through each confinement
of Haskap's own processes and checks what each reports of itself
(`harness/runtime/confine_check.py`). Anything reachable, or a failed probe, is
reported as not contained (exit status 7). It also prints this machine's
platform beside the verified one.

### Confinement of Haskap's own processes

Haskap confines the processes it starts itself on code it does not trust, outside
any jail, with Landlock and a seccomp filter (`harness/runtime/confine.py`):
the test suite of a change and its re-runs (`harness/runtime/testing.py`,
`harness/checks/efficacy.py`), the tests of its Rust code (`harness/runtime/rust_tests.py`), the installs of a project's declared Python
packages for an entry (`adapters/_shared/project_deps.py`), the attachment
reader, the document tools, archive readers, commands in Haskap's workspace,
git in a working copy and the model server of a local model.

* **Landlock ABI 6 or later** limits writes to the process's own folder and a
  scratch folder, and scopes signals and abstract Unix sockets to the same
  confinement. The test suite of a change, package installs and the attachment
  reader cannot read Haskap's data, settings, state and cache beyond their own
  folder and the installed toolchains, or the
  credential files of `sandbox.secret_paths` (SSH, git, gh, netrc, Docker,
  GnuPG, keyrings, the coding plans' sign-ins) (`harness/runtime/untrusted.py`).
  Nor can they read where you keep sign-ins and history of your own: the folders
  of the agents and accounts in the catalog, other command-line accounts,
  browsers, password managers and shell histories, also where a variable such as
  `CODEX_HOME` puts them and where a link in them leads
  (`harness/runtime/person_places.py`; not a folder an agent's own folder links
  to, which is a skill or a project). A program that
  lies in one of them and is on your PATH still runs. The rest of your home
  folder stays readable to them, for the toolchains there.
  The attachment reader, the document tools and workspace commands also cannot
  read your home folder or `/tmp` (`harness/runtime/confined_driver.py`).
* **A seccomp filter with user notification** sends every `connect`, `bind`
  and `listen` to a supervisor outside the process
  ([What the kernel enforces](#what-the-kernel-enforces)).
* **An allow-listed environment.** The process does not receive variables
  whose names mark or lead to a secret (`*_TOKEN`, `*_SECRET`, `*_PASSWORD`,
  `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` and others), `GITHUB_TOKEN`,
  `SSH_AUTH_SOCK` or `DBUS_SESSION_BUS_ADDRESS`; it receives only the variables
  in `PASSED_ENV` (`harness/runtime/confine.py`).
* **Fail closed.** Where Landlock is below ABI 6, there is no seccomp filter for
  the machine or no seccomp user notification, the start is refused with the
  reason (`ConfinementRefused`) and nothing runs.
* **Checked after the start.** The confined process checks that `no_new_privs`
  is set and that its Landlock domain refuses it a signal to its starter, and
  refuses to run its command otherwise.

**Package indexes.** `/etc/pip.conf`, `/etc/uv` and your own pip and uv
settings are not read by these installs, because they can hold an index
password: they run uv with `--no-config` (`adapters/_shared/project_deps.py`),
and an index variable whose address carries a password is not passed on
(`harness/runtime/confine.py`). To install from a mirror, set `HASKAP_PYTHON_INDEX`,
`HASKAP_PYTHON_EXTRA_INDEX` (space-separated) or `HASKAP_PYTHON_TRUSTED_HOST` in
Haskap's environment. A URL that carries a user name or password is not used
(`harness/runtime/python_index.py`).

### Where Haskap starts processes

"Agent content" is anything an agent or the repository decides: its files, its
git configuration, a model's commands, a downloaded package.

| What starts | Agent content | Boundary |
|---|---|---|
| A run (`harness host run`), its supervisor | starts entries and agents; runs none of their output | your account, outside any sandbox; it holds the model proxy, the entry broker and the risky-command check |
| A catalog entry, a host agent's turn, a saved agent's turn, an extracted agent, a reviewer's turn | yes | its own jail, started by the run's entry broker, with the risky-command check and the model proxy ([Jails](#jails)) |
| The exec check's supervisor (`haskap-exec-guard`, a Rust program; its Python equivalent where the program is not built) | no; it reads the path and arguments of each program an entry starts, and runs none of them | your account, outside the jail, as the jail's parent process; it asks the run's risky-command check and refuses on any failure |
| Haskap's own agents (the planner, a conversation's guests) | model output | the plan's client in its own bubblewrap sandbox (home hidden), its own tools off, Haskap's tools only |
| The test suite of a change and its re-runs; installs of a project's declared packages | yes | `confine.py` (Landlock, seccomp) with registries only, from `harness/runtime/untrusted.py` |
| The attachment reader, the document tools, archive readers, workspace commands | the files they read; a workspace command | `confine.py` with no network |
| git in a working copy | its config and attributes | `host_git.run_confined` (Landlock, no network, reads of that copy and the system's programs only). `host_git.run` (command settings off, no global configuration) is used only in repositories that Haskap made, such as frozen candidates and the commit store |
| The model server of a local model | no | `confine.py` with loopback only, in a systemd scope held to the model's memory |
| A crew's step for a teammate | yes | their Haskap, under their own controls ([Crews](#crews)) |
| A Git publishing step (push, pull request, merge) | no | your account; it holds the GitHub token |
| Setup: uv, the pinned runtimes, Chrome through `sudo apt` | no (pinned digests) | your shell, when you run `./setup.sh` |
| The UI server, the demo | no | your account |
| jcode's talk key, icon and status bar meter (Linux, off unless you turn them on) | what jcode says of itself, read field by field and shown as plain text | your account, in Haskap's own process. Nothing in the jail can begin a recording, hide one, learn a key you press or name a file: the recorder, its state and your Nari key are Haskap's. It records only while the key is held, with a notification shown, on your yes of that run, and never on a locked computer. A key your desktop cannot give is read from `/dev/input` only if your account already may; Haskap never changes that right, and keeps no key but the chosen one |

### Protected paths and the denylist

A run's protected paths (**Files it may not change** on a plan's card, `harness host run
--protected`, or a check step's own)
and the gate's denylisted paths (`gate.denylist_paths` in
`config/pipeline.yaml`: CI files, Dockerfiles, deployment definitions, keys)
are checked on the change: a change that touches, deletes or moves one is
refused by the final check `protected_files` or `denylist_paths`. Path matching
fails closed: an ambiguous pattern matches. A protected path is a file, a folder
(with all that is in it) or a pattern (`tests/**`, `*.lock`, `data/[ab].csv`; a
file of just that name is protected too); capitals make no difference, nor does the
way an accent is stored (as one character or as two). Only `*`, `**`, `?` and `[ab]`
are signs: braces and backslash escapes are not. A name without one of them is the
file at the top (`**/package-lock.json` is the one in every folder), and `.` or `/` is
the whole project. What a protected link leads to inside the project is protected with
it (`harness.host.protected_links`, read before the first step); what is outside the
project is not in the run's copy. One that
matches no file the run begins with is named when the run starts and in the
check's result. A run nobody presses Start for has
them too: a schedule and a workflow before a merge have a list of their own, such a workflow
also keeps the list of the run that made the pull request, an entry that starts by itself keeps
the one of the run it goes on from, and where none was set the person's last list for the
project holds (`host_runs.may_not_change`). These paths are not read-only while
the work is done: an entry can change them in its copy, and the check then
refuses the change.

### Process lifetime

A jail dies with the process that started it, and everything in it with its
PID namespace, at whatever moment that process is killed: a program in a jail
is started only once that is settled (`harness/runtime/jail_tie.py`). Stop ends the whole jail. A pause holds the entry's way out first
(new requests wait unsent), then stops the jail's whole process tree; a pause
is capped at one hour, and past it the entry is ended. A confined process, and
any process that carries its token, is killed when its command ends or when the
process that started it is gone (`confine.py --parent`). The containers of a
service stack end with Haskap as well, also while the stack still starts.

A run outlives the page that started it. **Stop** sends the run's process
SIGTERM, so it can write its record, and kills its whole tree 10 seconds later.
Haskap signals a run only after it has identified the process as the one that
runs it: its pid together with the kernel's start time and the boot id, checked
and signalled through a pidfd (`harness/runtime/run_control.py`). The UI reaps
the children it starts as soon as they exit
(`harness/runtime/child_reaper.py`).

## Network permissions

### Network by process

A jail has no network of its own. Its one way out is a Unix socket to a gate of
the run:

* **The model proxy.** Every entry's model requests go to Haskap's proxy on the
  run's grant. Tools a provider would run itself (its web search, code
  execution) are refused unless the entry is allowed them.
* **Hosts of its own.** An entry whose manifest names hosts (a vulnerability
  database, a package registry) reaches exactly those, on port 443, through
  `harness/entries/way_out.py`. Model providers' hosts can never be named.
* **A confirmed target.** A security scanner reaches the exact address of the
  app you confirmed, on any port.
* **The public web.** An entry that must read arbitrary public pages itself
  (manifest `network.web: public`) gets a network namespace whose only way out
  is the run's gate (`harness/platform/linux/netjail.py`): public addresses only,
  ports 80 and 443, each connection counted against the run's web limit and
  recorded.
* **A plan's own client on its own sign-in** (Claude Code on the Claude plan)
  reaches only that plan's hosts, through an allow-list gate.

Everything else is refused. Connections to an entry's own hosts and to the
public web, allowed or refused, are recorded in the run's `hosts.jsonl`. See
[What every entry gets](../guides/entries.md#what-every-entry-gets).

Every process Haskap confines itself gets one permission from a fixed set,
decided by what the process is (`harness/runtime/untrusted.py`, `NETWORK`).
Where it runs gives it nothing more.

* **none**: no internet socket at all (no TCP, UDP or raw), and Unix sockets
  only in its own places.
* **registries**: the package registries, by name, through Haskap's
  allow-listing proxy (`terminal_net.AllowListProxy`): PyPI and
  `files.pythonhosted.org`, the npm registry, and the indexes that
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` and
  `UV_DEFAULT_INDEX` name. A configured index on loopback is reached directly,
  and on loopback the process reaches what it listens on itself. No UDP and no
  DNS of its own: the proxy resolves the registries' names.
* **loopback**: only the loopback ports its own process tree listens on; no
  internet address, no LAN address, no other service of this computer. The tests
  of a change's Rust code get it (`harness/runtime/rust_tests.py`; on macOS,
  registries), and the model server of a local model Haskap runs
  (`harness/local_llm/server.py`). Haskap's model proxy is that server's only client:
  every request still goes through the proxy's limits and records.

| What runs | Permission |
|---|---|
| The test suite of a change, and Haskap's re-runs of it (revert-and-rerun, fail-to-pass) | registries |
| Fetching the crates a change's Rust code names, running none of them | registries (crates.io alone) |
| Installs of a project's declared Python packages for an entry | registries |
| A runner's `--version`, reading an attachment, the document tools, workspace commands | none |
| git in a working copy (and any filter it names), the archive reader | none |
| The tests of a change's Rust code | loopback |
| The model server of a local model | loopback |

No allow-list contains a model provider or a search provider, and none of these
processes receives a provider key or a session secret. A cloud metadata address
(`169.254.169.254`, `169.254.170.2`, `fd00:ec2::254`, `100.100.100.200`) is
refused in every mode. A start that names no network, or a kind of process
Haskap has no entry for, is refused before anything runs.

A refused connection is reported on the process's own error output, once per
address, for example: `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`.

### What the kernel enforces

`harness/runtime/confine_net.py` installs a seccomp filter on the confined
process tree and runs a supervisor outside it:

* The supervisor decides every `connect`, `bind` and `listen`. It copies the
  socket and the address and makes the call itself on its copy, so a thread
  that changes the address after the check gains nothing.
* For a registry-only process, an internet connection is made only to the
  proxy's exact address and port, or to a loopback address where every
  listening socket that could take it belongs to a process of the same tree.
  Not another loopback port, the local resolver (`127.0.0.53`), Haskap's own
  services, or a private, link-local, CGNAT or public address. A process with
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
  the process tree goes with it. Without seccomp user notification the process
  does not start; it never falls back to an open network.

### What the allow-list proxy enforces

`terminal_net.AllowListProxy` serves registry-only processes and checks:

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
* A loopback server of a confined process is kept from other confined
  processes, not from programs outside Haskap's confinement on the same
  computer.
* Loopback ownership is checked at `connect` time: a socket handed to another
  process, or a port shared with `SO_REUSEPORT` after the check, is not told
  apart.
* A Unix socket that something else creates beneath the process's own places is
  reachable.
* Looking up an interface by name (`if_nametoindex`, a scoped IPv6 literal)
  needs a datagram socket and fails in registry-only and no-network processes.

**What coding agents keep between runs.** A coding agent's sessions and what it
remembers of a project are kept in a folder of that project, named after where
your project folder is (or was, when you say that it was moved). A run is given the folder of its own project alone: it
can neither read nor change another project's, nor what Haskap notes beside
them.

What an agent keeps about you is for all your projects, because that is what it
is for. Text can pass from one project to another there: a run on a project you
do not trust could write in it, and an agent would read it in your next project.
These keep such notes:

* **Hermes Agent:** all it learns, its skills, its scheduled jobs and its past
  sessions.
* **Claude Code:** what its agents with `memory: user` note.
* **Qwen Code:** its memories about you, and its own set-up that its Commands
  change.
* **Gemini CLI:** what it remembers of you (its own GEMINI.md).
* **goose:** the apps it made and what it notes of your projects.
* **jcode:** what it remembers with the scope "global", and the wake-ups it set.
* **OpenHands**, with `tools: tom`: its Tom agent's profile of you.

The outcome of a run names what is new, changed or gone in these places once it
is over, in a few short lines (`adapters/_shared/passed_on.py`): read them after
a run on a project you do not trust, and take away what should not stay: in
Settings > Memory, or, where that does not list it, by telling the agent in a
run to forget it or in its folder under `entry-homes` of Haskap's data folder.
Hermes Agent and Qwen Code write in theirs while they work, so
what another of their runs wrote meanwhile is named too. Where a run left more
than Haskap looks at, or something it cannot read, the outcome says that. Not named: Hermes
Agent's past sessions, Qwen Code's set-up and jcode's wake-ups.

What was kept while all projects' was in one place is copied to the project it
names, and stays there too. What names none is given to no run by itself and
stays on your disk: an older chat of Aider's than a project's last one (its id
brings it back), benchmark runs of mini-swe-agent and the lines typed in its
terminal until then, Codex's memories of all projects together (it makes them
again from the project's own sessions), and what a Claude Code plugin kept when
more than one project may have used it (the run says where that is).

Haskap reads and splits the databases these agents wrote in a process of its
own, on Linux in a sandbox with no network that sees only a copy or a second
name of that database, and its time and memory end.

### Crews

Crews ([crews.md](../guides/crews.md), `harness/crews/`) is off unless the owner turns it on, which
takes the owner's password and a code emailed to the owner's address (the same check as a
password change; a code started for one is never accepted for the other). Haskap then listens
with Iroh (QUIC with TLS 1.3, each Haskap identified by an Ed25519 key kept in the settings
folder, mode 600, which no jail is shown). Nothing a run starts can reach it.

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
  50,000 files). It runs there as any run does, in that Haskap's jails, on that person's own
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
  Haskap only through the host's own run, as any of its steps (its own jails and connections).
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

**Provider keys.** Requests on an API key go through the model proxy
(`harness/runtime/proxy.py`), which holds the keys. An entry, or Haskap's own
agent on a connection that is not a plan (`harness/haskap_agents/gateway.py`),
gets a grant token that means nothing outside the proxy that issued it. Every
request the proxy forwards is logged in the run's `proxy.jsonl`. Work started
from the page uses the key saved in **Settings > Models**
(`provider-keys.json` in the settings folder, mode 600, hidden from every
jail), never a key exported in a shell. The page never receives a key back,
only its first characters and last four, and saving a key sends nothing to the
provider. A disconnected connection is not revived by a key exported in the
shell until a key is saved or the account signs in again
([providers.md](../models/providers.md)).

**Plan sign-ins.** Claude Code, Codex, Kimi Code CLI and GitHub Copilot CLI
keep their sign-ins in Haskap's own folders for them, which no other jail is
shown. When one of them runs Haskap's own agents, it runs in a bubblewrap
sandbox of its own with an empty home; its own tools are turned off and its
only tools are Haskap's, served over MCP. Haskap writes the runtime's
configuration and ignores instructions, hooks, skills and plugins planted in
its home or working directory. The page receives the account's email, plan and
status, never a token. Organization-managed Claude Code settings still apply
inside Claude Code's own sandbox.

When a plan's client runs as a catalog entry in a run, it holds only the run's
grant and reaches its plan through Haskap's proxy, with one exception: Claude
Code on the Claude plan, on this computer, uses its own sign-in, so the folder
holding it (`state/claude-code/signin`) is bound into its jail, where commands
it runs could read it or change it: a run could end your sign-in there, or put
another account's in its place. The folder also holds the sign-ins you made in a
run to its remote tool servers and the secrets you gave a plugin. Haskap keeps
those for each project apart (`harness/subscription/tool_signins.py`) and puts them
there only while a run on that project is at work. Haskap's own sessions are not
shown them. While runs on two projects are at
work at once, each could read and change the other's, and one that both projects
have under the same name is the first run's until it ends: the second run uses that
account meanwhile, and its outcome says so. A sign-in that is changed then goes to the
project that had it when it was only renewed. When both projects have one and
Haskap cannot tell in which run it was changed, each keeps what it had, and both
outcomes say so. When neither had one, a new sign-in could be of either: both runs can
use it until they end, and no project keeps it until you say whose it is. Both outcomes say
so, and Haskap asks you on the page of each project's next run. A run can also end the
other project's sign-in; that project's outcome says so, and you sign in again. What a run on an untrusted project puts in place of another
project's sign-in while both are at work can still pass for a renewal, and it
lasts: that project's later runs would use an account somebody else chose. Claude Code
keeps the sign-ins to tool servers in one file with the sign-in to Claude itself,
which every run must share, as a renewal in one run ends the one the others hold; so
Haskap cannot give each run a file of its own. Run an untrusted project while no
other project's run on the Claude plan is at work. To clear such a sign-in, sign out of the
server in Claude Code's terminal in that project (`/mcp`) and sign in again;
disconnecting Claude in **Settings > Models** forgets those of every project. Those made before
Haskap kept them apart go to the project when it is the only one you had; otherwise they are
put aside, and you sign in again once in each project. The folder holds nothing else. Claude Code's
configuration, which can name programs to start, is each run's own; the one of
Haskap's own sessions and the one of the sign-in in your terminal are folders no
run can write (`harness/subscription/signin_home.py`). Before Claude Code next
starts, Haskap takes out of the stored sign-in what is none of these, such as a gateway that would be sent every prompt. Its jail reaches only
Anthropic. On a machine its sign-in stays on this computer,
and Haskap's proxy sends its requests with the plan's access token
(`harness/subscription/claude_relay.py`).

**GLM Coding Plan key.** The key is given to one Claude Code process only, as
`ANTHROPIC_AUTH_TOKEN`, never to a run, a tool or an entry. That process has
its own configuration folder, never reads the Claude sign-in, and runs in a
sandbox whose only way out is an allow-list gate to Z.ai's coding endpoint.

**GitHub token.** The token is never visible in a jail. **Disconnect** deletes
the stored token and records the disconnection, so neither that token nor an
exported `GITHUB_TOKEN` is used again until you connect. Every holder re-checks
before it sends the token (`harness.github.auth.require_current`), so
publishing, fetching, cloning and the repository list are refused without a
request reaching GitHub. Haskap does not revoke the token on GitHub; delete it
in GitHub's token settings.

## Limitations

### Platforms

Verified on one computer: Ubuntu 26.04.1 LTS, x86_64, kernel 7.0, bubblewrap
0.11.1, Landlock ABI 8, with seccomp user notification and unprivileged user
namespaces. `make sandbox-check` prints this machine's versions beside the
verified ones.

Supported but not verified: other Linux x86_64 systems, and Linux ARM64
(aarch64) systems, with kernel 6.12 or later (Landlock ABI 6), bubblewrap and
unprivileged user namespaces. On such a host a tool may need an `/etc` entry
the allow-list lacks.

macOS (the Mac app, alpha): jails are Seatbelt policies. macOS has no network
namespace and no check of each program a process starts, so an entry that needs
one of those, a display, containers, a GPU, the public web or interception is
refused there, or runs in the optional Linux VM. Apple has deprecated
`sandbox-exec`; Haskap tests it at startup and refuses to run commands without
it ([macos.md](../install/macos.md)).

Windows: experimental; run on a Windows 11 PC (x64), not yet on Windows 10 or on Windows
on Arm ([windows.md](../install/windows.md)).

Refused rather than run with weaker confinement:

* Linux kernels with Landlock below ABI 6 or without seccomp user
  notification, and hosts that forbid unprivileged user namespaces (bubblewrap
  cannot start).
* Systems whose basic tools are installed outside `/usr` (Nix, Guix): a jail
  shows only the system places of its allow-list.

Unsupported and not tested: WSL, containers that run Haskap, and processor
architectures other than x86-64 and ARM64. The confinement has aarch64 syscall
numbers, but it has not been run on Linux ARM64.

Known restrictions: snap-installed commands do not run in a jail, and the host's
pip and uv configuration is not read.

### Git

Haskap's git (`harness/runtime/host_git.py`) needs git 2.45.1 or later. It
relies on settings that keep a repository from naming a command to run:
`core.hooksPath` and an empty `credential.helper` (git 2.9),
`protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false`
read as off (2.36), `GIT_NO_LAZY_FETCH` (2.45.0), and upload-pack's refusal to
lazily fetch with the local-clone ownership check (CVE-2024-32004, 2.45.1). A
git that reports an older version, or none, is not run: git calls fail with the
reason. A distribution's older git with the fixes backported is refused as
well. Ubuntu 26.04's git (2.53) is recent enough. Where the computer's git is
older (Ubuntu 24.04 has 2.43), `./setup.sh` builds git 2.53.0 from its source
tarball, checked against the sha256 in kernel.org's signed `sha256sums.asc`,
into its own folder under the toolchains folder (`harness/runtime/own_git.py`).
Haskap's git calls then run that build, which is version-checked as any git is,
and https remotes use libcurl with the system's CA certificates. Sources: git's
release notes (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1, 2.39.4) and the git,
git-config and git-upload-pack manuals on git-scm.com.

**Submodules.** Every git call of Haskap's pins `diff.submodule=short` and
`status.submoduleSummary=false`, so reading a change never starts git inside a
submodule, and a diff driver or other command that a submodule's own
configuration names does not run. A moved submodule shows as its old and new
commit ids (`tests/security/test_git_submodule_diff.py`). Haskap never asks git
to fetch or update a submodule. What a submodule contains is not reviewed or
checked.

**Publishing records.** The publishing journal, the approval decisions and the
record of the checked change are protected only by the file permissions of the
run's folder, which no jail is shown. They are not signed. Before each
publishing step Haskap reads the checked change, the branch and the remote
again.

### Other limitations

**A jail reduces risk; it is not absolute isolation.** This applies to built-in
entries and saved agents alike. A saved agent cannot get more access than its
host agent, but its instructions can make it use that access badly, for example
to write poor code in its copy or to give a wrong account. The checks, the
independent review and your approval are there for that.

**Haskap's checks of a change can read much of your machine.** The test suite
of a change and a project's package installs write only their own folders,
reach only what their network permission allows, and cannot read Haskap's
folders or the credential files listed in
[Confinement of Haskap's own processes](#confinement-of-haskaps-own-processes).
They can read the rest of what your account can read, such as your other
projects, because a test suite needs the toolchains installed in your home
folder. The test suite is code that an agent may have written. A credential
kept anywhere else is not covered.

**git in a working copy reads only that copy.** A repository can name programs
that git runs on its files (filters, `textconv`, diff drivers). In a repository
an agent can write, they run confined and read the repository, the system's
folders (`/usr`, `/etc`, `/opt`), Haskap's toolchains and your own list of
ignored files (`~/.config/git/ignore`), and nothing else of yours: no other
project, no terminal and no variable of your session. A filter program that is
only in your home folder does not run there. A repository whose `.git`, or whose
borrowed objects, are in a folder Haskap did not make for it is refused, with
that folder's name. git in your own repository, which no agent can write, reads
what you can. What such a program can still see on Linux is which programs you are
running and their command lines, as every program of your account can.

The same holds where steps that ran at the same time, a race's two attempts or a
team's work are brought together. Haskap keeps snapshots of the copies in
repositories of its own; the git that looks at a copy can add objects there, never
settings, and Haskap writes those settings anew before each use, so no program
that a copy names is started by a merge (`harness/host/route_copies.py`).

**What is copied into a run is visible to its entries.** The run's copy of a
Git repository holds its committed files, including a secret-like file that git
tracks. A folder that is not a Git repository is copied without the files that
look like secrets (the gate's `secret_paths`: dotenv files, keys, certificates,
`credentials*`, `.ssh` and `.aws`), the credential paths of
`sandbox.secret_paths` and Haskap's own folders when they sit inside it, and the
run names what it left out (`harness/host/cli.py`); a secret under another name
is copied. The secret scan
checks the change, not what the copy already held. It reads every changed file, also one Git calls
binary: a file that is mostly text is shown to the reviewers and counted like any other, and one
that is not (a picture, a program) is searched for keys in pieces and named to them as changed
(`harness/runtime/changed.py`). A key inside a compressed file is not found.

**Retrieved content is untrusted.** A dependency's README, a web page or a
remote error message can contain instructions. The jail bounds where an
injected instruction can write and what it can reach. Nothing bounds what an
agent can be persuaded to write inside its own working copy, which then goes
to the checks and the review like any other change.

**Reviewers from few model families correlate.** With two or three families
connected, every reviewer of a change comes from the few families that did not
make it, so their verdicts correlate.

**An outage leaves a change unreviewed.** If no model of another family is
connected or usable, the change is marked not reviewed, and only you can
approve it.

**Spending and request limits have edges.** What Haskap cannot limit is in
[billing-and-limits.md](../models/billing-and-limits.md#what-haskap-cannot-limit).

**A pinned version can have known vulnerabilities.** A pin keeps a program
identical; it does not keep it free of flaws found later. GitHub's dependency
alerts list such vulnerabilities in the lockfiles of this repository: on
2026-12-07, 200 (7 critical, 102 high), nearly all in npm packages that catalog
entries depend on. Haskap limits what an exploited dependency can do:

* It runs inside its entry's jail: it writes only the run's own places, cannot
  read your credentials, Haskap's data or your other projects, and reaches only
  the hosts its entry's manifest names.
* It never holds a real key. The entry gets a short-lived grant that only
  Haskap's model proxy accepts, with its spending and request limits.
* Its commands go through the risky-command check, and what the run makes goes
  through the checks, the review and your approval before it reaches your
  project.

What this does not cover: a flaw in Haskap's own process, in bubblewrap or in
the kernel; and harm inside the run, such as a wrong or corrupted output, which
the checks and the review are there to catch. Haskap's own dependencies
(`requirements.lock`, the desktop app's) are moved in Haskap releases; an
entry's are moved with a new pin of the entry, faithful to its upstream, and its
tests run again.

**Locks are local.** Haskap's locks use `flock`, which does not coordinate two
computers that share one data folder.

**The audit log is not tamper-evident.** `audit.jsonl` is append-only with an
fsync per line, which survives a crash but not an edit.

**Remote use depends on your gateway.** The generated Caddy configuration serves
HTTPS with its own certificate authority, requires a device certificate in the
TLS handshake and refuses non-private addresses after it; the host firewall is
the real perimeter. A device certificate and a device session are bearer
credentials in that device's certificate store and browser storage. Haskap is
not meant to face the internet
([remote.md](../install/remote.md#https-gateway)).

**One owner.** The UI is designed for one person. The email code is only as
strong as the owner's mailbox and the mail account that sends the codes: protect
both ([access.md](../install/access.md)).
