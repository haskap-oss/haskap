# Haskap for Mac: Electron and the Linux interface

The Mac Electron build serves the **same `harness/ui/index.html`, page modules,
fonts and assets as Linux**. It does not recreate the interface in SwiftUI.
Theme presets, custom colors, fonts, background effects,
hold-to-arrange gestures, hide/restore controls and layout persistence all use
the existing frontend implementation. The renderer has no Node access or
privileged preload; Chromium sandboxing and same-origin restrictions stay on.

## What works, and what is still being ported

The application window and local authenticated API run on macOS, with **no VM,
Lima, Docker or container startup**. Owner enrollment/sign-in and API access
retain their existing session, email verification and same-origin checks.
Opening the application does not start the backend; click **Start Haskap**.

**Native agent execution is unfinished.** The current engine uses Linux
namespaces, Landlock and seccomp for agent, terminal, editor, Git and browser
isolation. Those checks remain enforced. This Mac build cannot yet run the
complete planner/build/review pipeline without a macOS isolation port. An
Electron package or successful model connection test does not prove that port
is complete. It never silently falls back to a VM or unconfined agent commands.

A Linux VM left by an earlier Haskap build and its data are separate and
untouched; the removal helper can delete a leftover, verifiably stopped VM on
request. Windows/Linux packaging keeps its existing
platform backend and also uses the canonical frontend.

## Native workflow port status

The source includes an experimental native workflow backend. It remains off
in the application launcher while complete app-level build/review/Git approval
validation is unfinished. It does not replace the installed chat path yet.

Individual native tests now cover the outer filesystem boundary, scoped record
promotion, real SDK editor and terminal execution, protected inputs and
cancellation. A live canonical Claude Haskap turn read a disposable
repository successfully. Three complete existing engine fixtures also passed
with simulated agents and real native Git/check execution; their model answers
were scripted, so they do not establish live independent model review.

macOS refuses a second Seatbelt policy inside an existing sandbox. The native
implementation therefore keeps a scoped execution broker in the trusted outer
supervisor. It applies each tool's policy in a separate child and requires a
one-use pipe proof of actual read/write/signal denials before accepting that
child as ready. Tools receive neither the broker authorization file nor its
key. The trusted worker's local model and registry proxies receive exact
per-run loopback ports. Browser isolation and open command networking are still
refused. Native ChatGPT workflow execution still needs its own runtime port.

The backend uses the deprecated macOS `sandbox-exec` interface and tests its
behavior rather than assuming availability. Darwin process cancellation uses
kernel start times and kqueue exit observation; it does not claim Linux's
atomic pidfd signal guarantee. The stopped VM and the installed application
remain unchanged during these disposable-fixture tests.

## Build and install

On macOS, with Node 22.18+ and any Python 3.10+ to run the stdlib-only staging
script (it is not shipped):

```bash
npm ci --prefix desktop/electron
CSC_IDENTITY_AUTO_DISCOVERY=false npm run dist:macos --prefix desktop/electron
```

The output is under `desktop/electron/dist` (set `HASKAP_ELECTRON_OUTPUT` to
build elsewhere). Without a Developer ID the app is ad-hoc signed after packing
(`adhoc_sign.cjs`), so a downloaded copy can be allowed in Privacy & Security
instead of being reported as damaged. If the checkout is in an iCloud-synced
folder such as Documents, point `HASKAP_ELECTRON_OUTPUT` outside it (for example
`~/Library/Caches/haskap-build`): iCloud re-adds Finder metadata to the app,
which codesign refuses. The package is built for the Mac building it (`--arm64` on
Apple silicon, `--x64` on Intel). To build only the unpacked app, use
`npm run pack` instead. Development builds are not Developer ID signed or
notarized. A packaged download exists only when a real artifact link is
provided.

### The bundled Python runtime

The app carries its own Python; it needs no Homebrew, system Python, VM or
apt. `desktop/electron/stage_runtime.py --runtime darwin-arm64` (run by the
build) does this, using only the standard library and macOS's `curl`:

