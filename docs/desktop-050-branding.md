# Haskap 0.5.0-alpha.1 desktop naming

The OS-facing application name is **Haskap OSS** on Windows, macOS and Linux.
The workspace brand beside the logo remains **Haskap**. Release artifacts keep
the `Haskap-0.5.0-alpha.1-…` naming, and the Windows Installed Apps label is
`Haskap 0.5.0-alpha.1`. Python metadata uses the equivalent `0.5.0a1`.

Windows shortcuts and the Linux desktop entry use Haskap OSS; the Mac bundle is
`Haskap OSS.app`. Windows/Linux executable names, the application ID and existing
profile locations remain stable. Explicit user-data overrides are respected.
Mac removal recognizes both the renamed bundle and the earlier Haskap bundle.

New OpenAI registrations send `Haskap OSS` as the agent-name hint; Codex's
human-readable client title also uses it. The protocol client name stays
`haskap`. Existing registrations reuse their issued client ID and are not
silently disconnected or re-registered, so their provider-owned display name
is not guaranteed to change.

The startup action reads **Start Haskap OSS**. The redundant workspace subtitle
is removed. The button uses `#4D6797`, the most frequent visible RGB in the
approved raster logo, in both themes and all interaction states. The original
logo bytes are unchanged. Keyboard focus, disabled semantics and busy status
remain available.

## Local verification

- Electron: **99 passed, 1 platform-dependent skip**.
- Selected Python removal and subscription sign-in checks: **102 passed,
  1 platform-dependent skip**, including renamed Mac bundle discovery and data
  preservation.
- Headless Chrome: light/dark, normal/hover/focus/disabled button colors passed.
- Linux x64 AppImage and deb rebuilt locally. The deb desktop entry names the
  application Haskap OSS and retains package identity `haskap-desktop`.
- The rebuilt Linux unpacked package's actual Electron renderer passed the
  startup verifier, including name, blue button, unchanged brand, absent
  subtitle, decoded logo, fonts, renderer isolation and overflow checks.
- Windows x64 native timing-package build, disposable NSIS installation and
  actual startup renderer/normal-close verification passed (see
  `docs/desktop-validation.md` for payload scope and later canonical rebuild).
  Current macOS and ARM64 installed verification remain pending. Earlier native
  build evidence does not prove these new packages.

No publication was performed. These remain unsigned development packages.
Older TEST delivery references in desktop validation notes are historical;
that delivery was deleted and is not a current download location.