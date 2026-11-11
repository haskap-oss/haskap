# Windows/Linux feature parity audit follow-up

See `windows-linux-features.md` for feature-by-feature scope and open acceptance.
Local source audit: shared Electron **106 passed, 1 skipped**, exit 0; new Linux
Claude login helper **4 passed**, exit 0; initial backend/access/system/desktop
selection **392 passed, 11 skipped, 75 subtests**, exit 0. These are Linux-hosted
tests, not Windows GUI acceptance.

A broader feature selection was interrupted after three Agent Profiles UI
focus/keyboard failures: **3 failed, 364 passed, 24 skipped**, exit 2. A separate
first-failure run reproduced sidebar editor focus (**1 failed, 54 passed**, exit
1; overlapping). Failure logs: `/tmp/haskap-parity-features.txt` and
`/tmp/haskap-parity-first-failure.txt`. The broad selection is incomplete and
cannot establish that unexecuted features pass. No backend/process-group kill,
image/package rebuild, owner cleanup or deadline/security change was performed.

# Desktop validation evidence

## Current local continuation — November 9, 2026

Local, unpublished checks of the working checkout. Historical TEST delivery
below is separate; its former artifacts are unavailable and do not validate
later source. No production release, signing or notarization is claimed.

### Efficiency continuation (local, unpublished)

- Pin lookup reparses only when exact file contents change; the file is still
  read every call, results are independent and platform resolution is current.
  300-call Linux microbenchmark: 2.686s before, 0.038s after. This is not total
  application startup or a Windows timeout fix.
- Download archive hashing now streams: fresh SHA-256 for Node/uv/CAD and a
  single 1 MiB-block pass for npm SHA-512/base64, SHA-256 and SHA-1. All original
  digest/executable checks and verify-before-extract behavior are retained.
  128 MiB synthetic package microbenchmark: peak RSS 155228 -> 25004 KiB,
  0.292 -> 0.247s, identical digests. Regression: 419 passed, 68 skipped,
  19 subtests, exit 0; latest Linux AppImage/deb build and packaged renderer /
  normal window close pass. Windows and macOS packages do not yet include this
  latest follow-up.
- Before package streaming, the private Linux-host image passed full empty
  volume readiness in 701.668s, restart in 6.263s, stop in 0.377s (exit zero),
  persistence, real offline diagram outputs and confined mixed Python/Node
  acceptance. Network-dependent Chrome apt downloads dominated; these numbers
  are not a controlled whole-app before/after comparison. Newest-image fresh
  setup now passes **276.169s**, restart **6.280s**, stop **0.397s/exit zero**,
  persistence, real offline Graphviz/Mermaid SVG/PDF and confined mixed Python/
  Node acceptance. Backend-only idle: **0.01-0.03% CPU, 509.7-512.5 MiB**; not a
  whole-system budget. Final focused regression **46 pass / 6 subtests**, exit 0;
  latest broad safety rerun **1426 pass / 49 skip / 56 subtests**, exit 0.
- A new Windows private-image/full-setup drill did **not** complete: Docker
  became unavailable during a WSL service/update interval. The VM's System log
  records WSL service disabled at November 10, 2026 02:26:38 local time and WSL
  3.0.5.0 update success at 02:27:24; Docker logged
  `Wsl/ERROR_SERVICE_DISABLED`. The historical 1800-second timeout remains
  unresolved. Do not equate this interruption to that older timeout or claim
  a capacity cause. Private volume retained; stop unconfirmed with engine down.
- The normal safety selection passed 1426 tests / 49 skips / 56 subtests
  (exit 0) before package streaming. An additional exploratory native-runtime /
  subscription selection failed: 38 failures, 15 errors, 2004 passes, 376 skips.
  Failures include hardcoded macOS filesystem assumptions on Linux, an absent
  platform mock and a missing pinned runtime. These are recorded gaps, not a
  green cross-platform result. Evidence and raw exits: `/tmp/haskap-efficiency-*`.

### Repairs implemented and exercised

- Backend deadline follow-up: container inspection, HTTP probe and polling
  sleep now use the remaining readiness budget; a healthy response received
  after the deadline is refused. Stopped-container log diagnostics are bounded
  and cannot hide the stopped error. Default deadline remains **1800 seconds**;
  no container stop/removal or readiness bypass added. Regression:
  **427 passed / 68 skipped / 19 subtests**, exit 0. Linux live 0.2s-budget
  checks refused stalled HTTP in **0.201s** and delayed inspection subprocess
  in **0.203s**. OS scheduling/timeout cleanup can add small overhead; this is
  not a hard real-time guarantee or a fix for the historical Windows timeout.
  Source-only change, not yet rebuilt into packages/images; no new lint
  diagnostics relative to existing backend debt.
