# Progress & Goals

Living tracker for the Haskap desktop work. Updated as work proceeds; the git log
is the authoritative record, this file is the map. Started 2026-11-08.

## The goals (as requested, in order)

1. **Reorganize the repository by platform** — Windows things in a Windows folder,
   macOS and Linux likewise; delete the legacy Mac AppKit/VM build entirely.
2. **Clickable app icon to launch** on every platform.
3. **"Open as a link" option** — the same workspace in the default browser,
   offered in-app, never confusing or inconvenient.
4. **All features complete on Windows and Linux** (macOS continues natively).
5. **Easy install on all 3 platforms** — download-and-open, no clone, no setup.sh.
6. **Direct deletion in Settings on ALL OS's** — no downloaded helper, no terminal.
7. **Windows developed/validated on the local Windows VM** (`prism-win11`);
   macOS covered without owning a Mac (CI on real Apple hardware runners).
8. **Lightweight: low idle CPU/memory across all platforms.**

## Goal status

Current-source qualification: native TEST delivery evidence below is historical;
that delivery was deleted. It does not validate the subsequent 0.5.0-alpha.1
macOS rename or provide a current download. Current Linux/Windows 0.5.0 local
build, installed-renderer and private-backend checks are recorded in
`docs/desktop-validation.md`; current Mac and ARM64 end-user checks remain open.

| # | Goal | Status |
|---|------|--------|
| 1 | Platform reorganization + legacy deletion | ✅ Done (`8b88b67`) |
| 2 | Clickable app icon (3 OS) | Linux installed launcher/renderer verified; published Windows x64 NSIS installed and actual renderer/assets verified in local VM; native macOS DMG installed and actual renderer/assets verified in CI |
| 3 | Open as a link | Linux desktop metadata bug fixed; packaged renderer/button reaches native open action against disposable backend, separate Chrome session authenticates via real demo-owner API. Installed default-browser round trip and Windows/macOS account flows remain |
| 4 | Features complete Windows + Linux | 🔶 **In progress** — Linux installed provider workflow evidence retained. Current private Windows backend health, confinement, mixed Python/Node acceptance and offline writing/diagram drills pass after prerequisite repairs; final-image first setup and Windows credential-dependent GUI task remain unverified |
| 5 | Easy install, 3 platforms | Native five-target package CI green with downloadable artifacts; Linux installed deb, published Windows x64 NSIS installed in VM, and native macOS DMG smoke pass; packages unsigned development builds, ARM64 end-user drills remain |
| 6 | Direct deletion, ALL OS's | Linux AppImage GUI drills pass. Windows native identity/refusal, coordinator app/all and GUI app-only removal verified. Debian isolated dpkg app/all drills pass, graphical authorization unverified. Native macOS real-bundle app/all drills now pass with data/sentinel preservation |
| 7 | VM-based dev | Windows VM development and regression executed; macOS native CI now green, including packaging, launcher, installed-renderer, runtime and removal checks |
| 8 | Lightweight/CPU | Three-OS host footprint CI green; static signed-out on all, live signed-in demo on Linux/macOS. Full host-plus-backend baselines and performance budgets remain; no zero-overhead claim |

## Windows/Linux feature audit follow-up

Latest continuation: parity4 installer build finished, but its separate installed
payload was incomplete and is **not accepted** (missing UI; installed/build
inventories differ). Artifact bytes also changed during the run; cause remains
unproven. Normal writing retry failed on a truncated Graphviz HTTP transfer,
before Mermaid. Added bounded interrupted-transfer retries, preserving all pins,
size checks and setup deadline. Real truncated-response regression passes;
broader setup/backend selection **358 pass, 12 skip, 7 deselected, 26 subtests**.
Isolated parity5 package/installer exit **0**, strict complete installed inventory
and exact UI equality passed; installed startup renderer and normal close exit
**0**. Separate matching-image sandbox probe passed ABI 7/seccomp/bubblewrap.
Installed-source revision check passed; full setup passed on loopback 18775,
reusing only disposable parity4 data (prior container stopped and retained).
Readiness task exit **0**: real mixed Python/Node sandbox execution, writing
preflight and Graphviz/Mermaid SVG/PDF outputs passed. TeX cache verification
completed in 149.1s, all five templates compile offline. Subsequent Docker health
and direct health probe passed. Visible Windows Edge completed real keyboard
owner enrollment and separate password/mail-code sign-in using a disposable
loopback SMTP stand-in. Both overall browser runs failed (post-enrollment
debugger timeout; draft reload timeout respectively); persistence is not accepted
from those runs. No installed Electron owner GUI/provider success is inferred. See
`docs/windows-linux-features.md` for evidence and scope.

Capacity/modal continuation: Windows disk blocker cleared without deleting
owner resources. Attached a new 96 GiB data disk and used Docker Desktop's
visible disk-image relocation to `V:\DockerDesktopWSL`; C: now had 27.7 GB free,
V: 77.5 GB, retained container IDs unchanged. Actual installed parity3 source
built as disposable `haskap-parity4:installed`, exit 0; real Windows Landlock
ABI 7/seccomp notification/bubblewrap probe passed. A fresh private container
and volume on host-loopback port 18774 reached backend health, not yet full
toolchain or owner GUI/provider acceptance. Fixed the reproduced shared-modal initial-focus race
behind GLM Escape failure; GLM 20 pass, dialog/provider/settings 26 pass, five
keyboard reruns pass, frontend behavior 21 checks pass, Electron 106 pass/1
skip. The focus fix is verified in the new Linux package; Windows packaging remains pending. See
the feature audit's new continuation for evidence and preserved failures.
New Linux AppImage/deb now include the fix and pass actual packaged startup,
keyboard password/mail-code sign-in, upload/preview/draft reload and exact export
saving with exit 0 (disposable existing interpreter/toolchains, SMTP stand-in,
CDP file/save destinations). Staging/UI-refresh with Node: 58 pass/3 subtests,
no skips, after repairing a stale Designer test-wrapper result key. New Windows
package build remains running. Private Windows backend is healthy, but full
readiness failed on Mermaid npm download `ETIMEDOUT`; writing remains unavailable.
Normal pinned writing installation retry is running, not accepted yet. New Linux
backend and disposable mailbox have been stopped; no provider acceptance claim.

