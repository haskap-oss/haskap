# Roadmap

Haskap 0.5.0-alpha.1. One canonical frontend and backend, packaged by the shared
Electron host (`desktop/electron/`). Platform folders under `desktop/`:

| Folder | Owns |
| --- | --- |
| `desktop/electron/` | The shared desktop host: main process, navigation/security policy, packaging (`build.cjs`, `stage_runtime.py`), per-platform adapters in `backends/` |
| `desktop/native-macos/` | The Mac runtime: local Python API launcher (no VM), accounts/chat, the optional worker-identity helper |
| `desktop/windows/` | The Windows backend: Docker engine manager, container image, entrypoint, NSIS installer config, icon |
| `desktop/linux/` | Linux desktop integration notes (AppImage/.deb, launcher entries) |
| `desktop/uninstall.py` | The shared removal helper (app and data preview/removal) |

The legacy AppKit/VM Mac app and its Lima machinery were removed; `desktop/uninstall.py`
can still clean up a leftover VM from an earlier build.

## Where things stand

- **Linux (x86-64)**: the reference platform; agent workflows native and sandboxed.
  Verified on one Ubuntu machine (see `docs/capabilities.md`).
- **Linux ARM64**: packages built in CI; end-to-end validation still pending.
- **macOS**: Electron `Haskap.app` with the canonical UI and a local, no-VM Python
  API. Native agent execution is probe-gated: it turns on only when every same-user
  Seatbelt control passes at startup. Remaining: app-level build/review/Git-approval
  validation, browser isolation, open-command networking, ChatGPT (Codex) completion,
  other macOS versions and Intel Macs, and notarized release builds.
- **Windows**: NSIS installer; agents run in the local Docker Linux engine. Runtime
  validation on real Windows machines is still pending. Packaging is organized under
  `desktop/windows/`; no native (no-VM) Windows backend is planned.

## In progress

1. ~~Desktop polish: "Open workspace in browser" and direct in-app removal~~ — done;
   the macOS install story is now a downloadable DMG via the release pipeline
   (`desktop-release.yml`), signed/notarized automatically once Apple Developer
   secrets (`CSC_LINK`, `APPLE_ID`, `APPLE_APP_SPECIFIC_PASSWORD`, `APPLE_TEAM_ID`)
   are added to the repository.
2. macOS native completion: browser isolation and open-command networking ports,
   ChatGPT (Codex) enablement validation, an app-level end-to-end test, other macOS
   versions and Intel Macs — then the documentation status flip. These need runs on
   a real Mac; the probe-gated enablement path and the readiness gates are already
   in place. Checked on an Apple silicon Mac (2026-11-13, 0.5.0-alpha.1 build): the
   bundled launcher's `--doctor` reports READY (17/17 same-user controls, process
   arguments and environment unreadable); the pinned in-app Codex 0.160.1 app-server
   passes the offline Seatbelt test (effective config verified, only Haskap's MCP
   server, `~/.codex/auth.json` denied); a ChatGPT plan sign-in is stored; the text
   chat accepts the Homebrew Codex 0.166.0. Still unverified: a real ChatGPT
   workflow turn end to end in the app.
3. Consistency sweep: README/docs/platform tables kept in step with reality.

Done in this pass: platform reorganization with legacy deletion (desktop/windows,
desktop/electron/backends, desktop/linux), the open-as-link option, direct
in-app removal on macOS and Linux, and the release pipeline.

See `docs/capabilities.md` for the verified support status of every feature and
`TODO.md` for the detailed historical validation journal.
