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

A leftover `.desktop` entry or icon after removal is cleaned by the package
manager (`.deb`) or by deleting the AppImage file; see `desktop/uninstall.py`.
