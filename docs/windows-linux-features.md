# Windows/Linux feature acceptance audit

Goal 4 is **not complete**. This audit separates source implementation, automated
regressions and actual platform acceptance. It does not treat Linux tests that
simulate desktop variables as Windows GUI evidence. Setup duration is not the
focus of this audit; the 1,800-second deadline and confinement checks remain.

## Feature matrix

### Current continuation: isolated parity5 validation

- Parity4 NSIS build reported exit **0**, but the attempted separate installation
  failed its payload check: `harness/ui/index.html` was absent. Its installed
  inventory listed 1,980 files versus 2,738 in `win-unpacked`; the installer
  artifact changed during this continuation. This installation is **not accepted**;
  no repair-by-copy or readiness bypass was used. The exact concurrent writer has
  not been established.
- The normal writing retry exited **1** before Mermaid: the Graphviz download
  ended with `http.client.IncompleteRead` after its prerequisite builds. Retain
  this separately from the earlier npm `ETIMEDOUT`.
- `_fetch` now retries interrupted transfers from byte zero at most three times.
  Partial bytes are discarded; size limits, digest checks, HTTP/TLS refusals and
  the enclosing setup deadline remain. A real loopback truncated-chunk transfer
  reproduces the failure and passes on retry with the pinned digest checked.
- Focused download/inventory/staging checks: **64 passed, 1 skipped, 13 subtests
  passed**. Broader setup/Windows-backend/newline selection: **358 passed,
  12 skipped, 7 deselected, 26 subtests passed**, exit **0**. These overlap and
  must not be summed. Ruff and scoped whitespace checks passed.
- Isolated snapshot staged at `/tmp/haskap-parity5-stage/Haskap`, source digest
  `d5732476d4ea77377a60f194f2f6e08aa2caae9bc0ccf20323607a3da3416a80`.
  Separate Windows build/output paths are `C:\Users\Quickemu\haskap-parity5-build`
  and `C:\Users\Quickemu\haskap-parity5-windows-dist`. Package build and installer
  exited **0**. Strict complete installed inventory and manifest equality passed;
  installed UI SHA-256 is
  `1654a905534bd28a45d79e9ee9a927a46a183be69ff463eb0ccbf3291ea2790e`.
  Installer SHA-256 remained unchanged throughout installation:
  `92bef4db3aca64991e3757f17807022ad9dd07177507ebff4bd35d80af5b6704`.
  Installed startup renderer passed decoded logo/fonts, collapsed prerequisites,
  no Node exposure and normal close, exit **0**. Only build dependencies are
  shared; no other source/output tree is used for this build.
  The backend build wrapper reported task failure without an exit marker, but
  its image exists and a separate real doctor probe passed **Landlock ABI 7,
  seccomp notification and bubblewrap**. Installed-source launcher verified the
  image revision before starting `haskap-parity5-installed`, loopback **18775**.
  Full setup subsequently **passed**. It reuses only this audit's disposable
  parity4 data volume; parity4 was stopped normally and retained, not removed.
  Additional Electron packaging/startup regression selection: **26 passed**.
  Full Electron rerun: **106 passed, 1 skipped**, exit **0**. Non-browser
  writing/documents/CAD selection: **94 passed, 51 skipped, 13 deselected**;
  skipped live workflows remain open. Latest full-setup progress: Chrome
  signature verification/install passed, Graphviz build/verification completed
  in **239.3s**, locked Mermaid installation completed in **111.4s**, TeX offline
  cache warming/offline verification completed in **149.1s**. All five TeX
  templates compile offline with SyncTeX. `HaskapParity5Ready` exited **0**:
  unchanged bounded installed-launcher readiness, actual mixed Python/Node
  sandbox execution, writing preflight and real Graphviz/Mermaid **SVG and PDF**
  outputs all passed. Docker temporarily still reported unhealthy immediately
  after completion; a subsequent health record and direct health probe passed.
  This is full backend readiness, not installed owner GUI/provider acceptance.
  Retained Windows `haskap-parity5-ready-{result.json,log,exit}`.
  Evidence: `/tmp/haskap-parity5-{download-tests,setup-regressions}.txt` and
  Windows `haskap-parity5-{package,accept,backend}.{log,exit}` where emitted.

### Subsequent Windows browser acceptance (disposable parity6 account)

- Configured a loopback-only SMTP stand-in inside only the disposable parity5
  container. No production account, session injection, authentication bypass,
  Gmail redirection or host filesystem mount was used. Private grants/passwords/
  codes remain in a mode-0600 container file, not this audit or result logs.