- Further Windows check: ordinary `docker desktop start --timeout 60` returned
  exit 0 / "already running", but desktop status remained stopped and server
  information was absent. This is NOT recovery. VM free disk about **3.24 GiB**
  is below the existing private drill's 5 GiB build precondition; no new build
  attempted, disk precondition not relaxed, owner data not removed.
- Portability follow-up: native-runtime fixtures now use host temporary paths
  instead of requiring `/private/tmp`; system-grant tests use existing system
  paths. The Codex publisher-digest fixture explicitly selects macOS, and the
  venv script assertion checks the existing long-path shell trampoline as well
  as direct shebangs, retaining actual execution and read-only assertions.
  Linux native-runtime rerun: **249 passed / 102 skipped / 31 subtests**, exit 0.
  Real macOS/worker-UID controls remain skipped here, not claimed accepted.
  The GLM placeholder integration test now uses the same pinned-Claude guard
  as adjacent integration tests; required-runtime mode still errors on absence.
  No product runtime or security policy was changed in this follow-up. Changed
  legacy test files retain pre-existing lint debt; no new lint diagnostics.
  Combined native-runtime/subscriptions rerun: **939 passed / 370 skipped /
  31 subtests**, exit 0 in 421.86s. This narrower rerun does not supersede the
  entire earlier exploratory selection. Its 90 warnings include SDK
  deprecations, unmapped stand-in model costs and a fixture broken-pipe warning.
- Windows recovery recheck: WSL service running, but `docker-desktop` stopped
  and Docker still reports unable to start. Retained resources cannot yet be
  inspected through the daemon. No reset, resource deletion or new drill was
  performed; the historical setup timeout remains unresolved.

- Acceptance discovery/execution supports pytest plus Node built-in tests for
  `.js/.cjs/.mjs` inside the existing untrusted confinement. Python-only execution
  retains pytest and individual results. JS attribution is per file and requires
  actual tests, exit zero, no failures/skips. Unsupported formats (including
  TypeScript), unavailable runtimes and unreadable reports do not pass; no
  Jest/Vitest support is claimed. Raw reports and provenance remain available.
- The standalone mixed coordinator explicitly forwards a fixed runtime/locale
  environment, cleanup token and confinement-provided proxy/CA variables, not
  arbitrary credentials. Focused runner/environment tests passed 41 tests.
  Latest Windows NSIS also rebuilt with proxy preservation and passed disposable
  installed renderer/normal shutdown, exit zero.
- Linux desktop metadata now recognizes `HASKAP_LINUX_DESKTOP=1`. Previously
  `/api/meta` omitted the desktop identity, hiding the Settings browser button
  and showing downloaded removal helpers instead of direct desktop actions.
  Native Linux gateway support and access checks remain intact.
- Windows backend Dockerfile now installs `patch`, `cmake` and `ghostscript`:
  live writing installation exposed the first two missing prerequisites;
  Graphviz PDF requires Ghostscript's `ps2pdf` too. Real retry completed all five
  offline TeX templates with SyncTeX and real SVG/PDF Graphviz/Mermaid rendering.
- `desktop/electron/smoke_installed.cjs` uses a disposable profile, refuses an
  occupied debugger port, inspects actual renderer assets/controls/isolation,
  closes the window normally and requires exit zero. No process-group kill.
  Windows/Linux native build workflow now invokes it; those workflow additions
  have local coverage but have not been run in CI.
- Config-attribute source checker recognizes decoded JSON and Path division
  assignments as non-config locals, while its planted-invalid-field regression
  still fails bad references. Strict-TLS stand-in certificates now include
  subject/authority key identifiers; no product certificate check was weakened.
  The TLS failure was not an expired-date defect.

### Completed tests (separate runs; do not add counts)

