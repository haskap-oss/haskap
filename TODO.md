# Desktop handoff TODO

The complete UI and desktop project is on `ui/glass-desktop`. Keep using this branch. The former three remote UI branches were deleted at the user’s request. Never merge or push this work to `main`. Every new commit needs a descriptive subject and body describing behavior and validation.

## Finish next

- Rebuild the Apple Silicon Mac app with the new **4 CPU / 4 GiB** defaults and update `/Applications/Haskap.app`. The app already installed there opens correctly, but its bundled source and startup text predate this cap increase. Build with `python3 scripts/build_macos_app.py --arch arm64 --out /path/to/new/output-folder`. Extract the clean signed ZIP in `/private/tmp`, then copy with `ditto --norsrc --noextattr` to Applications; verify its signature and native `--self-test`. Quit the old app before replacing it; preserve any backend work.
- Keep the existing Haskap VM **stopped** until the user explicitly chooses Start. Retain the VM and its installed tools; the user declined deletion. Its CPU/RAM settings can be raised while stopped, without shrinking its existing sparse disk. New VM templates now specify 4 CPUs / 4 GiB and sparse 32 GiB storage.
- Fix the Windows/Linux package CI failures from [run 40395214715](https://github.com/haskap-oss/Haskap/actions/runs/40395214715). Windows job `121826334219` failed at `npm test`; Linux job `121826334559` failed at `npm run dist:linux`. Inspect bounded failed logs before changing code. The Mac job `121826334666` successfully built both the shared Electron package and native Swift app. Re-run the matrix until all packages pass.
- Validate actual backend first start, owner/provider setup, attachments/downloads and an agent run after the user starts the runtime. These have **not** been verified end to end. Do not claim native macOS/Windows agent execution: their app windows use the explicitly permitted Linux-engine fallback; Linux retains its native checks. Never bypass confinement checks.

## Already verified

- Native Apple Silicon app installed and launched from `/Applications/Haskap.app`; no browser/IP entry required.
- Clean Mac ZIP signature verification, native URL/token-redaction self-tests, six packaging tests and eleven desktop host/schema tests passed.
- UI preview tests: 27 passing. Hold-to-wiggle, whole-surface dragging, hide/restore menus, fonts/themes and background effects have browser evidence under `outputs/screenshots` in the parent workspace.
- Main remained at `e16a7a639c7d9b376371c8121fa150ebd2308e7c` when last checked.

## Local locations

Canonical checkout: `work/pearl` beneath the task workspace. Preview: `outputs/pearl/Preview.html`. Current Mac ZIP: `outputs/pearl/macos/Haskap-Mac.app.zip` (Apple Silicon; ad-hoc signed, not notarized; predates this cap update). Native app installation screenshot: `outputs/screenshots/macos-installed.png`.