- Visible Windows Edge with a fresh profile completed keyboard owner enrollment
  through the real password and emailed-code endpoints. An independent backend
  check confirmed the owner exists. The next automation step failed with
  `Debugger timeout: Runtime.evaluate`; the overall run remains **failed**.
- A separate fresh-profile browser run completed keyboard password/mail-code
  sign-in and reached a non-inert workspace with no Node exposure. Its draft
  reload assertion timed out, so persistence is **not accepted** from that run.
  Retained Windows `haskap-parity6-browser-result.json` and
  `haskap-parity6-browser-signin-result.json`; both explicitly record failure.
- Follow-up input diagnostic also failed, after independently passing sign-in:
  text reached the focused visible composer and a diagnostic input listener
  fired once, but no `draft:*` keys were stored. CDP reported no existing input
  listeners and captured no JavaScript exceptions; the root cause is **not
  established** (do not yet label it a confirmed application regression).
  Retained Windows `haskap-parity6-browser-{draft,diagnostic,input}-result.json`.
  The last diagnostic reports normal browser close and the scheduled task is
  no longer running. Disposable backend/mailbox remain running for follow-up;
  do not print `/home/haskap/parity6-auth-private.json`.
- These are external-browser checks of the installed-source backend, **not**
  the installed Electron workspace, native dialogs or the app's default-browser
  menu round trip. The Windows host launcher uses fixed Docker resource names;
  changing Electron user-data alone does not isolate its backend. Do not launch
  the acceptance app against the owner's default Docker data to claim success.

| Feature | Native Linux desktop | Windows Docker desktop | Remaining acceptance |
| --- | --- | --- | --- |
| Canonical workspace, conversations, planner, workflow editor | Shared frontend/backend | Same source staged into image | Current installed Windows owner-authenticated GUI workflow |
| Agent execution, delegation, reviews, stop/resume, approval gates | Linux confinement | Real Linux engine confinement required, no native Windows fallback | Complete current-package workflow on Windows; skips are not acceptance |
| Python/Node and offline writing/diagrams | Prior Linux live drills passed | Prior private backend drills passed | Revalidate current deliverables; this is not every tool/workflow |
| CAD, research/vision, documents, browser testing | Shared implementations | Same implementations inside Linux container | Feature-specific installed-package runs, including actual exports and browser results |
| Claude subscription terminal login | Account action added in this audit; verified backend CLI/config | Existing fixed Docker terminal action | Real packaged Linux action and Windows provider account/login round trips |
| ChatGPT, Kimi, GLM and API connections, usage/limits | Shared provider code | Same provider code | Real Windows browser return/code flow, renewal, cancellation and subsequent task; local stand-ins alone insufficient |
| GitHub connect, clone, push, PR and approval | Prior Linux provider/publication evidence | Shared backend implementation | Current Windows credential-dependent GUI publication with separate approvals |
| Attachments, native file picker, downloads and clipboard | Shared Electron host policies | Same host policies | Both installed OSes: spaces/non-ASCII paths, actual upload and saved bytes, no host-path assumptions |
| Persistence, reconnect, recovery and graceful stop | Prior Linux live evidence | Private backend evidence, not complete current installed GUI | End-to-end owner recovery, work resumed after restart, correct data retained |
| Open same workspace in system browser | Implemented; browser session separate | Implemented; browser session separate | Installed default-browser round trip on each OS |
| Remote browser access / HTTPS gateway | Available on native Linux | **Explicitly unavailable** in desktop container | Product parity gap; requires an explicitly authorized, authenticated remote transport design, not wider Docker port exposure |
| Local host filesystem / repositories | Backend sees Linux host paths subject to checks | Backend sees container/volume paths, not arbitrary Windows paths | Validate documented import/clone/attachment workflows; do not imply transparent Windows filesystem mounting |
| In-app removal | Detached helper, AppImage/package-specific rules | Registered NSIS uninstaller coordinator | Existing drills are scoped; graphical Debian authorization and latest-package checks remain |
| ARM64 | Architecture/pin paths implemented | Architecture/pin paths implemented | Real ARM64 feature runs on both OSes; CI build is insufficient |

Remote access refusal is explicit in `harness/runtime/desktop_host.py` and
`tests/access/test_desktop_urls.py`; it is not just missing test evidence.
Linux terminal sign-in previously had no menu action (`signin.available`), even
though the backend already supplied a command. The new action uses only
host-derived installed paths and the existing verified CLI. No renderer bridge,
sign-in relay, unverified CLI or unsandboxed execution has been introduced.