| Scope | Result |
|---|---|
| Latest combined review/access/desktop/backend/installation with proxy and TLS repairs | **1806 passed, 63 skipped, 23 subtests, two warnings; exit 0** |
| Review gate + subprocess environment, before latest proxy preservation | 1264 passed, 38 skipped, two collection warnings; exit 0 |
| Access + desktop tools + Windows backend + installation, after TLS fixture repair but before latest proxy preservation | 565 passed, 25 skipped, 23 subtests; exit 0 |
| Installation + Windows backend | 288 passed, 16 skipped, 13 subtests; exit 0 |
| Latest mixed runner + subprocess environment (proxy preservation) | 41 passed; exit 0 |
| Latest prerequisite/config-focused checks | 17 passed, 13 subtests; exit 0 |
| Cross-feature focused check | 46 passed, 13 subtests; exit 0 |
| Linux Electron | 103 passed, one platform skip; exit 0 |
| Native Windows Electron | 100 passed, four platform skips; exit 0 |

Changed Python sources pass Ruff; JS syntax, workflow YAML parsing and
`git diff --check` pass. Latest combined regression completed in 562.74s; raw
output and exit zero: `/tmp/haskap-act-latest-combined.{txt,exit}`.

### Packages and real lifecycle

- Latest Linux x64 AppImage/deb: `/tmp/haskap-oss-050-proxy-preserved-dist`,
  packaged source digest
  `d111303bb8a8af2dcd7f8e5e4faa4acbaec2e3dbf7043e61b914c2fe73217ced`.
  Actual unpacked-package startup renderer and normal close passed, exit zero.
  It contains all product repairs above. The system-installed deb remains older:
  replacement requires interactive package-manager authorization (`sudo -n true`
  refused). No privilege bypass was used.
- Native Windows 0.5.0-alpha.1 x64 NSIS rebuilt repeatedly in `prism-win11`.
  The Ghostscript-inclusive package installed into
  `Haskap-050-all-prereqs-validation`, passed actual startup renderer inspection
  and normal close, exit zero. A subsequent latest-source native rebuild with
  proxy preservation installed into `Haskap-050-proxy-validation` and also passed
  renderer/normal close, exit zero (`/tmp/haskap-act-proxy-install-final4.txt`).
  NSIS has one per-user app identity: subsequent disposable installs migrated
  earlier disposable payloads, never an owner installation.
- Current-0.5.0 app/all native coordinator drills passed: payload absent,
  app-only synthetic data kept, all-mode synthetic data removed, unrelated
  sentinel preserved, completed receipts. These are not GUI click-through claims.
- Final Ghostscript-inclusive installed payload built private image
  `haskap-validation-050:final`, gracefully stopped only the earlier disposable
  container (exit zero), then started `haskap-validation-050-final` on port
  18779 using only `haskap-validation-050-data`. Ready/health passed and setup
  reported every optional tool OK. Writing preflight and five cached PDFs
  survived. Real confined mixed Python/Node acceptance and Graphviz/Mermaid
  SVG/PDF checks then passed again inside this final image, exit zero.
- Separate final-container lifecycle: graceful stop 2.329 s, exit zero; restart
  ready 33.375 s; private sentinel and writing preflight retained.
  This is an upgrade/restart drill, not empty-volume first setup of the final
  image or a credential-dependent GUI task. Retained `haskap-desktop:local` and
  `haskap-desktop-data` were untouched.

### Browser and footprint scopes

- Packaged-main/renderer integration with an isolated demo backend: actual
  System & storage button reached native shell action with correct loopback
  origin and desktop sign-in survived. Backend launch was substituted and shell
  opening captured; this is not installed default-browser round-trip evidence.
  Separately, an independent Chrome profile authenticated through real
  password/mailbox-code APIs with only the isolated demo owner and acquired its
  own session. Automated form entry and real provider authentication are open.
- Linux signed-in demo host plus backend: 30-second idle baseline, 0.33% of one
  core, 374.02 MiB average PSS, 375.57 MiB maximum PSS, 243.48 MiB average USS,
  eight processes. Explicit-PID sampler unions overlapping trees and refuses
  missing/reused roots. Docker/VM and external services are excluded.
- Windows five-sample baseline: installed signed-out startup host 280.88 MiB
  average working set (284.04 MiB max); separate idle final backend 64.47 MiB,
  0.10–0.68% Docker CPU. Shared `vmmemWSL` 3805.07 MiB reported separately, not
  double-counted with the container or attributed solely to Haskap. Measurement
  app closed normally, exit zero. Not signed-in task/whole-system budget evidence.

### Failed/interrupted runs retained honestly