Goal 4 remains open for **feature parity and real installed-platform acceptance**,
not just setup timing. See `docs/windows-linux-features.md` for the per-feature
matrix. A confirmed gap is remote browser access: native Linux offers it, the
Windows desktop container explicitly refuses it. Another gap, Linux's missing
Claude terminal menu action, is addressed in source with verified-CLI/config
checks and automated tests; the rebuilt installed helper now reaches the real
CLI OAuth/code prompt in a PTY, but completed provider authentication remains. The old
capability page's blanket Windows rejection now distinguishes native checkout
execution from the Docker-backed desktop. Do not mark all features supported
on the strength of shared source, backend health or narrower green regressions.

November 9 continuation: fixed detached-content initial focus in Agent Profiles
and provider deep links, and marked sidebar navigation before asynchronous
loading. Added immediate/animated/reduced-motion focus coverage; preserved
keyboard-only configuration and native label requirements. Actual Windows
source host/policy/sign-in tests pass (48 passed, 4 POSIX-specific skips), but
Docker reported it could not start at that checkpoint (subsequently recovered
in the packaged-runtime continuation below). Research supervision tests now explicitly stand in for Codex readiness
rather than depend on a real installation; production checks are unchanged.
Retained broad-run failures/interruption counts and a potentially intermittent
GLM dialog Escape failure in the feature audit; no package rebuild or full
parity claim.
The initial audit found three Agent Profiles focus/keyboard failures, since fixed.
The interrupted broad selection was **3 failed/364 passed/24 skipped**, exit 2;
most selected features were not reached. Shared Electron **106 pass/1 skip** and
Linux login helper **4 pass** do not supersede those failures. No current Windows
GUI feature acceptance was established by those initial source checks.

Packaged-runtime continuation: rebuilt Linux AppImage/deb and native Windows
x64 NSIS; real new-payload startup/normal-close smoke passes on both OSes.
Linux disposable installed root completed full setup, normal mail-code API
sign-in (loopback SMTP, not Gmail), actual packaged authenticated workspace and
System & storage navigation, offline five-template/diagram exports and graceful
stop/restart with sentinel persistence. Docker recovered in the Windows desktop
session without reset/resource deletion; only the prior disposable acceptance
container resumed. Its readiness remains incomplete. A subsequent acceptance
follow-up installed the new Windows NSIS and verified its installed startup
renderer/normal close; its backend image has not been rebuilt. Low Windows disk space remains a
constraint. These narrower results do not close Goal 4; details and exploratory
validation failures are retained in `docs/windows-linux-features.md`.

Installed acceptance follow-up: archived and hash-verified 8,205 files from
three obsolete Windows validation build outputs before removing those output
copies, recovering roughly 1.7 GB without touching Docker/owner data. C: still
has only about 2.3 GB free, insufficient for another image build. The actual
Linux package now passes visible keyboard email/password/code sign-in using
loopback SMTP (no session injection), non-ASCII attachment upload with digest
verification, extracted preview and draft persistence. Its agent-export Download
saves bytes identical to the displayed export. File selection/save destinations
were CDP-controlled, so native dialogs remain open acceptance items. Focused
staging/browser-action/export-route tests: 33 passed; Electron suite 106 passed,
1 skipped, exit 0. Installed Linux backend stopped normally after validation.
Evidence is under `/tmp/haskap-parity3-*`; Goal 4 remains open.

## Phase progress

### Current continuation checkpoint — November 9, 2026 (local, unpublished)

- Deadline follow-up: readiness inspection/HTTP/sleep use remaining budget and
  late healthy replies are refused. Stopped-container diagnostic logs bounded.
  Default **1800s** unchanged; no readiness/security weakening or destructive
  action. Regression **427 pass/68 skip/19 subtests**, exit 0; live Linux 0.2s
  probes refused stalled HTTP in **0.201s**, delayed inspection in **0.203s**.
  Not a hard real-time guarantee or historical Windows timeout resolution;
  source-only, package/image validation pending. Ordinary Windows Docker start
  returned success but engine remained stopped, no server. VM disk **3.24 GiB**
  below existing 5 GiB drill build precondition; no rebuild or owner cleanup.
- Test-portability follow-up: native-runtime **249 pass/102 skip/31 subtests**,
  exit 0 on Linux after fixture-only repairs (host temporary paths, existing
  system grants, explicit Mac Codex mock, long-path venv wrapper assertion).
  Actual script execution, read-only and refusal assertions retained; no
  product policy change or macOS acceptance claim. GLM placeholder integration
  now declares its pinned-Claude prerequisite; required mode still errors when
  absent. No new lint diagnostics relative to these legacy test files' HEAD.
  Windows recheck still finds Docker unable to start, with its WSL distribution
  stopped despite WSL service running; retained private resources untouched.
  Combined native-runtime/subscriptions rerun **939 pass/370 skip/31 subtests**,
  exit 0 (90 warnings). Narrower than the previous exploratory selection; no
  claim that all earlier gaps are closed or skipped runtime coverage accepted.