1. Downloads python-build-standalone's relocatable CPython (`python_runtime`
   in `config/toolchains.yaml`, `install_only_stripped`) and the pinned uv for
   this Mac, and refuses either unless its sha256 is the pinned one (taken
   from the publisher's `SHA256SUMS` and `.sha256` files).
2. Installs exactly `requirements.lock` with `--require-hashes --no-deps`
   (the lock is resolved for Linux; screeninfo's macOS-only Cython/PyObjC
   extras are deliberately not fetched unpinned), leaving out
   `config/lock-excludes.txt`, then builds the OpenHands SDK offline from
   its pinned copy, `system_upstream/openhands-sdk` (refused unless its tree
   hash is its record's). uv's console scripts (with build paths) are removed and all
   bytecode is compiled as `unchecked-hash`, so nothing is written inside
   the app at run time.
3. Imports the locked packages, runs the launcher's `--check`, and writes
   `RUNTIME-MANIFEST.json` with the sha256 of every file and link.

electron-builder copies it to `Haskap.app/Contents/Resources/runtime`. Its
`afterPack` hook (`after_pack.cjs`, before any signing) refuses a Mac package
whose runtime is missing or differs from the manifest in any file. Before each
start, `local_backend.cjs` checks the interpreter and `libpython` against the
manifest and refuses a changed one; it never falls back to another Python. The
API runs with `PATH=/usr/bin:/bin:/usr/sbin:/sbin` and
`PYTHONDONTWRITEBYTECODE=1`.

To check a built app:

```bash
HASKAP_PACKAGED_APP=/path/to/Haskap.app npm test --prefix desktop/electron
python3 desktop/electron/stage_runtime.py --verify /path/to/Haskap.app/Contents/Resources/runtime
```

The unpacked Apple Silicon app is about 1.2 GB (the runtime is about 800 MB with
bytecode). The DMG and ZIP are each about 370 MB. A Developer ID signature
rewrites the Mach-O signatures inside the runtime, so a signed release must
verify in `afterPack` (as the build does) and record the signed digests for
the start-time check; this development build is not signed. The staging
is not byte-for-byte reproducible between builds (the manifest digest
differs), but every build is checked against its own manifest.

For a source checkout without a packaged app, the bootstrap still works:

```bash
python3 desktop/native-macos/runtime/bootstrap.py --install
```

It downloads the uv pinned for this Mac (sha256 checked) into
`~/Library/Application Support/Haskap Native/toolchains`, makes the
environment with uv's own managed CPython (`--python-preference only-managed`,
never Homebrew's), and installs the hashed dependencies plus the OpenHands SDK
from this checkout's pinned copy, `system_upstream/openhands-sdk` (fetched at
its recorded commit when missing, used only when its tree hash is the
record's, and built from a copy of it so the pinned tree is never written to).

### Toolchains, CAD tools and document readers on macOS

`config/toolchains.yaml` has `darwin-arm64:` and `darwin-x64:` blocks for uv,
Node, Codex and Claude Code. `harness.runtime.toolchains.declared()` resolves
them on macOS as it resolves `aarch64:` on ARM64 Linux. Directories are named by
the publisher's platform tag (`node-v24.21.0-darwin-arm64`,
`claude-code-2.1.296-darwin-arm64`, `uv-0.12.23-aarch64-darwin`). On macOS, a
declaration with per-machine blocks but none for this Mac is refused before any
download, so a Linux artifact is never used on a Mac. Each Mac pin was checked
against its publisher: uv's `.sha256`, Node's `SHASUMS256.txt`, the npm
registry's `dist.integrity` and `dist.shasum`, and for Claude Code the
`darwin-*` checksum in the release `manifest.json`, whose OpenPGP signature was
verified against key `31DD DE24 DDFA B679 F42D 7BD2 BAA9 29FF 1A7E CACE`.

`harness setup` installs them on a Mac through `harness.install` (it installs the
pinned uv itself, as the Mac has no `setup.sh`). The CAD tools and the document
readers install from their existing hash locks: `config/cad/requirements.txt`
and `config/documents/readers.txt` already pin macOS arm64 and x86_64 wheels
from PyPI for every package, so there is no source build and Xcode is not needed.
All of these were installed and checked into a temporary toolchains folder on an
Apple Silicon Mac. On macOS the setup status shows "macOS Seatbelt sandbox" and
"macOS tool confinement" rows, which come from the native checks
(`sandbox.available()`, `confine_check.problems`), in place of bubblewrap and
Landlock. They stay unavailable until those checks pass.

**Chrome and the writing tools on macOS.** Chrome for Testing has no digest or
signature and is ad-hoc signed, so it is not used. Setup installs Google Chrome
(no sudo, into the toolchains folder) from Google's universal disk image instead,
and only if the image and the copied app both pass `codesign --verify --strict`
with team identifier EQHXZ8M8AV and bundle id `com.google.Chrome`, and
`spctl --assess` reports a notarized Developer ID (checked 2026-11-02 on
156.0.8078.80). Google does not pin versions, so the version is the current
stable one, as with the Linux apt route. Tectonic 0.17.0 installs from the
release's Mac build, checked against the sha256 GitHub records for the asset (as
for Linux), and Mermaid CLI from its npm lockfile (every package checked against
the lockfile's sha512); Mermaid draws with the verified Chrome. Graphviz stays
refused on macOS: it publishes no Mac binary and a source build needs CMake,
Bison 3, Flex and Ghostscript, none pinned for macOS. The toolchains folder must
not be on a File Provider volume (for example an iCloud-synced Documents
folder), which adds extended attributes that make `codesign` refuse the copy.

Drag `Haskap.app` to Applications. Start it, click **Start Haskap**, and complete
the normal owner setup form. Set the new owner password and Gmail app password
yourself; do not enter them into a chat transcript. The app uses a distinct
local store at `~/Library/Application Support/Haskap/backend-data`, not the VM
volume. The API binds only `127.0.0.1:8765`. A conflicting listener is refused,
never silently reused. Its setup grant is delivered privately to the workspace
and is excluded from startup logs.

**Backend → Stop backend** and quitting the app stop only the local process
this Electron instance started. Neither action starts/stops/deletes the retained
VM. Nothing starts at login.

## Accounts and testing

On Mac, **Settings → Models & usage → Model providers** detects the Claude and ChatGPT accounts
already signed in on this computer. It does not show the Linux `setup.sh install`
instructions. For a connected Claude account, choose **Start conversation** and
send a message in the main home-page composer. The main box uses the connected
Claude account directly, without a separate chat button or a model for Haskap
setup requirement. All original API and subscription connector cards remain
below the Mac account section. This native conversation has an explicit empty tool
list, no repository access, commands, MCP servers or customizations. It is
separate from Haskap/build/review workflow, whose isolation port is
still unfinished. No Linux workflow provider records or credentials are forged
to enable this.

**ChatGPT conversation.** A ChatGPT account signed in to the official Codex CLI
(`codex login`) can also answer on the main page, with the same boundary. Haskap
runs `codex exec` from an empty private folder with the user's Codex
configuration and rules ignored, the MCP server table emptied, every tool
feature off (shell, patching, browser/computer use, apps, plugins, skills,
sub-agents, web search), approval `never`, a read-only sandbox, nothing
persisted, and a model list rewritten so no model carries a patch, code-mode or
search tool. `tests/native_runtime/test_chat_codex.py` runs the real CLI against
a local fixture Responses server and checks that the request offers the model
**no tools** and none of a user-configured MCP server. A reply that arrives with
any command, file, MCP, search or warning event is discarded. Chat is offered
only with a verified Codex CLI version (`native_codex.CHAT_VERSIONS`: 0.160.1, 0.166.0)
and is refused while managed Codex settings (`/etc/codex`, a managed
`com.openai.codex` preference) exist, since those are not covered by
`--ignore-user-config`.

### Mac wording instead of Linux commands

The canonical frontend is byte-identical to Linux. In the Mac app the API adds
`native_macos.platform = "macos"` and a wording table (from
`harness/ui/platform_text.py`) to `/api/meta`, `/api/auth/status` and
`/api/setup/status`; the page uses it to replace Linux-only instructions, and
the API rewrites the same text in setup, sign-in, provider, installation and
capability answers (never conversation or run records). In practice:

- A new setup link: **Backend → Stop backend**, then **Backend → Start / reconnect**
  (the launcher issues a fresh grant while no owner exists).
- Owner recovery (`./setup.sh recover-owner` on Linux) is said to be not yet
  available in the Mac app; the Electron **Backend → Owner recovery** item has no
  native implementation yet.
- Install hints name the official macOS CLI (`claude auth login`, `codex login`)
  instead of `./setup.sh install …`; components the Mac app cannot install (CAD
  tools, document readers) say so.
- Restriction texts name Seatbelt rather than Landlock/bubblewrap; browser roles,
  Kimi Code and the app-scoped probe mode are said to be unavailable on the Mac.

Linux and Windows send no `native_macos`, so they keep their existing text.

### Connectors in the Mac app

| Connector | Mac app status |
| --- | --- |
| Claude subscription (Mac accounts) | Works: the official CLI's own sign-in, text conversation only. |
| Claude subscription (workflow card) | Runnable when native workflows are READY; otherwise Unavailable with the plain NOT READY reason (chat in Mac accounts still works). The Linux terminal sign-in command is not shown. |
| ChatGPT (Mac accounts) | Works with Codex CLI 0.160.1 or 0.166.0 and no managed Codex settings; text conversation only. |
| ChatGPT (Continue with ChatGPT card) | Sign-in works natively (OpenAI returns to a 127.0.0.1 listener on this Mac); workflow use needs native workflows READY; otherwise the card shows the plain NOT READY reason. In Electron the sign-in page opens through the link the card shows, after the app's external-link confirmation. |
| Kimi Code | Unavailable: its pinned CLI (npm 2.1.1, platform-neutral, checked by the lockfile's sha512s on the pinned darwin Node) could be installed, and its process and socket checks now have libproc equivalents, but its `kimi web` server must listen on loopback and reach Kimi directly; no Seatbelt policy here allows a listener or open egress for anything but the trusted outer worker, so it is not started. |
| GLM Coding Plan | Key can be saved; unavailable to run (its Z.ai-only network sandbox is Linux-only). |
| Anthropic, OpenAI, OpenRouter, Kimi Platform API keys | Keys are checked and stored natively; agent use waits for native workflows. |
| GitHub | Token paste works natively (no callback). |

Native code emails direct the person to enter the code in the Haskap app on the
Mac where it was requested; browser emails still name their actual origin.
Authentication origin/binding checks remain unchanged. When a local checkout is
selected, the sidebar says **Connected to folder-name**, including when a GitHub
account is also connected;
the tooltip still explains that publishing needs GitHub authorization.

Claude Code and Codex maintain their own official local sign-ins. A successful
CLI login or fixed-prompt model probe verifies that CLI account only; it does
not enroll Haskap's owner or migrate the isolated backend's provider records.
The Linux provider/broker execution integration still needs its macOS port.
Credentials are never copied into Electron preferences or renderer IPC.

Run desktop policy/process tests:

```bash
npm test --prefix desktop/electron
python3 -m unittest discover -s tests/native_runtime -q
```

To exercise the real API in a temporary data folder, set
`HASKAP_NATIVE_RUNTIME_PYTHON` to the installed runtime's Python before running
the second command. This verifies health, owner/session protection,
cross-origin refusal, first-run setup grant and owned-process cleanup; it makes
no model call and does not claim a working native agent sandbox.


## Experimental workflow port status (October 29)

The app still uses its existing Claude conversation path. Native workflow
execution remains disabled. The source includes a per-tool Seatbelt broker,
protected input handling, native process supervision, fixed Claude MCP tools and
an experimental publisher-pinned Codex adapter. The broker avoids unsupported
nested Seatbelt policies by starting each tool from a trusted host service.

Actual native tool and simulated-model engine fixtures pass. A real Claude Task
Planner also read a disposable repository through the canonical tool path.
These checks do not prove an app-level build with independent live review.
Without the process-information rules a same-user tool could read another
process's arguments and environment with KERN_PROCARGS2; the rules now close
it and the readiness controls verify that (see below).

The [native worker identity helper](../desktop/native-macos/worker-helper/DESIGN.md)
(hidden worker UIDs started by launchd) is **optional and never required**.
Installing it needs root, and the owner's rule is no sudo or root install of
any kind, so the app, the doctor and the launcher never suggest it. Readiness
is decided by the same-user Seatbelt controls below; an installed, verified
helper would be used only if the argument controls ever failed again.

### Same-user process visibility (November 2)

Measured on this Mac (macOS 27.0.1, Apple Silicon, no privileged action):
a live same-user fixture carried a canary in its argv and environment, and a
reader tried every path from inside the per-tool Seatbelt policy (deny
default), with the same reader unsandboxed as the control (it read every
path).

| Read path | Policy before | Closed by |
| --- | --- | --- |
| **`KERN_PROCARGS2`, `KERN_PROCARGS` (argv and environment)** | **readable** | `(deny process-info*)` **and** `(sysctl-name-prefix "kern.procargs")` together |
| `KERN_PROC_PID` (one `kinfo_proc`) | readable | `(deny process-info*)` and the `kern.proc.` sysctl prefix together |
| `KERN_PROC_ALL` / `KERN_PROC_UID` process tables | readable | `(deny sysctl-read (sysctl-name-prefix "kern.proc."))` |
| `proc_pidinfo` (TASKALLINFO, TBSDINFO, TASKINFO, VNODEPATHINFO, LISTFDS, SHORTBSDINFO, UNIQIDENTIFIER), `proc_pidpath`, `proc_name`, `proc_pid_rusage`, `proc_regionfilename`, `proc_listallpids`, `proc_listpids`, `lsof -p` | readable | `(deny process-info*)` |
| `task_for_pid`, `task_read_for_pid`, `task_inspect_for_pid`, `task_name_for_pid` | refused | already refused (deny default) |
| `/bin/ps -E -ww`, `ps axeww` | refused | setuid `/bin/ps` cannot be exec'd under Seatbelt |
| `launchctl procinfo/print/getenv` | no data | already refused |

Each sysctl deny alone leaves KERN_PROCARGS2, KERN_PROCARGS and KERN_PROC_PID
readable; so does the process-info deny alone. They close only when both are
in the policy. The exact name `(sysctl-name "kern.procargs2")` never matches
(the kernel names the request with the pid appended), so a prefix is needed.
`syscall-unix` denies of `__sysctl` (202) or `proc_info` (336) are ignored by
Seatbelt and are not used. An earlier version of this note said nothing closes
KERN_PROCARGS2: that came from testing each rule alone, and was wrong.

The rules are `macos_seatbelt.PROCESS_INFO_RULES`, applied to every untrusted
tool policy (never the trusted outer worker):

```
(deny process-info*)
(allow process-info* (target self))
(deny sysctl-read (sysctl-name-prefix "kern.proc.") (sysctl-name-prefix "kern.procargs"))
```

The prefix `"kern.proc"` without the dot also works, but additionally matches
unrelated names such as `kern.proc_rsr_in_progress`; the two narrower prefixes
cover exactly the process tables and the argument sysctls. A tool can still
read its own arguments and path (`target self`). Under these rules python
(subprocess, `os`, `platform`, `multiprocessing.cpu_count`), git, node
(`child_process`, `os.cpus`), clang, npm, pip, make and shell job control
(`&`, `wait`, `kill %1`) work. `ps` of anything, self included, was already
impossible (setuid), and git's "setsid failed" notice comes from the existing
setsid deny, not these rules.

Model clients' tokens: tests start a GLM-style confined Claude Code stand-in
holding `ANTHROPIC_AUTH_TOKEN` (granted by name) and an unconfined owner
client stand-in holding a token in its argv and environment. Unsandboxed, both
tokens read through KERN_PROCARGS2 and KERN_PROCARGS; from inside a tool
policy, neither does.

Options evaluated without root:

- **Same-user Seatbelt with these denies** closes every path above; every
  control passes, so it is the boundary (no helper).
- **A user LaunchAgent or app-bundled helper** runs as the same UID: it adds
  no process isolation beyond Seatbelt.
- **A Linux VM through Apple Virtualization.framework** needs no root but
  costs a VM boot, a resident 2 CPU / 2 GiB guest and workspace transfer, and
  starts only when the person chooses it. Not needed and not built.
- **Secret hygiene** (no tokens in any Haskap process's argv or environment)
  remains good practice, but the boundary no longer depends on it.

### Agent execution readiness (November 2)

As on Linux, the real kernel controls alone decide whether agents may run;
there is no opt-in flag. At every backend start the launcher runs
`macos_sandbox.available()`: the same-user Seatbelt controls
(`EXPECTED_CONTROLS`: files, secrets, protected inputs, signals, process
groups, network, and every process-information path above, each a real kernel
outcome against a live fixture). When every control passes, native workflows
are ready with no helper (this Mac). If the KERN_PROCARGS2 family ever reads
again, they are refused with a plain reason unless the optional helper is
installed, in which case its verification and every control again from inside
a worker UID (`EXPECTED_PEER_CONTROLS` too) must pass. Any other failure
refuses. A missing result counts as a
failure. `HASKAP_NATIVE_WORKFLOWS=0` is only an off-switch; no value of it can
enable execution. The launcher then sets it to `1` or `0` for the provider
adapters and child commands.

**Backend → Check backend sandbox** runs `launcher.py --doctor`: the same
real probes, read-only (no backend, VM, install or agent command), in
the removed harness preflight command's READINESS shape (`[ok]`, `[!!]`, `[--]` with `->`
actions), ending in READY or NOT READY. Its verdict is exactly the startup
decision. **Status** reports whether the local API runs and the agent
execution state its verified startup handshake published.

On the development Mac (macOS 27.0.1, Apple Silicon, no helper) the doctor
shows:

```
READINESS
  [ok]  Seatbelt                           sandbox-exec present; deny-default per-tool policies
  [ok]  same-user controls                 17/17 file, secret, protected-input, signal, process-group, network and process-information controls hold
  [ok]  process arguments and environment  other processes' arguments and environment are unreadable (KERN_PROCARGS2/KERN_PROCARGS)
  [ok]  agent execution                    available: every control passed

READY: agent execution is enabled behind the verified native isolation.
```

Same-user runs do not stage: tools run at real paths under per-tool Seatbelt
grants with protected inputs denied, as on Linux, and results go through the
existing review and approval flow. The real outer-boundary tests (SDK editor
and terminal, protected input, cancellation, a confined editor-style child)
and three full loop-engine fixtures with simulated models and real native Git
and checks pass on this path with the project's Python environment. No live
model turn, Codex or GLM session, or app-level build/review run has been made
under the new rules.

For the optional helper only: workspace staging is built
(`harness/runtime/macos_staging.py`, `macos_worker.STAGED_WORKSPACES` is
true): with a leased slot, the execution
broker copies each tree a tool request names (candidate, snapshot, check,
scratch, SDK editor and terminal trees, and read-only Haskap source or venv
inputs a worker UID cannot reach) into the slot's run root, translates the
request's paths, and returns changes to the owner's real trees only after
validating them (no escaping links, special files, protected-input changes or
conflicts). Credentials, the broker's own files and anything not named are
never copied, and the existing review and Git approval flows are unchanged.
This flag does not enable anything by itself: worker slots are used only with
the installed, verified helper and every worker-UID control. Staging has been
tested only as the same user (it proves wiring, not the UID boundary). No
helper has been installed on the development Mac, so its real-UID controls
and the staged worker-UID run have not run yet; tests that need it skip. See
the helper's design notes for known staging limits (orchestrator Unix-socket
services are not reachable from a slot yet).

Native Codex's managed-preference startup problem is fixed with an exact
read-only identity-service lookup and Codex preference-domain grant. A real
offline session now verifies effective configuration, the sole Haskap MCP
connection and positive/negative filesystem controls. No account or model was
called. Effective configuration checks still run before any thread/model call.

Launcher readiness, Electron handshake and API metadata share one capability
decision. Only an explicit, verified workflow state bypasses the separate
tools-disabled home conversation path. With every same-user control passing
(macOS 27) the launcher now reports agent execution available; it stays in
chat mode whenever a control fails, and no privileged install is offered. The optional helper's staged workflow workspaces are wired but have
not run under a real worker UID.

OpenRouter is available in the shared Model providers settings. Its connector
and automatic role recommendations apply to all desktop backends; the Mac
execution limitation still applies. See [OpenRouter setup](providers.md#openrouter).