- Initial broad review attempt: 1227 passed, 38 skipped, seven failures, six
  errors from hidden user-site dependencies in child interpreters. A `.pth`
  alone was insufficient inside the inner sandbox. Dependencies were physically
  copied into the disposable venv already mounted read-only by the sandbox;
  no product safeguard changed. Fresh complete rerun: 1240 passed, 38 skipped.
- Initial installation audit: 268 passed, 16 skipped, seven failures. Validation
  venv lacked pytest's console script; source checker false positives and the
  coordinator's implicit child environment were repaired separately. Fresh
  installation/backend rerun passed as listed above.
- Expanded integration before certificate fixture repair: 559 passed, 25 skipped,
  23 subtests, six gateway TLS failures. `openssl verify -x509_strict` identified
  missing key identifiers. Nine gateway tests and the fresh 565-test integration
  subsequently passed; the failed attempt remains recorded.
- Native-macOS-runtime tests attempted on Linux: 221 passed, 100 skipped,
  37 failures, 15 errors (Mac `/private/tmp` and platform assumptions). Not native
  Mac evidence; tests were not weakened or system Mac directories manufactured.
- One focused 17-pass run was interrupted in pytest teardown; separate clean
  rerun passed 17 tests/13 subtests with exit zero. The earlier interrupted
  223-pass review run likewise remains incomplete, not a pass.

### Remaining acceptance work

Security follow-through after the canonical payload drill:

- Broad system/access/security/callback run exposed **7 failures, 1419 passed,
  48 skipped**. Preserved `/tmp/haskap-canonical-safety-regression.txt`. Fixed
  sandbox-root resolution to use `resolve(strict=True)` (symlink loops and missing
  roots deny consistently on Python 3.14), with a missing-root regression.
  Corrected the local TLS fixture CA's signing key usage without disabling TLS
  verification. Python-index integration keeps the explicit pinned-toolchain root,
  reports setup/download errors and invokes system pip with `-I` to avoid inherited
  checkout PYTHONPATH. Requires pinned uv; absent dependencies skip, not fabricate a
  pass. Test dependency copied from the disposable setup's verified uv into
  `/tmp/haskap-validation-venv/current-toolchains`, not borrowed from another app.
- Broad rerun **1455 passed, 20 skipped, 56 subtests, exit 0** (736.37s),
  `/tmp/haskap-canonical-safety-final.{txt,exit}`. A subsequent dependency-prerequisite
  test-only clarification passed focused rerun **131 passed, 1 skipped, exit 0**.
  All four security files and staging tests pass Ruff; diff check clean.
- Rebuilt image `haskap-acceptance-security:20261109`, image ID
  `sha256:6fe3a2761a89a56db3fa99cde1baeb0ba2fac05b96de59c2737aa9844b57d77b`,
  full empty-volume Linux-host setup **327.290s**, stop **0.373s/exit 0**,
  restart **7.296s**; sandbox, writing preflight, persistence, real SVG/PDF
  rendering and confined mixed-language acceptance passed again. Exact resources
  `haskap-acceptance-security-20261109` and
  `haskap-acceptance-security-data-20261109`; left stopped, volume retained.
  Six backend-only idle samples **0.01–0.03% CPU**, **101.8–551 MiB** (first
  sample precedes cache settling). No whole-system budget claim.
- Matching security-payload Linux AppImage/deb build and packaged renderer smoke
  passed. Windows tasks `HaskapSecurity{SourceBuild,PayloadSmoke,InstalledSmoke}20261109`
  all **exit 0**, installer **exit 0**, actual installed renderer and normal close
  **pass/app exit 0**; native Electron **100 passed, 4 skipped**. Pathguard SHA256
  `3469d515abd4bb606bbac57f5d082212c6af8c41b759ce5f1156aeb850a07408`
  matches local source, Windows checkout/unpacked/install and Linux staged/package.
  Subsequent test-only prerequisite/doc changes are not asserted packaged.
  Windows unsigned installer **138649744 bytes**, SHA256
  `d4a87c4058d6938b6f06749ce0524f3816d69d63be2610d8a9501f5576de5eb6`.
  Installed smoke never pressed Start and is NOT Windows backend/account acceptance.