## Evidence from this audit

### Capacity and modal-focus continuation

- Added a separate, persistent 96 GiB sparse qcow2 data disk to the Windows
  validation VM; initialized only that newly attached RAW disk as GPT/NTFS,
  `V:` (`HaskapAcceptance`). The system/recovery partitions were not changed.
- Used Docker Desktop's visible Settings → VM resources → disk-image folder
  selection and its explicit move confirmation to relocate the existing engine
  data to `V:\DockerDesktopWSL`. After restart C: had **27,696,578,560 bytes**
  free and V: **77,516,267,520 bytes** free. The four retained containers kept
  their IDs; the engine responded normally. No Docker reset, unregister,
  prune, container removal or volume deletion was performed.
- Built the actual installed parity3 payload with its own `DockerBackend`,
  overriding only the disposable image name (`haskap-parity4:installed`). Build
  and real sandbox probe exit **0**: Windows WSL2 kernel
  `6.18.58.1-microsoft-standard-WSL2`, Landlock ABI **7**, seccomp user
  notification and bubblewrap all passed. Started a new disposable container and
  volume, `haskap-parity4-installed` / `haskap-parity4-installed-data`, through
  that installed adapter, publishing only `127.0.0.1:18774`. Full setup remains
  separate from image/sandbox success; do not interpret these as GUI acceptance.
- Reproduced the GLM Escape failure and retained actual key/focus traces in
  `/tmp/haskap-parity4-glm-diagnostic.txt`: the sheet existed but every Tab and
  Escape reached background controls before its timer acquired focus. Fixed
  shared sheets to take focus synchronously, handle forward/reverse Tab from
  the sheet itself, and still focus the first control in the deferred callback.
  Locked-dialog refusal and return-to-opener behavior are preserved.
- Modal behavior/combined frontend parse: **21 checks**, exit **0**. GLM full
  module **20 passed**; dialog/provider/settings regression **26 passed**;
  keyboard case **five consecutive passing runs**. Electron **106 passed,
  1 skipped**. Initial GLM full run retained **3 failed, 17 passed**: the modal
  defect plus two attachment subprocess import failures in the disposable test
  venv. Configured that venv to import the checkout from foreign working
  directories, then reran the entire module successfully; no attachment
  confinement or product import policy was relaxed. These source changes are
  not yet in the installed parity3 package or its new image.
- Rebuilt Linux AppImage/deb with the focus fix, exit **0**, source digest
  `912788a54351195abccc4ae6857bb150c7fc9950c03f5808cc5aa157d5c9dea2`.
  Actual new packaged renderer/assets/normal close passed, exit **0**. Prepared
  its writable source using production `prepareRoot`; reused only the existing
  disposable profile's interpreter/toolchains. Full normal readiness checks
  passed, then the actual new packaged executable passed keyboard password and
  mail-code sign-in, non-ASCII attachment digest/extraction/preview, draft
  reload persistence, and exact **543-byte** export saving; normal close exit
  **0**. Mail delivery remains a loopback stand-in; file/save destinations remain
  CDP-controlled, not native dialog acceptance.
- With Node explicitly on the test PATH, staging/UI-refresh selection exposed
  a stale Python wrapper expecting the removed Designer suggestions counter.
  Updated only that wrapper's name/docstring/result key to match its existing
  JavaScript checks of the current Designer introduction and absent chips.
  Full selection then **58 passed, 3 subtests passed**, no skips. The initial
  failing run is retained as `/tmp/haskap-parity4-staging-node.txt`.
- New Windows packaging is running from the same staged payload in a separate
  output directory. Preserved its old staging tree and a ZIP before replacement.
  The private Windows backend subsequently became healthy, but full-toolchain
  acceptance **failed**: Mermaid's npm dependency download ended in
  `ETIMEDOUT` after 232.2s. All other listed toolchains passed, including CAD,
  documents and the Graphviz build; writing remained explicitly unavailable.
  Retained `/tmp/haskap-parity4-windows-setup-result.txt` and
  `/tmp/haskap-parity4-mermaid-failure.txt`. A normal `./setup.sh install writing`
  retry is running inside only this disposable container, with all pins and
  verification unchanged. Backend health is not full readiness or GUI acceptance.
  New Linux backend stopped with exit **0** and its disposable mailbox stopped.
