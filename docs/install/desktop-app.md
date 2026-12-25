# Desktop app

The desktop app is an Electron window around the same Haskap that `./setup.sh`
installs from source. On Linux it runs x86-64 (built and tested) and ARM64
(built from source, not verified). The macOS app is described in the
[macOS](macos.md) section below, and the Windows app (experimental) in
[Windows](windows.md#the-desktop-app).

## Install and remove

Download the `.deb` package (or the AppImage) and install it:

```sh
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

The package is `haskap-desktop`. It installs the app to `/opt/Haskap OSS`, adds
a **Haskap OSS** launcher, and depends on the system packages Haskap needs
(`git`, `curl`, `ca-certificates`, `iproute2`, `bubblewrap`, `gpgv` and the
libraries Electron uses). It suggests `incus`, which only machines need
([machines.md](../guides/machines.md)). An AppImage must be marked executable and started
by you.

To remove the app:

```sh
sudo apt remove haskap-desktop
```

**Settings > System > Remove Haskap** and **Backend > Remove Haskap…** do the
same from inside the app, after a confirmation: **Remove app · keep data**, or
**Remove app and local data**, which asks you to type `REMOVE HASKAP DATA`. The
app stops its backend first; a `.deb` installation is removed through the
package manager, never by deleting files with root rights. A receipt is written
to the home folder. Source checkouts, custom data folders and shared tools are
kept.

## First start

The app's data is in `~/.config/Haskap` (the backend's data in
`~/.config/Haskap/backend-data`). Opening the app starts nothing until you
choose:

1. The first window has one button, **Start Haskap OSS**. On the first start it asks your
   language, then checks this computer (Linux and its machine, Landlock
   and bubblewrap, system packages, Google Chrome, memory, free disk space,
   Incus). It installs nothing and never asks for a password. A line marked as
   failed says what to do; **Check again** repeats the check.
2. Choose what to install: **Light**, **Medium** or **Full**. Each size shows
   its disk space (`config/install_sizes.json`). Light is a first taste of the
   catalog, a few entries hand-picked by the Haskap team that need only a model
   connection; Medium, the default, adds the everyday entries of every shelf and
   the document readers; Full adds every catalog entry
   ([Install sizes](sizes.md)). A size that did not finish continues when the
   app starts again. **Install more…** in the **Backend** menu installs a larger
   size later.
3. Press **Start on this computer** in the window that opens ([access.md](access.md#first-run)).

After that, **Start Haskap OSS** opens the workspace. The app does not start with
the computer unless you turn that on.

## Start at login

**Start Haskap when I log in** (**Settings > Notifications**, off by default)
starts Haskap after you log in, so
[workflows with set times](../guides/workflows.md#at-set-times) go on after a
restart. It opens no window:

* With **Keep running in the tray when the window is closed** on, Haskap waits
  in the tray and its notifications come.
* Without it, on Linux only the backend runs, and the app ends; opening Haskap
  shows its window. On a Mac and Windows the window waits minimised, because the
  backend ends with the app.
* If Haskap cannot start, or an installation is not finished, its first window
  opens and says so.

On Linux the setting is one file,
`~/.config/autostart/haskap-desktop.desktop` (`$XDG_CONFIG_HOME` is respected).
It needs no administrator rights. Turning the setting off, or **Remove
Haskap…**, removes that file. A file you changed is kept: off marks it
`Hidden=true`. The switch shows what the file does now, so it is off once you
delete the file or turn the entry off in your desktop's own settings. When the
app has moved, its next start corrects the file; until then the desktop ignores
it. On a Mac and Windows the setting is the system's own login item (not tested
yet).

A Haskap run from its source on Linux has the same setting, with its own file
(`haskap-<id>.desktop`). It starts Haskap in the background as `./setup.sh`
does, without opening a browser. It works when you log in to a desktop, not for
a server without one.

## Menus

* **File**: **New conversation** (Ctrl+N), **Home**, **Settings** (Ctrl+,).
* **Backend**: **Start / reconnect**, **Open workspace in browser** (the same
  workspace at its loopback address; the browser keeps its own sign-in),
  **Copy workspace address**, **Owner recovery** (a recovery link, see
  [access.md](access.md#recovery)), **Startup and requirements**, **Install
  more…**, **Check backend sandbox**, **Stop backend…** and **Remove Haskap…**.
* **Account**: **Sign in to Claude in Terminal…** opens a terminal
  (`x-terminal-emulator`, GNOME Terminal, Konsole or xterm) that runs the
  backend's pinned Claude Code login. You finish Claude Code's own sign-in
  there; the app never sees the credential
  ([providers.md](../models/providers.md#claude-subscription)). The Mac and
  Windows apps open their own terminal for it ([Windows](windows.md#the-desktop-app)).

Behind the desktop app there is no shell for `./setup.sh`, so setup, sign-in
and repair messages name these menu actions instead.

Closing the workspace window quits the app unless **Keep running in the tray
when the window is closed** is on (**Settings > Notifications**, off by
default). On Linux the backend goes on without the app until **Stop backend…**,
so runs and schedules do too; on a Mac and Windows it ends with the app. Plain GNOME shows no tray icon without the AppIndicator extension.
Notifications use the system's notification centre, so Do Not Disturb applies.

## Window boundary

The workspace window has no preload, Node integration or webview, and keeps
renderer sandbox and context isolation on. It loads only the backend's exact
`http://127.0.0.1:PORT` origin; other hosts, ports and navigations are refused,
and an external HTTPS link opens in the system browser after a confirmation.
File uploads use the native file picker and downloads a native Save dialog.
Notifications, the tray and the start at login use fixed `haskap://app` actions whose fields the
main process validates (`desktop/electron/policy.cjs`). None of this replaces
the backend's own sign-in and approval checks.

## macOS

The Mac app uses the same Electron window, with a native Mac backend. It runs entries in a
macOS sandbox and starts a virtual machine only if you set up the optional Linux VM. It
downloads as a `.dmg` or `.zip`. The first open may need **Open Anyway** in Privacy &
Security. The download, sandbox and limits are in [macos.md](macos.md).

## Build the packages

On Linux, one command from the checkout builds the `.deb` for this computer's architecture
and prints the line that installs it:

```sh
make deb
sudo apt install ./desktop/electron/dist/Haskap-<version>-linux-<arch>.deb
```

`make deb` runs `./setup.sh --no-start` first if the checkout has no `.venv` yet (the
icons are made with it) and `npm ci` if `desktop/electron` has no `node_modules`. It
needs Node 22.18 or later (the release builds use Node 26) and Rust's `cargo` (the
package carries Haskap's native helpers, compiled
during the build): it stops and says so if `cargo` is missing. Electron and electron-builder are
pinned in `desktop/electron/package-lock.json`.

Each system's package is built on that system:

| On | Command | Builds | More |
| --- | --- | --- | --- |
| Linux | `make deb` | `.deb` and AppImage | above |
| macOS | `make dmg` | `.dmg` and `.zip` | [Building the app](macos.md#building-the-app) |
| Windows | `make exe` | the installer, `.exe` | [Building the installer](windows.md#building-the-installer) |

The same build by hand, with the desktop app's own tests first:

```sh
cd desktop/electron
npm ci
npm test
npm run dist:linux -- x64
```

The packages are written to `desktop/electron/dist/`
(`Haskap-<version>-linux-<arch>.deb` and `.AppImage`). The build stages the
checkout's source without credentials, data folders, Git history or generated
outputs, and never starts the app or a backend. Packages are unsigned.