- Efficiency continuation: reuse YAML parsing by exact contents (one cached
  document), but reread pins on every call, resolve the platform each time, and
  deep-copy results. Same-size/same-mtime edits, malformed/deleted pins and nested
  mutations are covered; no readiness or executable verification is cached by
  this change. Local 300-call lookup benchmark **2.686s -> 0.038s**; not a
  whole-app result. Writing now reports nested source-build/cache stages and
  reports interruption/failure rather than completion.
- Large Node/uv/CAD download checks now use fresh streaming SHA-256; npm archive
  checks compute all three original hashes in one 1 MiB-block pass, retaining
  verification before extraction, binary pins, data-filter extraction and
  previous-install preservation. Synthetic 128 MiB package benchmark, separate
  Linux processes: RSS **155228 -> 25004 KiB**, **0.292 -> 0.247s**, all three
  digests identical. Installation/backend/writing/CAD **419 pass, 68 skip,
  19 subtests**, exit 0; Ruff/diff clean. Latest Linux image and AppImage/deb
  rebuilt; actual packaged renderer/normal-close pass. Latest fresh-volume
  Linux-host setup **276.169s**, restart **6.280s**, stop **0.397s/exit 0**,
  persistence, real offline diagrams and confined mixed acceptance all pass.
  Latest backend-only idle **0.01-0.03% CPU / 509.7-512.5 MiB**; not a whole-system
  budget. Final focused regression **46 pass/6 subtests**, exit 0 (includes
  unchanged-pin install/removal readiness). Latest broad safety rerun
  **1426 pass/49 skip/56 subtests**, exit 0;
  no Windows/macOS packaging claim for this second change yet.
- First efficiency image (before package streaming) passed Linux-host fresh
  setup **701.668s**, restart **6.263s**, stop **0.377s/exit 0**, persistence,
  offline Graphviz/Mermaid SVG/PDF and confined mixed Python/Node acceptance.
  Chrome apt downloading dominated this run; no overall speedup claim against
  earlier runs with different network conditions. Backend-only idle samples
  **0.01-0.02% CPU, 544.8-548.2 MiB**; not whole-system budgets.
- Real Windows fresh private image/volume drill was interrupted by unavailable
  Docker/WSL, NOT passed and NOT a new 1800s deadline result. Windows event log
  records WSL service disabled **November 10, 2026 02:26:38 VM-local**, then
  WSL **3.0.5.0** update success at **02:27:24**; Docker reports
  `Wsl/ERROR_SERVICE_DISABLED`. This supports a service/update interruption for
  this drill, not the cause of the historical timeout. Node **49.9s**, Codex
  **145.5s**, Kimi **21.7s**, Claude **141.0s** were measured before Chrome.
  Private resources retained; stop could not be confirmed while engine was
  unavailable. No owner container/volume removed, WSL reset, service-setting
  changes or Electron process-group kill. Resource log captures container and
  disk samples, not complete whole-system CPU/memory.
- Safety rerun before the package-streaming follow-up: **1426 pass/49 skip/
  56 subtests**, exit 0. Wider exploratory native-runtime/subscription run is
  **NOT green**: 2004 pass, 38 fail, 15 errors, 376 skip. Failures include
  `/private/tmp` and `/System` assumptions on Linux, a Mac Codex fixture missing
  its platform mock, and a subscription probe requiring absent pinned Claude.
  These remain explicit validation gaps; no product checks weakened or failures
  hidden. Evidence: `/tmp/haskap-efficiency-*`.
- Cross-platform efficiency follow-up: writing cache hashing now streams in
  1 MiB blocks instead of allocating each entire file, preserving the exact
  digest/order/verification. Synthetic 128 MiB cache-file benchmark in separate
  Linux processes: peak RSS **148340 -> 26268 KiB**, elapsed **0.143 -> 0.106s**;
  not a whole-app or Windows/macOS benchmark, nor a setup-timeout fix.
  Writing/install regression **30 passed, 7 skipped**, exit 0; Ruff/diff clean.
  Optional toolchains still block full desktop readiness; eager-install design,
  repeated verification and actual whole-system budgets need investigation.
  Capacity is a test condition, not an established cause or excuse for poor
  performance. At that checkpoint this was source-only; the Linux efficiency
  packages/images above now include it, Windows/macOS packages do not.
- Security follow-through: fixed strict sandbox-root resolution; TLS fixture CA
  key usage and Python-index fixture isolation/dependencies repaired, no TLS or
  confinement weakening. Broad rerun **1455 pass/20 skip/56 subtests**, exit 0;
  final focused **131 pass/1 skip**. New security image fresh Linux-host setup
  **327.290s**, stop **0.373s/exit 0**, restart **7.296s**, persistence/rendering/
  confined acceptance pass. Rebuilt Linux packages/renderer and Windows security
  build/NSIS installed renderer/normal-close all pass, repaired pathguard hashes
  match source/checkout/packages/install. Windows installer SHA256
  `d4a87c4058d6938b6f06749ce0524f3816d69d63be2610d8a9501f5576de5eb6`.
  Subsequent test-only/doc edits not claimed packaged. Still NOT Windows fresh
  backend, account/browser, macOS/ARM64, Debian authorization, full-budget or
  signing acceptance. No new Windows image attempted (~5.51 GiB free).
