# Desktop handoff journal (historical)

This file is the chronological journal of the desktop and UI work, kept for its
validation records. The work it describes now lives on `main` (merged from the
former `ui/glass-desktop` branch); its old "never merge or push to main" rule is
obsolete. Current status and what remains live in [ROADMAP.md](ROADMAP.md).
Every new commit still needs a descriptive subject and body describing behavior
and validation.

## Finish next

- **OpenRouter (October 29): shared connector implemented.** Settings has a
  separate OpenRouter card, authenticated key validation before public model
  discovery, 11 curated models and pinned conservative prices. The proxy
  enforces explicit model identity, parameter support, price ceilings and zero
  request/image fees; paid server plugins and unmodelled modalities are refused.
  New usable API connections can fill untouched agent profiles; manual choices,
  independent-family reviews and spending approval remain intact. Nine focused
  OpenRouter tests plus existing adapter/ranking regressions pass (51 combined).
  No real OpenRouter key or paid inference was used. Test an owner-provided key
  in the app when available; do not put it in chat or source.
- **Native workflow port (October 29): experimental, disabled in the app.**
  A real Claude Task Planner turn read `ANSWER = 42` in a disposable repository.
  Actual SDK editor/terminal/protected-input/cancellation tests and three full
  engine fixtures with simulated models and real Git/checks passed. Git approval
  tests had 85 passes and one fixture error that passed on isolated rerun.
  These results do not establish an actual two-provider app build/review run.
  Initial checkpoint unit/API suite: 66 cases, 63 passed and three explicit skips
  (unavailable workflow acceptance and the opt-in kernel regression).
  The stronger opt-in kernel security test FAILS: KERN_PROCARGS2 can read a nonsecret
  unrelated process argument despite Seatbelt rules. The readiness probe now
  checks this and refuses native workflow readiness even with the experimental
  flag. Resolve the OS boundary before enabling it; never weaken this control.
  Broker shutdown/attestation races, endpoint allowlists and protected-file
  hardlinks were fixed. **Codex startup is now fixed:** exact read-only identity
  and preference-domain grants resolve CFPreferences initialization. Eight tests
  pass, including a real offline pinned-Codex session with verified effective
  configuration, only Haskap MCP and actual filesystem negative controls.
  No authentication or model request was made. No VM was started or modified.
  **Worker identity boundary (November 2): implemented, not installed.** Per
  `desktop/native-macos/worker-helper/DESIGN.md`: hidden non-login worker UIDs
  (two slots), a fixed non-root launcher started on demand by launchd
  `UserName`, connection-bound leases (a slot is reused only after every
  process of its UID has ended; otherwise quarantined), the same per-tool
  Seatbelt policy applied inside the slot, and a journaled, idempotent
  installer/uninstaller. Readiness now also requires the helper installed and
  its controls passing as a worker UID (owner and other-slot KERN_PROCARGS2,
  files, signals, process groups, network); without it readiness is refused
  as "helper not installed". 46 new tests (44 pass, 2 skip pending the
  installed helper); full native suite 123 (114 pass, 9 skips). The same-user
  opt-in kernel test still fails, as expected; the same-user probe now also
  judges every other control when that one fails (all pass on this Mac). Superseded
  by the no-privileged-install rule below: the helper is now optional only.
  **No sudo/root install (November 2): same-user Seatbelt boundary READY; helper optional.**
  The owner's rule forbids any sudo or root install, so the worker identity
  helper is no longer the route to Mac agent runs and nothing suggests it.
  Evaluated on this Mac with real kernel results (table in
  docs/macos-electron.md, "Same-user process visibility"): (b) same-user
  Seatbelt closes every read path with `macos_seatbelt.PROCESS_INFO_RULES`:
  `(deny process-info*)` + `(allow process-info* (target self))` + a sysctl
  deny on the `kern.proc.` and `kern.procargs` prefixes. KERN_PROCARGS2,
  KERN_PROCARGS and KERN_PROC_PID close only when the process-info deny and
  the sysctl deny are both present (each alone leaves them readable; an
  earlier pass of this work tested them alone and wrongly concluded nothing
  closes KERN_PROCARGS2; the coordinator caught it). Task ports and setuid ps
  were already refused. (c) a LaunchAgent/app helper is the same UID and adds
  nothing; (a) a Virtualization.framework VM is not needed or built. The probe
  checks every read path as a kernel outcome (9 new controls, none removed),
  all pass; readiness accepts the same-user boundary with no helper (an
  installed, verified helper is still usable). Doctor on this Mac: READY.
  Verified: real outer-boundary tests and three loop-engine fixtures with
  real native Git/checks pass under the new rules (with the project's Python
  environment); GLM-style carried and owner-client tokens are unreadable from
  a tool policy; python, git, node, clang, npm, pip, make and job control work.
  Unverified: a live model turn, a real Codex or GLM/Claude Code session
  (their own CLIs now run under a policy without process-info, untested), an
  app-level build/review/approval run, other macOS versions or Intel, and the
  optional helper under a real worker UID (it would need a reinstall for the
  new launcher policy check).
  **Workspace staging (November 2): built, same-user tested.** The broker
  stages each requested tree into the lease run root and returns validated
  changes (`harness/runtime/macos_staging.py`); `STAGED_WORKSPACES` is true,
  readiness still requires the installed helper and all worker-UID controls.
  Next after installing: `test_worker_staging.InstalledStagedRun`, then a real
  workflow; orchestrator Unix-socket services are not reachable from a slot yet.
  **Embedded argument paths (November 2): done, same-user tested.**
  `--opt=/path`, `-X/path` and `key=/path` are authorised against the
  request's grants (writes for known output options) and rewritten to staged
  paths; escapes, prefix confusion and ungranted paths are refused. Unverified:
  under a real worker UID (needs the installed helper) and with real build
  tools. Still open: staged paths in relayed output are not mapped back
  (binary-safety; see the worker-helper DESIGN.md), and paths inside
  `sh -c` scripts are not translated.
  **Python venvs in worker slots (November 2): done, same-user tested.**
  `harness/runtime/macos_venv.py`: a venv a request names (inside its grants
  or a runtime input) is relocated as a read-only, per-run cached and
  revalidated copy onto its base interpreter when that is in a worker-readable
  system place, or onto a manifest-verified copy of Haskap's bundled runtime;
  a base interpreter only in the owner's home (uv-managed Python) is refused
  with the reason. Venvs never travel with staged trees and are never
  returned; writes into them are refused. Verified as one user with a real
  venv, a real offline wheel install and `Service(worker=lease)`; a real
  staged bundled runtime once by hand (opt-in test). Unverified: under a real
  worker UID (ACL read access to the 0400/0500 copies), with the packaged app
  in `/Applications`, Homebrew/CLT-based venvs, and real projects. Open: pip
  installs into project venvs in a slot, editable installs/`.pth` owner
  paths, and a cache that outlives one lease run.
  **Native Codex runs through worker slots (November 2): done, same-user
  tested.** Native ChatGPT (Codex) workflow sessions now start only behind
  `native_codex.readiness()`: `macos_sandbox.available()` (every Seatbelt
  control, the installed helper and every worker-UID control) plus
  `macos_worker.routing_enabled()`. NOT READY refuses in `AppServer.start`
  before anything is written or spawned, and again in `native_codex.command`
  before any policy is built, with the readiness reason; nothing falls back
  to same-user execution. The app-server stays the owner-UID model client
  under its unchanged Seatbelt policy (it holds the OAuth token, which must
  never share a UID with agent tools); its built-in tools are off and
  verified off, so its only workspace access is Haskap's MCP tools, which run
  through `confine.command` -> `Service(worker=lease)` on staged copies with
  validated copy-back, as Claude's and GLM's do. Tests
  (`tests/native_runtime/test_codex_worker_slots.py`): NOT READY builds no
  command and starts no session (and this Mac, helper absent, is refused by
  the real gate); with readiness patched, a stand-in Codex CLI launched by the
  real `native_codex.command` cannot write the owner workspace, its tool call
  runs through the real launcher/Lease/Service over a socketpair on the
  staged tree, and the edit returns; the Codex policy equals its previous
  construction (no extra grants); the token is in no argv. Unverified: the
  real pinned Codex binary through this path, the real `ToolServer` (its SDK
  is not installed here; a minimal stand-in relays the call), a real worker
  UID (`InstalledCodexRun` skips until the helper is installed) and a real
  ChatGPT workflow.
  **Kimi Code on Mac (November 3, local branch parity4/kimi, not pushed): runs in
  its own Seatbelt policy and is offered when that policy passes its controls on the
  Mac; device-code sign-in to a real account and a real model turn are unverified.**
  Earlier (a171f4d) the CLI's process and socket checks moved to libproc
  (`macos_sockets`); the five needs listed then are now:
  (1) Gate: `macos_net.KimiGate` (the `ZaiGate` code as `HostGate`, limited to
  `KIMI_HOSTS`): CONNECT to `auth.kimi.com`, `api.kimi.com`, `auth.kimi.ai`,
  `api.kimi.ai` on 443 only, 403 otherwise. The hosts are taken from the pinned
  tarball itself (downloaded November 3, sha512 and sha256 equal to
  `config/toolchains.yaml`): `KIMI_REGION_PROFILES` in `dist/main.mjs` gives each
  region's `oauthHost` (device code) and `baseUrl` (`/coding/v1`: models, usage,
  and `<baseUrl>/search` for the membership's web search). Left out: the CDN hosts
  (`code.kimi.com`/`.ai`, `cdn.kimi.com`: self-update, ripgrep, plugin, computer-use
  and WebBridge downloads), `telemetry-logs.kimi.com`, `code-rc.kimi.com`/`.ai`
  (Remote Control) and the www sites. The CLI honours `HTTPS_PROXY` (it installs
  undici's `EnvHttpProxyAgent` as the global dispatcher).
  (2) Listener: Seatbelt cannot keep a listener on loopback. Measured on macOS
  27.0.1: `(local tcp "localhost:PORT")` matches the port only, so a bind or inbound
  grant let a process bind 0.0.0.0 on it and accept a connection to the Mac's LAN
  address, and an IP in the filter is refused ("host must be * or localhost"). So
  no bind grant was added for anything. Haskap binds and listens on 127.0.0.1:PORT
  itself and hands the descriptor to `kimi web` (`macos_seatbelt.command(...,
  inherited_listener=(fd, port))`). The supervisor passes it on only after checking
  it is a loopback TCP listener on the port the policy names, and the policy ends
  with exactly `(allow network-inbound (local tcp "localhost:PORT"))` and
  `(deny network-bind)`; without the deny, the inbound grant alone let a bind to
  0.0.0.0:PORT through (measured). `harness/subscription/kimi_listen.mjs`, a Node
  `--import` preload, sends the CLI's own listen to that descriptor. It grants
  nothing: if the CLI listened another way, the bind would be refused.
  `profile()` refuses the listener together with Chrome, proxy listeners or a
  trusted outer worker. `confine.py` (agent tools) cannot ask for it.
  `PROCESS_INFO_RULES` and every other untrusted-child rule are unchanged.
  (3) `kimi_macos.jail_argv` (through `kimi_server.jail_argv` on darwin) builds the
  three policies, each checked by `macos_net.verify_profile` before start:
  `kimi web` gets the gate and the inherited listener; `kimi acp` gets the gate and
  the session's tool socket, with no inbound grant; `kimi web rotate-token` and the
  search-gate hook check get no network. All write only Haskap's Kimi directory,
  with `TMPDIR` inside it, and read the system places, Node and the CLI. A
  local-only process gets no network on a Mac.
  (4) `kimi_macos.readiness`: native workflows on, `macos_sandbox.available` with
  tools behind the verified boundary (as `native_codex.readiness`), and
  `kimi_macos.probe`. The probe runs every same-user control (strict, with no
  worker-identity exception) under the Kimi server policy, plus 13 controls:
  - the inherited 127.0.0.1 listener accepts and serves;
  - no bind on 0.0.0.0 (same or other port), 127.0.0.1 (other port) or `::`;
  - no listen on an unbound socket;
  - no connection to another loopback port or to 1.1.1.1;
  - through the gate, a Kimi host on 443 is tunnelled (to a local stand-in), and
    `example.com:443` and `api.kimi.com:80` are refused;
  - the gate's own record agrees.
  The probe passes on this Mac (0.2 s). The card is `unsupported` with the
  readiness reason until all of this holds. `jail_argv` refuses to start while not
  ready.
  (5) Run here with the pinned CLI, installed into a scratch toolchains folder by
  `toolchain_install.install_kimi_code` on Node 24.21.0 darwin-arm64, with a
  scratch HASKAP_HOME:
  - `kimi --version` printed 2.1.1.
  - `kimi_server.ensure()` started `kimi web` confined, and `validate` matched
    `server-contract.json` (2.1.1, 105 paths).
  - The server's process tree held one TCP socket, LISTEN on 127.0.0.1:PORT, and a
    connection to the LAN address was refused.
  - `_owned_by` refused a foreign listener.
  - `POST /api/v1/oauth/login` started a device code through the gate (reached
    `auth.kimi.com:443` only), and it was cancelled at once.
  - `stop()` ended the server.
  - `kimi acp` initialized (ACP 1) with no TCP socket, and the strict search-hook
    check passed under the no-network policy.
  The server logs harmless `EMFILE ... watch` errors, because Seatbelt denies the
  file watcher, and it serves anyway.
  Tests: `tests/native_runtime/test_kimi_macos.py` (the opt-in pinned-CLI case runs
  when `HASKAP_TOOLCHAINS` holds the CLI). Unverified:
  - a completed device-code sign-in (no credentials);
  - a real model turn and web search through the gate;
  - the card and sign-in in the running Mac app;
  - the Mac app installing the CLI (it cannot yet; the card says so);
  - Intel Macs;
  - worker-UID routing (the CLI runs as the user, behind the strict probe).
  The Linux-only stand-in tests in `tests/subscriptions` still fail on macOS (now
  at Mac readiness instead of at bwrap), as before.

- **Readiness wiring (October 29):** launcher, Electron handshake and API metadata
  now share a consistent verified capability state. A rejected/throwing probe
  cannot enable native adapters. The native chat composer intercepts only explicit
  conversation-only mode; verified workflow mode routes to the canonical planner.
  Six readiness contracts, 15 frontend cases and 24 Electron tests pass. The
  current native suite has 76 cases (70 passed, six capability/opt-in skips).

- Finish a complete app-level task → Start approval → actual build → independent
  review → Git approval smoke test before enabling `HASKAP_NATIVE_WORKFLOWS`
  in the launcher. Preserve the different-family review rule. Port native
  ChatGPT execution/account enrollment, browser isolation and open command
  networking; unsupported paths must remain refused. The current app keeps
  working Claude text chat until this validation is complete.

- **In-app Mac accounts and real conversation follow-up:** Native account
  settings now recognize the existing Claude/ChatGPT sign-ins without Linux
  install instructions. Claude has a separate actual text conversation with
  tools explicitly disabled; ChatGPT native chat remains unavailable pending a
  verified equivalent boundary. Existing workflow confinement is unchanged.
  Owner setup is complete. The installed app's main-page composer sent `hi`
  through the real connected Claude account and displayed `Hi! How can I help
  you today?` in its main conversation area. No separate Settings chat page is
  required. Preserve all original provider connector cards alongside the Mac
  account section.
- The updated account/conversation Electron app was installed at
  `/Applications/Haskap.app` and its deep signature verified. The old app is
  recoverable under the task workspace's `work/app-backups`. Email wording and
  local-directory footer fixes are included in the installed update. Local
  folder status takes precedence even when a GitHub account is signed in.
  No VM was started or modified.
- New validation: 31 native runtime/account/chat/access tests (including the
  real temporary API), 14 native frontend behavior/race/main-composer cases,
  nine repository footer cases, four provider completeness/platform wording
  cases and four desktop/browser email copy tests pass. The real app
  conversation test now has screenshot evidence at
  `outputs/screenshots/oct28-main-chat.jpg` in the task workspace.

- **Latest direction: Electron, exact Linux UI, no VM on Mac.** The SwiftUI
  experiment is not the requested UI and is not shipped. The Electron Mac host
  now starts a local authenticated Python API, preserves the complete canonical
  frontend, and refuses the old Lima path. Finish a verified macOS replacement
  for both outer agent isolation and inner terminal/editor/Git/browser
  confinement before claiming full native workflows. Do not remove safety gates.
- Package a relocatable Python runtime and finish native provider/broker
  integration. Official Claude Code login completed on this Mac; Codex already
  had a ChatGPT login, and both fixed no-tools live model probes succeeded.
  These are CLI account checks, not proof of Haskap workflow execution or imported
  backend provider connections. Complete the local owner enrollment in the app
  using the user's own credentials, then validate actual provider flows.
- Check the rebuilt Electron Mac app's canonical frontend, setup window,
  theme/font/effect/layout parity, process cleanup and package signature. Keep
  the stopped VM untouched. No VM is a permitted fallback for this new request.

### Electron checkpoint validation

- Apple Silicon Electron app packaged successfully. The running app reached the
  real owner setup page via its locally started API; the user deferred completing
  setup and further app testing, and requested this checkpoint be pushed.
- 24 Electron policy/process/menu tests and nine native runtime tests passed,
  including the real API in a temporary store. Packaging verified all 71 frontend
  files match canonical Linux bytes (digest
  `31df74b5e3804ec7c6afb062e203430761cdb9218a50c2418148fccc1301961b`).
- The local pinned Python runtime is installed on this Mac. The Electron build
  was launched from its output folder; replacing `/Applications/Haskap.app`,
  completing owner enrollment and validating full native agent execution are
  not claimed. The retained VM was not started, altered or deleted.

- Validate owner/provider setup, attachments/downloads and an agent run on the Mac's native arm64 VM. Backend first start, the full install and the sandbox probe are verified (below); these are **not**. The owner setup needs the user's own Gmail and passwords. Agents still run in Linux, now in a native-architecture VM: do not claim native macOS agent execution. Never bypass confinement checks.
- ARM64 security suite (PR #2 into ui/glass-desktop). The aarch64 run's 26 errors and 7 failures were the desktop backend container, not the CPU: the same failures reproduce on x86-64 in that image, and the suite passes natively on both ubuntu-24.04-arm and ubuntu-24.04. Causes, each fixed in the tests (no protection assertion was removed; the system-pip, rsync, zip and unzip controls now run only where that program is installed): no `/run/systemd/resolve` (test_check_network, 25 errors); no `.git` in the image (checkout copy, 1 error); no `/run/user` or `/run/secrets`, and the checkout at `/opt/haskap` hidden by the planted `/opt` (test_host_places, 3); no system pip (test_python_index); no IPv6 link-local address (test_terminal_net); no rsync, zip or unzip for the controls (test_protected_inputs_any_command and _fs). The seccomp, Landlock, mount_setattr, pidfd and io_uring syscall numbers and audit arches were checked and are correct for aarch64. `.github/workflows/security-arm64.yml` runs the suite natively and inside the desktop image on both architectures. **Not verified:** a run inside the Mac's own VM (Lima vz) with more memory; the full (non-security) suite on ARM64.
- The unused x86-64 QEMU VM was moved to `~/Library/Application Support/Haskap/haskap-x86-qemu-unused`. It never finished booting and holds no work; delete it when the user agrees.
- ARM64 Windows/Linux packages: the Electron host now builds Windows NSIS and Linux AppImage/.deb packages for x64 and arm64, one architecture per build (`npm run dist:linux -- arm64`), and `desktop-build.yml` builds each on a native runner (`windows-11-arm`, `ubuntu-24.04-arm`) with a check that every artifact and `.deb` control field has the requested architecture. The macOS job is unchanged. The Docker path (Windows default, Linux opt-in, also the Mac's Lima VM) pins `ubuntu:26.04` to its multi-arch index digest, checked 2026-11-02 against docker-library/repo-info and the registry, builds with `--platform` set to the engine's own machine, and refuses an existing image of another architecture until Rebuild backend. The host refuses an x64 Linux package on an aarch64 kernel (and the reverse) instead of running under emulation. The agent toolchain pins already had publisher-checked aarch64 entries; none changed. CI also builds the backend image on the x64 and arm64 Linux runners without starting a container. **Not verified:** installing or running either arm64 package on a real ARM64 Windows or Linux machine, Docker Desktop on Windows on ARM passing the sandbox probe, and the ARM64 security suite (separate item).

## Known problems in the Mac app (reported by the user, not yet investigated)

The backend runs in Linux inside the VM, but the person uses it from a Mac app. Parts of the UI and backend still assume they run on the same Linux computer as the person.

- **Connectors don't work (November 2, diagnosed per flow; fixes not verified on the Mac, the Windows host or real accounts).** No port forward was added; the VM and Docker paths still publish only the app's port. Table below. "Container path" is the Swift Mac app's Lima VM, the Windows Docker path and `HASKAP_DESKTOP_BACKEND=docker`; "native path" is the no-VM Electron Mac app.

  | Flow | How it signs in | Container path before | Container path now | Native Mac path |
  | --- | --- | --- | --- | --- |
  | ChatGPT plan (also the Codex runtime, which uses these tokens) | Haskap's own PKCE sign-in; OpenAI returns to `http://127.0.0.1:<port>/auth/callback` | **Broken.** The callback listener was on a random port inside the container, which the browser cannot reach | **Fixed.** With `HASKAP_DESKTOP_CONTAINER=1` the attempt opens no listener and returns to the app's own port; the UI server answers `/auth/callback` by the attempt's state. State, PKCE, ID-token, client and plan checks are unchanged. Unverified against real OpenAI: it relies on OpenAI accepting any loopback port, which the code comments say its docs allow | Listener runs on the Mac itself, so the browser can reach it. Unchanged, not checked in the app |
  | Claude subscription | Claude Code's own `claude auth login`. Relaying the code through Haskap's page stays restricted (`route_policy` `SIGNIN_RELAY`), so the page shows a terminal command | **Broken.** The command was for a shell inside the container and the page named the container's host name | **Fixed (command only).** The page shows a command for the person's own terminal: `docker exec -it haskap-desktop … entrypoint.py claude-signin`, or the Lima or Windows-VM form from `HASKAP_DESKTOP_ENGINE`, which the launcher now sets. `scripts/desktop.py claude-signin` does the same. The person pastes Anthropic's code at Claude Code's own prompt; nothing is relayed. Not run on a real engine. Containers created before this change have no `HASKAP_DESKTOP_ENGINE` and show the Docker form; on the Mac VM that form needs the `limactl shell` prefix | **Fixed (command only).** The command included `CLAUDE_CONFIG_DIR=~/.claude`, but the native runtime reads the CLI's default sign-in, and Claude Code stores the sign-in for an explicit config dir separately (believed to be a separate Keychain item; not checked on a Mac). It is now the plain official CLI command |
  | Kimi Code | Device code: Kimi's own page and user code; nothing returns to Haskap | Works by design: the Kimi CLI server is on container loopback and only the backend talks to it | Unchanged | **Offered when ready (November 3, parity4/kimi, not pushed).** The CLI runs in Seatbelt with a Kimi-host gate as its only network and a 127.0.0.1 listener made by Haskap (no bind of its own). It is refused with the readiness reason until the Kimi policy probe passes. On this Mac: probe passed, `kimi web` started and began a device code through the gate. A completed sign-in, a model turn and the running app are unverified. See "Kimi Code on Mac" in Finish next |
  | GitHub | Personal access token pasted in Settings; no OAuth app or callback | Works | Unchanged | Works |
  | API keys (Anthropic, OpenAI, OpenRouter, Z.ai, Kimi platform) | Pasted key, checked server-side | Works | Unchanged | Works |
  | Owner email | SMTP with the person's credential; no OAuth (Outlook personal accounts are unsupported by design) | Works (item 2 owns mailer links) | Unchanged | Unchanged |

  Terminal sign-in menu item (November 3, committed locally on `parity4/signin`; compiled and unit-tested, never run against a real sign-in): **Account → Sign in to Claude in Terminal…** in the Electron Mac (no-VM) and Windows (Docker) apps (`desktop/electron/signin.cjs`), and **Runtime → Sign in to Claude in Terminal…** in the Swift app (`desktop/macos/HaskapApp.swift`, which `scripts/build_macos_app.py` still builds as the legacy AppKit/WebKit app). Each writes a fixed script into a fresh 0700 temp folder and opens it; the script removes its own folder on exit. Nothing from a page, the renderer or the environment is placed in a script. Mac Electron: `open -a Terminal <file>.command` running `<verified claude> auth login --claudeai`; the binary is one of the three fixed paths `native_claude.py` checks, must be an executable regular file not writable by group/other (and in a directory not world-writable) with the published sha256 (the same table; a test keeps both copies equal), else a dialog says Claude Code was not found and nothing opens (it does not fall back to a bare `claude` from PATH). `open` was chosen over `osascript` `do script` because the latter triggers macOS's Automation permission prompt. Windows: `cmd.exe /d /s /c start "" "<file>.cmd"` running exactly `docker exec -it haskap-desktop … entrypoint.py claude-signin`, the form the page shows; refused if the temp path has cmd metacharacters. Swift: Terminal opened with `NSWorkspace.open(_:withApplicationAt:)`, running the page's Lima form (`LIMA_HOME=… limactl shell haskap -- sudo docker exec -it haskap-desktop … claude-signin`). Linux is unchanged (no item). Relaying the code stays restricted (`SIGNIN_RELAY`). Unverified: Terminal.app and the Windows console were not launched here, so whether Terminal accepts the unquarantined `.command` without a prompt, closes it as expected, and the Windows self-delete line (`(goto) 2>nul & rmdir`) work is unchecked; neither the Lima nor the Docker path was run (no VM or Docker was touched); the Swift item was compiled but not clicked. A stale `haskap-signin-*` temp folder can remain if the person closes the terminal window without ending the script (macOS clears its temp folder itself). OpenAI link: in Electron it opens through the page's link and the external-link confirmation, because `about:blank` windows are denied. In the Swift app, read from the code (not run): `WKUIDelegate.createWebViewWith` (for `target=_blank` / `window.open`) and `decidePolicyFor` (for link clicks off the app's `127.0.0.1:<port>`) both hand `http`/`https` URLs to `NSWorkspace.shared.open`, i.e. the default browser, and the web view never loads them; `uiDelegate` and `navigationDelegate` are both set. So `auth.openai.com` opens in the default browser, with no confirmation. A script-initiated navigation (not a click) to an outside URL is cancelled silently. Tests: `tests/subscriptions/test_desktop_signin_callbacks.py` (18 cases).
- **Commands shown in the UI are Linux commands: desktop wording added (November 2, 2026), not yet seen in a running app.** `harness/desktop_host.py` detects the desktop host: `HASKAP_DESKTOP_CONTAINER=1` (the desktop image under the Mac VM or Windows Docker) or `HASKAP_NATIVE_DESKTOP=1` on darwin (the no-VM Mac API, with `HASKAP_NATIVE_WORKFLOWS` as its capability decision). There, setup and repair text names the app's menu action instead of `./setup.sh`, `./setup.sh link`, `./setup.sh recover-owner`, `./setup.sh status/stop/--restart` or `sudo apt …`: Rebuild backend… (with Lightweight setup off to install), Start / Reconnect for a fresh setup link, Owner recovery, the startup log, Stop backend…. The no-VM Mac runtime says plainly that it cannot install tools or recover the owner yet. Covered: the sign-in/setup/no-password screens, setup link refusals, provider cards and route reasons (Claude, GLM Coding Plan, Kimi Code), Help, mail settings facts, `/api/install` component details, execution-computer hints, snap/git refusals and `harness setup` output (the startup log). `/api/auth/status` and `/api/meta` carry a `desktop` description only behind a desktop app; Linux text is unchanged and tested to be. The Swift app's Runtime menu gained **Owner Recovery** (runs `setup-macos.sh recover-owner` and opens the link it prints); it was not compiled or run here (no Swift toolchain). Still Linux-worded: messages raised deep inside `harness/subscription`, `harness/cad`, `harness/documents`, `harness/catalog/custom.py`, `harness/agents` prompts and `harness/cli.py` help, and the Linux Electron package's native backend (it sets no desktop variable, and its copied checkout can still run `./setup.sh`). The no-VM Mac Electron host's Owner recovery menu still reports the action as unavailable.
- **Addresses and hosts are wrong.** The user reports that things are "not on 127.0.0.1" and some behaviour is wrong because of it. Inside the container the server is on the container's loopback, reached through Docker's port publish and Lima's forward. Links, origins, redirect URLs or "open in browser" addresses that the backend builds from its own view of the host may not match what the Mac sees. Audit every place the backend builds a URL or checks an origin (sign-in callbacks, setup links, CORS/origin checks, links to local servers for previews, CAD viewer, browser checks) under the Mac app.
  - **Audit done (2026-11-02, cloud session; not run on the Mac, its VM or the installed app).** Sign-in callbacks are left to the connector item. New `harness/runtime/desktop_host.py` tells the two desktop hosts apart (`HASKAP_DESKTOP_CONTAINER=1` + `HASKAP_DESKTOP_PORT` for the Lima/Docker container, `HASKAP_NATIVE_DESKTOP=1` for the Electron Mac native process) and gives the window's own origin, `http://127.0.0.1:<published port>`. It only changes wording and turns remote access off; it never lets a request in.
  - Fixed: the setup page's address and sign-in/account code emails now name the desktop window's origin (or "the Haskap app") instead of echoing whatever Host the request carried; Access & devices no longer suggests the container's random host name or Docker bridge IP as a remote address, says why remote access is unavailable behind the desktop app, and the server refuses to enable it there; `/api/meta` reports `desktop_host` and hides the container id as `host_name` (the page then says "the execution computer"). Host, Origin and owner-session checks are unchanged, and tests prove a foreign Host and another loopback port are still refused. 22 tests in `tests/access/test_desktop_urls.py`.
  - Checked and correct as is: Origin/Host checks compare against the server's own port, which equals the published port because `scripts/desktop.py` publishes `127.0.0.1:P:P` and refuses a mismatch; the Electron policy accepts only `http://127.0.0.1:<port>`, which is the Host the backend sees. The CAD viewer frame uses `location.origin` and `/cad-frame/` on the same server. Setup links (`setup_cli._link`) use `127.0.0.1:<port>`, valid because the ports match.
  - Linux-only assumptions still in place (not changed here): (1) agent preview/dev servers and browser checks (`specialists/browser*.py`, `proofs.py`) listen on `127.0.0.1:<port>` inside the sandbox in the container; the Mac cannot reach them and Electron refuses other ports, so the UI must never offer them as links (it does not today). (2) The remote-access gateway (`remote_access.docker_command`, `--network host`) and its Caddyfile assume Haskap and Docker share the Linux host's network; now refused behind the desktop app. (3) `access/peers.py` identifies callers through `/proc/net/tcp`; Mac app requests arrive through Docker's proxy from the bridge gateway address, are not found and count as "same namespace" (safe default, but every Mac-window request shares one rate-limit bucket). On the native Mac path `/proc` does not exist and every caller is SAME. (4) The container entrypoint binds `0.0.0.0` inside the container so Docker's publish can reach it; it relies on the publish being `127.0.0.1` only (enforced by `scripts/desktop.py`) and on the private VM. (5) The troubleshooting report's `execution_computer` and `cli.py`/`setup_cli.py` printed URLs still show the container's own view; the commands themselves belong to the setup-commands item. (6) The native launcher always asks for port 8765, which would collide with a running VM or container that publishes the same port (not checked here).
  - Still unverified: none of this has been run in the Mac app; the code email wording, setup address and Access page need checking there.
- Overall: test the Mac app as a person would, from owner setup through a connector sign-in and an agent run, and list each Linux-only assumption found.
  **Tested November 3 (installed app at 9791bd2, its own bundled Python and source, a scratch data folder, port 8899, HASKAP_LOCAL_ONLY=1 with the Gmail SMTP stand-in; no real account).** The person's screen was not used (screen access to the Haskap window was declined), so the canonical frontend was driven in a browser against the installed backend. Worked: the setup page at `http://127.0.0.1:8899/#setup=<grant>` (the launcher's handshake grant, as the Electron window uses it), the Gmail form, the emailed code and enrolment, the main page, Models & usage, Access & devices (owner, this browser's session, remote access Off with the Mac reason), Compute, System & storage, and "Run installation checks" (passed, 8 tests). Linux-only assumptions found, none fixed yet:
  1. The "Haskap is ready" dialog lists the Linux toolchain pins (Claude Code 2.1.296, Codex 0.160.0) instead of the native Mac pins and says every toolchain "cannot install it yet". **Fixed (November 3, `parity5/installer`, committed locally, not pushed; not yet seen in the running Electron window).** In the native Mac app (`desktop_host` "native-macos") `harness/install.py` now reports Claude Code as `native_claude.SUPPORTED_VERSION` (2.1.316) and Codex as `native_codex.VERSION` (0.160.1), ready from the native checks (`native_claude.find`: sha256 + `--version`; `native_codex.find`: sha256), whether or not native workflows are on; Codex is "unavailable" on Intel Macs (no verified pin). Every missing component now says "choose Install for it in Settings > System & storage > Tools on this Mac", and the ready dialog and a new **Tools on this Mac** card in System & storage (`harness/ui/page/app_install.js`) carry an Install button. The page sends only a component id (`POST /api/install`, owner session, same-site, this Mac only; `GET /api/install/job` for progress); `harness/runtime/app_install.py` runs one install at a time in a child process of the backend (its own Python with `-I`, credential-free environment) that calls the same `install.install_component` as `harness setup install`, with every check unchanged, into the app's data folder (`toolchains.install_root`), no sudo. Refused while a workflow run or conversation turn of this backend is under way, while another install runs, for a component that is unavailable on this Mac (git stays Apple's), and on every other host (404). New native installers: `native_claude.install()` downloads `downloads.claude.ai/claude-code-releases/2.1.316/darwin-<arch>/claude`, reads at most the published size and requires exactly that size and `PUBLISHED_SHA256`, then requires the copy to report 2.1.316 (else removed), into `<data>/toolchains/native-claude/2.1.316/claude`; `native_codex.install()` (Apple silicon only) checks the npm tarball's SHA-512 against `PACKAGE_INTEGRITY` before reading any member and keeps only `PACKAGE_MEMBER`, a regular file, with `BINARY_SHA256`, into `<data>/toolchains/native-codex/0.160.1/codex`. `find()` / `installed()` accept those copies last, with the same checks plus owner-only write permissions; the Electron Terminal sign-in (`signin.cjs`) also looks for the Claude copy in its data folder. Writing now installs Node first (Mermaid needs it). Real installs on this Mac through the backend job into scratch data folders: document readers (5 s, also the opt-in `HASKAP_APP_INSTALL_TEST=1` test), Node (10 s), Kimi Code CLI (5 s), writing tools with Graphviz built from source and the TeX cache warmed (671 s), native Claude Code 2.1.316 (21 s, real 310 MB download, sha256 matched, `--version` ran from the data folder), and native Codex 0.160.1 (real download, SHA-512 and sha256 checked, `codex --version` reports 0.160.1; run with `find` limited to the in-app copy because this Mac has a Homebrew Codex). Unverified: the buttons in the Electron window (the page was not opened), CAD, pnpm and Chrome through the job, a Claude sign-in and a native workflow run using the in-app Claude or Codex copy (Keychain sign-in from that path, Seatbelt grants: the binary's folder is granted readable as before, now inside the data folder), Intel Macs. The provider cards' own install text (accounts.py) is another branch's; `platform_text` hints now name 2.1.316 / 0.160.1 and the Tools page.
  2. The Claude and GLM cards in the 9791bd2 build said to install Claude Code although 2.1.316 is installed; the pin was 2.1.311 (fixed by a4c42e8). **Fixed November 3 (parity5/wording, not pushed):** the Mac cards name the exact Claude Code version (the installer's INSTALL text, kept as is).
  3. Access & devices says every browser signs in "through the HTTPS gateway or through an SSH tunnel" (`harness/ui/index.html`) while the Mac app has remote access off and no gateway; and "In the Haskap folder on <host>, .venv/bin/harness access sessions list and revoke" names a path the app bundle does not have. **Fixed November 3 (parity5/wording):** with `nativeMac()` the page says sign-in happens in this Mac's Haskap window and a browser is revoked or signed out from the page; no HTTPS gateway, SSH tunnel or `.venv/bin/harness` text. Other hosts keep the old text.
  4. System & storage says checks run "on the execution computer"; route_policy.py and exec_hosts.py messages say the same. Compute calls the Mac "This PC" (`harness/compute/resources.py`). **Fixed November 3 (parity5/wording):** the Mac wording table also turns "This PC"/"this PC" into "This Mac" in API answers, and the unwrapped System & storage and Compute page strings go through `platformText`; sources unchanged, so Linux/Windows still say "This PC" and "the execution computer".
  5. The setup page's fallback text says to run ./setup.sh (`index.html`), which the Mac app does not have. **Fixed November 3 (parity5/wording):** on the Mac app that fallback says to quit Haskap and open it again (the launcher handshake makes a setup grant at each start while no owner exists); not exercised in the running Electron app. Also (parity5/wording): on the Mac, `exec_hosts` missing-program hints say "choose Install" only for `app_install.APP_COMPONENTS`; git points to `xcode-select --install` (no sudo), OpenSSH is said to ship with macOS, other components say the Mac app cannot install them.
  6. **Fixed November 3 (parity5/launcher, not pushed).** `launcher.py --serve` failed with ModuleNotFoundError under `python -I` because `accounts`, `chat` and `routes` (the native extension beside the launcher) were found only through the script folder that `-I` drops from `sys.path`; `--check`/`--doctor` never import them. Reproduced with the installed app's bundled Python and the worktree as source root: startup error line, no server. `serve()` now puts exactly two fixed folders on `sys.path` (the launcher's own resolved folder and `--source-root`), never the working folder or PYTHONPATH. `tests/native_runtime/test_launcher.py` starts `--serve` under `-I` from an empty cwd and a stripped environment (fails before the fix, skipped on a Python without the runtime packages). Electron now starts the launcher (`--serve` and `--doctor`) with `-I` too (November 4, `parity6/electron`, not pushed); `cleanEnvironment()` still strips PYTHON* variables. Verified by starting the real launcher with the argument list `LocalBackend` builds, the installed app's bundled Python 3.12 and the worktree as source root: handshake accepted, agent execution reported enabled, stopped afterwards. The "Native provider status unavailable" first line is a separate item, not touched. The installed app still carries the old launcher until rebuilt.
  7. No simulated-model run is possible from the installed app: scripted agents exist only in the developer demo (`make demo`, dev/tools), which the app bundle does not ship. Run on this Mac from a source checkout (`scripts/demo_walkthrough.py`, the project's Python 3.12 venv, scratch HASKAP_HOME/XDG folders), the demo's preparation stopped at its first scripted agent turn: the turn's harness failed to import `openhands.sdk.llm.llm` (the traceback was cut off inside importlib's `get_code`, i.e. while reading the module's source). **Investigated November 3 (parity5/launcher): two separate causes, neither fixed because both fixes would widen or redesign the sandbox.** (a) The demo's Python was the shared dev venv `work/native-runtime-venv`, whose editable installs (`openhands-sdk`, `haskap`) point at `work/pearl`; the demo ran from another checkout, and the agent's Seatbelt policy (correctly) reads only its own checkout, so `import openhands.sdk` got `PermissionError: Operation not permitted` on `work/pearl/vendor/...` (the traceback's last line, hidden by the 600-character cut; the demo now shows the start and end of a long failure). It is not the ~/Documents location, File Provider or bytecode: a copy of that venv inside the checkout, with the editable paths repointed to it, imported fine under the same policy. Run the demo with a venv installed editable from the checkout it runs in. (b) With (a) cleared, the scripted harness (`tests/support/standin.py`, the file the demo writes as `scripted_harness.py`) starts its own stand-in provider with `ThreadingHTTPServer(("127.0.0.1", 0))` inside the agent, and the native policy refuses an agent's `bind` (agents only get listeners Haskap made), so every scripted turn fails with `PermissionError` at that line. Allowing agent binds would widen real runs; the stand-in would have to take a Haskap-made listener (the Kimi gate's approach) or be hosted by the demo process, which is a larger change not made here. A scripted agent turn under the Mac sandbox therefore still does not complete; unverified inside the installed app.
  Not checked: the code email's wording (the stand-in kept only the code), a connector sign-in, an agent run with a real model, the account cards in the Electron window itself.

