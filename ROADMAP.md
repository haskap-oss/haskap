# Roadmap

## The catalog pivot

Haskap is becoming a curated catalog of popular open-source AI projects, each run
unmodified through a complete, tested adapter, with the same controls for every entry
([docs/entries.md](docs/entries.md)). Linux first; everything pinned; nothing updates
itself.

**Milestone 1, the adapter contract proven on Linux: done.** The manifest and its checks,
pinned upstream copies with a tree hash, the installer from hash-locked lockfiles, one
shared jail builder (Codex moved onto it), the proxy's entry grants (expiry, revocation,
hosted-tool policy, model family), the broker that starts each entry in its own jail, the
run engine's adapter step and entries as builders, budget admission and post-run checks,
`harness entries`, credit on the run graph and the library listing. mini-swe-agent is the
first listed entry; Codex CLI's adapter is built and verified but not listed until the
owner decides how large upstream sources are kept.

Next, in order:

1. **M2** Claude Code and Kimi move onto the shared jail; one runtime base and registry
   replace the hand edits across the broker, request limits, records and the UI.
2. **M3** Entries on plans: re-hosting through Claude Code and Codex, and a plan's own
   sign-in inside an entry's sandbox.
3. **M4** LangGraph as the host for composed and re-hosted workflows, with the Agent Spec
   importer; barebones Task Planner and Designer.
4. **M5** Clone-and-patch extraction tooling and the fidelity-suite runner.
5. **M6** The media-provider connection.
6. **M7** execve audit and deny.
7. **M8** A rootless container sandbox.
8. **M9** A virtual display service.
9. **M10** Whole entries on saved machines (a reverse tunnel to the proxy, confinement
   there).
10. **M11** Approval modes in Settings.
11. **M12** The interface rebuilt around entries.
12. **M13** The launch library, built in parallel, then the built-in workflows retired.

Follow-ups from M1: an entry's writing step should report from the entry's own outcome
rather than a describe-the-commit call; pausing inside a running entry is built in the
runner but not yet connected to the run page; local models are not yet a connection.

## Desktop and platforms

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
