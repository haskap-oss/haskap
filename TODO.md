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

- **Connectors don't work (November 2, diagnosed per flow; fixes not verified on the Mac, the Windows host or real accounts).** No port forward was added; the VM and Docker paths still publish only the app's port. Table below. "Container path" is the Swift Mac app's Lima VM, the Windows Docker path and `HASKAP_DESKTOP_BACKEND=docker`; "native path" is the no-VM Electron Mac app.

  | Flow | How it signs in | Container path before | Container path now | Native Mac path |
  | --- | --- | --- | --- | --- |
  | ChatGPT plan (also the Codex runtime, which uses these tokens) | Haskap's own PKCE sign-in; OpenAI returns to `http://127.0.0.1:<port>/auth/callback` | **Broken.** The callback listener was on a random port inside the container, which the browser cannot reach | **Fixed.** With `HASKAP_DESKTOP_CONTAINER=1` the attempt opens no listener and returns to the app's own port; the UI server answers `/auth/callback` by the attempt's state. State, PKCE, ID-token, client and plan checks are unchanged. Unverified against real OpenAI: it relies on OpenAI accepting any loopback port, which the code comments say its docs allow | Listener runs on the Mac itself, so the browser can reach it. Unchanged, not checked in the app |
  | Claude subscription | Claude Code's own `claude auth login`. Relaying the code through Haskap's page stays restricted (`route_policy` `SIGNIN_RELAY`), so the page shows a terminal command | **Broken.** The command was for a shell inside the container and the page named the container's host name | **Fixed (command only).** The page shows a command for the person's own terminal: `docker exec -it haskap-desktop … entrypoint.py claude-signin`, or the Lima or Windows-VM form from `HASKAP_DESKTOP_ENGINE`, which the launcher now sets. `scripts/desktop.py claude-signin` does the same. The person pastes Anthropic's code at Claude Code's own prompt; nothing is relayed. Not run on a real engine. Containers created before this change have no `HASKAP_DESKTOP_ENGINE` and show the Docker form; on the Mac VM that form needs the `limactl shell` prefix | **Fixed (command only).** The command included `CLAUDE_CONFIG_DIR=~/.claude`, but the native runtime reads the CLI's default sign-in, and Claude Code stores the sign-in for an explicit config dir separately (believed to be a separate Keychain item; not checked on a Mac). It is now the plain official CLI command |
  | Kimi Code | Device code: Kimi's own page and user code; nothing returns to Haskap | Works by design: the Kimi CLI server is on container loopback and only the backend talks to it | Unchanged | Refused: the Kimi Code CLI needs bubblewrap, which macOS doesn't have. Left refused |
  | GitHub | Personal access token pasted in Settings; no OAuth app or callback | Works | Unchanged | Works |
  | API keys (Anthropic, OpenAI, OpenRouter, Z.ai, Kimi platform) | Pasted key, checked server-side | Works | Unchanged | Works |
  | Owner email | SMTP with the person's credential; no OAuth (Outlook personal accounts are unsupported by design) | Works (item 2 owns mailer links) | Unchanged | Unchanged |

  Still open: an app menu item that opens a terminal running `claude-signin` (Swift app, Windows Electron), so nobody has to copy a command. In Electron, OpenAI's page opens through the page's link and the external-link confirmation, because `about:blank` windows are denied. The Swift app's WKWebView handling of that link was not checked. Tests: `tests/subscriptions/test_desktop_signin_callbacks.py` (18 cases).
- **Commands shown in the UI are Linux commands.** Setup and troubleshooting text tells the person to run `./setup.sh`, `./setup.sh link`, `sudo apt-get …` and so on. On the Mac those must run inside the VM's container, so the person can't run them as written. The Mac app needs its own wording or buttons (for example Haskap > Rebuild backend, or a menu item for a fresh setup link), or the UI must know it runs behind the desktop app (`HASKAP_DESKTOP_CONTAINER=1` is already set in the container).
- **Addresses and hosts are wrong.** The user reports that things are "not on 127.0.0.1" and some behaviour is wrong because of it. Inside the container the server is on the container's loopback, reached through Docker's port publish and Lima's forward. Links, origins, redirect URLs or "open in browser" addresses that the backend builds from its own view of the host may not match what the Mac sees. Audit every place the backend builds a URL or checks an origin (sign-in callbacks, setup links, CORS/origin checks, links to local servers for previews, CAD viewer, browser checks) under the Mac app.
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