- Fixed explicit LF staging gaps in legacy Windows checkouts (confined shell,
  TeX/patches/templates/text metadata), preserves binary bytes; LF/CRLF fixture
  package revisions now match. Regression **334 pass/16 skip/19 subtests**, exit 0.
  Current staged image fresh-volume native Linux-host readiness **265.956s**,
  stop **0.360s/exit 0**, restart **6.229s**, persistence, real Graphviz/Mermaid
  SVG/PDF and confined Python/Node acceptance pass. This is NOT a Windows VM
  deadline pass. Backend-only idle **0.01–0.03% CPU, 426.3–429 MiB**; no full budget
  claim. Linux AppImage/deb build and packaged renderer pass. Canonical Windows
  build/unpacked renderer and new installed NSIS/renderer/normal-close pass,
  installed LF payload verified. Electron **103 pass/1 skip Linux**, **100 pass/4
  skip Windows**, exit zero. Windows host
  resource pressure observed (2 CPUs/8 GiB, ~627 MiB free), cause not established.
- Setup-stage timing added without changing ordering/verifications/deadlines.
  Expanded installation/backend/desktop-tools **317 pass, 16 skip, 19 subtests,
  exit zero**; focused timing/interruption/readiness **9 pass/6 subtests**.
  New Windows build `HaskapTimingSourceBuild20261109` **exit zero**; native Electron
  **100 pass/4 skip**. Packaged-payload renderer smoke **pass/normal exit zero**;
  both repaired Python files match local hashes. Full audit: 2624 exact files,
  28 CRLF-only differences, two newer local docs, none missing. New disposable
  NSIS installer/task **exit zero**, installed startup renderer **pass**, normal
  app close **exit zero**; installed copies of both repairs match exactly.
  This does not validate backend/account workflows or a new image.
  First-start speed remains open; VM capacity limits further image work.
- Follow-up: system/removal/browser-action/footprint regression **98 pass, 2 skip,
  46 subtests**; Electron **103 pass, 1 skip**; owner-browser/provider-callback/
  subscription UI source checks **49 pass, 3 skip**; all exit zero. Stand-ins only,
  not real installed-account evidence. Fresh empty-volume setup of pinned image
  timed out at 30 minutes, then served after about 33m51s (log timestamps).
  Separate post-timeout rendering, confined acceptance, persistence and lifecycle
  passed: stop 1.797s/exit zero, restart ready 34.843s; disposable 18780 container
  left stopped. First-start deadline/latest-image validation still open.
  Timeout wording repaired in source; installation/backend regression **291 pass,
  16 skip, 19 subtests, exit zero**; later installed timing payload verified above.
  Exact scope/failed attempts in
  desktop-validation.
- Linux metadata now recognizes the desktop flag; Settings browser/direct removal
  controls appear without loosening owner/Host/Origin checks.
- Mixed pytest/Node acceptance runs confined with file-level JS attribution,
  fail-closed gaps/provenance and explicit credential-free runtime environment.
  Latest proxy/CA preservation passed 41 focused tests; Linux packages rebuilt
  at `/tmp/haskap-oss-050-proxy-preserved-dist`, actual renderer/normal close pass.
- Windows Dockerfile supplies missing `patch`, CMake and Ghostscript. Live
  writing drill: all five offline TeX templates + SyncTeX, real Graphviz/Mermaid
  SVG/PDF pass. Current native x64 NSIS install/renderer/normal exit passed;
  latest proxy-preservation NSIS also installed and passed renderer/normal close.
- Final private installed-payload image upgrade passed; only disposable volume
  reused, old container exited zero, new backend ready on 18779, optional tools
  all OK, real mixed acceptance and render outputs pass again in final image.
- Separate lifecycle: stop 2.329s/exit zero; restart ready 33.375s; marker/writing
  retained. Current app/all removal coordinator drills preserve correct synthetic
  data selections and unrelated sentinels. No owner backend/volume was selected.
- Completed tests (separate scopes, counts not additive): review/environment
  1264 pass/38 skip; expanded integration 565 pass/25 skip/23 subtests;
  installation/backend 288 pass/16 skip/13 subtests; Linux Electron 103 pass/1
  skip; native Windows Electron 100 pass/4 skip. Latest combined run with proxy
  and TLS-fixture repairs: **1806 pass, 63 skip, 23 subtests, two warnings, exit
  zero** in 562.74s. Ruff/diff clean. Earlier failed/interrupted attempts remain
  distinguished in docs.
- Browser check: packaged button dispatch to native shell captured against demo;
  independent Chrome API-assisted demo-owner sign-in gets separate session.
  True installed default-browser/account/return and real provider GUI task open.
- Linux demo host+backend 30s: 0.33% one-core CPU, 374.02 MiB average PSS.
  Windows signed-out installed host average working set 280.88 MiB; separate idle
  backend 64.47 MiB/0.10–0.68% CPU. Shared WSL 3805.07 MiB reported separately,
  not Haskap-only attribution or a signed-in workload/performance-budget pass.
- Open: native current Mac/ARM64 drills, empty-volume final-image setup, Debian
  graphical authorization, provider/account GUI flows, task/performance budgets,
  signing/notarization. System deb replacement requires interactive authorization.
  Synthetic Git dates unchanged; no confirmed date defect or external publication.
- Verified same-disk recovery: 2687 source files + bundle + hashed raw evidence at
  `/home/raymondl/Haskap-recovery/20261109-desktop-continuation-190241`.
  Detailed scopes/failures: `/home/raymondl/Documents/Haskap/docs/desktop-validation.md`.

### Phase W — Windows on `prism-win11` (in progress)
- [x] VM found & booted (libvirt `prism-win11`, quickemu-built Win11 24H2, 4 vCPU/8 GiB,
      nested virt OK, clean-install snapshot, `~/VMs/shared` exchange folders)
- [x] OpenSSH enabled with verified host identity and key authentication; local connection details omitted from the handoff.
- [x] Toolchain via winget: Git 2.56, Node 26.13 LTS, Python 3.12.10
- [x] Repo transferred (git bundle over scp; branch `main` with all local commits)
- [x] `npm ci` + **Electron suite on real Windows: 64 tests / 60 pass / 0 fail / 4 macOS-only skips**
      — found & fixed a POSIX-only test assumption (0600 mode on NTFS)
