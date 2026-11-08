# Roadmap

Haskap 0.2.0-alpha.1. One canonical frontend and backend, packaged by the shared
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

1. Desktop polish: distribution-ready macOS install (signed/notarized DMG, GitHub
   Release pipeline), "Open workspace in browser" from the app, direct in-app
   removal from Settings on macOS and Linux.
2. macOS native completion: the remaining isolation capabilities above, an
   end-to-end app-level test, then the documentation status flip.
3. Consistency sweep: README/docs/platform tables kept in step with reality.

See `docs/capabilities.md` for the verified support status of every feature and
`TODO.md` for the detailed historical validation journal.
