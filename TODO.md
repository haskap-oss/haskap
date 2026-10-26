# Desktop handoff TODO

The complete UI and desktop project is on `ui/glass-desktop`. Keep using this branch. The former three remote UI branches were deleted at the user’s request. Never merge or push this work to `main`. Every new commit needs a descriptive subject and body describing behavior and validation.

## Finish next

- Validate owner/provider setup, attachments/downloads and an agent run on the Mac's native arm64 VM. Backend first start, the full install and the sandbox probe are verified (below); these are **not**. The owner setup needs the user's own Gmail and passwords. Agents still run in Linux, now in a native-architecture VM: do not claim native macOS agent execution. Never bypass confinement checks.
- Run the full test suite on ARM64 Linux (inside the Mac VM's container: set `HASKAP_TEST_ISOLATED_TOOLCHAINS=/home/haskap/haskap-data/toolchains`). The security suite was started there at commit time; its result is not recorded here.
- The unused x86-64 QEMU VM was moved to `~/Library/Application Support/Haskap/haskap-x86-qemu-unused`. It never finished booting and holds no work; delete it when the user agrees.
- Linux Electron packages and the Windows Docker path are still x86-64 only.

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
