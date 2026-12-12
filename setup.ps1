# setup.ps1
# Purpose: Installs Haskap on Windows from a source checkout, then starts it and opens it in the
#   browser: the Windows counterpart of setup.sh, with the same commands and options.
# Used by: the person installing Haskap on Windows (.\setup.ps1).
#
#   .\setup.ps1                  install what is missing, start Haskap, open it in the browser
#   .\setup.ps1 status           what is installed and set up, and whether Haskap runs
#   .\setup.ps1 stop             stop the Haskap this script started (runs keep going)
#   .\setup.ps1 install entry:<id>   install one catalog entry (entries:all: every one)
#   .\setup.ps1 --required-only  what Haskap cannot start without: no catalog entry
#   .\setup.ps1 check --json     only the checks of this computer, as JSON; installs nothing
#   .\setup.ps1 link             a new setup link (the owner's setup) for the running Haskap
#   .\setup.ps1 recover-owner    a link that sets a new password for the owner
#
# What it does here: finds Python 3.12 (the Python launcher, py -3.12) and, when it is missing
# and the Python install manager is there, installs it for this user (py install 3.12, no
# administrator); makes Haskap's own Python environment (.venv) from requirements.lock, each
# package checked against its pinned hash and installed exactly as locked (as setup.sh's
# `uv pip sync` does); then hands over to `harness setup` (harness/setup_cli.py), which installs
# the rest and starts Haskap. Nothing here needs administrator rights. Run it again at any time:
# what is done is found done and left alone.

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 3.0

$Root = $PSScriptRoot
$PyVersion = "3.12"
$Venv = Join-Path $Root ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"
$Marker = Join-Path $Venv ".haskap-installed"

# Prints a line.
function Say([string]$Text = "") { Write-Host $Text }

# Prints a message and stops with status 1.
function Fail([string]$Text) { Write-Host ""; Write-Host $Text -ForegroundColor Red; exit 1 }

$Command = "run"
$Rest = @($args)
if ($Rest.Count -gt 0 -and $Rest[0] -notlike "-*") {
    $Command = [string]$Rest[0]
    $Rest = @($Rest | Select-Object -Skip 1)
}
if ($Command -in @("help", "-h", "--help") -or $Rest -contains "--help" -or $Rest -contains "-h") {
    Get-Content -LiteralPath $PSCommandPath -TotalCount 14 | Select-Object -Skip 4 |
        ForEach-Object { $_ -replace '^# ?', '' }
    exit 0
}
$Known = @("run", "status", "check", "stop", "link", "recover-owner", "install")
if ($Command -notin $Known) {
    Fail "Unknown command: $Command. .\setup.ps1 --help lists the commands. Nothing was changed."
}

# True when .venv's Python exists and imports Haskap (and its logo renderer, as setup.sh asks).
function Test-Installed {
    if (-not (Test-Path -LiteralPath $Py)) { return $false }
    & $Py -I -c "import harness.cli, resvg_py" *> $null
    return $LASTEXITCODE -eq 0
}

# Every command but run and check changes nothing here before handing over.
if ($Command -notin @("run", "check")) {
    if (-not (Test-Installed)) { Fail "Haskap is not installed in $Root yet. Run .\setup.ps1 first." }
    & $Py -m harness.cli setup $Command @Rest
    exit $LASTEXITCODE
}

# Returns: the path of a Python 3.12 interpreter on this computer, or "" when there is none.
function Find-Python {
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        $found = & py "-$PyVersion" -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $found) { return ([string]$found).Trim() }
    }
    return ""
}

$Base = Find-Python
if (-not $Base) {
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        Say "Python ${PyVersion}: installing it for this user (py install $PyVersion) ..."
        & py install $PyVersion
        $Base = Find-Python
    }
    if (-not $Base) {
        Fail ("Haskap needs Python $PyVersion. Install the Python install manager from " +
              "https://www.python.org/downloads/windows/ (or the Microsoft Store's 'Python " +
              "Install Manager'), then run .\setup.ps1 again. Nothing was changed.")
    }
}
Say "Python ${PyVersion}: $Base"

if ($Command -eq "check") {
    if (-not (Test-Installed)) {
        Fail "The checks run in Haskap's own Python environment. Run .\setup.ps1 first."
    }
    & $Py -m harness.cli setup check @Rest
    exit $LASTEXITCODE
}

# Haskap's own environment: made once, filled again whenever the lock, pyproject.toml or the
# checkout's place changed (as setup.sh decides it), each package checked against its hash.
$Lock = Join-Path $Root "requirements.lock"
$Want = (Get-FileHash -Algorithm SHA256 -InputStream ([IO.MemoryStream]::new(
    [Text.Encoding]::UTF8.GetBytes((Get-Content -Raw $Lock) + (Get-Content -Raw (Join-Path $Root "pyproject.toml")) + $Root)))).Hash
$Have = if (Test-Path -LiteralPath $Marker) { (Get-Content -Raw -LiteralPath $Marker).Trim() } else { "" }
if ($Have -eq $Want -and (Test-Installed)) {
    Say "Python packages: installed"
} else {
    if (-not (Test-Path -LiteralPath $Py)) {
        Say "Haskap's Python environment: making it (.venv)"
        & $Base -m venv $Venv
        if ($LASTEXITCODE -ne 0) { Fail "Making .venv failed (above). Run .\setup.ps1 again." }
    }
    Say "Python packages: installing from requirements.lock, each checked against its hash"
    # As locked, without resolving again (the lock is the whole resolved set).
    & $Py -m pip install --quiet --disable-pip-version-check --no-deps --require-hashes -r $Lock
    if ($LASTEXITCODE -ne 0) { Fail "Installing the Python packages failed (above). Run .\setup.ps1 again." }
    # Haskap itself, editable, built offline by the build tools the lock holds.
    & $Py -m pip install --quiet --disable-pip-version-check --no-deps --no-build-isolation -e $Root
    if ($LASTEXITCODE -ne 0) { Fail "Installing Haskap into .venv failed (above). Run .\setup.ps1 again." }
    Set-Content -LiteralPath $Marker -Value $Want -Encoding ascii
}

& $Py -m harness.cli setup run @Rest
exit $LASTEXITCODE
