# Desktop applications

Haskap has one canonical frontend and backend source tree. The shared Electron host embeds that same workspace inside an application window on macOS, Windows and Linux. Users do not need to keep a browser tab or enter an IP address. Internal transport stays on the backend's checked loopback origin; account-provider links may open the system browser after confirmation.

## Platform capability, rather than a native-backend claim

| Package | Desktop window | Agent execution |
| --- | --- | --- |
| macOS | Electron DMG/ZIP (`Haskap.app`) with a Dock icon | Local Python API, no VM; native agent execution only when every same-user macOS isolation check passes at startup |
| Windows | Electron NSIS installer (x64 or arm64), Start Menu and desktop shortcuts | Existing local Docker Linux engine at the host's own architecture; its real kernel must pass Haskap's checks |
| Linux | Electron AppImage or Debian package (x64 or arm64), application icon/launcher | Native x86-64 or ARM64 Linux by default; compatible Landlock, seccomp and bubblewrap required |

Windows implements no native replacement for Linux Landlock, seccomp or bubblewrap: the explicitly authorized local Docker Linux engine supplies those capabilities. macOS replaces them with its own Seatbelt-based isolation, verified by a startup probe; the Mac app has no VM fallback. A userspace image of a different architecture than its kernel is insufficient: the Docker image is built with `--platform` set to the engine's own machine, an existing image for another architecture is refused until **Rebuild backend…**, and a Linux package running under emulation (an x64 package on an aarch64 kernel, or the reverse) refuses to start. Windows on ARM uses the arm64 package and its Docker engine's native arm64 Linux kernel; this path is built in CI but has not been run end to end on an ARM64 Windows machine. Docker Desktop/WSL compatibility is established by the actual sandbox probe, not assumed from a version number. A failed probe is an actionable prerequisite error; the app does not launch unsandboxed agents.

The current Electron host/build configuration and pure policy tests can be checked on this computer. Windows/Linux installers must be built and runtime-tested on their respective OSes. CI packaging success alone does not verify owner enrollment, provider sign-in, VM/kernel confinement, attachments, downloads or complete agent runs on another OS. No foreign-OS runtime validation is claimed here.

## Start and stop deliberately

Installation, packaging and opening the shared startup window do not start a backend. Choose **Start Haskap** to initialize/start it; first setup can download dependencies. There is no login item or scheduled auto-start. Existing data is preserved. When a source fingerprint reports an older container image, finish active work and choose **Backend → Rebuild backend…**. The app asks before stop/build/restart and preserves the data volume; normal startup never silently rebuilds a running backend. Closing the shared workspace window leaves existing backend work available; choose **Backend → Stop backend…** after finishing active work to release its resources. On the Mac the app stops the local API process it started; a Linux VM left by an earlier Haskap build is untouched. Windows' shared Docker/WSL engine may remain active for other applications and must be stopped through its own controls when appropriate.

Leave the app installed and the runtime stopped when it is not needed. Do not delete a VM or Docker volume merely to stop it.

## Prerequisites and small-machine settings

**macOS.** No Homebrew, VM or container engine is needed: the app carries its own pinned Python 3.12 runtime with hash-locked packages (see [macos-electron.md](macos-electron.md)). macOS 13 or newer is required.

**Windows.** Install [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/) (WSL 2, Linux containers) and open it once to accept its terms. Nothing else is needed: the installer carries its own pinned, hash-checked Python 3.12 (python-build-standalone, `python_runtime` `win32-x64`/`win32-arm64` in `config/toolchains.yaml`) for the host-side launcher, so no separately installed Python is used. When Docker Desktop is installed but not running, **Start Haskap** starts it and waits for its engine; it is never started merely because the app opens. A `DOCKER_HOST` override is left alone. A source checkout without the bundled runtime still falls back to a Python 3.10+ on PATH (Windows Store execution aliases are ignored). The Python adapter refuses remote Docker contexts/endpoints, checks that the daemon runs a native x86-64 or ARM64 Linux kernel, builds the image for that architecture from the digest-pinned `ubuntu:26.04` base, and probes the sandbox. The app never overwrites a global `.wslconfig` or another application's Docker settings.

For a small machine, configure Docker Desktop's own resource controls, or manually merge suitable settings into your existing user `.wslconfig` if your engine uses WSL2:

```ini
[wsl2]
memory=4GB
processors=4
swap=1GB
```

These are **user-managed shared-VM limits**, not per-Haskap guarantees. Review existing settings first. Applying WSL resource changes may require stopping other WSL work; the app does not run `wsl --shutdown` on your behalf. Containers, image builds and optional toolchains may need more memory than this small default. Increase limits deliberately when work requires it. Low caps can slow or fail builds; they do not justify weakening isolation.

