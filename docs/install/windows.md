# Windows (experimental)

Native Windows support is **experimental and off by default**. Its sandbox checks pass on
a real Windows 11 PC, but Haskap as a whole has not yet been verified there. Until it is,
Haskap does not claim to run on Windows.

## What it does

On Windows 10 (1809 or later) or 11, x64 or Arm, each catalog entry runs in its own
AppContainer with no network and no capabilities. It can reach only the folders it is
given, and every process it starts belongs to a job object that ends them all when the
run finishes. No administrator rights are needed. The entry reaches its model and the
web only through Haskap's proxy, as on Linux and macOS.

Before any entry runs, Haskap checks that the confinement really works: secrets stay
hidden, read-only folders stay read-only (also inside a writable one), no internet, and the
whole process tree ends.
If any check fails, it refuses to run entries natively.

Entries run natively only if they publish a Windows build and list `windows-x64` or
`windows-arm64` in their platforms. Entries that need system packages are refused on Windows.

## Trying it

The desktop app stays on its default backend unless you opt in:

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