- Outputs: `/home/raymondl/Haskap-recovery/security-linux-dist-20261109`, Windows
  `C:\Users\Quickemu\haskap-security-dist`; installed directory
  `C:\Users\Quickemu\AppData\Local\Programs\Haskap-security-validation-20261109`.
  NSIS registration/shortcuts remain shared state. About **5.51 GiB** Windows free
  afterward; no additional Windows image build attempted. No owner-resource cleanup.
  Evidence `/tmp/haskap-security-{current-drill-result,post-setup-result}.json`,
  `/tmp/haskap-security-{payload-audit,final-local-audit,install-final-status}.txt`,
  `/tmp/haskap-security-latest-focused.{txt,exit}`, copied Windows logs/smoke/audit.
  The Windows deadline/performance and credential/platform/signing blockers below
  remain open; these Linux-host passes do not replace them.

Canonical payload/fresh Linux-engine continuation:

- Corrected incomplete LF staging for legacy Windows checkouts: confined_shell,
  Makefile, TeX, patch/diff, webmanifest, spec/Jinja and Git text metadata now use
  explicit canonical-text rules. Binary suffixes remain byte-preserved. Regression
  proves equivalent LF/CRLF fixture checkouts produce the same package revision.
  Final expanded suite **334 passed, 16 skipped, 19 subtests, exit 0** (89.75s);
  focused staging/runtime/backend **46 passed, 1 skipped, 19 subtests, exit 0**.
  Staging tests pass Ruff; five implementation lint findings match HEAD exactly.
- New image `haskap-acceptance-canonical:20261109`, image ID
  `sha256:3747730390d85efb9cd8231a3448ad782bcf6654f27c477dcb079d8deccac4bf`,
  built successfully from staged source. Full native Linux sandbox probe passed:
  Landlock ABI 8, seccomp user notification, bubblewrap. Confirmed empty volume
  `haskap-acceptance-canonical-data-20261109`; container
  `haskap-acceptance-canonical-20261109`, loopback **18783**.
  Fresh readiness **265.956s**, unchanged **1800s** deadline; writing preflight,
  sentinel persistence and lifecycle passed: stop **0.360s**, exit **0**, restart
  readiness **6.229s**. This is Linux host evidence, NOT the Windows VM.
- Real Graphviz/Mermaid SVG/PDF and confined mixed Python/Node acceptance passed.
  Six post-task idle container samples: **0.01–0.03% CPU**, **426.3–429 MiB**;
  backend only, not host+VM or a workload-budget pass. Container left stopped,
  volume retained. Measured component intervals: writing **180.4s**, Chrome
  **26.6s**, CAD **20.9s**, Codex **7.9s**, Claude **6.3s**, Node **2.9s**.
  No speed optimization was implemented; unlike-host numbers do not erase the
  historical Windows first-start failure. An initial drill preflight refused
  before volume creation due to case-sensitive matching of Docker's missing-volume
  diagnostic; helper corrected, failed attempt preserved.
- Linux x64 AppImage/deb rebuild **exit 0**, output
  `/home/raymondl/Haskap-recovery/canonical-linux-dist-20261109`; unpacked actual
  renderer/normal-close smoke **pass, exit 0**. Windows canonical rebuild
  `HaskapCanonicalSourceBuild20261109` and unpacked renderer task
  `HaskapCanonicalPayloadSmoke20261109` **exit 0**, including LF confined-shell
  check. New disposable NSIS task `HaskapCanonicalInstalledSmoke20261109`
  and installer **exit 0**; installed actual renderer/security/assets and normal
  close **pass, app exit 0**. Installed confined-shell/patch/TeX/staging files
  match the unpacked payload and contain no CRLF. Installer SHA256
  `839e1ff15b4b022da02db530d0cbeb4e7c8aae63cf711a27f2dc0caa8c661895`,
  **138648086 bytes**, unsigned/unpublished. Native Windows Electron suite
  **100 passed, 4 skipped**; native Linux Electron **103 passed, 1 skipped**.
- Windows host observation: **2 logical CPUs, 8 GiB RAM**, about **627 MiB free**;
  Docker engine **2 CPUs, 3.82 GiB**. Resource pressure is observed, not proven as
  the cause of setup delay. No VM resource setting or owner resource was changed.
- Evidence: `/tmp/haskap-current-canonical-image-build.{txt,exit}`,
  `/tmp/haskap-current-canonical-drill.txt`,
  `/tmp/haskap-current-canonical-drill-result.json`,
  `/tmp/haskap-canonical-post-setup-result.json`,
  `/tmp/haskap-canonical-{timeline,builds-status,installed-status}.txt`,
  `/tmp/haskap-canonical-expanded-final.{txt,exit}`.

Latest setup diagnostics/build continuation:

