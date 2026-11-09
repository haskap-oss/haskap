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

| # | Goal | Status |
|---|------|--------|
| 1 | Platform reorganization + legacy deletion | ✅ Done (`8b88b67`) |
| 2 | Clickable app icon (3 OS) | ✅ Done; verified in real Linux + Windows package builds |
| 3 | Open as a link | ✅ Done (`e60b045`); Windows suite green in the VM |
| 4 | Features complete Windows + Linux | 🔶 **In progress** — Windows: toolchain+tests+install+Docker done; backend Start/run + feature sweep remain. Linux: packaged drill remains |
| 5 | Easy install, 3 platforms | ✅ Pipeline done (`e5ada42`); macOS DMG drill in CI (`3815671`); Windows install drill done in VM; Linux .deb drill remains; notarization awaits Apple secrets |
| 6 | Direct deletion, ALL OS's | ✅ Coded everywhere (`9307868` macOS/Linux, `9db8a06` Windows); real-Windows live drill remains |
| 7 | VM-based dev | ✅ Windows VM fully set up; macOS via CI (no Mac owned; EULA forbids macOS VMs on non-Apple hardware) |
| 8 | Lightweight/CPU | ⏳ Not started (harness exists: `dev/tools/idle_footprint`) |

## Phase progress

### Phase W — Windows on `prism-win11` (in progress)
- [x] VM found & booted (libvirt `prism-win11`, quickemu-built Win11 24H2, 4 vCPU/8 GiB,
      nested virt OK, clean-install snapshot, `~/VMs/shared` exchange folders)
- [x] OpenSSH enabled (host key `haskap-dev`, elevated sessions, `quickemu@192.168.122.175`)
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
- [x] DMG install smoke added: mount, codesign check, copy to /Applications, launch (`3815671`)
- [ ] (blocked on credentials) notarization via `CSC_LINK`/`APPLE_*` secrets
- Note: macOS-as-a-VM on this laptop is EULA-restricted (Apple hardware only) and
      x86_64-only regardless; cloud/physical Mac remains the only interactive option.

### Phase P — Lightweight/CPU (not started)
- [ ] Baseline via `dev/tools/idle_footprint` (static + live demo backend) recorded here
- [ ] Targeted cuts: idle polling backoff; spellcheck off on workspace session; backend
      event-loop idle sleeps on polled endpoints
- [ ] Non-blocking budget warning in `idle-footprint.yml` + baseline table in its README

### Phase L — Linux packaged drill (not started)
- [ ] `.deb` install (contents + desktop-file validation; full GUI drill if a desktop
      session is available), AppImage launch, in-app removal, open-in-browser

## Environment facts

- **Host**: `z13-halo`, AMD Ryzen AI MAX+ 395, 32 threads, 61 GiB, KVM+AVX2.
- **Windows VM**: `prism-win11` @ `192.168.122.175` (NAT), SPICE console via
  `virt-manager --show-domain-console prism-win11`, SSH `quickemu@…` (admin, key auth).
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

Phase W, backend leg: verify the Docker engine, launch Haskap in the VM, run the
first Start (image build + setup — long), then the deletion drill with a fresh build.
