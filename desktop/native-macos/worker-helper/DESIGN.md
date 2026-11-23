# Native worker identity boundary

Status (November 2): **optional; implemented, not installed on any machine,
and never required.** The owner's rule is no sudo or root install of any
kind, so this helper is no longer the path to Mac agent runs and the app,
doctor and launcher never suggest installing it. It stays in the repository
as an optional component: if someone installs it and it verifies, native
readiness may use its worker slots for the one gap below; nothing requires it.

Native readiness is decided by the same-user Seatbelt controls
(`macos_sandbox.available`). On macOS 27 every one of them passes, including
KERN_PROCARGS2/KERN_PROCARGS (other same-user processes' argv and
environment), which `macos_seatbelt.PROCESS_INFO_RULES` close: the
process-info deny and the `kern.procargs` sysctl prefix together. So native
agent runs are ready on the same-user boundary with no helper. See
docs/macos-electron.md ("Same-user process visibility", removed from the docs in
commit 59c2a353; read it there with `git show 59c2a353^:docs/macos-electron.md`) for the
experiments. The helper would only matter if the argument controls
failed again. Workspace staging into worker run roots is built (below) and
tested as the same user only.

## What is implemented

| Part | Where |
| --- | --- |
| Slot/identity model, launchd and config rendering, installation verification, owner-side leases, in-slot kernel controls, readiness | `harness/runtime/macos_worker.py` |
| Fixed non-root slot launcher (runs as the slot UID, on demand) | `launcher.py` (installed as a root-owned copy) |
| Installer / uninstaller (root, journaled, idempotent, `--dry-run`) | `install.py`, `install.sh`, `uninstall.sh` |
| Tool launches inside a leased slot with the same per-tool policy | `macos_exec.Service(worker=lease)` |
| Workspace staging into the lease's run root and validated return | `harness/runtime/macos_staging.py` |
| Readiness gate | `macos_sandbox.available`: same-user controls; `macos_worker.readiness` only when the helper is installed |
| Native Codex workflow sessions gated on the same readiness | `harness/subscription/native_codex.py` (`readiness`) |
| Tests | `tests/native_runtime/test_worker_identity.py`, `test_worker_staging.py`, `test_worker_venv.py`, `test_codex_worker_slots.py` |

