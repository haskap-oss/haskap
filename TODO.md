# Desktop handoff TODO

The complete UI and desktop project is on `ui/glass-desktop`. Keep using this branch. The former three remote UI branches were deleted at the user’s request. Never merge or push this work to `main`. Every new commit needs a descriptive subject and body describing behavior and validation.

## Finish next

- Keep the existing Haskap VM **stopped** until the user explicitly chooses Start. Retain the VM and its installed tools; the user declined deletion. Its CPU/RAM settings can be raised while stopped, without shrinking its existing sparse disk. New VM templates now specify 4 CPUs / 4 GiB and sparse 32 GiB storage.
- Validate actual backend first start, owner/provider setup, attachments/downloads and an agent run after the user starts the runtime. These have **not** been verified end to end. Do not claim native macOS/Windows agent execution: their app windows use the explicitly permitted Linux-engine fallback; Linux retains its native checks. Never bypass confinement checks.

## Already verified

- `/Applications/Haskap.app` rebuilt from this branch with the 4 CPU / 4 GiB defaults and the null-safe VM mount guard; clean ZIP checksum, signature and native `--self-test` passed. Older app copies (Trash, Downloads ZIP, temporary builds) were deleted at the user’s request.
- The existing-VM guard no longer refuses a safe VM whose Lima config has `mounts: null`; it still refuses VMs with mounts or SSH agent/X11 forwarding (checked with Lima 2.2.1).
- Windows/Linux package CI fixed: target-platform launch paths and .deb metadata. Run 40396163941 passed on Windows, Linux and macOS.
- Native Apple Silicon app installed and launched from `/Applications/Haskap.app`; no browser/IP entry required.
- Clean Mac ZIP signature verification, native URL/token-redaction self-tests, six packaging tests and eleven desktop host/schema tests passed.
- UI preview tests: 27 passing. Hold-to-wiggle, whole-surface dragging, hide/restore menus, fonts/themes and background effects have browser evidence under `outputs/screenshots` in the parent workspace.
- Main remained at `e16a7a639c7d9b376371c8121fa150ebd2308e7c` when last checked.

## Local locations

Canonical checkout: `work/pearl` beneath the task workspace. Preview: `outputs/pearl/Preview.html`. Native app installation screenshot: `outputs/screenshots/macos-installed.png`.
