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
- The `.deb` depends on the system packages `setup.sh` needs (`git`, `curl`,
  `ca-certificates`, `iproute2`, `bubblewrap`, `gpgv`; `tar` and `coreutils` are
  Essential and always present) besides Electron's own libraries and
  `xdg-utils`, so apt installs them with the package (`build.deb.depends` in
  `desktop/electron/package.json`). Incus is suggested, not required: it is
  only needed to run steps in machines of their own (`sudo apt install incus`).
- The native Linux backend is the existing installer and sandbox: the app copies
  its verified source into the user data folder and runs `setup.sh` from there
  (`desktop/electron/backends/linux.cjs`). Nothing about the sandbox or its
  kernel checks changes in the package.
- Agent workflows require Landlock ABI 6+, seccomp user notification and
  bubblewrap, exactly as the source installation does.

## First start

The first start runs in the app's startup window, in five steps:

1. **First start.** "Your local workspace" and Start Haskap OSS.
2. **Check this computer.** `setup.sh check --json`: Linux and its machine, the
   sandbox (Landlock and bubblewrap), the system packages, Google Chrome,
   memory, free disk space and Incus (optional). Nothing downloads, and the
   check needs nothing installed. A required check that fails stops here and
   says what to do; a missing package is named with the `sudo apt install …`
   to run in a terminal (reinstalling the `.deb` brings the ones it depends on).
3. **Choose what to install.** Light, Medium (the default) or Full, each with
   its size from `config/install_sizes.json` (`scripts/install_sizes.py`, from
   Haskap's own size data), whether it fits the free space, what it includes and
   which catalog entries.
4. **Installing.** `setup.sh run --no-browser --size <size>`. The rows and the
   overall bar come from the progress file setup writes in the backend data's
   state folder (`state/setup-progress.json`). "Close the window" hides it while
   installing carries on; a closed or restarted app resumes the chosen size
   (recorded in `install-choice.json` in the app's profile), and setup picks up
   where it left off. When it finishes with the window hidden or in the
   background, a system notification says "Haskap is installed".
5. **Set up the owner.** The workspace opens on its own owner setup page.

The app never asks for a password and never runs sudo: Google Chrome and Incus
are left for the person to install, and a missing system package stops setup
with the command to run. Later starts go straight to the workspace with the
installed size. **Backend → Install more…** reopens step 3 to add a larger size;
installing more only adds, and nothing installed is removed.

Settings → System → Remove Haskap uses the app's own confirmation screen. An
AppImage removes its own file. A Debian installation verifies the running
executable's exact `haskap-desktop` package ownership, then requests removal through
the system authorization prompt (`pkexec` → the fixed system `dpkg --remove`
command). No privileged Python helper or terminal is launched. Cancellation,
changed identity, missing authorization tools or unconfirmed removal retain local
data. App-only preserves known data; app-plus-data removes selected standard data
folders only after package removal succeeds. Custom locations, unrelated files and
shared tools are retained. A receipt is written to the home folder.