- [x] **NSIS installer built natively on Windows** (W1 `desktop/windows/installer.json`
      split verified live: `oneClick=false`, per-user, `__uninstaller.exe` present)
- [x] Silent install verified: `%LOCALAPPDATA%\Programs\Haskap`, Desktop + Start Menu
      shortcuts, HKCU uninstall entry with `QuietUninstallString`, app launches (4 procs)
- [x] Docker Desktop installed (winget) + rebooted; Docker processes running
- [ ] Docker engine verified (`docker version`) — in progress
- [ ] App → Start Haskap: image build, sandbox probe, owner setup, conversation (the long first run)
- [ ] Rebuild installer with current code → reinstall → **live Windows in-app deletion drill**
- [ ] Feature sweep: open-in-browser, copy address, Claude sign-in terminal, Stop/Rebuild backend
- [ ] Idle-footprint measurement (static) on Windows
- [ ] `desktop/windows/DEVELOPMENT.md` + `docs/windows-validation.md`; VM snapshot `haskap-dev`

### Phase M — macOS without a Mac
- [x] CI macOS job already ran the full `tests/native_runtime` suite (pre-existing)
- [ ] DMG install smoke added (`3815671`), but has not been run or verified on CI
- [ ] (blocked on credentials) notarization via `CSC_LINK`/`APPLE_*` secrets
- Note: macOS-as-a-VM on this laptop is EULA-restricted (Apple hardware only) and
      x86_64-only regardless; cloud/physical Mac remains the only interactive option.

### Phase P — Lightweight/CPU (baseline started)
- [ ] Baseline via `dev/tools/idle_footprint` (static + live demo backend) recorded here
- [ ] Targeted cuts: idle polling backoff; spellcheck off on workspace session; backend
      event-loop idle sleeps on polled endpoints
- [ ] Non-blocking budget warning in `idle-footprint.yml` + baseline table in its README

Initial Linux x64 baseline (Electron 45, real desktop session, static signed-out UI,
unpackaged host, no backend; short exploratory measurement, not a release budget):

| Phase | Seconds | CPU % of one core | PSS MB | USS MB |
|---|---:|---:|---:|---:|
| Startup | 10 | 8.79 | 277.8 | 145.3 |
| Visible workspace | 30.1 | 0.43 | 288.3 | 160.7 |
| Minimized workspace | 20 | 0.25 | 286.7 | 158.7 |

Startup was destroyed after Start, one workspace window remained, minimized page
reported hidden, and the workspace made zero requests per minute during sampling.
Working-set totals double-count shared pages; PSS above is the more useful Linux
memory measure. Raw result: `/tmp/haskap-linux-idle-baseline.json`.

### Phase L — Linux packaged drill (not started)
- [ ] `.deb` install (contents + desktop-file validation; full GUI drill if a desktop
      session is available), AppImage launch, in-app removal, open-in-browser

## Environment facts

- **Host**: `z13-halo`, AMD Ryzen AI MAX+ 395, 32 threads, 61 GiB, KVM+AVX2.
- **Windows VM**: local Windows 11 VM behind NAT; console and verified-host SSH
  access are configured locally. Network address and login details are omitted.
  Repo at `C:\Users\Quickemu\Haskap`; toolchain Git/Node 26.13/Python 3.12.10;
  installed app at `%LOCALAPPDATA%\Programs\Haskap`; Docker Desktop installed.
- **macOS**: no Mac owned; GitHub Actions `macos-latest` runners are the Apple hardware.
- Host dev bits: pinned Node 24.21 at `/tmp/node-v24.21.0-linux-x64`,
  pytest venv at `/tmp/haskap-test-venv`.

## Commits this effort (on `main`, not yet pushed)

```
9db8a06  Direct in-app removal on Windows too: the app drives its registered uninstaller
3815671  macOS CI: mount the built DMG, install to /Applications and launch it once
e5ada42  Add the desktop release pipeline: draft GitHub Releases + checksums
9307868  Remove Haskap directly from Settings on macOS and Linux: no downloaded helper
e60b045  Add the desktop app open-as-link option: Backend menu items and a Settings card
8b88b67  Reorganize desktop/ per platform; remove the legacy Mac AppKit/VM build
```

## Current focus

Removal safety: Windows automatic removal remains disabled until the exact installed
app and its uninstaller can be validated. Linux package-managed removal refuses
before changing files; AppImage removal uses the APPIMAGE environment path. The
helper now rejects symlinked extra paths and the host detects helper spawn errors.
The junction and process-inspection safeguards passed 31 focused tests plus eight
subtests in `/tmp/haskap-removal-safety-clone`. Windows payload inventory validation
is implemented separately, but is not yet wired to authorize uninstall execution.
Inventory generation runs after packing for unsigned builds and refreshes after
signing for signed builds. Windows automatic removal stays disabled.

Additional evidence from this continuation:
- SSH host key read through the trusted QEMU guest agent, then used with strict
  host-key checking in `/tmp/haskap-verified-known-hosts` (no mismatch bypass).
- WSL MSI signature: Valid, Microsoft Corporation; MSI exit 0; WSL version reports
  successfully and `docker-desktop` boots under WSL2. Docker API remains failing.
- Linux AppImage and .deb rebuilt successfully; dpkg metadata/content checks and
  desktop-file validation passed. Packages were extracted into a disposable folder,
  not installed over the host system.
- Both removal modes exercised against copies of the actual rebuilt AppImage with
  simulated stopped-process checks. App-only preserved fixture data; app-plus-data
  removed only known fixture data; unrelated sentinel survived both. This is not a
  GUI end-to-end removal test or proof of a live backend shutdown.