- Added monotonic per-component elapsed output for required and optional setup
  installs. Installation order, pinned verification, failure handling and the
  readiness deadline are unchanged; interrupted installs never print completed.
  This is diagnostic instrumentation, not an installation-speed improvement.
- Focused timing/interruption/readiness: **9 passed, 6 subtests, exit 0**.
  Expanded installation/backend/desktop-tools: **317 passed, 16 skipped,
  19 subtests, exit 0** in 87.37s. Changed setup/timing-test files pass Ruff.
- Historical timestamp analysis: writing roughly **10m28s**, CAD **5m48s**,
  Chrome **4m41s**, Codex **3m01s**, Claude **2m01s**. These include network and
  build/install work, not CPU-only timings. Chrome encountered a mirror index
  mismatch but its package installation subsequently completed. No checksum or
  signature check was disabled. Filtered timestamp collection's SSH exit 1 is
  retained; the earlier full stage capture exited zero.
- Latest native Windows rebuild task `HaskapTimingSourceBuild20261109` exited **0**;
  native Electron **100 passed, 4 skipped**. Separate output:
  `C:\Users\Quickemu\haskap-timing-dist`. Task
  `HaskapTimingPayloadSmoke20261109` exited **0**, verified both source
  repairs in the payload and passed renderer/normal-close smoke (app exit **0**).
  This is unpacked
  packaged-payload validation, not a new NSIS installation or backend-image pass.
- Unsigned NSIS artifact: **138646018 bytes**, SHA256
  `e140dab5f4c33292b0c319d1785e63046d038519a756d5e72cacfa2331fff1eb`.
  Windows checkout HEAD is `3815671c103574e9d936c8143713938631a05371`,
  local HEAD `8258a99fd6288995bfc2add33de29a3ce191eb77`; uncommitted overlay
  means a revision alone does not identify this payload. Full source audit found
  **2624 byte-identical files**, no missing source files, 28 line-ending-only
  differences, and two newer local progress documents. Both changed Python
  files match local SHA256 exactly. Older Windows checkout CRLF survives staging
  in some nonstandard text suffixes; do not describe the entire payload as
  byte-identical or count this as latest-image Linux execution evidence.
- New disposable NSIS installation task `HaskapTimingInstalledSmoke20261109`
  targets `C:\Users\Quickemu\AppData\Local\Programs\Haskap-timing-validation-20261109`.
  Task and installer exited **0**; installed renderer/assets/security checks
  passed and the app closed normally with **exit 0, no signal**. Both repaired
  source files match the checkout, unpacked payload and installed copy exactly.
  This startup smoke does not press Start or exercise backend/account workflows.
  No existing
  install is intentionally removed; installer registration/shortcuts are shared
  Windows state, so this is not an isolated registry drill.
- Raw logs: `/tmp/haskap-setup-timing-focused.{txt,exit}`,
  `/tmp/haskap-timing-expanded.{txt,exit}`,
  `/tmp/haskap-setup-stage-timeline.txt`,
  `/tmp/haskap-first-setup-stage-summary.txt`,
  `/tmp/haskap-timing-windows-build-status3.txt`.
  Windows free disk was about 7 GiB before rebuilding; no image build or cleanup
  of owner resources was attempted. Final free space **6599409664 bytes**;
  a new image build was deferred rather than risk exhausting the VM.
  Build/source/install evidence also lives in
  `/tmp/haskap-timing-{resume-status,artifact-audit,full-source-audit,source-normalization-audit,install-bounded-result}.txt`.

Follow-up local continuation (November 9 local / November 10 UTC):

- Removal/system + browser-action + footprint regression: **98 passed, 2 skipped,
  46 subtests, exit 0**. Fresh Electron suite: **103 passed, 1 skipped, exit 0**.
- Owner browser authentication + desktop provider callbacks + subscription UI
  source checks: **49 passed, 3 skipped, exit 0**. Local provider/mail stand-ins
  only; not a real account or installed-app browser round-trip pass.
- Empty-volume final-image setup exceeded the 30-minute readiness deadline in task
  `Haskap050EmptyVolume3_20261109`, container
  `haskap-validation-050-empty3-20261109`, volume
  `haskap-validation-050-empty3-data-20261109`, loopback port **18780**.
  Image ID `sha256:e9aa450ddfd2c5d705a8d1616ba6d3ce66160e3de2ae567068a8fbd64636da82`
  predates proxy preservation. Empty volume and sandbox probes passed. The original
  task exited 1 after 1812.453s; it remains a failed first-start deadline check.
  Timestamped logs show setup at **06:41:09 UTC November 10, 2026**, all five offline
  TeX templates with SyncTeX installed at **07:14:17 UTC**, UI serving at
  **07:15:00 UTC** (approximately 33m51s after setup began, not a readiness poll).
  Production container options were used directly, not latest-launcher compatibility.