- Additional access/Windows-readiness/packaging/browser-action regressions:
  **41 passed, 6 subtests passed**. Scoped whitespace check exit **0**; Linux
  backend and debugger ports 18805/19499/19504 confirmed closed. Last Windows
  progress query timed out after 30 seconds, so neither the package nor writing
  retry is recorded as complete. Do not stop/reset the VM to clear that query.

Evidence: `/tmp/haskap-parity4-{docker-relocation,container-start,setup-status}.txt`,
`/tmp/haskap-parity4-{glm-full,glm-five,dialog-regressions,electron-tests}.txt`,
and `/tmp/haskap-parity4-ui-check.{txt,exit}`. Windows build log/exit are
`C:\Users\Quickemu\haskap-parity4-build.{log,exit}`. Goal 4 remains open.

- Initial Linux-hosted backend/access/system/desktop selection:
  **392 passed, 11 skipped, 75 subtests**, exit 0. This includes Windows backend
  adapter tests, not native Windows GUI execution.
- New Linux sign-in helper: **4 passed**, exit 0. Checks terminal prerequisite,
  missing/tampered runtime refusal, fixed login arguments, backend account
  directory and removal of API credential overrides.
- Shared Electron suite: **106 passed, 1 skipped**, exit 0. The skip requires a
  built Mac package; it is not a Windows/Linux runtime acceptance result.
- Broader feature selection was deliberately interrupted after finding failures:
  **3 failed, 364 passed, 24 skipped**, exit 2 (143.55s). Only the audit's pytest
  PID was interrupted; no backend or Electron process group was killed. Most of
  the selection was not reached. Failures in `tests/planning/test_agent_profiles_ui.py`:
  sidebar/back-forward navigation did not focus `pick-builder-0`, a direct link
  did not focus the primary model control, and keyboard-only configuration timed
  out waiting for `pick-lead-builder-0` focus. The continuation below diagnoses
  and fixes these source defects; the original failed evidence is retained.
- A separate stop-on-first-failure reproduction reported **1 failed, 54 passed**,
  exit 1, reproducing the sidebar editor-focus failure. This overlaps the broad
  selection and must not be added to it.
- New Python files pass Ruff; modified tracked files pass `git diff --check`.

The initial audit above was source-only. The packaged-runtime continuation below
records subsequent rebuilds separately; it does not establish full acceptance.

### Packaged-runtime continuation

- Rebuilt Linux x64 AppImage/deb in `/tmp/haskap-parity2-linux-dist`, exit 0.
  Payload source digest:
  `06d2e80e0d0ec5e939eda7f0de7b6257ffaadb89ba4f759654015f25c0a970cc`.
  Packaged frontend and Linux Claude helper match the checkout bytes. Added an
  explicit source-staging regression for the helper: staging/helper selection
  **26 passed**, exit 0. These packages precede this new test/documentation only.
- Real packaged Linux startup renderer/normal close passed. A new writable root
  created with the production `prepareRoot` installed its own venv and all listed
  toolchains into `/tmp/haskap-parity2-linux-profile/backend-data`; full setup,
  Landlock ABI 8 and bubblewrap checks passed. No existing account was reused.
- Normal enrollment HTTP requests created the disposable owner through a
  loopback SMTP stand-in. The first exploratory script then failed its assertion
  because it used the wrong session header; a retry initially reused the already
  consumed setup grant and failed closed. Corrected validation retained the
  owner and passed a fresh password/mail-code sign-in and authenticated API
  request using `X-Haskap-Session`. This is not real Gmail delivery or wizard
  keyboard acceptance. No production authentication check was changed.
- Actual packaged Linux executable connected to that actual installed backend,
  loaded an authenticated workspace, reached System & storage and closed with
  exit 0; Node was not exposed to the workspace renderer. Session was obtained
  through the normal mail-code APIs and inserted into this disposable renderer;
  this does not verify entering login fields in the desktop wizard.
- Installed Linux Claude helper ran with its own venv in a PTY, verified the
  real pinned CLI and reached its browser OAuth/code prompt. Cancelled without
  supplying provider credentials: launch/account-directory wiring verified,
  completed provider login/task still open.
- Actual installed native lifecycle passed: stop **0.728s**, restart **3.112s**,
  final stop **0.718s**, all exit 0, disposable sentinel preserved. Native backend
  was left stopped. These are local observations, not startup performance limits.
- Actual installed Linux offline exports passed: all five templates produced
  PDFs/SyncTeX; Graphviz and Mermaid produced SVG/PDF. Output bytes are retained
  in `/tmp/haskap-parity2-exports`; this is renderer-library execution against
  installed toolchains, not GUI export/download acceptance.