- Native Windows Electron suite with the inventory-hook tests: 62 passed, four
  platform skips; Windows packaging was launched but has not completed verification.
- Inventory fixture suite also run on the actual Windows VM: 11 tests passed,
  including a real NTFS junction with unrelated-data preservation. Final Linux
  clone suite: 41 passed, one Windows-only skip, 15 subtests passed. Electron on
  Linux: 66 passed, one packaged-Mac skip.

### Subsequent UX and packaged-install work
- Added a read-only helper preflight before backend shutdown; a rejected plan or
  missing interpreter leaves the app open and backend untouched. Removal rejects
  duplicate requests and cancellation while the operation is active. The removal
  page explains retained Docker/custom data and unsupported package types.
- Corrected staged-copy discovery to use Electron's user-data root, not the nested
  backend-data folder. Failure receipts now record stopped/incomplete outcomes
  instead of leaving a misleading verified/planned state.
- First inventory-bearing NSIS installer built successfully and installed into a
  disposable directory (exit 0). Verification correctly refused an additional
  `resources/elevate.exe` injected by NSIS. Disabled that unnecessary helper for
  the per-user installer, rebuilt NSIS successfully, and started a fresh install
  drill; its outcome still needs checking.
- Docker server responded successfully once after WSL installation, but did not
  remain available across SSH session exits. Found and corrected the pre-existing
  interactive Docker task's broken executable path (`C:\Program`); interactive
  startup and backend validation still in progress. No sandbox success claimed.
- Focused clone tests after preflight/receipt changes: 44 passed, one Windows-only
  skip, 15 subtests. Electron suite including removal view interactions: 72 passed,
  one packaged-Mac skip. Later final verification is recorded in the session logs.
- Follow-up: elevation-helper-free NSIS rebuild completed, disposable installation
  returned 0, and strict installed inventory verification returned 0. Actual Windows
  Electron suite now passes 70 tests with four platform skips; Linux passes 73 with
  one skip. A formerly platform-dependent host test was corrected to explicitly
  select Linux for its Linux-removal branch.
- Corrected interactive Docker task now keeps Docker processes in console session
  1. A later independent `docker version` returned the Linux server successfully.
  Backend run from the disposable installed package has been started; no owner
  setup, conversation, or sandbox-probe pass is claimed yet.

### Live startup and removal continuation
- Linux packaged startup exposed `--no-browser` incorrectly appended to stop/link:
  fixed the native adapter to pass it only to run. A rebuilt package now opens
  the actual owner-setup page with Node unavailable in the workspace renderer.
- Linux first-run toolchain installation completed; real `harness sandbox-check`
  returned 0: Landlock ABI 8, seccomp notification, bubblewrap process isolation,
  credential-path hiding and network modes checked. Owner completion/conversation
  are not claimed: Gmail/app-password and provider credentials were not supplied.
- Actual AppImage GUI confirmation drills completed for app-only and all modes in
  disposable homes. App-only deleted the AppImage and staged copies, retaining
  backend data. All deleted the selected app/profile data. Personal and neighboring
  sentinel files survived both; receipts say completed. Earlier failures correctly
  stopped removal; they exposed a false process match on `git -C .../Haskap` and
  a relaunch stop path pointing inside the AppImage, both corrected and tested.
- Settings action calls hit the UI's historical global `open(kind,id)` instead of
  the browser API. Replaced them with native target-blank anchors; the live anchor
  request opened the host's removal page. Added a shadowed-open regression test.
- Staged extra paths now require the exact managed parent, native digest directory,
  source revision marker and setup file. Receipts reject links and out-of-home
  destinations and are replaced atomically. Windows app-exit checks now use
  read-only process handles rather than Windows' unsafe `os.kill(pid, 0)` behavior.
- Windows installed-source image build succeeded in an interactive session, then
  Linux startup failed on CRLF shell input. Added LF attributes and byte-level LF
  staging (including backend Dockerfile and revision output), with a CRLF fixture
  test. Native Windows NSIS rebuild returned 0. Subsequent disposable installation
  timed out and its inventory currently refuses; no final startup pass is claimed.
- Added fixed-key, current-user Windows registry/install identity authorization,
  strict inventory snapshot and uninstaller hash rechecks plus fixed-argv execution
  and completion checks. Real original disposable install authorized 2702 files;
  native Windows authorization fixtures passed. This is not wired into the UI:
  automatic Windows removal remains disabled until safe live execution drills pass.
- Linux live signed-out host measurement: 20-second visible phase 0.3% of one CPU
  core and zero page requests/minute. This measures Electron, not backend memory,
  and is neither a signed-in nor a Windows/macOS baseline.
- Latest expanded Python clone verification: 74 passed, one Windows-only skip,
  55 subtests. Electron final rerun: 79 passed, one Mac-package skip
  (`/tmp/haskap-host-final-tests.txt`). Windows rebuild suite passed 74
  with four platform skips before the last additional host regression.
- CI now runs the standard-library Windows inventory, authorization and CRLF
  staging regression suites on every package runner, and rechecks the actual
  installed Mac runtime manifest after the DMG smoke. CI execution remains pending.
- Windows LF install diagnosis: no extra inventory files, but missing files and
  no uninstaller after the 120-second install timeout; LF setup bytes verified.
  A fresh, non-time-limited disposable install subsequently returned 0 and its
  strict inventory verification returned 0 (`/tmp/haskap-windows-lf-install-long.txt`).
  Backend task resumed against that complete install; readiness is not yet verified.
  Docker's Linux server still responds independently. No data reset made.