- Separate post-timeout task `Haskap050EmptyFollowup20261109` exited **0**:
  HTTP health, actual Graphviz/Mermaid SVG/PDF and confined mixed Python/Node
  acceptance passed. Stop **1.797s**, exit **0**; restart ready **34.843s**;
  sentinel/writing retained. Container was left stopped, exit **0**; volume kept.
  Previously running disposable backend on 18779 remained healthy. Raw evidence:
  `/tmp/haskap-empty-volume-{first-result,followup-result}.json`,
  `/tmp/haskap-empty-volume-final-state.txt`, `/tmp/haskap-empty-volume-timing.txt`.
  Timestamp-log collection returned SSH exit 1 despite output and is corroborating
  evidence only; the task/result/health checks independently establish the above.
- Source repair changes misleading timeout wording from a claim of installation
  still running to readiness not reached, preserves the deadline/container/data,
  and explains Start / Reconnect. New tests cover exact healthy responses,
  proxy-free loopback probes, timeout non-mutation and stopped-container failure.
  Backend suite: **16 passed, 19 subtests, exit 0**; expanded installation/backend
  rerun: **291 passed, 16 skipped, 19 subtests, exit 0** in 83.56s. At this historical
  checkpoint source repair was not yet rebuilt; later timing-package installation
  above verifies it. New test passes Ruff; five launcher lint findings are
  identical to HEAD and predate this edit (`/tmp/haskap-resume-lint-audit.txt`).
- First attempt correctly refused the older image from the newer package before
  container creation. Second attempt could not load the removed older install;
  neither counts as first-setup evidence. No compatibility guard was weakened.
  Initial additional pytest launcher attempt lacked checkout `PYTHONPATH` and
  failed before collection; the isolated rerun with the import path passed above.
- Follow-up raw logs: `/tmp/haskap-continuation-{safety-regression2,signin-regression,electron}.{txt,exit}`;
  disposable setup observation `/tmp/haskap-empty-volume-current.txt` and Windows
  `C:\Users\Quickemu\haskap-050-empty-volume3-result.json`. No owner data selected.

Current macOS/ARM64 installed drills; true installed default-browser/account/
return flows; Windows credential-dependent GUI task/test/repair; empty-volume
first-start deadline/performance and latest-image setup; Debian graphical removal authorization; full startup/
task/post-task/shutdown and shared-VM performance budgets; signing/notarization.
Date investigation remains unconfirmed; deterministic synthetic Git dates were
not changed. External publication needs an approved destination.

### Recovery and raw evidence

`/home/raymondl/Haskap-recovery/20261109-desktop-continuation-190241` contains
verified source snapshots (2687 files), Git bundle, SHA256 manifests and hashed
raw evidence. This is same-disk recovery, not an off-device backup. Real profiles
were preserved; isolated Linux demo processes were shut down gracefully. Private
Windows backend remains available for follow-up validation.

Raw evidence names use `/tmp/haskap-act-` plus:
`final-broad.{txt,exit}`, `final-integration-fixed.{txt,exit}`,
`installation-fixed.{txt,exit}`, `proxy-preservation.{txt,exit}`,
`proxy-package-smoke.json`, `windows-installed-result-progress.txt`,
`upgrade-last-readiness28.txt`, `final-image-live-drills.txt`,
`haskap-050-lifecycle-result.json`, `haskap-050-footprint-result.json`,
`windows-footprint-summary.json`, `combined-footprint.json`,
`browser-safe-result.json`, and `browser-auth-result.json`. Raw temporary files
are not public downloads; selected evidence is copied into the recovery folder.

## Historical TEST delivery — no longer available

The TEST delivery described below was deleted. It is historical evidence for the
named source commit, **not a current download location** and not native validation
of the subsequent 0.5.0-alpha.1 rename. Current local branding/package evidence is
in `docs/desktop-050-branding.md`; the new Windows rebuild is recorded above;
current macOS rebuild and ARM64 installed checks remain outstanding.

