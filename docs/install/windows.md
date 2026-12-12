# Windows (experimental)

Native Windows support is **experimental**. Haskap runs on Windows itself, with no Docker,
WSL or virtual machine, and has been run on a Windows 11 PC (x64): the sandbox passes every
check, the app starts and serves its interface, catalog entries with a Windows build install
and run confined, and Haskap's own checks and git run confined. Windows 10 and Windows on Arm
have not been run yet. The desktop app keeps its Docker backend unless you opt in (below).

## Installing from a checkout

You need Windows 10 (1809 or later) or 11, git, and the Python install manager (from
python.org, or "Python Install Manager" in the Microsoft Store). No administrator rights.

```powershell
git clone https://github.com/haskap-oss/haskap
cd haskap
.\setup.ps1
```

`setup.ps1` is `setup.sh`'s Windows form, with the same commands: it installs Python 3.12 for
you when it is missing, makes Haskap's own Python environment from `requirements.lock` (each
package checked against its hash), checks this PC, installs what is missing, starts Haskap in
the background and opens its setup page. `.\setup.ps1 status`, `.\setup.ps1 stop`,
`.\setup.ps1 check`, `.\setup.ps1 install entry:<id>` and `--required-only` work as they do on
Linux. If PowerShell refuses to run scripts, run it once as
`powershell -ExecutionPolicy Bypass -File .\setup.ps1`.

## What it does

Each catalog entry runs in its own AppContainer with no network and no capabilities. It can
reach only the folders it is given, and every process it starts belongs to a job object that
ends them all when the run finishes. The entry reaches its model and the web only through
Haskap's proxy, as on Linux and macOS. Haskap's own confined work (git in a copy an agent
wrote, the target's checks, the archive reader) runs the same way, in a jail of its own.

Before anything runs confined, Haskap checks that the confinement really works: secrets stay
hidden, read-only folders stay read-only (also inside a writable one), no internet, and the
whole process tree ends. If any check fails, it refuses to run entries natively.
`harness sandbox-check` (`.\.venv\Scripts\python.exe -m harness.cli sandbox-check`) shows each
check.

Haskap's own folder lets in only you (and Windows' SYSTEM and Administrators), wherever it is.
The first time a jail runs, Haskap's Python folder and its Python environment are made readable
by every AppContainer, as Program Files is (they hold only public code), so later launches start
in about a second.

These catalog entries name Windows, and each installs there: auto-editor, gitleaks, opengrep
(and its rules), OSV-Scanner, Ruff, ShellCheck, typos and Vale (gitleaks has also been run
confined from start to end). Every download is checked against its pinned digest. Tar
archives are unpacked by Haskap itself, because the last Python 3.12 installer for Windows
(3.12.10) has the known `tarfile` filter bypasses; nothing in one becomes a link.

Some pinned sources have paths longer than Windows' old 260-character limit (opengrep's tests
do). Haskap tells git to accept them; Python needs Windows' long paths setting on (off by default;
the Python installer offers to turn it on). If an install says a path is too long, an
administrator can turn it on once:
`Set-ItemProperty HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem LongPathsEnabled 1`.

Git in Haskap's sandbox (an agent's change, a crew's copy) looks at every folder above the
repository before it writes, and Windows lets no sandboxed program see `C:\Users` itself.
`.\setup.ps1 check` says so under "Sandboxed git". An administrator can allow it once (the
folder's name and dates only, nothing in it), in an administrator PowerShell:
`icacls "C:\Users" /grant *S-1-15-2-1:(RA)`. A target's tests, Haskap's checks and the
catalog entries do not need it.

A checkout in OneDrive works. OneDrive and the virus scanner read new files before letting
them be moved, so Haskap waits for them (up to a minute for a folder) rather than failing.

## What does not work on Windows yet

- Catalog entries without a Windows build (most of the catalog today: each needs a Windows
  pin), and entries that need system packages, a display, a browser, containers or the GPU.
- Entries that check every command before it runs (Linux's seccomp), and those that read the
  public web themselves.
- OpenCode: on Linux each command it runs is kept from its connection's grant by a sandbox of
  its own; inside one AppContainer a command could read OpenCode's memory, and a program in an
  AppContainer cannot make another, so it is not run on Windows yet.
- Codex on the ChatGPT plan and Claude Code on the Claude plan: on Linux and macOS they reach
  their providers through the host's network, but a program in Windows' sandbox has no network
  unless Haskap gives it a way out, and only the GLM plan's (its allow-list gate) is built yet.
- The Kimi Code plan: its server runs in Haskap's sandbox, and Windows lets nothing outside an
  AppContainer connect to it; the way in and its way out to Kimi's hosts are being built.
- Running a command in Haskap's workspace: commands run in a POSIX shell, which Haskap's command
  check reads, and none starts inside Windows' sandbox (Git's ends at once there). Reading,
  writing, searching and extracting files in the workspace work.
- GitHub Copilot, tool search and voice input; Google Chrome must be installed by hand.

## The desktop app

The desktop app stays on its Docker backend unless you opt in:

```powershell
$env:HASKAP_DESKTOP_BACKEND = "native-windows"
```

`HASKAP_NATIVE_WORKFLOWS=0` turns native runs off again.

## Checking it on your PC

From a Haskap checkout, with Python 3.12:

```powershell
py -3.12 scripts\windows_check.py
```

It needs no administrator rights, undoes everything it changes, and prints one line per
check. It exits 0 only when all of them pass. Please report the output in an issue,
whether it passes or fails.
