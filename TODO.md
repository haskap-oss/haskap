# Desktop handoff TODO

The complete UI and desktop project is on `ui/glass-desktop`. Keep using this branch. The former three remote UI branches were deleted at the user’s request. Never merge or push this work to `main`. Every new commit needs a descriptive subject and body describing behavior and validation.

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
  No authentication or model request was made. The remaining identity boundary
  is described in `desktop/native-macos/worker-helper/DESIGN.md`; it is a design
  proposal, not an installed helper. No VM was started or modified.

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
- Run the full test suite on ARM64 Linux (inside the Mac VM's container: set `HASKAP_TEST_ISOLATED_TOOLCHAINS=/home/haskap/haskap-data/toolchains`). The security suite on aarch64: 1012 passed, 7 failed, 26 errors, 3 skipped. The errors are in `tests/security/test_check_network.py` (every network-kind case) and `test_checkout_data_hidden_under_another_root.py`; the 7 failures' names were not kept. A second run to get the reasons was killed (exit 137, likely out of memory in the 4 GiB VM). Re-run with more VM memory and fix or explain each one.
- The unused x86-64 QEMU VM was moved to `~/Library/Application Support/Haskap/haskap-x86-qemu-unused`. It never finished booting and holds no work; delete it when the user agrees.
- Linux Electron packages and the Windows Docker path are still x86-64 only.

## Known problems in the Mac app (reported by the user, not yet investigated)

The backend runs in Linux inside the VM, but the person uses it from a Mac app. Parts of the UI and backend still assume they run on the same Linux computer as the person.

- **Connectors don't work.** Not yet diagnosed. A likely cause: sign-ins and connectors that use a local callback or a local server (Claude subscription, Codex/ChatGPT, Kimi Code device sign-in, GitHub, other OAuth flows) listen on ports inside the VM. The VM forwards only the app's port (8765) and ignores every other guest port by design, so the browser on the Mac can't reach them. Check each connector's flow and decide, per flow, whether to forward that one port or change the flow. Never open a catch-all forward.
- **Commands shown in the UI are Linux commands.** Setup and troubleshooting text tells the person to run `./setup.sh`, `./setup.sh link`, `sudo apt-get …` and so on. On the Mac those must run inside the VM's container, so the person can't run them as written. The Mac app needs its own wording or buttons (for example Haskap > Rebuild backend, or a menu item for a fresh setup link), or the UI must know it runs behind the desktop app (`HASKAP_DESKTOP_CONTAINER=1` is already set in the container).
- **Addresses and hosts are wrong.** The user reports that things are "not on 127.0.0.1" and some behaviour is wrong because of it. Inside the container the server is on the container's loopback, reached through Docker's port publish and Lima's forward. Links, origins, redirect URLs or "open in browser" addresses that the backend builds from its own view of the host may not match what the Mac sees. Audit every place the backend builds a URL or checks an origin (sign-in callbacks, setup links, CORS/origin checks, links to local servers for previews, CAD viewer, browser checks) under the Mac app.
  - **Audit done (2026-11-02, cloud session; not run on the Mac, its VM or the installed app).** Sign-in callbacks are left to the connector item. New `harness/runtime/desktop_host.py` tells the two desktop hosts apart (`HASKAP_DESKTOP_CONTAINER=1` + `HASKAP_DESKTOP_PORT` for the Lima/Docker container, `HASKAP_NATIVE_DESKTOP=1` for the Electron Mac native process) and gives the window's own origin, `http://127.0.0.1:<published port>`. It only changes wording and turns remote access off; it never lets a request in.
  - Fixed: the setup page's address and sign-in/account code emails now name the desktop window's origin (or "the Haskap app") instead of echoing whatever Host the request carried; Access & devices no longer suggests the container's random host name or Docker bridge IP as a remote address, says why remote access is unavailable behind the desktop app, and the server refuses to enable it there; `/api/meta` reports `desktop_host` and hides the container id as `host_name` (the page then says "the execution computer"). Host, Origin and owner-session checks are unchanged, and tests prove a foreign Host and another loopback port are still refused. 22 tests in `tests/access/test_desktop_urls.py`.
  - Checked and correct as is: Origin/Host checks compare against the server's own port, which equals the published port because `scripts/desktop.py` publishes `127.0.0.1:P:P` and refuses a mismatch; the Electron policy accepts only `http://127.0.0.1:<port>`, which is the Host the backend sees. The CAD viewer frame uses `location.origin` and `/cad-frame/` on the same server. Setup links (`setup_cli._link`) use `127.0.0.1:<port>`, valid because the ports match.
  - Linux-only assumptions still in place (not changed here): (1) agent preview/dev servers and browser checks (`specialists/browser*.py`, `proofs.py`) listen on `127.0.0.1:<port>` inside the sandbox in the container; the Mac cannot reach them and Electron refuses other ports, so the UI must never offer them as links (it does not today). (2) The remote-access gateway (`remote_access.docker_command`, `--network host`) and its Caddyfile assume Haskap and Docker share the Linux host's network; now refused behind the desktop app. (3) `access/peers.py` identifies callers through `/proc/net/tcp`; Mac app requests arrive through Docker's proxy from the bridge gateway address, are not found and count as "same namespace" (safe default, but every Mac-window request shares one rate-limit bucket). On the native Mac path `/proc` does not exist and every caller is SAME. (4) The container entrypoint binds `0.0.0.0` inside the container so Docker's publish can reach it; it relies on the publish being `127.0.0.1` only (enforced by `scripts/desktop.py`) and on the private VM. (5) The troubleshooting report's `execution_computer` and `cli.py`/`setup_cli.py` printed URLs still show the container's own view; the commands themselves belong to the setup-commands item. (6) The native launcher always asks for port 8765, which would collide with a running VM or container that publishes the same port (not checked here).
  - Still unverified: none of this has been run in the Mac app; the code email wording, setup address and Access page need checking there.
- Overall: test the Mac app as a person would, from owner setup through a connector sign-in and an agent run, and list each Linux-only assumption found.

## Already verified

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
- The Mac workspace remains a shared HTML interface inside WKWebView, not a SwiftUI port. No live workload performance benchmark, provider callback fix, complete ARM64 security-suite rerun or end-to-end Mac agent run is claimed. Existing app/VM state was not changed.
