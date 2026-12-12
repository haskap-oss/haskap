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
The first time a jail runs, Haskap's Python folder is made readable by every AppContainer, as
Program Files is, so later launches start in about a second.

## What does not work on Windows yet

- Catalog entries without a Windows build (most of the catalog today: each needs a Windows
  pin), and entries that need system packages, a display, a browser, containers or the GPU.
- Entries that check every command before it runs (Linux's seccomp), and those that read the
  public web themselves.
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