- Complete LF Windows install subsequently authorized 2710 inventory files and
  its setup script's LF bytes were checked. The read-only Windows process waiter
  was exercised against a real disposable child: confirmed alive without killing
  it, then confirmed exited after the test explicitly terminated it.
- Windows resumed task is blocked in `docker rm haskap-desktop`, not image
  compilation. Added 60-second deadlines to Docker stop/remove so this cannot
  leave the desktop indefinitely busy; backend tests pass 12 plus 13 subtests.
  This last deadline change still needs syncing/repackaging on Windows.


## Startup visual redesign verification

- Replaced the startup document layout with a compact branded welcome card, one primary action, collapsed requirements and diagnostic details. Existing backend checks and removal confirmations are unchanged.
- Added light/dark styling, reduced-motion handling, keyboard focus, busy/retry states and compact-height layout.
- Real Electron light/dark idle, busy and failure checks completed; screenshots reviewed. Minimum-size idle layout fits. Test fixtures simulate backend statuses; this is not new backend-readiness evidence.
- Rebuilt Linux AppImage and deb in `/tmp/haskap-startup-redesign-dist`. Packaged startup and requirement toggle verified, with Node unavailable in the renderer. No existing installation or user data replaced.
- Electron regression suite: 83 passed, one platform-package skip. Whitespace check passed. Evidence: `/tmp/haskap-startup-visual-results.json`, `/tmp/haskap-packaged-startup-result.json`, `/tmp/haskap-startup-redesign-final-tests.txt`.
- Windows/macOS packaging and broader cross-platform release blockers remain pending.

## Original-goal continuation (not complete)

- Continued against the eight original goals rather than stopping at startup appearance.
- Windows backend eventually finished setup without resetting Docker or deleting its
  volume. Installed launcher run returned zero; `/healthz` returned `ok: true`.
  Live sandbox report: Landlock ABI 7, seccomp notification and bubblewrap all pass.
  Optional writing/diagram tools are still reported missing; this is not full feature
  or credential-dependent conversation completion.
- Synced current source and rebuilt NSIS in the interactive VM session. Windows
  packaged startup verified: collapsed requirements, no renderer Node, and safe
  retry/error/log expansion when its backend image is older than the package.
- Real disposable NSIS refusal drill preserved unknown files and rejected a changed
  uninstaller. An SSH-session execution removed payload but left registration, and
  correctly failed. Interactive-session execution completed and preserved a sibling
  sentinel. Completion now waits for payload and registry cleanup within one deadline.
- Added the private Windows standard-library coordinator and wired the existing
  confirmation UI/Settings actions. Preflight pins inventory, registry, uninstaller
  and selected data identities. Data deletion follows confirmed native completion;
  Docker resources remain. Real packaged coordinator app/all drills passed with
  synthetic data roots, sentinel preservation and completed receipts. GUI drill is
  running separately; do not conflate these evidence scopes.
- Added Debian exact-package authorization and private coordinator. Privileged action
  is only fixed `/usr/bin/pkexec /usr/bin/dpkg --remove haskap-desktop`; no privileged
  Python or recursive application-tree deletion. Cancellation/failure keeps data.
  Real isolated dpkg and coordinator app/all drills pass, including unknown sibling
  file preservation, data selection and receipts. No host installation was changed.
  The graphical authorization prompt is still unverified.
- Added opt-in real macOS bundle app/all removal tests using disposable copies and
  synthetic homes, and wired them after the CI DMG smoke. Native execution remains
  blocked: this environment has no GitHub CLI authentication/token or Apple runner.
  Linux skip is explicitly not macOS validation.
- Split CI safety suites into separate steps so native PowerShell cannot mask an
  earlier Python failure behind a later successful exit.
- Current regression evidence: 93 Python passed, 2 platform skips, 59 subtests;
  Electron 86 passed, 1 package-platform skip. Workflow YAML and whitespace pass.
  Rebuilt Linux AppImage/deb in `/tmp/haskap-original-goals-current-dist` (not installed).
- Evidence: `/tmp/haskap-original-goals-python-regression.txt`,
  `/tmp/haskap-original-goals-electron-current.txt`,
  `/tmp/haskap-original-goals-followup.txt`, `/tmp/haskap-deb-disposable-drill.txt`,
  `/tmp/haskap-windows-container-check.txt`. Historical disabled-removal notes above
  describe earlier checkpoints; this section and the goal table describe current work.
- Initial end-to-end Windows GUI removal reached the private confirmation but did
  not remove the app or write a receipt. The sentinel survived. A diagnostic rerun
  subsequently completed: `haskap-removal-receipt.txt` reports completed/app mode,
  and an independent `Test-Path` returned false for the disposable install. The
  first JSON remains a failed attempt, not overwritten as a pass. Its CDP harness
  can hang on an outstanding evaluation after the app quits, so receipt/filesystem
  evidence is recorded separately in `/tmp/haskap-gui-diagnose-v2.txt`.

## Installed branding and connected-account validation

- Restored the approved logo byte-for-byte, bundled the canonical Geist and
  Instrument Serif fonts, and aligned startup light/dark colors with the workspace.
  The startup protocol permits only exact bundled asset paths and supplies PNG and
  WOFF2 MIME types. Requirements use platform-specific factual rows. Startup details
  has an empty state, retains diagnostic failures and expands automatically on error;
  redundant idle status is hidden. No workspace data was removed.
- Installed the Linux Debian package and launched its installed application entry.
  A fresh-profile renderer check against the installed executable confirms decoded
  logo, loaded fonts, enabled Start, collapsed requirements, empty diagnostics,
  no renderer Node globals and no horizontal overflow. This is not a temporary
  preview. `desktop/electron/verify_startup.cjs` now provides the same check for
  native macOS CI instead of treating a surviving process as window evidence.