The actual Haskap desktop source was delivered to **R546730/TEST, draft PR #2**, branch
`haskap/desktop-validation`. The task-list app in PR #1 is a separate provider-flow
smoke test, not the Haskap deliverable. Neither PR was merged. This test delivery
does not change the upstream repository or publish a public production release.

The tested code commit is `17bcb5ceba87e42531b0d10d792b0836ce98890f`.
Subsequent documentation-only commits record the evidence without changing tested
application or workflow code.

## Passing checks

- Final Linux Electron suite: **96 passed, 1 platform-specific skip, 0 failures**.
- Removal regression: 20 passed, 1 macOS-only skip on Linux. Separate uninstall,
  Windows inventory/authorization and line-ending regression suites passed.
- Native build run **42725874500**: success. Windows x64 and ARM64, Linux x64 and
  ARM64, macOS, and optional developer archive all completed successfully.
- Native footprint run **42725874929**: success on Windows, Linux and macOS.
- Installed Linux package: startup renderer verified without starting a backend.
- Published Windows x64 NSIS artifact installed in the local Windows VM; actual
  startup renderer verification returned success in the interactive user session.
- macOS DMG copied into `/Applications` and launched on the native Apple runner;
  the actual renderer, assets and isolation passed, as did bundled runtime
  verification and disposable app/all removal with data and sentinel preservation.

The startup verifier checks decoded logo, loaded fonts, enabled Start, collapsed
requirements, empty diagnostics, no renderer Node globals, and no horizontal
overflow. It does not infer these from a process simply being alive.

## Repairs prompted by real execution

The initial macOS removal drill failed because abrupt shutdown left application
processes alive. The installed-app smoke now requests graceful quit and waits for
the entire bundle to exit before removal. The next native run passed. No removal
safeguard was disabled.

An older locally built Windows installer failed current branding checks. The
published CI artifact was downloaded, installed and checked separately; that
artifact passed. The older failure is not counted as a pass.

## Connected provider evidence

The signed-in installed Linux workspace completed a real provider conversation,
planning, implementation, repair, browser acceptance, independent reviews and
draft GitHub publication to PR #1. The sample passed 8 unit tests and 39 browser
assertions after a repair round, and an independent published checkout passed all
8 unit tests. This establishes a connected Linux workflow, not corresponding
Windows/macOS credential-dependent workflows.

## Scope and remaining limitations

- Those packages were **unsigned development builds**. Signing,
  notarization, Gatekeeper/SmartScreen acceptance and a production release are not
  established. That CI configuration used two-day artifact retention.
- ARM64 packages built on native runners; end-user ARM64 installed task flows are
  not claimed.
- Footprint artifacts measure the Electron host. Windows is a signed-out static
  capture; Linux/macOS additionally use a signed-in demo backend, not the owner's
  real-provider workload. They are not total host-plus-backend usage or proof of a
  strict performance budget.
- Debian graphical removal authorization, Windows optional writing tools and
  remaining platform account flows stay open in `progress/goals.md`.
- Sample acceptance execution exposed a pytest/JavaScript runner mismatch in
  `run_marked_tests`. Empty individual acceptance results are not passing evidence;
  the separate node suite and browser assertions are valid evidence in their own
  scopes. A subsequent local repair is described below; it does not retroactively
  make the historical sample's missing results pass.

## Subsequent acceptance-runner repair

Python-only runs retain pytest and its individual result attribution. Mixed runs
use a standard-library coordinator inside the same untrusted confinement, invoking
pytest for Python and Node's built-in runner for `.js`, `.cjs`, and `.mjs` files.
JavaScript is attributed at file level: every test must execute and pass, and the
runner must exit zero. Empty and partially skipped runs are incomplete; unavailable
runtimes, unsupported formats (including TypeScript), and unreadable reports do not
pass. All submitted acceptance files are considered, including unconventional names.
Raw JUnit and runner logs are kept with the combined report. No packages are fetched
by the coordinator. Individual JavaScript test-name attribution and other JS test
frameworks are not claimed.

Repair validation: **100 targeted Python tests passed** (including pipeline-level
JavaScript discovery and real confined runner execution); Electron **99 passed,
1 platform skip**. Changed Python files pass Ruff and the working-tree diff has
no whitespace errors. A wider review-gate attempt was interrupted after 223 passes
and 33 skips, so is not reported as a full-suite pass. This repair has not yet
been rebuilt into the installed desktop packages or validated on native Windows
or macOS.

This is a tested source-and-development-package delivery to TEST, not a claim
that every original cross-platform production goal is complete.