- Windows Docker recovered after a normal restart followed by launch in the
  logged-in interactive desktop session. Before recovery its stored error was
  a WSL version-command timeout; WSL now answered version 3.0.5.0. Do not claim a
  uniquely established root cause. Engine reports Linux x86_64; retained images
  and volumes were inventoried, not reset/unregistered/deleted.
- Resumed only `haskap-acceptance-efficiency-20261109`, the prior disposable
  acceptance container. It passed Landlock ABI 7/bubblewrap checks and completed
  Chrome installation in **432.7s**, then continued CAD setup. This is an older
  image, not the new package's image or completed readiness acceptance. At the
  capacity check C: had fallen to 780 MB free during CAD installation. Stopped
  only this disposable container with Docker's 30-second stop request; confirmed
  exited, code **143** (interrupted setup, not clean backend lifecycle acceptance).
  Final C: free space was **545128448 bytes**. Volume/logs retained; no further
  image build/install should proceed without disk headroom or approved cleanup.
- Built a new unsigned Windows x64 NSIS package natively in
  `C:\Users\Quickemu\haskap-parity2-build`, exit 0. Initial packaging failed
  because the disposable build workspace omitted inventory helper scripts;
  restoring those existing scripts fixed the build, without product changes.
  Actual new `win-unpacked` payload renderer/normal close passed, exit 0, in the
  interactive desktop session. An initial smoke scheduled script failed before
  producing output; encoded invocation passed without changing execution policy.
  The new NSIS installer has **not** been installed; no latest-image or complete
  Windows workspace workflow is claimed.
- Evidence: `/tmp/haskap-parity2-*` logs/JSON; Windows native smoke JSON is also
  recorded in `/tmp/haskap-parity2-windows-final-status.txt`. Counts overlap.
  Goal 4 remains open: actual provider completion/tasks, publication, browser
  round trips, file workflows, recovery/removal and ARM64 still require evidence.

### Installed acceptance follow-up (November 9, 2026)

- Recovered Windows capacity without deleting owner data or Docker resources:
  copied three obsolete validation build-output directories to
  `/home/raymondl/Haskap-recovery/parity3-windows-build-artifacts`, verified
  **8,205 files / 1,682,625,438 bytes** against Windows SHA-256 hashes, then
  removed only those archived output directories. C: increased from about
  546 MB to 2.30 GB free. Crash dumps, unknown temporary directories, installed
  applications, containers and volumes were not cleaned up. This is still not
  sufficient headroom for another backend-image build.
- Installed the newly built unsigned Windows x64 NSIS in the disposable
  `C:\Users\Quickemu\AppData\Local\Programs\Haskap-parity3-validation`
  location through an interactive scheduled task; installer exit **0**. Actual
  installed startup renderer/assets/security inspection and normal close passed,
  exit **0**. Installed frontend and Linux helper hashes match the staged source.
  This supersedes the earlier statement that this NSIS was not installed, not
  the missing current-image/full-readiness/authenticated-Windows acceptance.
- Actual packaged Linux app completed keyboard owner sign-in through its visible
  email/password/code forms, including initial focus and Tab order, using the
  disposable installed owner and loopback SMTP. No session was injected in this
  drill. Renderer Node exposure remained absent and workspace was not inert.
- Uploaded `résumé 日本語 notes.txt` from a path containing spaces using the
  real renderer file-input handler and installed backend; SHA-256 matched
  original bytes, confined extraction reached ready, preview displayed the text,
  and the draft attachment survived reload. CDP selected the real input file;
  this does **not** validate interaction with the native file-picker dialog.
- Created a disposable research-template agent through normal authenticated
  routes, displayed the real export sheet and activated Download in the packaged
  renderer. Saved **543 bytes**, exactly equal to the preview plus newline, in
  a non-ASCII destination. CDP page-specific download configuration selected the
  private save directory; the native Save dialog remains unverified. Initial
  default-context download attempts did not save a file; page-specific settings
  resolved the automation issue without changing application policy.
- Staging/browser-action/export-route regressions: **33 passed**, exit **0**.
  Electron suite: **106 passed, 1 skipped**, exit **0**; these do not establish
  live provider tasks. Installed Linux backend stopped normally, exit **0**, and
  the disposable loopback mail listener was stopped after validation.