- The owner signed in and connected providers directly. Through the installed
  workspace, a real task in `R546730/TEST` exercised Claude subscription planning,
  acceptance-test correction, building and repair, ChatGPT-plan browser acceptance,
  security and architecture reviews, approval and draft publication. Round one was
  rejected; round two passed 8 unit tests and 39 browser assertions. Fresh cloning of
  the published branch independently reproduced all 8 unit-test passes. GitHub
  confirms draft PR #1, `haskap/desktop-smoke-test`, commit `7ac3e3a92b8b`, open and
  unmerged. Because the destination was empty, publication created an empty base
  commit on `main`; application files exist only on the feature branch.
- Evidence limitations remain explicit: the acceptance-test timeline showed failed
  executions without individual results, while final required gates passed. AC7 and
  AC9 remain marked not independently verified in Haskap; documentation commands and
  credential/path hygiene were checked separately before approval. The sample PR
  validates a connected flow; it is not delivery of Haskap itself or Windows/macOS
  end-to-end proof. No GitHub CI checks were reported for that sample.
- Final-source regression: Electron 95 passed, 1 platform-specific skip (96 total),
  removal tests 20 passed, 1 macOS-only skip. Temporary desktop debugging was closed
  after the connected task; the normal installed application was restored.
- Actual Haskap delivery and native CI are being prepared on the separate
  `haskap/desktop-validation` branch of the authorized TEST repository. No native
  CI result is claimed until its jobs execute. Remaining goals above stay open.

## Actual Haskap TEST delivery and completed native CI

- Published Haskap itself as draft `R546730/TEST#2`, branch
  `haskap/desktop-validation`; initial source snapshot `ba8cb89f338d`, repaired
  native-validation commit `17bcb5ceba87`. This is distinct from sample PR #1.
  Source snapshot contains 2,679 reviewed source paths, no workspace data,
  credentials, dependency trees or generated packages. Main remains unchanged.
- Native build run `42725874500` completed **success**: Windows x64/ARM64,
  Linux x64/ARM64, macOS and optional developer archive. All six package jobs
  passed and artifacts were uploaded. These are unsigned development packages,
  not a signed/notarized public release. Artifacts have two-day retention.
- First macOS attempt correctly failed removal after abrupt smoke-test shutdown
  left app processes alive. Replaced main-process termination with graceful quit
  and a bounded whole-bundle exit check. Rerun passed the actual installed startup
  renderer, six runtime-manifest tests, native API-launcher suite and real bundle
  app/all removal with synthetic data and unrelated sentinel preservation. Removal
  safeguards were not weakened or mocked to obtain the pass.
- Final local Electron suite: **96 pass, 1 platform skip, 0 failures** (97 total).
  Native Windows CI passes the same source; a separate VM regression also passes
  its earlier local checkout (not misrepresented as the published source).
- Host footprint run `42725874929` completed **success** on all three OSes.
  Static capture is signed out; Linux/macOS live mode uses a signed-in demo,
  not the owner's providers. The earlier source run measured visible live host
  Linux 0.68% of one CPU core / 606.5 MB aggregate working set, macOS 1.61% /
  456.5 MB; Windows static 0.11% / 316.6 MB. These are Electron host figures,
  not total host-plus-backend consumption, and not strict performance budgets.
- A final Windows VM install attempt exposed a stale locally built package
  without current startup branding; that is explicitly not a pass. Downloaded
  the x64 artifact for `17bcb5ceba87` for a fresh installed-artifact drill. The
  original source/VM data and approved logo remain intact.
- That published Windows x64 artifact subsequently installed successfully in the
  interactive `prism-win11` session; the scheduled drill returned zero and its
  installed-renderer JSON reports every startup check passed, including logo/fonts,
  no Node globals and no overflow. The stale-package failure remains recorded as
  a failed attempt; it was not reclassified as successful.
- Acceptance-diagnostic investigation found `run_marked_tests` hardcodes pytest
  while the connected sample submitted JavaScript acceptance tests. This is a
  concrete runner mismatch to fix, not evidence that those acceptance executions
  passed; node unit tests and browser acceptance remain separate valid evidence.

## Current-source acceptance-runner repair

- Fixed non-Python acceptance disappearing during discovery and the unconditional
  pytest invocation. Python-only runs keep their existing path. Mixed runs use
  pytest and Node's built-in runner inside the existing untrusted confinement.
- JavaScript `.js`/`.cjs`/`.mjs` results are required file-level checks: a zero exit,
  actual executed tests, and no failures or skips are needed. Unsupported formats,
  missing runtimes, empty reports and interrupted runs never establish a pass.
  Raw reports/logs are retained. This does not claim Jest/Vitest or TypeScript support.
- Current targeted regression: **100 passed**, including pipeline acceptance
  discovery, real Node execution, completeness, test-first, required evidence,
  provenance and open-in-browser surface tests. Electron: **99 passed, 1 skip**.
  Changed Python files pass Ruff; `git diff --check` is clean.
- A broader review-gate run was interrupted after **223 passed, 33 skipped**;
  that is not a complete suite pass. The focused 100-test rerun completed with
  exit zero. Tests used a temporary environment with read-only dependency access
  while retaining the suite's home/data isolation; no owner credentials were used.
- Still open: installed browser authentication/return flow, current Windows/macOS
  rebuild/install validation, ARM64 installed drills, optional Windows tools and
  provider task, Debian graphical authorization, combined host/backend performance
  budgets, and signing/notarization. No new packages or external publication were
  produced by this repair. Date behavior remains an investigation, not a confirmed
  defect; deterministic synthetic Git dates have not been changed.