**Linux.** Install the package for your machine (x64 or arm64) and use a compatible native Linux kernel, installed system dependencies and Haskap's normal setup/preflight checks. The packaged canonical source is copied to the application's writable user-data directory before native installation; persistent backend data uses a separate `backend-data` directory. If system dependencies require an interactive `sudo` prompt, install them through the normal documented installer first; the GUI does not collect the system password. `HASKAP_DESKTOP_BACKEND=docker` explicitly selects a checked local Docker backend instead; this is optional, not the default.

The shared host uses the full installer by default, including available optional toolchains. This can take extra time and storage, and heavy browser/CAD/document workflows may need a larger explicit memory budget. The native Mac app offers a clearly labeled Lightweight setup choice; it skips optional tools until a later full rebuild. Workflows remain subject to their real tool availability. Model/provider configurations, review gates, owner sign-in and Git approval retain the canonical backend's behavior.

## Build the shared host

Use Node.js 22.18+ and Python 3.10+ on the target build OS, plus Git and that platform's packaging dependencies. The build pins Electron and electron-builder in `desktop/electron/package-lock.json`. The Electron Mac host requires macOS 13+.

```sh
cd desktop/electron
npm ci
npm test
npm run stage
# Choose the matching target OS; Windows/Linux take x64 or arm64 (default: this machine's):
npm run dist:windows -- arm64
npm run dist:linux -- x64
npm run dist:macos
```

Before anything else, `build.cjs` makes the app's icons from the one logo art, `harness/ui/assets/haskap-oss.svg`: `build/icon.png` (512 px, the Linux package and window icon), `build/icon.icns`, `desktop/windows/icon.ico` and the startup page's `startup/assets/haskap-oss.svg`, with Haskap's own code (`python -m harness.ui.brand desktop`) in the checkout's `.venv`, so run `./setup.sh` first; none of them is kept in the repository (`npm start` makes them too, and `node build.cjs brand` makes only them).

`build.cjs` refuses a foreign-OS installer target. It stages current canonical source through the same source-only collector and desktop overlay as the Mac app, with credentials, data directories, Git history, dependencies and generated outputs excluded. It creates a source fingerprint and never starts an engine or app. Rebuilding replaces only generated `desktop/electron/staged/`; it never deletes user data.

Outputs are in `desktop/electron/dist/`. Windows builds produce an NSIS `.exe` with an icon and shortcuts; Linux builds produce `.AppImage`/`.deb`; Windows/Linux artifacts carry their architecture in the file name, one architecture per build, and CI builds each on a native x64 and arm64 runner; optional Mac builds produce `.dmg`/`.zip`. Icons derive from Haskap's existing `harness/ui/assets/icon-512.png`, not a replacement logo. Linux package installation installs its desktop entry. An AppImage must be marked executable and launched by the user; desktop integration depends on the user's environment.

Developer-ID signing/notarization and Windows code signing require their respective release credentials. Without them, these are unsigned development packages; packaging does not imply OS trust or production release readiness. Build scripts never publish automatically. The GitHub Actions workflow builds each platform package on relevant pushes to `ui/glass-desktop`, or by manual dispatch when available, but does not start a VM or backend, nor does it claim end-to-end execution validation.

## Host boundary

The actual workspace has no Electron preload, Node integration, webview support or relaxed web security. Renderer sandbox and context isolation remain enabled. It can access only the selected backend's exact `http://127.0.0.1:PORT` origin, its blob downloads and in-page data resources; other ports/hosts and navigations are refused. New external HTTPS links require an application confirmation. Startup IPC is exposed only to the packaged prerequisite page and validates its sender/main frame.

Notifications in the desktop app use the same fixed `haskap://app` actions as the page's other application actions, not a bridge: the page asks for `haskap://app/notify` (an id token, a title, a body and whether it needs the person) or `haskap://app/tray?on=1|0`. Main acts only for the workspace window on the backend's exact origin and validates every field (`policy.appAction`, `policy.notificationPayload`). It shows the notification with Electron's own `Notification`, silent, so the system's notification centre and Do Not Disturb apply; the web `notifications` permission stays refused. Clicking one shows and focuses the window and runs one fixed call in the page, `window.HaskapNotifications.open("<id>")`, whose id must be a token of letters, digits, `-` and `_` (`policy.notificationClickScript`); no script is built from other text. One that needs the person flashes the taskbar entry; there is no dock or launcher badge. With **Keep running in the tray when the window is closed** on (Settings > Notifications, off by default), closing the window hides it to a tray icon with Open and Quit instead of quitting; plain GNOME shows no tray icon without the AppIndicator extension.