Optional install, only for someone who chooses a privileged install (the
Haskap owner's machines do not; nothing in the app asks for it), from the
repository root (review the plan first):

```bash
desktop/native-macos/worker-helper/install.sh --dry-run
sudo desktop/native-macos/worker-helper/install.sh
```

Remove: `sudo desktop/native-macos/worker-helper/uninstall.sh` (add
`--remove-worker-data` to delete leftover run data; without it, uninstall
refuses while data remains). `/usr/bin/python3 -I install.py status` prints the
verification result without changing anything.

What the installer creates, all recorded in
`/Library/Application Support/Haskap/WorkerHelper/journal.json`:

- groups and hidden users `_haskapw1`, `_haskapw2` (free IDs in 460–499; shell
  `/usr/bin/false`, home `/var/empty`, password `*`, no supplementary groups).
  An account, group, file, directory or job it did not journal is a refused
  collision, never repurposed;
- root-owned `WorkerHelper/` with `launcher.py`, `tool_probe.py` (a copy of
  `harness/runtime/macos_tool_probe.py`), `config.json` and `run/`;
- `Workers/slotN`, `root:_haskapwN` mode `1770`, with two inheritable ACL
  entries: the owner (to stage and collect run files) and that slot only;
- `/Library/LaunchDaemons/com.haskap.worker.slotN.plist`, bootstrapped into the
  system domain: the slot's `UserName`/`GroupName`, `InitGroups` false, an
  owner-only (`SockPathOwner`, mode 0600) Unix socket, and no `RunAtLoad`,
  `KeepAlive`, Mach services or login items. Nothing runs until the owner
  connects.

The launcher interpreter is the root-owned Command Line Tools Python 3.9; the
installer checks that its whole path is root-owned and not writable by others.
Re-running the installer changes nothing when nothing changed; when a file
changed it boots the jobs out, replaces the files atomically and bootstraps
them again. Each creation is journaled as soon as it succeeds, so a failed
install can be reversed with the uninstaller.

### Run protocol as built

The owner connects to a slot's socket. The launcher refuses to start unless its
real/effective UID and GID are exactly the slot's (never root or the owner) and
it has no supplementary groups. It accepts only peers whose `LOCAL_PEERCRED`
UID is the installed owner. Frames are length-prefixed JSON; stdio and the
attestation pipe travel as `SCM_RIGHTS` descriptors.

1. `hello` reports protocol, slot and UID; the owner refuses a mismatch.
2. `begin` binds the slot's only lease to this connection. It first ends any
   leftover process of the slot UID (from a crashed launcher) and quarantines
   the slot if any survive, removes stale run folders, then creates a fresh
   `run-<random>` root (0700) with `work/` and `proofs/`.
3. `launch` requires the lease, a fresh deny-default child Seatbelt policy
   (setsid/setpgid denied, no trusted-outer grants), a bounded argv/env and a
   cwd inside the run, then runs `sandbox-exec -p POLICY …` in a new session.
   `macos_exec.Service` builds that policy with the unchanged
   `macos_seatbelt.profile`, requires every grant to lie in the run root (or
   fixed system places), and keeps the existing one-use-pipe tool attestation.
4. `signal` sends INT/TERM/HUP/KILL to an owned tool's group only.
5. `end`, or a broken connection, revokes the lease first, kills each tool
   group, then sends `kill(-1, SIGKILL)` as the slot UID until the kernel lists
   no process of that UID, removes the run root and releases the slot. If
   anything survives, the slot stays quarantined. The UID-wide kill refuses
   unless the process is exactly a dedicated slot UID that is neither root nor
   the owner.

### Readiness as built

`macos_sandbox.available()` still runs the unchanged same-user Seatbelt probe;
any failure other than the known host-argument one refuses. It then requires
`macos_worker.readiness()`:

1. the installation verifies: root-owned files and parents, journaled hashes
   equal to this source, accounts and groups as journaled, no admin
   membership, slot folders and launchd descriptions exactly as rendered,
   owner-only sockets present, at least two slots;
2. `macos_seatbelt.CONTROL_CODE`, the same control program as the same-user
   probe, runs as slot A under a per-tool policy against an owner-UID fixture
   and a fixture running in slot B. Every same-user expectation must hold, plus
   `peer_arguments`, `signal_host` and `signal_peer` denied, and the reported
   UID must be slot A's. KERN_PROCARGS2 must fail for both fixtures;
3. `STAGED_WORKSPACES` is true (it now is: the broker stages every tree a
   tool request names, see below). This flag never makes readiness pass on
   its own: items 1 and 2 still decide. On a Mac without the helper the
   helper is not consulted or mentioned; the doctor reports the same-user
   result (READY on macOS 27). The desktop
   shows a fixed, path-free explanation for each refusal, never an install
   command.

`run_supervised` leases a slot only when the helper's configuration exists and
`readiness()` passed. If an installed helper does not verify, the run needs the
same-user boundary to pass every control by itself, or it is refused; it never
falls back to anything weaker. The slot launcher refuses a child policy
without `PROCESS_INFO_RULES`, so an installed helper must be reinstalled to
pick up the new launcher bytes (its verification fails until then).

### Workspace staging as built

The engine is unchanged: it still creates candidates, snapshots, check trees
and SDK editor/terminal working trees at the owner's real paths, and the
orchestrator (owner UID, trusted outer Seatbelt) still reads and reviews them
there. The translation happens at the broker boundary, in
`macos_exec.Service` with a lease, using `macos_staging.Workspace` rooted at
`Lease.work/stage` (0700):

1. Each tool request is first authorised against the run's grants on the real
   paths exactly as before (`Service._checked`).
2. Every writable, readable and protected path it names, and its cwd, is
   mapped to a copy beneath the stage. The topmost requested path becomes one
   staged tree; later requests inside it reuse that copy (an outer request
   absorbs inner trees once no tool uses them). argv elements, environment
   path lists (`PATH`, `HOME`, `TMPDIR`, ...) and hidden paths are translated
   with it. A cwd the request does not grant becomes an empty directory.
   A path embedded in one argument (`--opt=/path`, `-X/path`, `-X=/path`,
   `key=/path`, and `key=/a:/b` lists whose elements are all absolute) is
   authorised before it is rewritten: its real path (links and `..`
   resolved) must lie under one of the request's already-checked grants
   (`_under` on whole components, so `/proj-evil` is not `/proj`), never in
   a hidden, excluded or staged-workspace place. A value whose option name is
   a known output (`-o`, `--output`, `--outdir`, `of=`, `--junitxml`, ...)
   needs a write grant and may not name a protected or runtime input;
   any other is checked as a read, may name a worker-readable system place
   (left as it is) or a runtime input (staged read-only). Anything else is
   refused (`StagingError`), not passed through. Relative values, URLs
   (`://`), multi-line arguments (scripts) and arguments that do not match
   these forms are left unchanged, as relative whole arguments are; the
   per-tool Seatbelt policy still decides what a tool may actually reach, so
   a write option the list does not know meets a read-only staged tree.
3. Read-only inputs a worker UID cannot traverse are staged only when a
   request names them: the fixed readable places of `default_readable()`
   are split into world-readable system places (kept as they are) and owner
   places such as the Haskap source, which are copied read-only
   (without `__pycache__`); a write grant into one is refused. Python venvs
   are handled separately (see "Python venvs in a slot" below). The worker policy gets only the system places as its fixed
   readable set (`macos_seatbelt.profile(defaults=...)`), never an owner path.
   Nothing is granted by owner-path ACLs or by loosening owner permissions.
4. Never copied: the run's credential denials and masked places, the
   broker's key, socket, request and proof files, special files, and any link
   that leaves its tree (a link to a worker-readable system place, such as a
   venv's interpreter, is kept). Links are never followed: every directory is
   opened with `O_NOFOLLOW` from `/` down. A grant that names the stage
   itself, a home folder or one of its parents is refused. Size limits:
   250,000 entries and 8 GiB per tree.
5. Staged files are owner-created with mode 0600/0700 (0700 directories); the
   slot reaches them through the run root's inherited ACL, and its own new
   files carry the owner's inherited entry.
6. Results return only from the owner process, three-way against the state
   recorded at the last transfer: before each chunk of a tool's output is
   relayed (so what the owner side reads after a reply already holds the
   tool's changes; rate-limited for large trees), after the tool ends, and
   once more after every tool ended, before the lease is released. A return
   is validated as a whole before anything is written: no special file, no
   link (changed or not) that resolves outside its tree or through an
   owner-only entry, no change to a protected input, no removed tree root,
   and no path the owner side also changed. Owner-side writes go through
   `O_NOFOLLOW` directory descriptors into temporary files that are renamed
   into place; owner entries that were never staged are left alone. A refused
   return fails the tool (`staged results were not returned: ...`), leaves the
   owner's tree as it was, and a run with unreturned results exits non-zero.
7. Nothing from a candidate is executed to transfer it. The existing
   snapshot, review, final-check and Git approval flows read the owner's trees
   as before; publishing remains a separate, explicit owner-side approval.
8. `Service.close` removes the stage; the launcher then removes the run root
   when the lease ends.

### Python venvs in a slot

A venv's `bin/python` links to a base interpreter and its console scripts
carry the venv's absolute path in `#!`, so a venv in the owner's home, or one
built on an interpreter that lives there (a uv-managed Python under
`~/.local/share/uv`), cannot run as a worker UID. `macos_venv` (used by
`macos_staging.Workspace`) relocates venvs instead of granting anything:

1. A venv (a directory with its own regular `pyvenv.cfg`) is never part of a
   staged tree: tree scans skip it on both sides, so the owner's venv is not
   copied in with a candidate and nothing a tool puts in a directory with a
   `pyvenv.cfg` is ever returned.
2. It is relocated only when a request names it: a whole argument
   (`.venv/bin/python`, `.venv/bin/pytest`; the last component is not
   resolved, so the interpreter link still belongs to its venv), a
   non-output embedded argument, a grant inside it, or an environment path
   (`PATH`, `VIRTUAL_ENV`). The venv must lie inside the request's
   already-checked grants or a runtime input; otherwise the value is left as
   it was and nothing is copied. A write grant or output argument inside a
   venv is refused (`worker tools cannot write a Python venv`).
3. Planning reads `pyvenv.cfg` and the `bin/python*` links without running
   anything. The base interpreter (its real path) and its standard library
   (`<prefix>/lib/pythonX.Y/os.py`) must be in a worker-readable system place
   the worker policy already grants (`split_defaults` system places: Homebrew,
   Command Line Tools, or the python.org framework or bundled runtime the
   broker itself runs on, when outside the home). If the base is inside a
   bundled runtime (`RUNTIME-MANIFEST.json`; the parent of the broker's
   `sys.base_prefix` or a development `desktop/electron/staged/runtime`), the
   manifest's digest must match its entries and the interpreter and
   `libpython` must match their sha256 (as `runtime_manifest.cjs
   verifyInterpreter` does on every app start). A bundled runtime that is only
   in the owner's home (a development build) is copied: `python/` minus
   `site-packages` (included only for a venv with
   `include-system-site-packages = true`), every file checked against the
   manifest sha256 while it is copied, links only relative and inside
   `python/`. Any other base interpreter only in the owner's home is refused
   with that reason, which reaches the caller as `Native execution refused: a
   Python venv's base interpreter is only in the owner's home ...` (staging
   refusals now report their fixed, path-free reason instead of only
   `StagingError`). A venv refused while only named in the environment leaves
   the variable as it was instead of failing the tool.
4. The copy (`stage/venvs/vNN-<key>/<name>`) is made through `O_NOFOLLOW`
   descriptors, without `__pycache__` or excluded places. Links that do not
   resolve inside the venv are dropped; `bin/` links to the base interpreter
   point at the worker-readable interpreter. `pyvenv.cfg` `home`/`executable`
   are rewritten and `command` is dropped; the venv's old path is rewritten in
   `bin/` scripts, and a `#!` line whose new path has whitespace (slot run
   roots are under `Application Support`) or is long becomes pip's `/bin/sh`
   `'''exec'` wrapper. Python derives `sys.prefix` from the copy's location.
   Files are 0400/0500 and directories 0500.
5. The worker policy gets the copy (and any runtime copy) as readable places
   only; neither is under a write grant, and they belong to no tree, so
   copy-back can never return them.
6. Cache: per Workspace, i.e. per lease run root, never shared between slots
   or runs. The key is a sha256 of the owner venv's metadata (names, kinds,
   sizes, mtimes, modes, link targets), its path and the plan; an unchanged
   venv is not copied again, a changed one gets a new copy and the old one is
   removed once no running tool uses it. Before every reuse the copy is
   re-scanned and must match the snapshot taken when it was made, including
   inodes and ctimes (which a writer cannot restore); a mismatch refuses the
   request (`changed after it was copied`). A verified runtime copy is cached
   the same way by manifest digest. Everything is removed with the stage.

### Native Codex workflow runs

Codex runs take the same route as native Claude and GLM runs: the model
client stays in the owner UID, and everything the model does to a workspace
runs in a leased worker slot.

1. `codex_runtime.AppServer.start` (native) first calls
   `native_codex.require_ready()`: `macos_sandbox.available()` (every
   Seatbelt control, the installed helper and every worker-UID control) and
   `macos_worker.routing_enabled()`. NOT READY raises `RuntimeUnavailable`
   with `native_codex.NOT_READY` and the readiness reason before the home is
   written, the model catalog is read or anything is spawned; the plan broker
   reports it as the session's refusal. `native_codex.command` checks again
   before building a policy. There is no same-user fallback.
2. The app-server is the trusted model client. It holds the Haskap OAuth
   token (in its environment only, never on argv), needs the provider's
   network and runs under its own unchanged owner-UID Seatbelt policy
   (`native_codex.command`: private home and empty workdir, the verified
   binary, the interpreter, the scoped tool socket, credential places
   denied). It is deliberately not moved into a slot: a slot UID can read the
   arguments and environment of other processes of that UID (KERN_PROCARGS2),
   so the token would be exposed to the agent tools the slot runs. A slot
   launch also could not carry its policy: the launcher refuses trusted-outer
   grants and the broker gives a tool no provider network (`none`, the
   registry proxy or an approved app's endpoints only).
3. That Seatbelt launch is therefore kept, but it is not an agent execution
   path: shell, exec, patching, code mode, sub-agents, plugins, skills,
   browser/computer use and the rest of `codex_runtime.FEATURES_OFF` are off,
   approval is `never`, the sandbox read-only, and `verify_configuration`
   checks the effective settings and that Haskap's bridge is the only MCP
   server before any model request. The model's only way to act is Haskap's
   MCP bridge -> `ToolServer` -> `confine.command` ->
   `macos_exec.Service(worker=lease)`: the leased slot, staged copies, the
   validated copy-back and the existing review/approval flow, exactly as for
   Claude.

## Verified and not verified

Verified here (macOS 27, Apple Silicon, no administrator action taken):

- slot allocation, collision refusal and journaled reuse; launchd rendering
  (`plutil -lint` passes); installer plans for a fresh install, an idempotent
  re-run, foreign objects and uninstall; the real `install.sh --dry-run`
  changes nothing; a real install without root is refused;
- lease rules with injected process tables: exclusivity, reuse only after all
  processes end, quarantine, leftover cleanup, revocation before cleanup,
  policy/cwd/argv refusal and descriptor mapping;
- the real launcher code, sandbox-exec, descriptor passing and tool
  attestation end to end through `Service(worker=lease)`, **as the same user**
  over a socketpair. This proves protocol and policy wiring only;
- readiness logic; on this Mac (helper absent) native readiness is READY on
  the same-user boundary, and the helper is not consulted or mentioned;
- workspace staging as the same user: layout and modes in a temporary run
  root, exclusions, runtime inputs, refusal of escaping or chained links,
  special files, protected inputs and conflicts on return, root-to-link
  replacement, cleanup, a policy that grants nothing outside the run root and
  worker-readable system places, and a tool run end to end through
  `Service(worker=lease)` over a socketpair whose changes reach the owner's
  tree. Again this proves wiring, not the UID boundary;
- embedded argument paths, as the same user: every form translated, system
  places kept, runtime inputs staged read-only; URLs, relative values and
  plain words unchanged; refusal of `..` and link escapes, `/proj-evil`
  prefix confusion, ungranted absolute paths, list elements outside the
  grants, writes outside write grants or to protected inputs, hidden,
  excluded and staged-workspace places; and through `Service(worker=lease)`
  over a socketpair a tool that reads `--file=` and writes `-o` on the
  staged tree, with its output returned, and a refused escaping request;
- native Codex, as the same user (`tests/native_runtime/test_codex_worker_slots.py`):
  NOT READY refuses with the readiness reason, builds no command, writes and
  spawns nothing, and this Mac (helper absent) is refused by the real gate;
  with readiness patched, a stand-in Codex CLI launched through the real
  `native_codex.command` and sandbox-exec cannot write the owner's workspace,
  its tool call (relayed by a minimal stand-in for `ToolServer`, whose SDK is
  not installed here) runs through the production `confine.command`, the
  macos_exec client and `Service(worker=lease)` over a socketpair on the
  staged tree, and its edit returns to the owner tree; the Codex policy equals
  its previous construction (no extra grants) and the token is in no argv;
- Python venvs, as the same user (`tests/native_runtime/test_worker_venv.py`):
  a real venv made with the current python.org Python 3.14 and a real wheel
  installed offline by its own pip, relocated and run directly and through
  `Service(worker=lease)` over a socketpair under the per-tool Seatbelt
  policy: it imports the package, `sys.prefix` is the copy, the console
  script runs through the `/bin/sh` wrapper (the test run root contains
  `Application Support`), a write into `sys.prefix` is denied, the tool's
  other output returns and the owner venv is unchanged; the policy grants
  nothing outside the run root and system places and never writes the copy;
  cache reuse (same inode), re-copy after an owner change, refusal of a
  tampered copy; no relocation outside the grants; dropped escaping links
  (including a `same/..` chain); venvs never staged or returned with a
  writable tree; refusal for a home-only interpreter (a fake one, and a real
  uv-managed Python 3.12 venv on this Mac, also end to end); a fake bundled
  runtime copied with manifest checks and refused when a file, the
  interpreter or the manifest digest differs. Once, opt-in
  (`HASKAP_TEST_BUNDLED_RUNTIME`), a venv on a real staged bundled runtime
  (Python 3.12.16, in the owner's home) ran from its verified copy (about
  one second of copying), without the Seatbelt wrapper.

Not verified (needs the installed helper or later work):

- everything that depends on a real worker UID: launchd socket activation with
  `UserName`, the ACL layout, the in-slot KERN_PROCARGS2 and other controls,
  and `kill(-1)` revocation. The `InstalledBoundary` tests cover these and skip
  until the helper is installed;
- the installer, update and uninstaller actually run as root;
- staging under a real worker UID: the ACL-based access to owner-created
  staged files, worker-created files returning, and the installed staged-run
  test (`test_worker_staging.InstalledStagedRun`, skipped until installed);
- XPC with code-signing requirements (see below), a bundled immutable
  runtime, and a real workflow through slots;
- native Codex with the real pinned binary, the real `ToolServer` and a real
  worker UID (`test_codex_worker_slots.InstalledCodexRun` skips until the
  helper is installed), and a real ChatGPT workflow.

Known staging limits: Unix sockets the orchestrator serves in its private
folder (browser sessions, plan brokers) cannot be reached by a worker UID, so
tools that need them do not work in a slot yet; paths inside a shell script
(`sh -c '... /path ...'`), other embedded forms (`-DNAME=/path`,
`-Wl,-rpath,/path`) and relative embedded values are not translated (the
Seatbelt policy still confines them); an option whose value is any
ungranted absolute path, including a harmless one such as `--prefix=/opt/x`,
is now refused. Tools still see staged paths in their own output: relayed
stdout/stderr is not mapped back, because a byte rewrite could corrupt binary
output (an archive or build product written to stdout that embeds a staged
path) and a path split across relayed chunks would need output held back,
delaying interactive prompts. A venv whose interpreter exists only in the
owner's home and is not the manifest-verified bundled runtime is refused
(recreate it on a system or the bundled Python). Venvs are read-only in a
slot: `pip install` into a project venv fails, and a venv a tool creates is
not returned. Editable installs and `.pth` entries naming owner paths are not
rewritten (those imports fail in a slot). The venv cache lasts one lease run,
so each run still copies each venv it uses once, and a development bundled
runtime once (about 80 MB without `site-packages`); staging a large
repository also costs a copy per run.

### Deviations from the proposal

- **Unix socket with `LOCAL_PEERCRED`, not XPC with code-signing
  requirements.** The peer is authenticated by UID (owner only) and the socket
  is owner-only in a root-owned folder. Any owner-UID process can therefore
  use the helper. That grants nothing the owner does not already have (workers
  are less privileged), but it is weaker than an exact signed-peer requirement
  and must be replaced before a signed release.
- **System Python 3.9 (Command Line Tools)** instead of a bundled relocatable
  runtime. A Command Line Tools update that moves the interpreter makes
  verification fail until the installer is re-run.
- A slot owns the files it creates and could remove the owner's inherited ACL
  entry from them. That only denies the owner its own run's results; promotion
  must fail closed.

The original proposal follows; where it differs from the above, the sections
above describe what was built.

## Why this is needed

The current native prototype confines files, networking and process-group changes
with Seatbelt. Its actual negative control still shows that a target can read a
fresh same-user fixture's command-line arguments with numeric `KERN_PROCARGS2`.
Denying sysctl names and the tested syscall filters did not stop that read.

Apple's current [XNU argument handler](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/kern_sysctl.c#L1253)
checks the target UID against the caller UID. Its code-signing restriction for
environment variables does not make same-user arguments private. A different
worker UID is therefore a concrete kernel boundary to validate, rather than a
claim that another profile string fixes the existing test.

The proposal adds that identity boundary around target-controlled execution. The
Electron UI, accounts, planner, model clients, approval decisions and publishing
credentials remain in the owner's app processes. No VM is involved.

## Minimal service model

Use a small pool of non-login worker identities, one per concurrently active run.
Start with two slots; queue additional runs. Each slot has a dedicated UID and
primary group, no password, no interactive login shell, no administrator group,
and no access to the owner's home. Do not recycle a slot until every process from
its previous run has ended and its execution lease has been revoked.

Run the fixed native launcher as its slot's UID through a launchd job's `UserName`
setting. The launcher does not run as root and accepts no root command. Root is
needed only for installing/removing the identities and root-owned files. Separate
UIDs between active runs preserve the outer Linux PID-namespace separation;
per-tool Seatbelt profiles still enforce each role's filesystem permissions.
If policy later requires argument privacy between roles inside one run, UID
allocation must be per role domain instead, with an explicit scheduling design.

Use on-demand service activation, not `RunAtLoad`, `KeepAlive`, login items, or an
automatic app startup. The user still chooses Start Haskap. Closing/stopping the
runtime revokes leases and ends its workers. Installing this helper never starts
or modifies the retained stopped Linux VM.

All launcher binaries, bundled runtimes and launchd descriptions must be
administrator-owned and not writable by the owner app or a worker. The actual
release signing identity, bundle identifiers, supported macOS minimum and
upgrade policy must be fixed before implementing registration. The current
ad-hoc development app is not evidence of a production-ready helper installation.

## Authenticate the app, not a claimed PID

Use XPC with a fixed service name for each slot. Enforce the owner's effective
UID and an exact code-signing requirement for the designated Haskap host process
before accepting messages. The application must enforce the helper's exact
requirement in the reverse direction. Requirements include the release Team ID
and signing identifier; a matching application name, arbitrary signed binary,
bearer string supplied by the renderer, or PID lookup is insufficient.

Apple supplies [connection peer code-signing requirements](https://developer.apple.com/documentation/foundation/nsxpcconnection/setcodesigningrequirement(_:))
for this purpose. Set requirements before resuming connections, and fail closed
when the expected signed peer is absent. A worker child must not authenticate
merely by executing the signed launcher again: the required app signing identity
and effective owner UID must both match.

Keep XPC in a small native bridge owned by the Electron main process. The web
renderer receives ordinary Haskap API results, never the privileged/helper IPC
interface, signing requirements, authorization handles or worker credentials.

## Narrow run protocol

The helper API is a lease-based execution protocol, not a generic administrator
shell:

1. `beginRun`: authenticate the app, choose an unused fixed slot, create a random
   run identifier, install a bounded workspace manifest, and bind the connection
   to that run. The app's existing Start/approval gate must already have accepted
   the workflow and its capabilities. Selecting a worker never approves a run.
2. `launchTool`: accept a run lease, tool kind, bounded argument list, environment
   allowlist, workspace-relative read/write/protected scopes, exact approved
   network endpoints and deadline. Resolve paths relative to helper-controlled
   run roots; reject traversal, symlink escapes and arbitrary host path grants.
3. `stdin`, `signal`, `status`: address only an opaque tool ID belonging to the
   authenticated connection's run. Signals are an enum, not an arbitrary PID.
   Streams and requests have length, concurrency and lifetime bounds.
4. `endRun`: revoke the lease first, stop owned groups while retaining their
   process identities, wait for completion, then release the slot. Broken XPC
   connections take the same cleanup path. Report unresolved cleanup and keep
   the slot quarantined rather than reusing it.

The program vocabulary can include fixed bundled Python/tool workers, selected
system tools and a target command in the staged workspace. Every such process
already runs as the non-login UID and receives its fresh Seatbelt policy before
any target code executes. No request can select a UID, add groups, execute as
root, install packages on the host, change service registration or edit the
helper's files.

Per-tool positive/negative attestations remain actual kernel operations. Check
writes outside the candidate, protected files and aliases, credentials, network,
parent signals, process-group escape, and owner-process argument isolation.
Failure must prevent tool readiness; an IPC reply claiming “sandboxed” is not a
substitute. Preserve the host-side broker's launch/close locking and approved
per-run endpoint allowlists.

## Filesystem and credential mapping

This is the principal redesign, not a one-line `setuid` change.

- The current `macos_exec.Service` uses real owner paths and a private `0700`
  scratch directory. Those grants cannot simply be forwarded to a different UID.
  Its authorization JSON, request directory and socket key stay with the owner
  and must never become readable by a worker.
- Create a root-owned slot parent under a dedicated machine-level Haskap worker
  directory. Give its dedicated worker group only the permissions needed to
  create run children; the worker must not own or chmod the slot parent. Keep
  other users out. Use fresh private candidate/scratch/record subdirectories per
  run. Any owner ACL is scoped to this installation's owner, not everyone or a
  broad shared group. Do not change ownership or ACLs on a person's checkout.
- Stage a sanitized repository snapshot into that run's candidate. Exclude
  owner credentials, untracked secret inputs and remote credentials. Normalize
  metadata and links. A protected regular file with hardlink aliases is refused;
  recursive protected directories need the same check.
- Preserve relative path identity in model-visible tools and translate it only
  at the broker boundary. Candidates, snapshots, checks, SDK editor workers and
  Git operating on agent-written trees all use worker roots. Paths displayed in
  the UI may name the original repository but must not grant access to it.
- Return changes through the existing snapshot/review/final-check and Git
  approval flow. Promotion happens in the owner process only after those gates.
  Never execute hooks, filters or commands obtained from a candidate as the
  owner merely to transfer its results. Publishing credentials stay in the
  owner-side publishing broker.
- Bundle a relocatable, immutable Python/SDK/tool runtime with the helper. The
  current editable Python environment points into an owner's development
  checkout and cannot be treated as a worker runtime. Giving the service broad
  home-directory or Keychain access to make those imports work defeats the
  design.
- Model clients and official Claude/Codex sign-ins stay in the owner UID. Send
  only tool requests and observations across the worker boundary. Do not pass
  API keys, subscription tokens, a Keychain grant, inherited host environment,
  owner model-proxy authority or a provider-runtime directory to target tools.

Browser/application isolation and general command egress remain separate
unsupported native capabilities until their own boundaries pass. Installing a
worker identity does not automatically make those paths available.

## User approval and installation

The app can present one concrete setup action: “Enable native workflows” with an
explanation that it installs a small execution helper and non-login identities,
requires administrator approval, uses no VM, and starts workers only when a run
starts. Show the exact system paths, identities, resource/concurrency policy and
removal behavior in the review details.

Apple's [Service Management registration documentation](https://developer.apple.com/documentation/servicemanagement/smappservice/register())
requires administrator approval before a LaunchDaemon is bootstrapped. Its
[helper migration guidance](https://developer.apple.com/documentation/servicemanagement/updating-helper-executables-from-earlier-versions-of-macos)
also describes approval/status handling. Identity creation is a separate
installer responsibility; registering a service must not be represented as
having created or secured the UID pool automatically.

The installer needs a root-owned journal of exactly what it created. Refuse
colliding account names, UIDs, groups, files and services instead of repurposing
existing objects. Stage and verify signed files before activation. Revoke old
leases and drain workers before any update; a mixed old helper/new app protocol
must fail its version check. Runtime failure or revoked system approval leaves
native workflows unavailable and preserves chat, accounts and existing data.

Rollback stops only this installation's verified workers, unregisters its jobs,
and restores its previous verified helper package. Removal of worker data or
accounts happens only after workers have drained and ownership matches the
installer journal; destructive data removal needs an explicit choice. Do not
remove the existing VM or its tools, owner repositories, sign-ins or app data.

## Required validation before enabling anything

A release candidate needs a real, explicitly approved temporary installation and
negative controls under its actual worker UID. Compilation or a same-user
simulation cannot establish this boundary.

- A harmless owner-UID argv/env canary is unreadable to target code; a fixture
  from another active worker UID is also unreadable. No actual credentials are
  inspected to prove this.
- Invalid signing identity, wrong owner UID, expired lease, replay, forged tool
  ID and replaced app/helper binaries cannot launch commands.
- Original checkout, owner home, credentials, other run records, helper files,
  protected aliases and unauthorized endpoints stay inaccessible.
- A real SDK editor and terminal can modify the staged candidate, run checks,
  return observations, pass review, and stop/cancel without orphaned processes.
- Stopping during launch/attestation, parent crash, app update, approval
  revocation and low-resource failure leave no usable stale lease or reused UID.
- A real workflow reaches its existing final review and Git approval screen;
  publishing remains an explicit, separately authorized action.

## Remaining work before enabling (optional helper only)

Workspace staging (item 2) is built and tested as the same user; the rest
needs the installed helper or later work.

1. Not planned on the owner's machines (no privileged install). Only if
   someone chooses the optional helper: install it, then run the skipped
   `InstalledBoundary` tests and the readiness report (Backend → Check
   backend sandbox, or `desktop/native-macos/runtime/launcher.py --doctor`).
   No opt-in flag is needed: the controls decide, and
   `HASKAP_NATIVE_WORKFLOWS=0` only turns workflows off.
2. Done in source: candidates, snapshots, checks and SDK editor/terminal trees
   are staged into `Lease.work` by the broker and results return through the
   existing review and approval flow; `STAGED_WORKSPACES` is set, so
   `run_supervised` leases a slot per run once readiness passes. Still to do
   under a real worker UID: the staged-run test, then an actual workflow, and
   reaching the orchestrator's Unix-socket services from a slot.
3. Replace UID-only peer authentication with exact signed-peer requirements
   and bundle an immutable runtime before any release.
4. Complete the validation list above, ending in the app-level build, review
   and approval acceptance run.
