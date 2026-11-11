# 0.5.0-alpha.1 developer handoff

This is a source/development handoff, **not a completed production release**.
Goal 4 (complete Windows/Linux installed-workflow acceptance) remains open.
Read this checklist first, then [goals.md](goals.md), the
[feature audit](../docs/windows-linux-features.md), and the
[validation journal](../docs/desktop-validation.md) for detailed scope.

## Commit history and attribution

The seven unpublished commits after `3e1007a` were reworded without changing
their trees, authors, committers, timestamps or message bodies. Their recorded
author/committer is Raymond Lee; there were no co-author trailers. The new
handoff commit uses the same configured author/committer, with no invented
co-author credits. Historical journal references retain their original hashes:

| Historical hash | Reworded hash |
| --- | --- |
| `8b88b67` | `6713f77` |
| `e60b045` | `998a686` |
| `9307868` | `4971696` |
| `e5ada42` | `ee7736e` |
| `3815671` | `cab139e` |
| `9db8a06` | `d4488cb` |
| `8258a99` | `0870b27` |

Before rewording, a live remote query confirmed `origin/main` at `3e1007a`.
The local backup branch `backup/pre-handoff-message-cleanup-8258a99` retains
the old chain. It is a local safety copy, not a branch to publish wholesale.

## Included work

- Haskap OSS desktop naming, version metadata, canonical logo/fonts, startup
  requirements and bounded diagnostics, keyboard/menu actions and focus repairs.
- Windows payload inventory, uninstall identity and private removal coordinator;
  Linux package removal authorization and Claude terminal sign-in helper.
- LF-normalized source staging, installed-renderer checks and native CI coverage.
- Bounded interrupted-download retries, streaming digest verification, pin-cache
  lookup and setup timing instrumentation; pinned checks and deadlines retained.
- Confined mixed Python/Node acceptance coordinator and regression tests.
- Source-level safeguards, platform fixture repairs and validation documentation.

## Verified, with scope limits

- Latest isolated Windows parity5 NSIS installation passed complete payload
  inventory, staged/installed UI equality, startup renderer and normal close.
- Its installed-source backend passed Landlock ABI 7, seccomp notification and
  bubblewrap probes, full setup/readiness, mixed Python/Node execution, offline
  writing preflight and actual Graphviz/Mermaid SVG/PDF output. All five TeX
  templates compiled offline. Later direct health and Docker health passed.
- External Windows Edge completed real keyboard owner enrollment and separate
  password/mail-code sign-in using a disposable loopback SMTP stand-in. This is
  not real Gmail delivery or the installed Electron workspace authentication path.
- Pre-handoff regression selection: **533 passed, 35 skipped, 65 deselected,
  52 subtests passed**. Electron: **106 passed, 1 skipped**. These are scoped
  checks, not the full release suite. Historical totals in other notes overlap.
- Lint of the affected normal-scope Python files initially found 62 issues:
  14 newly introduced test-style findings were cleaned up; 48 findings in the
  affected native-runtime tests also occur at the previous HEAD. The broad lint
  run is not clean. Desktop/developer-tool files are outside the Makefile lint
  scope and an exploratory broader check also reported findings.

## To do before claiming supported end-to-end desktop parity

- [ ] Diagnose Windows browser draft persistence. Multiple diagnostic runs passed
  sign-in but failed draft checks: text reached the visible composer, no draft
  keys were saved, and CDP found no existing input listeners. No JavaScript
  exceptions were captured. Determine whether this is a harness/served-document
  issue or an application regression, fix the cause and retain failing evidence.
- [ ] Resolve the earlier post-enrollment debugger timeout separately. Do not
  convert a failed overall browser run into a pass because enrollment succeeded.
- [ ] Exercise the verified installed Windows Electron workspace with real
  keyboard owner authentication. The launcher uses fixed Docker resource names;
  changing Electron user-data alone does not isolate its backend. Never attach
  acceptance runs to an owner's existing Docker data as a shortcut.
- [ ] Complete current-package provider connection/return/code flows and actual
  tasks on Windows, including renewal/cancellation and approval boundaries.
- [ ] Complete attachments, exports, clipboard and native file/save dialogs on
  installed packages. CDP-controlled paths are not native-dialog acceptance.
- [ ] Verify the app's default-browser workspace round trip, separate browser
  authentication and reconnect on each OS.
- [ ] Complete repository import/clone, push and publication using explicit,
  separate approval; do not infer Windows acceptance from historical Linux PRs.
- [ ] Complete owner recovery, restart/resume/persistence and latest-package
  removal with data/sentinel preservation. Debian graphical authorization remains
  open despite isolated package-manager removal evidence.
- [ ] Re-run current macOS and native ARM64 installed workflows. Historical CI
  packages do not validate subsequent source; package builds alone are not
  end-user acceptance.
- [ ] Address the Windows desktop remote-access parity gap with an explicitly
  authorized authenticated transport design. Do not broaden Docker bindings.
- [ ] Establish whole host-plus-backend footprint baselines and performance
  budgets; existing host-only/short backend measurements are not full budgets.
- [ ] Resolve outstanding lint debt and run the complete release suite with its
  required sandbox, browser and toolchain dependencies; investigate skips.

## Release/send-off checklist

- [ ] Build fresh packages from the final committed revision and record their
  source revision, inventories and checksums. Local installed snapshots predate
  this handoff commit; they are not binaries built from its eventual Git hash.
- [ ] Run native CI against that revision and review all failures and skips.
- [ ] Review unsigned alpha warnings, signing/notarization requirements and
  Gatekeeper/SmartScreen acceptance before advertising production installation.
- [ ] Publish release notes that clearly state the open items above. Historical
  TEST delivery was deleted and is not a current download location.
- [ ] Obtain explicit authorization for a push or release publication. Creating
  this local handoff commit does not push, tag or publish anything.

## Data and evidence handling

Only source, tests, intentional branding assets and documentation belong in this
handoff. Do not commit runtime homes, provider/owner credentials, setup grants,
session files, mail codes, logs, screenshots, test scratch directories or built
packages. Evidence paths in the journals are local references, not bundled files;
the next developer must reproduce checks or arrange a separately sanitized copy.

The disposable Windows backend/mailbox were retained for diagnosis. Local helper
scripts and their private files are intentionally not part of this repository.
Do not print private JSON to recover their state. Preserve owner resources;
never reset Docker/WSL or remove volumes to make an acceptance check pass.