The canonical file input uses Electron's native file picker, and downloads use a native Save dialog. Clipboard writes are limited to the trusted backend. Startup logs redact setup grants and common token query parameters. This does not replace backend authentication or approval checks, and it does not grant the workspace a shell.

## Checks

```sh
node --test desktop/electron/test/*.test.cjs
python3 -m unittest discover -s tests/ui_refresh -v
```

The desktop tests cover origin/scheme refusal, bootstrap-grant redaction, renderer isolation preferences, native/fallback platform selection, argument-array launch behavior, architecture refusal and package/icon configuration. Platform installers and real Linux isolation must still be exercised on the target computers before a release is called supported end to end.

The installed startup smoke check (`desktop/electron/verify_startup.cjs`) connects
only to a temporary loopback debugger and checks the actual bundled renderer:
decoded logo, loaded fonts, enabled Start action, initially collapsed requirements,
empty diagnostics, no Node globals and no horizontal overflow. Native macOS CI runs
this after copying the app from its DMG into `/Applications`; merely finding a
process is not treated as evidence that the startup page rendered. The check never
starts a backend or signs into an account. The debugger ends when the test app quits.

Linux installed-package validation also exercised an owner-connected provider task
through planning, building, repair, browser testing, independent reviews and GitHub
draft publication. This evidence does not establish corresponding native Windows or
macOS account flows.

## Setup commands in the app

Behind a desktop app the person has no shell where `./setup.sh` or `sudo apt` could run. The backend detects that (`HASKAP_DESKTOP_CONTAINER=1` in the desktop image; `HASKAP_NATIVE_DESKTOP=1` for the no-VM Mac API, see `harness/desktop_host.py`) and its setup, sign-in and repair messages name the app's menu action instead: **Rebuild backend…** to install or repair (turn Lightweight setup off first to install optional tools), **Start / Reconnect** for a fresh setup link, **Owner recovery** for a recovery link, the startup log, and **Stop backend…**. The Mac app's **Runtime** menu and the shared host's **Backend** menu provide these. A Linux installation keeps its command-line wording.

## Desktop navigation

**Claude sign-in.** The Account menu offers **Sign in to Claude in Terminal…**
on Windows and native Linux as well as macOS. Linux starts the installed backend's
own venv and verifies its pinned Claude binary before login, using the backend's
same account directory and excluding API credential overrides. Start Haskap first.
It requires a supported terminal: `x-terminal-emulator`, GNOME Terminal, Konsole
or xterm. The person completes Claude Code's own login; the app does not relay
credentials. This Linux action has automated coverage; a packaged interactive
provider login still needs acceptance.

**Removal.** On the macOS and Linux packages, **Settings → System → Remove Haskap**
and **Backend → Remove Haskap…** remove the app entirely inside it: the bundled
helper runs as a detached process from a private copy after the app's own typed
confirmation (the local-data mode requires typing the shown phrase), its backend is
stopped first, and the app quits while the helper waits for its exit, re-applies
its own path checks and writes a receipt to the home folder. Nothing is downloaded.
On Windows the registered NSIS uninstaller owns removal; a source checkout keeps the
interactive helper (`desktop/uninstall.py --help`).

Windows removal uses a private copy of the bundled standard-library coordinator.
Before stopping the backend, it pins the full payload inventory, the exact
current-user registry identity, the fixed uninstaller hash and the selected data
directories. It rechecks these after the app exits, runs only the fixed native
uninstaller arguments, and waits for both payload and registration cleanup before
removing selected local data. Docker images and volumes remain intact. Debian
packages similarly verify exact package ownership and ask the system authorization
agent to run the fixed system package-manager command; privileged recursive file
deletion is never used. Missing authorization tools, cancellation or failed
completion checks preserve data and produce a failure receipt rather than claiming
success.

Native File menus provide New Conversation (**⌘N / Ctrl+N**). Settings uses **⌘, / Ctrl+,**, in the Mac application menu or the Windows/Linux File menu. Home uses the existing workspace home control. **Backend → Open workspace in browser** opens the same workspace at its local loopback address in the default browser (the browser keeps its own owner sign-in), and **Copy workspace address** puts that address on the clipboard; Settings → System offers the same opening behind a desktop app. Edit and Window menus follow platform conventions; backend start/stop/rebuild actions remain separate and have no keyboard accelerators. Browser reload/developer-tool entries are omitted from the shared View menu. Commands remain unavailable outside the current loaded workspace and follow its sign-in, modal and disabled-control guards. The visual design and backend approval flow are unchanged.