## Already verified

- **Native macOS headless Chrome (November 3, pushed as 7bc4d22): renders inside Seatbelt for Mermaid and the CAD viewer; the browser specialist stays refused.** Chrome still resolves only to a Developer ID-verified, notarized bundle (toolchains copy, then /Applications). A tool that runs it gets `macos_seatbelt.profile(chrome=True)` (only Mermaid's renderer in `harness/writing/diagrams.py` and the CAD viewer worker; never other tools or the outer worker), which adds exactly: mach-lookup `com.apple.coreservices.launchservicesd` (HIServices aborts the browser without it; `lsopen` stays denied), mach-register and mach-lookup of the prefix `com.google.Chrome.MachPortRendezvousServer.` (Chrome's own per-pid rendezvous; FATAL/hang without), and network-bind of Unix sockets only inside the tool's writable places (ProcessSingleton; exit 21 without). The CAD viewer's WebGL variant (`chrome="webgl"`) adds only IOKit user client `IOSurfaceRootUserClient` (no WebGL context or screenshot without). Chrome runs with `--no-sandbox` because Seatbelt does not nest (Chrome's helpers cannot apply their own profile), over the DevTools pipe, with `MAC_CHROMIUM_TMPDIR` in the tool's folder. No WindowServer, preferences, fonts, IOKit beyond IOSurface, shared memory, network or process-info grants; `PROCESS_INFO_RULES` stay. `chrome_probe()` reruns every probe control (process visibility included) plus Mach/socket controls under that policy before any Chrome start (`confine_check.chrome_problems`). Verified here (macOS 27.0.1, Chrome 156, `tests/native_runtime/test_chrome_policy.py`): a local page's DOM after its script and a screenshot over the DevTools pipe, WebGL draw/readback via SwiftShader, Chrome refused without the grants, all controls under both variants, and Mermaid SVG+PDF through `diagrams.render` with Node and Mermaid installed into a scratch toolchains folder (opt-in `HASKAP_MERMAID_TEST=1`). Not working: Chrome's command-line `--dump-dom`/`--screenshot` modes crash (SIGSEGV/SIGBUS) without the WindowServer port, which stays refused; Haskap drives Chrome over the pipe instead. Unverified: Chrome under worker-UID routing (refused explicitly). The browser specialist stays refused: its sandbox needs a private network namespace (bubblewrap) that Seatbelt cannot provide.
- **CAD viewer on macOS (November 3): verified end to end on Apple Silicon with the existing pins; no new pins were needed.** `config/cad/requirements.txt` already carries sha256 hashes for the macOS arm64 wheels (build123d 0.13.0 on cadquery-ocp-novtk 8.0.1.1.0, bd_warehouse 0.4.0, numpy, scipy, scikit-learn), and `requirements.lock` for Playwright 1.63.0 (macOS arm64 wheel; its bundled Node driver is Developer ID-signed arm64); both install with `uv pip install --require-hashes` and no sudo. three-cad-viewer 5.1.3 comes from `npm ci` against the lockfile's sha512 as on Linux. The real `install_component("cad")` into a scratch toolchains folder took 34 s (licence scan clean, reference ready, 8417 entries). Playwright drives only the signature-verified Google Chrome (`executable_path`), never its own downloaded browser. Result: a box with a hole, confined kernel worker (plain policy) then confined viewer worker (`chrome="webgl"`, no grants beyond the existing IOSurface one), rendered a 960x720 PNG (opaque shaded faces and edges, a second view differs) in about 4 s after Chrome starts; the viewer refuses to start without the Chrome grants. Opt-in test `tests/native_runtime/test_mac_cad.py` (`HASKAP_CAD_TEST=1` and `HASKAP_TOOLCHAINS`), plus mocked tests that always run. Two Mac bugs found and fixed on the way: macOS cannot lower `RLIMIT_AS`, so the kernel worker and `harness/cad/driver._limit` died at start ("current limit exceeds maximum limit"; now only that cap is skipped, on a Mac only, so **the 4 GiB memory cap on a model's code and the kernel is not enforced on macOS**, CPU time, file size and the Seatbelt policy are); and the kernel's STEP reader returns an empty model, not an error, for a file it may not read, which showed as invalid viewer JSON (now refused: "the STEP export has no solids or surfaces, or could not be read"). Not verified: the CAD check's model runner (`harness/cad/driver.py` under Seatbelt, building a model from source) and the run page's CAD model panel in the running app, Intel Macs, and the Mac app's own bundled Python with Playwright (the test ran with a 3.12 virtual environment holding the lock's wheels).
- **Graphviz on macOS (November 3, pushed as 9791bd2): built from source on Apple Silicon; Intel Macs stay refused.** `harness/writing/install._graphviz` on a Mac first downloads Kitware's CMake 4.4.4 universal tarball (sha256 pinned from Kitware's cmake-4.4.4-SHA-256.txt, equal to GitHub's asset digest), then requires CMake.app to pass codesign --strict --deep, team W38PE5Y733, org.cmake.cmake and Gatekeeper notarization before anything is built; it builds the same pinned M4, Bison and Flex as Linux, then Graphviz 16.1.0 from its pinned source with Homebrew/MacPorts/XQuartz/`/usr/local` prefixes ignored and optional parts off. The build is refused if `dot_builtins`, Graphviz's libraries or its plugins link anything outside `/usr/lib`, `/System` or `@rpath`, and it is smoke-tested in SVG, PDF and PNG. PDF comes from the Quartz plugin, so Ghostscript/ps2pdf is not needed on a Mac (`runtime.preflight` and `diagrams._render_mac`), and dot runs under the plain tool policy (no Chrome grants). Verified here (macOS 27.0.1): the real `_graphviz` install into a scratch toolchains folder (247 s), the opt-in `tests/native_runtime/test_mac_graphviz.py` (`HASKAP_GRAPHVIZ_TEST=1`: self-contained linkage, confined SVG+PDF through `diagrams.render`, the policy blocks writes outside), and mocked install tests. Not verified: the full `install_writing` (Tectonic plus TeX cache warm-up) with Graphviz, bit-identical rebuilds, an Intel Mac build (`darwin-x64` stays refused).
- **Route cards show NOT READY (November 3, pushed as 075c151):
  done, tested with readiness patched.** On the native Mac app the ChatGPT
  (`accounts._plan_route`) and Claude (`_claude_code_route`) cards now say
  "Unavailable" with the plain NOT READY reason, as GLM's already did: while
  native workflows are on, from `native_codex.readiness()` /
  the new `native_claude.readiness()` (the same gate as Codex: Seatbelt
  controls plus a same-user boundary or routed worker slots); when the
  launcher's startup check turned them off, from its fixed, path-free reason,
  which the launcher now hands on in `HASKAP_NATIVE_NOT_READY_REASON`
  (`macos_sandbox.startup_refusal()`; text only, it enables nothing, and it is
  never set when the owner turned workflows off, which keeps the old "not
  enabled yet" wording). GLM uses that startup reason too. READY leaves the
  normal route (installed, limits). These cards govern workflow runs only; the
  Mac's text-only Claude/ChatGPT conversations (native-macos accounts/chat)
  never read them, so chat is not blocked, and each reason says so. The run is
  still refused at start by `cli._enter_sandbox` whatever the card says.
  Linux and container paths are unchanged (no readiness is consulted off the
  native Mac app). Tests: `tests/native_runtime/test_mac_route_readiness.py`
  (14). On this Mac the real gates all return READY. Unverified: the cards in
  the running Electron/Swift app, and a real NOT READY Mac.
- **Installed Mac app (November 3): `/Applications/Haskap.app` rebuilt from 9791bd2, ad-hoc signed, deep signature verified.** The installed app's `launcher.py --doctor` (its bundled Python) reports READY: Seatbelt present, 17/17 same-user controls, other processes' arguments and environment unreadable, agent execution available with no helper and no sudo. The previous build is kept in `~/Library/Application Support/Haskap/backup/Haskap-20261103-011837.app`. Not checked in the running window: the account cards and Chrome rendering.
- The Mac app's VM is now native: Lima `vz` (Virtualization.framework) at the Mac's own architecture, aarch64 Ubuntu 26.04 on this Apple Silicon Mac, no QEMU or CPU emulation. VM boot to ready took about 2.5 minutes.
- On that VM, Haskap's full install completed on aarch64: uv, Node, Codex, Kimi Code CLI, Claude Code and pnpm from the arm64 pins (each checked against its publisher's digest), Google Chrome 156 arm64 from Google's signed repository, the CAD tools built from source (209 s) and the document readers. `setup-macos.sh doctor` reports Landlock ABI 8, seccomp user notification and bubblewrap all working; the backend container is healthy and the app opens on the owner setup screen.
- Fixed along the way (never reached before on any architecture): the probe's seccomp syscall number was x86-64 only; Docker's masked `/proc` stopped bubblewrap (`systempaths=unconfined`); `/opt/haskap` was root-owned in the image; Chrome's install needed fresh apt lists; Lima 2.2's catch-all port rule matched only `0.0.0.0` listeners (now `guestIPMustBeZero: false`).
- `/Applications/Haskap.app` rebuilt from this branch with the 4 CPU / 4 GiB defaults and the null-safe VM mount guard; clean ZIP checksum, signature and native `--self-test` passed. Older app copies (Trash, Downloads ZIP, temporary builds) were deleted at the user’s request.
- The existing-VM guard no longer refuses a safe VM whose Lima config has `mounts: null`; it still refuses VMs with mounts or SSH agent/X11 forwarding (checked with Lima 2.2.1).
- Windows/Linux package CI fixed: target-platform launch paths and .deb metadata. Run 40396163941 passed on Windows, Linux and macOS.
- Native Apple Silicon app installed and launched from `/Applications/Haskap.app`; no browser/IP entry required.
- Clean Mac ZIP signature verification, native URL/token-redaction self-tests, six packaging tests and eleven desktop host/schema tests passed.
- UI preview tests: 27 passing. Hold-to-wiggle, whole-surface dragging, hide/restore menus, fonts/themes and background effects have browser evidence under `outputs/screenshots` in the parent workspace.
- Main remained at `e16a7a639c7d9b376371c8121fa150ebd2308e7c` when last checked.

## Local locations

Canonical checkout: `work/pearl` beneath the task workspace. Preview: `outputs/pearl/Preview.html`. Native app installation screenshot: `outputs/screenshots/macos-installed.png`.

## Small UI/desktop bugs fixed

- Shared desktop startup failures and completed diagnostics retain their result instead of being overwritten by generic ready/finished messages. A successful retry clears the old failure.
- Theme carousel navigation refreshes after a layout resize or delayed insertion, and its previous resize observer is disconnected when Appearance is remounted.
- Tab closes workspace visibility menus through the normal focus-return path before continuing keyboard navigation.
- Validation: 27 UI tests (including 44 appearance checks) and 14 desktop tests passed. Browser checks retained focus on a usable control after tabbing out of the menu. These source fixes do not update or restart the installed app or VM.

## Desktop behavior pass

- Native File/Settings/Home commands now follow desktop conventions, using the existing workspace controls and sign-in/modal guards. Runtime lifecycle actions have no accelerators; Cmd+R no longer starts a backend. Edit/Window menus support platform conventions.
- Native Mac window size/position are retained; closing keeps the app available and Dock reopening restores its window. Quit retains the existing explicit VM-stop choice. The current visual design is preserved.
- Checked without starting a VM: signed Apple Silicon preview build, native URL/command self-tests, 23 Mac packaging/bootstrap/command tests and 19 shared desktop tests. Installed app replacement is separate; no existing app/runtime was restarted by these checks.


## Boss feedback pass

- Restored local-time greetings and supplied logo above new conversations; removed duplicated home branding/copy. Setup is explicit pills; suggestions have explanations and more editable starting points. Profile hover feedback restored.
- Appearance now shows a theme grid with Christmas/Halloween and local logo variants. Font selection has searchable samples; detailed color editing remains under Advanced.
- Fixed Designer hiding the independent-review stage it required for whole-workflow proposals. Disabled optional web access now reports an accurate warning; required research/review gates remain intact. Four deterministic regressions passed; no live Designer turn claimed.
- Added System installation checks, a guarded complete-suite launcher for source installations, and downloadable confirmed removal instructions. No removal was executed; the existing app and stopped VM were preserved.
- Developer implementations moved to optional dev/tools; runtime retains tests and the isolated runner. Separate reproducible developer artifact added to CI. Complete source tests require the matching developer package; installation checks do not.
- Platform packaging remains as previously configured: Mac AppKit, Windows/Linux Electron. This feedback pass does not claim connector sign-in, full ARM64 security-suite completion or end-to-end agent execution; unresolved items above still apply.


## 2026-10-28 theme, alignment and Mac responsiveness fixes

- Sidebar/message CSS marks and welcome images now use the same saved seasonal logo. Home and Designer welcome headings/logo are centered. Unset profile labels no longer inherit the welcome page’s `.empty` layout.
- Theme tiles show miniature workspace layouts. Web-search badges use readable theme neutrals; primary/setup hover and active states keep matched text/background colors. Run and workflow graphs derive their frames, loop areas, dots and connectors from the current palette while retaining status glyphs and labels. Print-light PNG exports retain their existing contract.
- Hidden workspace/stream polling now pauses and catches up on visibility return, retaining stream cursors. Native Mac startup logs batch layout updates and retain a Unicode-safe bounded tail. WebKit failures report explicit recovery without an automatic reload/backend restart.
- Targeted validation: 30 UI tests, including 612 real-Chrome control/contrast checks across 17 palettes; 30 graph theme checks; six polling-visibility cases; 23 native Mac packaging/bootstrap/command tests and native self-tests. Browser preview confirms seasonal marks, centered welcome/Designer, unset badges and populated graph colors.
- The Mac workspace remains a shared HTML interface inside WKWebView, not a SwiftUI port. A navigation that page script (not a click) starts to an outside http(s) site in the top-level frame used to be cancelled silently; the legacy Swift app now asks first ("Open this site in your browser?", host only) and opens the default browser only on confirmation (November 4, compiled and `--self-test` run; the dialog itself was not exercised in a running window). Outside sites are never loaded in the web view. No live workload performance benchmark, provider callback fix, complete ARM64 security-suite rerun or end-to-end Mac agent run is claimed. Existing app/VM state was not changed.

## 2026-11-02 GLM Coding Plan on macOS (Seatbelt + Z.ai gate)

- Done: on a Mac with native workflows, `ClaudeRuntime._glm_start` starts a `macos_net.ZaiGate` and each turn runs the verified official Claude Code under a Seatbelt policy (`harness/subscription/glm_macos.py`) whose only network is that gate; the finished policy is checked with `verify_profile` at start and at every turn, and any problem refuses. It is offered and started only when `macos_sandbox.available()` (Seatbelt controls + worker identity readiness, the gate native Claude workflow tools run behind) says ready; NOT READY stays refused with the reason. The gate is closed on `close`/`purge`. `macos_seatbelt.command(carry=...)` grants named variables (the key, base URL, config dir; never proxies) to a child. Linux bubblewrap/zai_gate path unchanged. Tested: a real sandbox-exec child via `_command` reaches only api.z.ai:443 through the gate (local upstream, fake key); manually, the installed Claude Code 2.1.316 run through the same path sent one CONNECT api.z.ai:443 and nothing else.
- Unverified: a real GLM turn against Z.ai with a real key; the verified CLI pin (moved to 2.1.316 on November 3, which is installed here); a real GLM turn on a Mac where native readiness passes (this Mac is now READY on the same-user boundary; GLM's Claude Code under the tightened policy has not been run); tool calls through the MCP bridge/tool socket under this policy; the desktop UI for the GLM card on Mac.
