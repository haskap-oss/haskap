# Linux desktop integration

Haskap ships on Linux as an AppImage or a Debian package, both built by the
shared host (`npm run dist:linux -- x64|arm64` in `desktop/electron/`, on a
runner of the matching architecture).

- The `.deb` installs the application menu entry (Name, Comment, StartupWMClass)
  from `desktop/electron/package.json` (`build.linux.desktop`), with Haskap's icon.
- An `.AppImage` is a single file: mark it executable once
  (`chmod +x Haskap-*.AppImage`) and launch it. Desktop integration (menu entry,
  icon) depends on the desktop environment; AppImageLauncher, if installed,
  provides it automatically.
- The native Linux backend is the existing installer and sandbox: the app copies
  its verified source into the user data folder and runs `setup.sh` from there
  (`desktop/electron/backends/linux.cjs`). Nothing about the sandbox or its
  kernel checks changes in the package.
- Agent workflows require Landlock ABI 6+, seccomp user notification and
  bubblewrap, exactly as the source installation does.

Settings → System → Remove Haskap uses the app's own confirmation screen. An
AppImage removes its own file. A Debian installation verifies the running
executable's exact `haskap-desktop` package ownership, then requests removal through
the system authorization prompt (`pkexec` → the fixed system `dpkg --remove`
command). No privileged Python helper or terminal is launched. Cancellation,
changed identity, missing authorization tools or unconfirmed removal retain local
data. App-only preserves known data; app-plus-data removes selected standard data
folders only after package removal succeeds. Custom locations, unrelated files and
shared tools are retained. A receipt is written to the home folder.