- Evidence: `/tmp/haskap-parity3-*`, especially `linux-ui.json`, the retained
  `linux-ui.json.files-passed`, `windows-installed.txt`,
  `windows-installed-integrity.txt` and `windows-archive-verified.json`.
  Mailbox/code files are private and must not be published. Goal 4 remains open
  for current Windows backend readiness, completed providers/tasks, native
  dialogs/default-browser round trips, publication, recovery/removal, remote
  access parity, ARM64 and the previously recorded GLM Escape intermittency.

### Continuation (November 9, 2026)

- Fixed Agent Profiles initial focus: its editor was built off-document and
  attempted focus before the loading transition attached it. The transition now
  offers an attachment callback, guarded against a superseding navigation.
  Immediate, animated and reduced-motion paths have real-browser coverage.
- Fixed the same detached-content error for provider deep links (disabled
  connection switch and API-key field). Sidebar `aria-current` now updates before
  asynchronous rendering rather than after the loading animation.
- The keyboard profile test now recognizes native HTML label associations; its
  radio buttons were labelled, not an accessibility defect. Model selection,
  backup reordering, visible focus and keyboard save assertions remain.
- Agent Profiles and Documentation profile UI: **21 passed**, exit 0. Expanded
  Settings/Library/agent-settings selection after navigation fix: **42 passed**,
  exit 0. These selections overlap; do not sum them.
- Actual Windows VM source tests (host, policy, sign-in, workspace actions and
  Linux command construction): **48 passed, 4 skipped**, exit 0. The skips need
  POSIX ownership/mode semantics; this is not Windows packaged GUI acceptance.
  An initial incomplete source copy failed to import backend adapters; after
  copying those dependencies, the recorded rerun passed.
- Windows read-only probe: Docker reports **“Docker Desktop is unable to
  start”**. No Haskap process was listed. Live Windows backend acceptance remains
  blocked; the probe did not reset Docker or remove owner resources.
- Full Linux-hosted Electron suite: **106 passed, 1 skipped**, exit 0. Source
  staging/newline tests: **23 passed**, exit 0. Neither rebuilt an installed app.
- Broader exploratory execution selection was interrupted via its pytest PID:
  **648 passed, 94 skipped**, exit 2; remaining tests were not executed. A
  separate overlapping non-browser contract selection was interrupted after
  **96 passed, 20 skipped, 84 deselected**, exit 2. Do not sum these selections.
- Provider/tool exploration: **2 failed, 174 passed, 12 skipped**, exit 2;
  both failures were provider deep-link focus on desktop/phone. They motivated
  the attachment fix above. The selection was interrupted, not completed.
- Non-browser document/writing/CAD/research/storage/compute/desktop selection
  printed **3 failed, 780 passed, 59 skipped, 12 deselected**. The runner recorded
  signal exit -2 when an audit-only interrupt raced with completion. All three
  failures were policy tests assuming a real Codex installation; they now mock
  that prerequisite explicitly, without changing production readiness.
  Both affected search modules then passed: **51 passed**, exit 0.
- Provider/GLM/Settings follow-up: **1 failed, 44 passed**, exit 1; the remaining
  failure timed out dismissing the GLM disconnect dialog with Escape. An isolated
  rerun passed (**1 passed**, exit 0); retain it as potentially intermittent,
  not yet a proven fix. Final combined regressions are recorded separately.
- Final combined Agent Profiles/Documentation/Settings/Library/agent settings/
  provider switch/provider cards/GLM browser selection: **76 passed**, exit 0. This
  includes both desktop/phone provider deep-link regressions and the previously
  failing GLM keyboard dialog; the earlier intermittent failure remains retained.
- Final non-browser document/writing/CAD/research/storage/compute/desktop rerun:
  **783 passed, 59 skipped, 12 deselected**, exit 0. Skips and excluded browser
  workflows remain unverified, not supported-by-inference. This overlaps earlier
  artifact/search selections and must not be summed with them.

Detailed output is retained in `/tmp/haskap-parity-continue-*.txt` with runner
exit files where available. All source changes still require package inclusion
and the installed acceptance matrix below.

## Exit criteria

Use a new private Windows/Linux test identity and retained evidence. On each
installed package run enrollment/recovery, provider sign-in and actual task,
planning/build/test/review/approval, browser test, document/diagram/CAD export,
attachment/download, GitHub publication, stop/resume/restart and removal with
data/sentinel preservation. Record exact artifact/source identity, stage result,
failures and prerequisites per feature. Keep every unexecuted feature open.
Resolve the remote-access product gap explicitly before claiming full parity.