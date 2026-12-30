# harness/runtime/toolchain_install.py
# Purpose: Downloads, verifies against pinned digests, and installs the pinned toolchains (not uv), Google Chrome, the document readers and Haskap's own git.
# Used by: harness.install (the `harness setup` command, which ./setup.sh hands over to).
# Installs the toolchains config/toolchains.yaml pins (Node, Codex, Claude Code, the
# Kimi Code CLI, GitHub Copilot CLI) under toolchains.install_root(), and Google Chrome (system-wide
# on Linux, into the toolchains on a Mac and on Windows); uv is
# installed by ./setup.sh itself. Nothing here uses a credential or signs in.
# Verified before anything is unpacked: Node's tarball against the pinned sha256; an npm
# registry tarball (Codex, Claude Code) against the pinned sha512 (required) and the
# pinned sha256 and/or sha1 (at least one required), and for Claude Code the executable
# inside against binary_sha256. The Kimi Code CLI is installed by the pinned Node's npm ci
# from config/kimi-code/package-lock.json, whose sha256 is pinned and whose entry for the CLI
# must match the pinned version, URL and sha512; npm ci then checks each package against the
# lockfile, with install scripts and optional packages left out. Archives are unpacked with
# tarfile's "data" filter, in a temporary directory beside the destination that is renamed
# into place when complete, so an interrupted download or unpack leaves the previous state.
# The destination is removed just before the rename, so an interruption at that moment
# leaves nothing, and the next run installs it again. The URLs come from the YAML file;
# this module does not require https. A pinned download (Node, uv, an npm package, FFmpeg)
# is fetched from its URL first; only when that cannot give the pinned file and Haskap's
# mirror is set (harness.runtime.mirror) is the mirror's copy of its sha256 fetched, with the
# same checks; which one served it is recorded in the toolchain's folder (FETCHED_FROM).
# macOS (Apple Silicon and Intel): Node, Codex and Claude Code install from their darwin-arm64
# or darwin-x64 pins with the same checks; a toolchain with no pin for this Mac is refused
# before any download, with the reason. Google Chrome installs on a Mac from Google's universal
# disk image, taken only when the image and the copied app carry Google's Developer ID
# signature (team EQHXZ8M8AV) and pass notarization (install_chrome). On Windows a Chrome the
# person installed is used once Windows accepts the Authenticode signature of every program and
# library in its folder, signed by the pinned "Google LLC" (harness.platform.windows.windows_signature);
# otherwise Google's own offline installer of one version, by the sha256 Google's update server
# gives for it (pinned), is never run: its Chrome archive is taken out of it as it downloads and
# unpacked by the pinned 7-Zip into the toolchains folder (no administrator, no updater), and
# what it holds must pass the same signature check (install_chrome).
# Google Chrome (Debian or Ubuntu, x86_64 or aarch64): Google's signing key must have the pinned
# fingerprint, gpgv must report a valid signature by that primary key on the repository's
# InRelease, the package list must match the signed index's sha256, and the .deb must match
# the list's sha256 (and size). apt then installs it with sudo. Chrome's version is not
# pinned: the package adds Google's repository so system updates keep it current.

from __future__ import annotations

import base64
import gzip
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from harness.runtime import file_lock, mirror, toolchains
from harness.runtime.run_env import subprocess_env

# The record, in an installed toolchain's folder, of where its download came from:
# {"url": the pinned URL, "source": "upstream" | "mirror"}.
FETCHED_FROM = ".haskap-fetched-from.json"


# A toolchain that could not be installed; the message says why. Raised through _refuse.
class InstallError(RuntimeError):
    pass


# An optional part this computer cannot run (no build for it, too little memory): nothing was
# downloaded, and setup leaves it out with the reason, which is no failure.
class CannotRun(InstallError):
    pass


# Raises InstallError(message); never returns.
# Errors: InstallError always.
def _refuse(message: str):
    raise InstallError(message)


# Downloads a pinned file with ``attempt(url)``, which writes it and checks it against its
# pins (raising InstallError, or a network error, when it cannot give the pinned file): from
# ``url`` first, and only when that fails, from Haskap's mirror's copy of ``sha256``, with the
# same checks, so the mirror can never substitute anything.
# Returns: Which served it: "upstream" or "mirror".
# Errors: The original's error when no mirror is set (or no sha256 is pinned); InstallError
#   naming both when the mirror fails too.
def _original_or_mirror(url: str, sha256: str, attempt) -> str:
    try:
        attempt(url)
        return "upstream"
    except (InstallError, OSError, http.client.HTTPException) as first:
        alt = mirror.file_url(sha256 or "")
        if not alt:
            raise
        try:
            attempt(alt)
        except (InstallError, OSError, http.client.HTTPException) as second:
            _refuse(f"refused: {url} could not be used ({first}), and Haskap's mirror could "
                    f"not serve it either ({second})")
    return "mirror"


# Gives the toolchain folder ``dest``, just moved into place from its staging folder, the access
#   list of the folder it is now in (on Windows; nothing elsewhere): a staging folder Python
#   makes there keeps to its owner alone and inherits nothing, and a folder moved keeps the list
#   it had, so the jail's grants on the toolchains' folder would not reach it
#   (windows_sandbox.inherit_again).
def _inherit(dest: Path) -> None:
    if sys.platform != "win32":
        return
    from harness.platform.windows import windows_sandbox

    windows_sandbox.inherit_again(str(dest))


# Writes FETCHED_FROM into the new toolchain folder ``folder``.
def _note_fetched(folder: Path, url: str, source: str) -> None:
    (folder / FETCHED_FROM).write_text(json.dumps({"url": url, "source": source}) + "\n", encoding="utf-8")


# Refuses a declaration that cannot be installed on this machine (toolchains.unavailable: on
# macOS, one with no darwin-arm64/darwin-x64 pin, or one whose block says why), before any
# download, so a Linux artifact is never fetched for a Mac.
# Errors: InstallError naming the toolchain and the reason.
def _require_pin(name: str, decl: dict) -> None:
    why = toolchains.unavailable(decl)
    if why:
        _refuse(f"refused: {name} cannot be installed on this {toolchains.platform_tag()} "
                f"computer: {why}; nothing was downloaded")


# Unpacks the zip archive ``archive`` (already checked against its pin) into ``into`` as the data
# filter unpacks a tarball: every member a plain file or folder inside ``into``; one whose name is
# absolute, has a drive, climbs out with "..", or is a link is refused before anything is written.
# Errors: InstallError naming the member; zipfile and OSError errors propagate.
def _unzip(archive: Path, into: Path) -> None:
    import stat as _stat
    import zipfile

    root = into.resolve()
    with zipfile.ZipFile(archive) as z:
        members = z.infolist()
        for m in members:
            name = m.filename.replace("\\", "/")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            mode = m.external_attr >> 16
            if (name.startswith("/") or ":" in name or ".." in parts
                    or _stat.S_ISLNK(mode)
                    or not (root / Path(*parts)).resolve().is_relative_to(root)):
                _refuse(f"refused: {archive.name} holds {m.filename!r}, which would land outside "
                        "its folder or is a link; nothing was installed")
        z.extractall(root)


# Installs the pinned Node from its declared URL unless node() already reports it installed.
# Returns: A line for the person (already installed, or installed with sha256 checked).
# Errors: InstallError when the tarball's sha256 is not the pinned one (nothing unpacked);
# network errors from urllib, tarfile errors (including the data filter refusing a member),
# KeyError for a missing url or sha256, and OSError propagate.
# Side effects: Downloads into a temporary directory under install_root(), unpacks it there,
# writes the marker with the pinned sha256, removes any earlier directory of that name and
# renames the new one into place. The whole archive is read into memory to be hashed.
def install_node() -> str:
    node_decl = toolchains.declared().get("node") or {}
    if toolchains.node():
        return f"Node {node_decl['version']} is installed at {toolchains.node_home(node_decl)}"
    _require_pin("Node", node_decl)
    dest = toolchains.install_root() / toolchains.node_home(node_decl).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / Path(node_decl["url"]).name

        def attempt(url: str) -> None:
            with urllib.request.urlopen(url, timeout=120) as resp, open(archive, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            with archive.open("rb") as source:
                got = hashlib.file_digest(source, "sha256").hexdigest()
            if got != node_decl["sha256"]:
                _refuse(f"refused: {archive.name} has sha256 {got}, not the pinned "
                                 f"{node_decl['sha256']}")

        came = _original_or_mirror(node_decl["url"], node_decl["sha256"], attempt)
        if archive.suffix == ".zip":
            _unzip(archive, Path(tmp))          # Node's Windows archive
        else:
            with tarfile.open(archive) as tar:
                tar.extractall(tmp, filter="data")
        unpacked = Path(tmp) / dest.name
        if not unpacked.is_dir():
            _refuse(f"refused: {archive.name} does not unpack to {dest.name}; nothing was "
                    "installed")
        (unpacked / toolchains.MARKER).write_text(node_decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(unpacked, node_decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        unpacked.rename(dest)
        _inherit(dest)
    return f"Node {node_decl['version']} installed at {dest} (sha256 checked)"


# Installs the pinned uv (on Linux ./setup.sh does this itself; the Mac has no setup.sh) unless
# pinned_uv() already reports it.
# Returns: A line for the person.
# Errors: InstallError when no uv is pinned for this machine, the archive's sha256 is not the
# pinned one (nothing unpacked) or it does not hold the declared binary; network, tarfile and
# OSError errors propagate.
# Side effects: Downloads into a temporary directory under install_root(), unpacks it with the
# data filter, writes the marker with the pinned sha256 and renames it to uv_home_dir()'s name.
def install_uv() -> str:
    decl = toolchains.declared().get("uv") or {}
    found = toolchains.pinned_uv()
    if found is not None:
        return f"uv {decl['version']} is installed at {found}"
    _require_pin("uv", decl)
    dest = toolchains.install_root() / toolchains.uv_home_dir(decl).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / Path(decl["url"]).name

        def attempt(url: str) -> None:
            with urllib.request.urlopen(url, timeout=300) as resp, open(archive, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            with archive.open("rb") as source:
                got = hashlib.file_digest(source, "sha256").hexdigest()
            if got != decl["sha256"]:
                _refuse(f"refused: {archive.name} has sha256 {got}, not the pinned "
                        f"{decl['sha256']}")

        came = _original_or_mirror(decl["url"], decl["sha256"], attempt)
        unpacked = Path(tmp) / "unpacked"
        if archive.suffix == ".zip":
            unpacked.mkdir()
            _unzip(archive, unpacked)        # uv's Windows archive
        else:
            with tarfile.open(archive) as tar:
                tar.extractall(unpacked, filter="data")
        if not (unpacked / decl["binary"]).is_file():
            _refuse(f"refused: {archive.name} does not hold {decl['binary']}; nothing was installed")
        (unpacked / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(unpacked, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        unpacked.rename(dest)
        _inherit(dest)
    return f"uv {decl['version']} installed at {dest} (sha256 checked)"


# Installs the pinned BusyBox (Windows: the shell of workspace commands) unless toolchains.busybox()
# already reports it: its one program, checked against its pinned sha256, with its copies under the
# names a POSIX /bin gives it (toolchains.POSIX_NAMES, in toolchains.POSIX_FOLDER).
# Returns: A line for the person.
# Errors: InstallError where it is not pinned (Linux and macOS) or the download is not the pinned
# file (nothing installed); network and OSError errors propagate.
def install_busybox() -> str:
    decl = toolchains.declared().get("busybox") or {}
    _require_pin("busybox", decl)
    found = toolchains.busybox()
    if found is not None:
        install_windows_launcher()
        return f"BusyBox {decl['version']} is installed at {found.parent}"
    dest = toolchains.busybox_home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        exe = home / "busybox.exe"

        def attempt(url: str) -> None:
            with urllib.request.urlopen(url, timeout=300) as resp, open(exe, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            with exe.open("rb") as source:
                got = hashlib.file_digest(source, "sha256").hexdigest()
            if got != decl["sha256"]:
                _refuse(f"refused: {Path(decl['url']).name} has sha256 {got}, not the pinned "
                        f"{decl['sha256']}")

        came = _original_or_mirror(decl["url"], decl["sha256"], attempt)
        (home / "python3").write_bytes(toolchains.PYTHON3_SHIM.encode("ascii"))
        (home / toolchains.POSIX_FOLDER).mkdir()
        for name in toolchains.POSIX_NAMES:
            shutil.copyfile(exe, home / toolchains.POSIX_FOLDER / f"{name}.exe")
        (home / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(home, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
        _inherit(dest)
    install_windows_launcher()
    return f"BusyBox {decl['version']} installed at {dest} (sha256 checked)"


# Installs the pinned ttyd (Linux: the page an entry's own terminal program is shown in) unless
# toolchains.ttyd() already reports it: its one program, checked against its pinned sha256.
# Returns: A line for the person.
# Errors: InstallError where it is not pinned (macOS and Windows) or the download is not the pinned
#   file (nothing installed); network and OSError errors propagate.
def install_ttyd() -> str:
    decl = toolchains.declared_one("ttyd")
    _require_pin("ttyd", decl)
    dest = toolchains.ttyd_home_dir(decl)
    if toolchains.ttyd() is not None:
        return f"ttyd {decl['version']} is installed at {dest}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        exe = home / "ttyd"

        # Downloads it from ``url`` and checks it against its pin.
        def attempt(url: str) -> None:
            with urllib.request.urlopen(url, timeout=300) as resp, open(exe, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            with exe.open("rb") as source:
                got = hashlib.file_digest(source, "sha256").hexdigest()
            if got != decl["sha256"]:
                _refuse(f"refused: {Path(decl['url']).name} has sha256 {got}, not the pinned "
                        f"{decl['sha256']}")

        came = _original_or_mirror(decl["url"], decl["sha256"], attempt)
        exe.chmod(0o755)
        (home / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(home, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return f"ttyd {decl['version']} installed at {dest} (sha256 checked)"


# Installs the pinned Windows launcher (distlib's t64.exe, config/toolchains.yaml windows_launcher)
# unless toolchains.windows_launcher() already reports it: pip's own copy in Haskap's environment
# when it is the pinned file (pip vendors distlib), else the pinned wheel, checked against its
# sha256 and size, and the launcher in it against its own.
# Returns: A line for the person.
# Errors: InstallError where it is not pinned or a file is not the pinned one (nothing installed);
#   network and OSError errors propagate.
def install_windows_launcher() -> str:
    import io

    decl = toolchains.declared().get("windows_launcher") or {}
    _require_pin("windows_launcher", decl)
    found = toolchains.windows_launcher()
    if found is not None:
        return f"The Windows launcher {decl['version']} is installed at {found.parent}"
    want = decl["binary_sha256"]
    data = b""
    try:
        import pip

        vendored = Path(pip.__file__).parent / "_vendor" / decl["binary"]
        data = vendored.read_bytes()
    except (ImportError, OSError):
        data = b""
    if hashlib.sha256(data).hexdigest() != want:
        with urllib.request.urlopen(decl["url"], timeout=300) as resp:
            wheel = resp.read(int(decl["size"]) + 1)
        got = hashlib.sha256(wheel).hexdigest()
        if got != decl["sha256"] or len(wheel) != int(decl["size"]):
            _refuse(f"refused: {Path(decl['url']).name} has sha256 {got}, not the pinned "
                    f"{decl['sha256']}")
        data = zipfile.ZipFile(io.BytesIO(wheel)).read(decl["binary"])
        if hashlib.sha256(data).hexdigest() != want:
            _refuse(f"refused: {decl['binary']} in the pinned wheel is not the pinned launcher")
    dest = toolchains.windows_launcher_home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        (home / "launcher.exe").write_bytes(data)
        (home / toolchains.MARKER).write_text(want + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
        _inherit(dest)
    return f"The Windows launcher {decl['version']} installed at {dest} (sha256 checked)"


# Installs the pinned PowerShell 7 (Windows: GitHub Copilot CLI's shell) unless toolchains.pwsh()
# already reports it: its portable zip, checked against its pinned sha256, unpacked whole (the
# data filter's rules: no member outside its folder, no link).
# Returns: A line for the person.
# Errors: InstallError where it is not pinned (Linux and macOS), the download is not the pinned
# file or it does not hold its program (nothing installed); network and OSError errors propagate.
def install_pwsh() -> str:
    decl = toolchains.declared().get("pwsh") or {}
    _require_pin("PowerShell 7", decl)
    found = toolchains.pwsh()
    if found is not None:
        return f"PowerShell {decl['version']} is installed at {found.parent}"
    dest = toolchains.pwsh_home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / Path(decl["url"]).name

        def attempt(url: str) -> None:
            with urllib.request.urlopen(url, timeout=300) as resp, open(archive, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            with archive.open("rb") as source:
                got = hashlib.file_digest(source, "sha256").hexdigest()
            if got != decl["sha256"]:
                _refuse(f"refused: {archive.name} has sha256 {got}, not the pinned "
                        f"{decl['sha256']}")

        came = _original_or_mirror(decl["url"], decl["sha256"], attempt)
        home = Path(tmp) / "home"
        home.mkdir()
        _unzip(archive, home)
        if not (home / str(decl.get("binary") or "pwsh.exe")).is_file():
            _refuse(f"refused: {archive.name} does not hold {decl.get('binary')}; nothing was "
                    "installed")
        (home / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(home, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
        _inherit(dest)
    return f"PowerShell {decl['version']} installed at {dest} (sha256 checked)"


# Installs the pinned Python ``version`` a catalog entry's environment is built from
# (config/toolchains.yaml entry_python_<major>_<minor>: python-build-standalone's relocatable
# CPython) unless entry_python() already reports it.
# Returns: The interpreter's path.
# Errors: InstallError when no such Python is pinned (or none for this machine), the archive's
# sha256 is not the pinned one (nothing unpacked) or it does not hold the declared binary;
# network, tarfile and OSError errors propagate.
# Side effects: Downloads into a temporary directory under install_root(), unpacks it with the
# data filter, writes the marker with the pinned sha256 and renames it into place. Nothing it
# holds is run here.
def install_entry_python(version: str) -> Path:
    found = toolchains.entry_python(version)
    if found is not None:
        return found
    decl = toolchains.entry_python_decl(version)
    if not decl.get("version"):
        _refuse(f"refused: config/toolchains.yaml pins no Python {version} for catalog entries")
    _require_pin(f"Python {version}", decl)
    dest = toolchains.entry_python_home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / "python.tar.gz"

        def attempt(url: str) -> None:
            with urllib.request.urlopen(url, timeout=600) as resp, open(archive, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            with archive.open("rb") as source:
                got = hashlib.file_digest(source, "sha256").hexdigest()
            if got != decl["sha256"]:
                _refuse(f"refused: Python {decl['version']}'s archive has sha256 {got}, not "
                        f"the pinned {decl['sha256']}")

        came = _original_or_mirror(decl["url"], decl["sha256"], attempt)
        unpacked = Path(tmp) / "unpacked"
        if archive.suffix == ".zip":
            unpacked.mkdir()
            _unzip(archive, unpacked)        # uv's Windows archive
        else:
            with tarfile.open(archive) as tar:
                tar.extractall(unpacked, filter="data")
        if not (unpacked / decl["binary"]).is_file():
            _refuse(f"refused: Python {decl['version']}'s archive does not hold "
                    f"{decl['binary']}; nothing was installed")
        (unpacked / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(unpacked, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        unpacked.rename(dest)
        _inherit(dest)
    return dest / decl["binary"]


# Returns: ``argv`` (a program and what it is given) run in Windows' sandbox, an AppContainer of
#   its own with no network, reading beneath ``readable`` and writing beneath ``writable``
#   alone, with no input (harness.platform.windows.windows_jail.confine_argv).
# Errors: InstallError when it cannot be confined, does not end within ``timeout`` seconds, or
#   ends with a status other than 0 (its last lines named).
def run_confined(argv: list[str], writable: list[Path], readable: list[Path], what: str,
                 timeout: int = 3600) -> None:
    from harness.platform.windows import windows_jail

    try:
        cmd = windows_jail.confine_argv([str(a) for a in argv], [str(p) for p in writable],
                                        readable=[str(p) for p in readable])
    except (ValueError, RuntimeError, windows_jail.Unsupported) as exc:
        _refuse(f"refused: {what} could not be confined: {exc}")
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=False,
                              env=subprocess_env(harness_tools=False))
    except subprocess.TimeoutExpired:
        _refuse(f"refused: {what} did not end within {timeout} seconds")
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "no detail").strip().splitlines()[-4:]
        _refuse(f"refused: {what} failed (status {proc.returncode}): " + " | ".join(tail)[-600:])


# Installs the pinned 7-Zip (config/toolchains.yaml seven_zip) unless it is installed as pinned:
# its standalone 7zr.exe (bootstrap_url) and its installer, each checked against its sha256,
# then 7z.exe, 7z.dll and License.txt taken out of the installer (a 7z archive behind a stub)
# by 7zr.exe in Windows' sandbox (run_confined); the installer itself is never run. Windows only.
# Returns: Its 7z.exe.
# Errors: InstallError off Windows, for a download that is not as pinned, or when 7zr.exe fails.
# Side effects: Downloads into a temporary folder under install_root(), copies the three files
#   out of the sandbox's folder (a file the sandbox writes carries Windows' low integrity label,
#   and a program so labelled runs at low integrity, unable to write the folders it is given; a
#   copy is labelled as its new folder is), writes the marker (the installer's sha256) and
#   renames that folder into place.
def install_seven_zip() -> Path:
    found = toolchains.pinned_tool("seven_zip")
    if found is not None:
        return found
    decl = toolchains.declared().get("seven_zip") or {}
    _require_pin("7-Zip", decl)
    if sys.platform != "win32" or not decl.get("bootstrap_url"):
        _refuse("refused: 7-Zip is pinned for Windows only")
    dest = toolchains.pinned_tool_home("seven_zip", decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        given, unpacked, kept = Path(tmp) / "given", Path(tmp) / "unpacked", Path(tmp) / "kept"
        for folder in (given, unpacked, kept):
            folder.mkdir()

        def fetch(url: str, sha256: str, to: Path) -> str:
            def attempt(u: str) -> None:
                with urllib.request.urlopen(u, timeout=900) as resp, open(to, "wb") as fh:
                    shutil.copyfileobj(resp, fh)
                with to.open("rb") as source:
                    got = hashlib.file_digest(source, "sha256").hexdigest()
                if got != sha256:
                    _refuse(f"refused: {Path(url).name} has sha256 {got}, not the pinned "
                            f"{sha256}")

            return _original_or_mirror(url, sha256, attempt)

        bootstrap = Path(tmp) / "7zr" / "7zr.exe"
        bootstrap.parent.mkdir()
        fetch(decl["bootstrap_url"], decl["bootstrap_sha256"], bootstrap)
        installer = given / "7-zip-installer.exe"
        came = fetch(decl["url"], decl["sha256"], installer)
        run_confined([bootstrap, "x", "-y", "-bd", f"-o{unpacked}", str(installer),
                      "7z.exe", "7z.dll", "License.txt"], [unpacked], [given],
                     "taking 7-Zip out of its installer")
        if not (unpacked / decl["binary"]).is_file() or not (unpacked / "7z.dll").is_file():
            _refuse("refused: 7-Zip's installer does not hold 7z.exe and 7z.dll; nothing was "
                    "installed")
        for name in (decl["binary"], "7z.dll", "License.txt"):
            if (unpacked / name).is_file():
                shutil.copyfile(unpacked / name, kept / name)
        (kept / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(kept, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        kept.rename(dest)
        _inherit(dest)
    return dest / decl["binary"]


# Installs pinned tool ``name`` (toolchains.PINNED_TOOLS: config/toolchains.yaml's url, sha256,
# unpack and binary for this machine) unless pinned_tool() already reports it.
# Returns: Its program's path.
# Errors: InstallError when it is not a pinned tool, has no build for this machine, its archive's
# sha256 is not the pinned one (nothing unpacked) or it does not hold the declared program;
# network, archive and OSError errors propagate.
# Side effects: Downloads into a temporary directory under install_root(), unpacks it (zip
# members checked to stay inside, tar with the data filter), writes the marker and renames it
# into place. Nothing it holds is run here.
def install_pinned_tool(name: str) -> Path:
    import zipfile

    if name not in toolchains.PINNED_TOOLS:
        _refuse(f"refused: {name} is not a pinned tool")
    found = toolchains.pinned_tool(name)
    if found is not None:
        return found
    decl = toolchains.declared().get(name) or {}
    _require_pin(name, decl)
    dest = toolchains.pinned_tool_home(name, decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / "download"

        def attempt(url: str) -> None:
            with urllib.request.urlopen(url, timeout=900) as resp, open(archive, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            with archive.open("rb") as source:
                got = hashlib.file_digest(source, "sha256").hexdigest()
            if got != decl["sha256"]:
                _refuse(f"refused: {name}'s download has sha256 {got}, not the pinned "
                        f"{decl['sha256']}")

        came = _original_or_mirror(decl["url"], decl["sha256"], attempt)
        unpacked = Path(tmp) / "unpacked"
        unpacked.mkdir()
        if decl.get("unpack") == "file":
            # A program published as one file (kind): kept as its binary, made runnable.
            target = (unpacked / decl["binary"]).resolve()
            if unpacked.resolve() not in target.parents:
                _refuse(f"refused: {name}'s binary is not a path inside its folder")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(archive, target)
            os.chmod(target, 0o755)
        elif decl.get("unpack") == "zip":
            with zipfile.ZipFile(archive) as z:
                for info in z.infolist():
                    target = (unpacked / info.filename).resolve()
                    if unpacked.resolve() not in target.parents and target != unpacked.resolve():
                        _refuse(f"refused: {name}'s archive names a path outside it")
                    kind = (info.external_attr >> 16) & 0o170000
                    if kind == 0o120000:
                        # A link (a macOS app bundle's frameworks): kept as a link, only one
                        # that stays inside the archive.
                        link = z.read(info).decode("utf-8")
                        if os.path.isabs(link) or (unpacked.resolve() not in (
                                target.parent / link).resolve().parents):
                            _refuse(f"refused: {name}'s archive links outside it")
                        target.parent.mkdir(parents=True, exist_ok=True)
                        os.symlink(link, target)
                        continue
                    z.extract(info, unpacked)
                    mode = (info.external_attr >> 16) & 0o777
                    if mode and not info.is_dir():
                        os.chmod(target, mode)
        else:
            with tarfile.open(archive) as tar:
                tar.extractall(unpacked, filter="data")
        if not (unpacked / decl["binary"]).is_file():
            _refuse(f"refused: {name}'s archive does not hold {decl['binary']}; nothing was "
                    "installed")
        (unpacked / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(unpacked, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        unpacked.rename(dest)
        _inherit(dest)
    return dest / decl["binary"]


# Removes the folders of earlier versions of Node, Codex, the Kimi Code CLI, Claude Code and the
# GitHub Copilot CLI (toolchains.superseded: Haskap's own, with its marker, no pin names them
# any more, and the pinned version of the same toolchain is installed) so that a moved pin does
# not leave the old copy (a few hundred MB each) behind.
# Returns: A line saying what was removed, or "" when nothing was. A folder a running process
#   started from is kept (toolchains.running_from; it goes at a later install), so is one that
#   cannot be removed.
# Side effects: Deletes those folders. Configuration and sign-in folders are elsewhere
#   (harness.paths) and are never touched.
def prune_superseded() -> str:
    gone = toolchains.remove_idle(old["home"] for old in toolchains.superseded())
    return ("removed the earlier version" + ("s" if len(gone) > 1 else "") + " "
            + ", ".join(gone)) if gone else ""


# Installs the pinned Codex package from its declared URL unless codex() already reports it.
# Returns: A line for the person.
# Errors: Through _install_package.
# Side effects: Through _install_package.
def install_codex() -> str:
    from harness.subscription import native_codex

    if native_codex.enabled():
        # The native Mac app's Codex is the publisher-verified one (its in-app installer).
        return native_codex.install()
    decl = toolchains.declared().get("codex") or {}
    if toolchains.codex():
        return f"Codex {decl['version']} is installed at {toolchains.codex_home_dir(decl)}"
    _require_pin("Codex", decl)
    dest = toolchains.install_root() / toolchains.codex_home_dir(decl).name
    _install_package(decl, dest)
    return f"Codex {decl['version']} installed at {dest} (sha512 and sha256 checked)"


# Installs the pinned Claude Code (Anthropic's linux-x64 or linux-arm64 package, unpacked unchanged) unless
# it is installed and its binary does not fail its pinned binary_sha256.
# Inputs: wait is how many seconds to wait for running Claude Code processes to finish.
# Returns: A line for the person.
# Errors: InstallError through _wait_for_claude_code when one is still running, and through
# _install_package.
# Side effects: Installs the declared version in its own directory beside earlier versions,
# which are left as they are; the declared version's directory is replaced only when its
# binary no longer matches. Configuration directories are not touched.
def install_claude_code(wait: float = 0) -> str:
    decl = toolchains.declared().get("claude_code") or {}
    found = toolchains.claude_code()
    check = toolchains.verify_binary("claude_code") if found else None
    if found and (check is None or check["ok"] is not False):
        return (f"Claude Code {decl['version']} is installed at {found['home']}"
                + (" (its binary matches the pinned sha256)" if check and check["ok"] else ""))
    _require_pin("Claude Code", decl)
    dest = toolchains.install_root() / toolchains.claude_code_home_dir(decl).name
    _wait_for_claude_code(wait, only=dest if dest.exists() else None)
    _install_package(decl, dest)
    return (f"Claude Code {decl['version']} installed at {dest} (sha512 and sha256 checked"
            + (", and its binary's sha256" if decl.get("binary_sha256") else "") + ")")


# Installs the pinned GitHub Copilot CLI (GitHub's native package for this platform, unpacked
# unchanged) unless it is installed and its binary does not fail its pinned binary_sha256.
# Returns: A line for the person.
# Errors: InstallError where this platform has no pin (macOS: _require_pin), and through
# _install_package.
# Side effects: Installs the declared version in its own directory beside earlier versions;
# its configuration folder (harness.paths.copilot_home, the sign-in) is not touched.
def install_copilot() -> str:
    decl = toolchains.declared().get("copilot") or {}
    _require_pin("GitHub Copilot CLI", decl)
    found = toolchains.copilot()
    check = toolchains.verify_binary("copilot") if found else None
    if found and (check is None or check["ok"] is not False):
        return (f"GitHub Copilot CLI {decl['version']} is installed at {found['home']}"
                + (" (its binary matches the pinned sha256)" if check and check["ok"] else ""))
    dest = toolchains.install_root() / toolchains.copilot_home_dir(decl).name
    _install_package(decl, dest)
    return (f"GitHub Copilot CLI {decl['version']} installed at {dest} (sha512, shasum and "
            "sha256 checked, and its binary's sha256)")


# Installs the pinned Antigravity CLI (Google's release build for this platform, unpacked unchanged)
# unless it is installed and its binary does not fail its pinned binary_sha256.
# Returns: A line for the person.
# Errors: InstallError where this platform has no pin (macOS, Windows: _require_pin), and through
# _install_package.
# Side effects: Installs the declared version in its own directory beside earlier versions; its
# folder (harness.paths.antigravity_home, the sign-in) is not touched.
def install_antigravity() -> str:
    decl = toolchains.declared().get("antigravity") or {}
    _require_pin("Antigravity CLI", decl)
    found = toolchains.antigravity()
    check = toolchains.verify_binary("antigravity") if found else None
    if found and (check is None or check["ok"] is not False):
        return (f"Antigravity CLI {decl['version']} is installed at {found['home']}"
                + (" (its binary matches the pinned sha256)" if check and check["ok"] else ""))
    dest = toolchains.install_root() / toolchains.antigravity_home_dir(decl).name
    _install_package(decl, dest)
    return (f"Antigravity CLI {decl['version']} installed at {dest} (sha512 and sha256 checked, "
            "and its binary's sha256)")


# Waits up to wait seconds until no Claude Code started from Haskap's toolchains runs.
# Inputs: only is the directory about to be replaced (only processes of that version count),
# or None (every Haskap Claude Code process counts).
# Returns: None.
# Errors: InstallError when a counted process still runs at the deadline; with only set this
# also happens when wait is 0 and one runs now.
# Side effects: Prints one waiting line to stdout; sleeps. Returns at once when wait <= 0 and
# only is None.
def _wait_for_claude_code(wait: float, only: Path | None) -> None:
    import time

    # Returns the running Haskap Claude Code processes that count (all, or those of only's version).
    def busy() -> list[dict]:
        procs = toolchains.running_claude_code()
        if only is not None:
            tag = "-" + toolchains.platform_tag()
            procs = [p for p in procs if p["version"] == only.name[len("claude-code-"):-len(tag)]]
        return procs

    if wait <= 0 and only is None:
        return
    deadline = time.monotonic() + max(0.0, wait)
    procs = busy()
    told = False
    while procs and time.monotonic() < deadline:
        if not told:
            print(f"    waiting for {len(procs)} running Claude Code process(es) to finish "
                  f"(up to {int(wait)}s): " + ", ".join(str(p["pid"]) for p in procs), flush=True)
            told = True
        time.sleep(min(2.0, max(0.0, deadline - time.monotonic())))
        procs = busy()
    if procs:
        _refuse("refused: Claude Code is still running (process "
                + ", ".join(f"{p['pid']} on {p['version']}" for p in procs)
                + "); nothing was changed. Run it again when those sessions have finished.")


# Installs an npm registry tarball into dest after checking it.
# Inputs: decl is the toolchain's declaration (url, sha512, sha256 and/or shasum, binary,
# optional binary_sha256 and command).
# Returns: The tarball's sha256 (hex), whether or not one is pinned.
# Errors: InstallError when sha512 is not pinned or differs, when neither sha256 nor shasum
# is pinned, when a pinned sha256 or sha1 differs, or when binary_sha256 is pinned and the
# unpacked binary is missing or differs. Network, tarfile (including data filter refusals),
# KeyError and OSError errors propagate.
# Side effects: Downloads into a temporary directory beside dest, unpacks with the data
# filter, makes the binary executable (0755), adds bin/<command> as a relative symbolic link
# when command is declared, writes the marker toolchains.package_marker names (the pinned
# sha256, or "sha1:<shasum>" for a pin without one; toolchains counts the package as
# installed only when the marker equals it), removes the old dest and renames the new tree
# into place.
def _install_package(decl: dict, dest: Path) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / Path(decl["url"]).name
        digests: list[str] = []

        def attempt(url: str) -> None:
            with urllib.request.urlopen(url, timeout=300) as resp, open(archive, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            sha512, sha256, sha1 = _package_digests(archive)
            if (not decl.get("sha512") or sha512 != decl["sha512"]
                    or not (decl.get("sha256") or decl.get("shasum"))
                    or decl.get("sha256", sha256) != sha256 or decl.get("shasum", sha1) != sha1):
                _refuse(f"refused: {archive.name} does not match the pinned digests "
                                 f"(sha512 {sha512}, sha256 {sha256})")
            digests[:] = [sha256]

        # (Its mirror copy is asked for by its pinned sha256; a package pinned by sha1 alone
        # is fetched from its registry only.)
        came = _original_or_mirror(decl["url"], decl.get("sha256", ""), attempt)
        sha256 = digests[0]
        unpacked = Path(tmp) / "unpacked"
        if archive.suffix == ".zip":
            unpacked.mkdir()
            _unzip(archive, unpacked)        # uv's Windows archive
        else:
            with tarfile.open(archive) as tar:
                tar.extractall(unpacked, filter="data")
        binary = unpacked / decl["binary"]
        if decl.get("binary_sha256"):
            # The executable itself, as its publisher lists it (Claude Code:
            # the signed release manifest's checksum for this platform).
            got = toolchains.file_sha256(binary) if binary.is_file() else ""
            if got != decl["binary_sha256"]:
                _refuse(f"refused: {decl['binary']} in {archive.name} has sha256 {got or 'none'}, "
                        f"not the pinned {decl['binary_sha256']}")
        binary.chmod(0o755)
        if decl.get("command"):
            # The program's own entry under its name, for PATH (as npm's
            # bin/npm is in Node's folder); nothing in the package changed.
            (unpacked / "bin").mkdir(exist_ok=True)
            (unpacked / "bin" / decl["command"]).symlink_to(
                os.path.relpath(binary, unpacked / "bin"))
        # Every pinned digest matched above, so this marker is the pin itself.
        (unpacked / toolchains.MARKER).write_text(toolchains.package_marker(decl) + "\n", encoding="utf-8")
        _note_fetched(unpacked, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        unpacked.rename(dest)
        _inherit(dest)
    return sha256


def _package_digests(archive: Path) -> tuple[str, str, str]:
    """Check all package pins in one bounded-memory pass, before extraction."""
    sha512, sha256, sha1 = hashlib.sha512(), hashlib.sha256(), hashlib.sha1()
    with archive.open("rb") as source:
        while block := source.read(1024 * 1024):
            sha512.update(block)
            sha256.update(block)
            sha1.update(block)
    return (base64.b64encode(sha512.digest()).decode(), sha256.hexdigest(), sha1.hexdigest())


REGISTRY = "https://registry.npmjs.org/"


# Returns: The PATH and home an npm run with the Node in ``node_bin`` is given, its home being
#   ``scratch``: Node's folder and the system's (/usr/bin and /bin; on Windows System32, with
#   SystemRoot, which Windows programs need, and USERPROFILE and APPDATA, where npm looks for
#   its home there).
def _npm_home(node_bin: Path, scratch: Path) -> dict[str, str]:
    if sys.platform == "win32":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        return {"PATH": os.pathsep.join([str(node_bin), os.path.join(root, "System32"), root]),
                "SystemRoot": root, "HOME": str(scratch), "USERPROFILE": str(scratch),
                "APPDATA": str(scratch / "AppData"), "LOCALAPPDATA": str(scratch / "AppData")}
    return {"PATH": f"{node_bin}:/usr/bin:/bin", "HOME": str(scratch)}


# Runs ``npm ci --ignore-scripts --omit=optional`` in ``work`` (which holds package.json
# and package-lock.json) against REGISTRY with the Node in ``node_bin``: HOME and the npm
# cache in ``scratch``, empty user and global npmrc files, PATH limited to Node's bin and
# the system folders, credentials and *_API_KEY removed (run_env.subprocess_env), and only
# LANG and the TLS and proxy variables passed through. No install script runs. With
# ``legacy_peer_deps``, --legacy-peer-deps (a project whose own install passes it: viser's
# web client, whose lock holds peers its packages' ranges do not name). An hour at most: a
# lock of a few thousand packages (Slidev's) on a slow connection takes longer than 15 minutes.
# With ``lock_only`` nothing is installed: package-lock.json is written for its package.json.
# Returns: The CompletedProcess (not checked). Network access.
def npm_ci(work: Path, node_bin: Path, scratch: Path, *, timeout: float = 3600,
           optional: bool = False, legacy_peer_deps: bool = False, lock_only: bool = False
           ) -> subprocess.CompletedProcess:
    empty, empty_global = scratch / "npmrc", scratch / "npmrc-global"
    empty.write_text("", encoding="utf-8")
    empty_global.write_text("", encoding="utf-8")
    env = {**_npm_home(node_bin, scratch),
           "npm_config_cache": str(scratch / "cache"), "npm_config_userconfig": str(empty),
           "npm_config_globalconfig": str(empty_global), "npm_config_update_notifier": "false",
           "LANG": os.environ.get("LANG", "C.UTF-8")}
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "https_proxy", "NO_PROXY",
                 "no_proxy"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    # Optional packages are left out unless asked for (``optional``: a lock whose native
    # builds are this platform's optional packages, as some bundlers' are); npm takes
    # only those for this platform, each checked against the lock like any other.
    verb = ["install", "--package-lock-only"] if lock_only else ["ci"]
    return subprocess.run([*toolchains.npm_argv(node_bin), *verb, "--ignore-scripts",
                           *([] if optional else ["--omit=optional"]),
                           *(["--legacy-peer-deps"] if legacy_peer_deps else []),
                           "--no-audit", "--no-fund", f"--registry={REGISTRY}"],
                          cwd=work, env=subprocess_env(env, harness_tools=False),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)


# Runs one of a project's own `npm run <script>` build steps in ``work`` on the pinned Node,
# offline (no registry reachable, update checks and tool telemetry off), after npm ci has
# installed its devDependencies there. Unlike npm ci, the project's script does run — this
# is the project's documented build (e.g. a TypeScript compile to dist/), from a copy of its
# pinned source, so its output can be what the entry runs. The caller checks the result and
# that the build wrote what it expected. ``wrap(argv)`` is the command in a sandbox, for a project
# whose scripts may not run here (a custom entry's).
# Returns: The completed process (its returncode and captured output).
def npm_run(work: Path, node_bin: Path, scratch: Path, script: str, *,
            timeout: float = 1800, wrap=None) -> subprocess.CompletedProcess:
    empty, empty_global = scratch / "npmrc", scratch / "npmrc-global"
    empty.write_text("", encoding="utf-8")
    empty_global.write_text("", encoding="utf-8")
    env = {**_npm_home(node_bin, scratch),
           "npm_config_cache": str(scratch / "cache"), "npm_config_userconfig": str(empty),
           "npm_config_globalconfig": str(empty_global), "npm_config_update_notifier": "false",
           # The build reaches no network: npm stays offline and the project's build tools
           # make no telemetry calls (turbo, update notifiers, husky's git hooks).
           "npm_config_offline": "true", "DO_NOT_TRACK": "1", "TURBO_TELEMETRY_DISABLED": "1",
           "NO_UPDATE_NOTIFIER": "1", "HUSKY": "0", "CI": "1",
           "LANG": os.environ.get("LANG", "C.UTF-8")}
    argv = [*toolchains.npm_argv(node_bin), "run", script, "--offline", "--no-audit", "--no-fund"]
    return subprocess.run(wrap(argv) if wrap is not None else argv,
                          cwd=work, env=subprocess_env(env, harness_tools=False),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)


# Installs the pinned Kimi Code CLI with the pinned Node's npm ci, unless kimi_code() reports it.
# Returns: A line for the person.
# Errors: InstallError when the declared Node is not installed, when the lockfile's sha256 is
# not the pinned one, when its entry for the package does not match the pinned version,
# sha512 integrity and URL, when npm ci fails, or when the installed version or entry script
# is not the declared one. KeyError, OSError, json errors and subprocess.TimeoutExpired
# (900 s) propagate.
# Side effects: Runs npm ci --ignore-scripts --omit=optional against REGISTRY in a temporary
# directory beside the destination, with HOME and the npm cache there, empty user and global
# npmrc files, PATH limited to Node's bin and the system folders, credentials and *_API_KEY
# removed (run_env.subprocess_env), and only LANG and the TLS and proxy variables passed
# through.
# Network access. Then writes the marker (the lockfile's sha256) and renames the tree into
# place. The package.json copied beside the lockfile is not checked against a pin here.
def install_kimi_code() -> str:
    from harness.paths import harness_root

    decl = toolchains.declared().get("kimi_code") or {}
    if toolchains.kimi_code():
        return f"Kimi Code CLI {decl['version']} is installed at {toolchains.kimi_code_home_dir(decl)}"
    node_found = toolchains.node()
    if node_found is None:
        _refuse("refused: the Kimi Code CLI runs on the declared Node, which is not installed")
    lock_path = harness_root() / decl["lockfile"]
    lock_bytes = lock_path.read_bytes()
    got = hashlib.sha256(lock_bytes).hexdigest()
    if got != decl["lockfile_sha256"]:
        _refuse(f"refused: {decl['lockfile']} has sha256 {got}, not the pinned "
                         f"{decl['lockfile_sha256']}")
    lock = json.loads(lock_bytes)
    entry = (lock.get("packages") or {}).get(f"node_modules/{decl['package']}") or {}
    if entry.get("version") != decl["version"] or entry.get("integrity") != "sha512-" + decl["sha512"] \
            or entry.get("resolved") != decl["url"]:
        _refuse(f"refused: the lockfile does not pin {decl['package']} {decl['version']} "
                         "at the declared address and sha512")
    dest = toolchains.install_root() / toolchains.kimi_code_home_dir(decl).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work = Path(tmp) / "unpacked"
        work.mkdir()
        shutil.copyfile(lock_path.with_name("package.json"), work / "package.json")
        (work / "package-lock.json").write_bytes(lock_bytes)
        proc = npm_ci(work, Path(node_found["bin"]), Path(tmp))
        if proc.returncode != 0:
            _refuse("refused: npm ci did not install the pinned Kimi Code CLI: "
                             + (proc.stderr.strip().splitlines() or ["no detail"])[-1])
        installed = json.loads((work / "node_modules" / decl["package"] / "package.json").read_text(encoding="utf-8"))
        if installed.get("version") != decl["version"] or not (work / decl["entry"]).is_file():
            _refuse("refused: npm ci installed another version of the Kimi Code CLI")
        (work / toolchains.MARKER).write_text(decl["lockfile_sha256"] + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        work.rename(dest)
        _inherit(dest)
    return (f"Kimi Code CLI {decl['version']} installed at {dest} (every package checked "
            "against the lockfile's sha512)")


# ------------------------------------------------------------------ Google Chrome

# Returns why setup installs no Chrome on this computer ("" where it can): on macOS and Windows,
# the reason config/toolchains.yaml's browser block for this machine gives when it declares none
# (on Windows also when it pins no versioned installer by its sha256, or no signer to check
# Chrome against).
def chrome_unavailable() -> str:
    darwin = toolchains.is_darwin()
    if not darwin and sys.platform != "win32":
        return ""
    decl = toolchains.declared().get("browser") or {}
    if darwin:
        return toolchains.unavailable(decl) or ("" if decl.get("url") else
                                                "no verifiable Chrome is pinned for macOS")
    return toolchains.unavailable(decl) or (
        "" if all(decl.get(k) for k in ("version", "url", "sha256", "signer", "binary")) else
        "no verifiable Chrome is pinned for Windows")


# Returns the Chrome app folder installed under the toolchains on a Mac (verified at install,
# marker equal to the declaration's digest), or None. Not re-verified here: what runs Chrome
# uses resolve_chrome_app, which checks the signature again.
def chrome_app() -> Path | None:
    if not toolchains.is_darwin():
        return None
    decl = toolchains.declared().get("browser") or {}
    home = toolchains.install_root() / f"chrome-{toolchains.platform_tag()}"
    try:
        marker = (home / toolchains.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    app = home / str(decl.get("app") or "Google Chrome.app")
    if marker != _chrome_marker(decl) or not (app / str(decl.get("binary") or "")).is_file():
        return None
    return app


# The system-wide Chrome a Mac may also use, only when it passes the same checks as the
# toolchains' copy (the Mac counterpart of Linux accepting a system google-chrome).
SYSTEM_CHROME_APP = Path("/Applications/Google Chrome.app")
# Signature results of _verified_bundle, by bundle path: the identity of the files that change
# with any update or re-signing (_bundle_key) plus the team and bundle id checked. Per process.
_VERIFIED: dict[str, tuple] = {}


# Returns what identifies an app bundle's current contents cheaply: (inode, size, mtime_ns,
# ctime_ns) of its executable, Info.plist and CodeResources seal, or None when any is missing.
def _bundle_key(app: Path, binary: str) -> tuple | None:
    out = []
    for rel in (binary, "Contents/Info.plist", "Contents/_CodeSignature/CodeResources"):
        try:
            st = os.stat(app / rel, follow_symlinks=False)
        except OSError:
            return None
        out.append((st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    return tuple(out)


# Returns the real path of candidate when it is a Chrome bundle that passes
# _check_mac_signature now (codesign --verify --strict --deep, the pinned team and bundle id,
# spctl reporting a notarized Developer ID) and whose executable is a regular file inside it
# (no link); else None. A pass is reused while _bundle_key and the pins are unchanged; a
# failure is never cached.
def _verified_bundle(candidate: Path, decl: dict) -> Path | None:
    team, bundle, binary = decl.get("team_id"), decl.get("bundle_id"), decl.get("binary")
    if not (team and bundle and binary):
        return None
    app = Path(os.path.realpath(candidate))
    if app.suffix != ".app" or not app.is_dir():
        return None
    exe = app / binary
    if (Path(os.path.realpath(exe)) != exe or not exe.is_file()
            or not os.access(exe, os.X_OK)):
        return None
    key = _bundle_key(app, binary)
    if key is None:
        return None
    if _VERIFIED.get(str(app)) == (key, team, bundle):
        return app
    _VERIFIED.pop(str(app), None)
    try:
        _check_mac_signature(app, team, bundle_id=bundle, is_app=True)
    except (InstallError, OSError, subprocess.SubprocessError):
        return None
    if _bundle_key(app, binary) != key:      # changed while it was being checked
        return None
    _VERIFIED[str(app)] = (key, team, bundle)
    return app


# Returns the Google Chrome app bundle a Mac may run (its real path), or None: the toolchains'
# copy (chrome_app: installed and marked from the pinned declaration), then SYSTEM_CHROME_APP,
# each only when _verified_bundle accepts it against the declaration's team, bundle id and
# executable. On Windows the folder of the first Google Chrome of windows_chrome_folders (this
# user's, every user's, then the pinned one in the toolchains) that _verified_windows_folder
# accepts against the declaration's signer. None elsewhere and when no verifiable Chrome is declared
# for this Mac or PC.
def resolve_chrome_app() -> Path | None:
    darwin = toolchains.is_darwin()
    if not (darwin or sys.platform == "win32") or chrome_unavailable():
        return None
    decl = toolchains.declared().get("browser") or {}
    if not darwin:
        for folder in windows_chrome_folders():
            if (found := _verified_windows_folder(folder, decl)) is not None:
                return found
        return None
    for candidate in (chrome_app(), SYSTEM_CHROME_APP):
        if candidate is not None and (app := _verified_bundle(candidate, decl)) is not None:
            return app
    return None


# Returns the executable inside resolve_chrome_app(), or None. On Windows that folder holds the
# program itself (the declaration's binary names it inside the pinned installation's home), so
# it is the binary's own name there.
def resolve_chrome_executable() -> Path | None:
    app = resolve_chrome_app()
    binary = (toolchains.declared().get("browser") or {}).get("binary")
    if not (app and binary):
        return None
    return app / binary if toolchains.is_darwin() else app / Path(binary).name


# Returns whether a usable verified Chrome is installed: on a Mac or Windows, one
# resolve_chrome_app accepts (checked now, not only at install); elsewhere google-chrome or
# google-chrome-stable is on PATH or /opt/google/chrome/chrome exists.
def chrome_installed() -> bool:
    if toolchains.is_darwin() or sys.platform == "win32":
        return resolve_chrome_executable() is not None
    return bool(shutil.which("google-chrome") or shutil.which("google-chrome-stable")
                or Path("/opt/google/chrome/chrome").exists())


# Where Google's installer puts Chrome on Windows, as the environment names them, in the order
# they are tried: for this Windows user, then for every user (Program Files, then its 32-bit one).
WINDOWS_CHROME_FOLDERS = ("LOCALAPPDATA", "ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")
# The programs and libraries of a Chrome folder whose signatures are checked (every one there).
_WINDOWS_CODE = (".exe", ".dll")
# Of those, Chrome's own (its program's version folder's), which only the pinned signer may sign.
_WINDOWS_OWN = ("chrome.dll", "chrome_elf.dll")


# Returns: The folders Google Chrome may be installed in on Windows, in the order they are tried:
#   the person's own (WINDOWS_CHROME_FOLDERS, each <it>\Google\Chrome\Application, each once),
#   then the pinned one in the toolchains (pinned_windows_chrome), when it is there.
def windows_chrome_folders() -> list[Path]:
    out: list[Path] = []
    for var in WINDOWS_CHROME_FOLDERS:
        base = os.environ.get(var)
        folder = Path(base) / "Google" / "Chrome" / "Application" if base else None
        if folder is not None and all(os.path.normcase(folder) != os.path.normcase(f) for f in out):
            out.append(folder)
    pinned = pinned_windows_chrome(toolchains.declared().get("browser") or {})
    return [*out, pinned] if pinned is not None else out


# Returns: The folder Google Chrome for Windows is installed in from declaration ``decl``
#   (chrome-<version>-<platform> under the toolchains).
def windows_chrome_home(decl: dict) -> Path:
    return toolchains.install_root() / f"chrome-{decl.get('version', '')}-{toolchains.platform_tag()}"


# Returns: The folder holding the pinned Google Chrome's program (the declaration's ``binary``,
#   Chrome-bin\chrome.exe) when it is installed as pinned (its marker the pinned installer's
#   sha256), else None. Not checked here: resolve_chrome_app checks its signatures as every
#   Chrome's.
def pinned_windows_chrome(decl: dict) -> Path | None:
    if not (decl.get("version") and decl.get("sha256") and decl.get("binary")):
        return None
    home = windows_chrome_home(decl)
    try:
        marker = (home / toolchains.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    exe = home / str(decl["binary"])
    return exe.parent if marker == decl["sha256"] and exe.is_file() else None


# Returns: Every program and library (_WINDOWS_CODE) in ``folder`` and the folders below it,
#   sorted; None when any folder or file there is a link or a junction (what is checked must be
#   what is there) or it cannot be read.
def _windows_code(folder: Path) -> list[Path] | None:
    out: list[Path] = []
    todo = [folder]
    try:
        while todo:
            with os.scandir(todo.pop()) as entries:
                for e in entries:
                    if e.is_symlink() or e.is_junction():
                        return None
                    if e.is_dir(follow_symlinks=False):
                        todo.append(Path(e.path))
                    elif e.name.lower().endswith(_WINDOWS_CODE):
                        out.append(Path(e.path))
    except OSError:
        return None
    return sorted(out)


# Returns: What identifies the code ``files`` hold now, cheaply: each one's (name, index, size,
#   modification time); None when one is gone.
def _code_key(files: list[Path]) -> tuple | None:
    out = []
    for f in files:
        try:
            st = os.stat(f, follow_symlinks=False)
        except OSError:
            return None
        out.append((str(f), st.st_ino, st.st_size, st.st_mtime_ns))
    return tuple(out)


# Returns: ``folder`` (absolute) when it is a Google Chrome Application folder this PC may run:
#   no link or junction in it or at it; its program (the declaration's ``binary``'s name) there, with
#   the version folder its version resource names holding chrome.dll; and Windows accepting the
#   Authenticode signature of every program and library in it (windows_signature.signer), signed
#   by the pinned ``signer``, or, for one that is not Chrome's own (chrome.exe, chrome.dll,
#   chrome_elf.dll), by one of ``also_signed_by``. Else None. A pass is reused while the files
#   (_code_key) and the pins are unchanged; a failure is never cached.
def _verified_windows_folder(folder: Path, decl: dict) -> Path | None:
    from harness.platform.windows import windows_signature

    signer, binary = str(decl.get("signer") or ""), str(decl.get("binary") or "")
    also = tuple(str(a) for a in decl.get("also_signed_by") or ())
    if not (signer and binary):
        return None
    folder = Path(os.path.abspath(folder))
    try:
        if not folder.is_dir() or os.path.normcase(os.path.realpath(folder)) != \
                os.path.normcase(str(folder)):
            return None
    except OSError:
        return None
    exe = folder / Path(binary).name
    version = windows_signature.file_version(exe) if exe.is_file() else ""
    if not version or not (folder / version / "chrome.dll").is_file():
        return None
    files = _windows_code(folder)
    key = _code_key(files) if files else None
    if key is None or exe not in files:
        return None
    pins = (signer, also)
    if _VERIFIED.get(str(folder)) == (key, pins):
        return folder
    _VERIFIED.pop(str(folder), None)
    own = {os.path.normcase(exe), *(os.path.normcase(folder / version / n) for n in _WINDOWS_OWN)}
    for f in files:
        try:
            who = windows_signature.signer(f)
        except (windows_signature.SignatureError, OSError):
            return None
        names = {who.common_name, who.organization}
        if names == {signer}:
            continue
        if os.path.normcase(f) in own or not any(names == {a} for a in also):
            return None
    if _code_key(files) != key:      # changed while it was being checked
        return None
    _VERIFIED[str(folder)] = (key, pins)
    return folder


def _chrome_marker(decl: dict) -> str:
    keep = {k: decl.get(k) for k in ("url", "team_id", "bundle_id", "app", "binary")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True).encode()).hexdigest()


# Runs a macOS tool, returning (exit status, stdout + stderr). The environment is
# subprocess_env()'s (PATH and the rest of the person's, every credential removed), as
# for every other spawn here: one of these runs the Chrome just downloaded (--version),
# which is handed no key of the person's either.
def _mac_tool(argv: list[str], timeout: int = 600) -> tuple[int, str]:
    done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, check=False, env=subprocess_env())
    return done.returncode, (done.stdout or "") + (done.stderr or "")


# Checks that a disk image or app is signed by the pinned Developer ID team and accepted by
# Gatekeeper as notarized: `codesign --verify --strict` (apps: --deep), the signature's
# TeamIdentifier (and, for an app, its Identifier) equal to the pinned ones, and
# `spctl --assess` accepting it with "Notarized Developer ID".
# Errors: InstallError naming what failed.
def _check_mac_signature(path: Path, team: str, *, bundle_id: str = "", is_app: bool) -> None:
    deep = ["--deep"] if is_app else []
    code, out = _mac_tool(["/usr/bin/codesign", "--verify", "--strict", *deep, str(path)])
    if code != 0:
        _refuse(f"refused: {path.name} fails codesign verification: {out.strip()[:300]}")
    code, out = _mac_tool(["/usr/bin/codesign", "-dvv", str(path)])
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if fields.get("TeamIdentifier") != team:
        _refuse(f"refused: {path.name} is signed by team {fields.get('TeamIdentifier')!r}, not "
                f"the pinned {team}")
    if bundle_id and fields.get("Identifier") != bundle_id:
        _refuse(f"refused: {path.name} has identifier {fields.get('Identifier')!r}, not the "
                f"pinned {bundle_id}")
    argv = (["/usr/sbin/spctl", "--assess", "--type", "execute", "-vv", str(path)] if is_app else
            ["/usr/sbin/spctl", "--assess", "--type", "open", "--context",
             "context:primary-signature", "-vv", str(path)])
    code, out = _mac_tool(argv)
    if code != 0 or "Notarized Developer ID" not in out or f"({team})" not in out:
        _refuse(f"refused: Gatekeeper does not accept {path.name} as notarized by {team}: "
                f"{out.strip()[:300]}")


# Installs Google Chrome on a Mac into the toolchains folder (no sudo): downloads the pinned
# universal disk image, checks its Developer ID signature and notarization, mounts it read-only,
# copies the app out without extended attributes, detaches, and checks the copy the same way
# before marking it installed. The version is not pinned (Google serves only the current one).
# Errors: InstallError when any check fails (nothing is installed), network and OSError propagate.
def _install_chrome_mac() -> str:
    decl = toolchains.declared().get("browser") or {}
    _require_pin("Google Chrome", decl)
    app = chrome_app()
    if app:
        return f"Google Chrome is installed at {app}"
    dest = toolchains.install_root() / f"chrome-{toolchains.platform_tag()}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".chrome-") as tmp:
        image = Path(tmp) / "chrome.dmg"
        with urllib.request.urlopen(decl["url"], timeout=120) as resp, open(image, "wb") as fh:
            size = 0
            while chunk := resp.read(1 << 20):
                size += len(chunk)
                if size > 600_000_000:
                    _refuse("refused: the Chrome disk image is larger than expected")
                fh.write(chunk)
        _check_mac_signature(image, decl["team_id"], is_app=False)
        mount = Path(tmp) / "mnt"
        mount.mkdir()
        staged = Path(tmp) / "home"
        staged.mkdir()
        code, out = _mac_tool(["/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noverify",
                               "-noautoopen", "-mountpoint", str(mount), str(image)])
        if code != 0:
            _refuse(f"refused: could not open the Chrome disk image: {out.strip()[:300]}")
        try:
            source = mount / decl["app"]
            if not source.is_dir():
                _refuse("refused: the Chrome disk image does not contain " + decl["app"])
            code, out = _mac_tool(["/usr/bin/ditto", "--norsrc", "--noextattr", "--noqtn",
                                   str(source), str(staged / decl["app"])])
            if code != 0:
                _refuse(f"refused: could not copy Chrome out of its disk image: {out.strip()[:300]}")
        finally:
            _mac_tool(["/usr/bin/hdiutil", "detach", str(mount), "-force"])
        copied = staged / decl["app"]
        _check_mac_signature(copied, decl["team_id"], bundle_id=decl["bundle_id"], is_app=True)
        executable = copied / decl["binary"]
        code, version = _mac_tool([str(executable), "--version"], timeout=60)
        if code != 0:
            _refuse(f"refused: the copied Chrome does not run: {version.strip()[:300]}")
        (staged / toolchains.MARKER).write_text(_chrome_marker(decl) + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        staged.rename(dest)
        _inherit(dest)
    return (f"{version.strip()} installed at {dest} (Google's Developer ID signature, team "
            f"{decl['team_id']}, and notarization checked)")


# Returns: (file offset, size) of the resource named ``name`` (any type and language) in the PE
#   file whose first bytes are ``head``, or None when it is not there (or not inside ``head``'s
#   resource folder's first part). Reads only Windows' own layout: the section table, then the
#   .rsrc section's directory tree.
def _pe_resource(head: bytes, name: str) -> tuple[int, int] | None:
    import struct

    try:
        pe = struct.unpack_from("<I", head, 0x3C)[0]
        if head[pe:pe + 4] != b"PE\0\0":
            return None
        count, opt = struct.unpack_from("<H", head, pe + 6)[0], struct.unpack_from("<H", head, pe + 20)[0]
        rsrc = None
        for i in range(count):
            sec, _vsize, va, _rsize, raw = struct.unpack_from("<8sIIII", head, pe + 24 + opt + 40 * i)
            if sec.rstrip(b"\0") == b".rsrc":
                rsrc = (va, raw)
        if rsrc is None:
            return None
        va, raw = rsrc

        # Returns: The name a resource folder entry's label at ``off`` gives.
        def label(off: int) -> str:
            n = struct.unpack_from("<H", head, raw + off)[0]
            return head[raw + off + 2:raw + off + 2 + 2 * n].decode("utf-16-le")

        # Returns: (offset, size) of the first resource named ``name`` below the folder at
        #   ``off`` (``depth`` 0 types, 1 names, 2 languages), or None.
        def walk(off: int, depth: int, named: bool):
            _c, _t, _ma, _mi, nn, ni = struct.unpack_from("<IIHHHH", head, raw + off)
            for i in range(nn + ni):
                ident, data = struct.unpack_from("<II", head, raw + off + 16 + 8 * i)
                this = named or (depth == 1 and bool(ident & 0x80000000)
                                 and label(ident & 0x7FFFFFFF).upper() == name.upper())
                if data & 0x80000000:
                    if depth < 2:
                        got = walk(data & 0x7FFFFFFF, depth + 1, this)
                        if got:
                            return got
                elif this:
                    rva, size = struct.unpack_from("<II", head, raw + data)
                    return raw + rva - va, size
            return None

        return walk(0, 0, False)
    except (struct.error, UnicodeDecodeError):
        return None


# Installs Google Chrome on Windows into the toolchains folder (no administrator) unless a Chrome
# that passes its signature check is there already (resolve_chrome_app: the person's own, or the
# pinned one installed before): Google's offline installer of the pinned version (its URL, size
# and the sha256 Google's update server gives for it) is downloaded and checked whole, but only
# its Chrome archive (the BN resource CHROME.7Z) is kept as it comes; the installer is never run,
# so no Google updater is installed and Chrome never updates itself (a newer one comes as a new
# pin). The archive is unpacked by the pinned 7-Zip in Windows' sandbox, and every program and
# library it holds must pass the signature check every Chrome passes (_verified_windows_folder:
# Google LLC's, or a pinned other publisher's for a library not Chrome's own) before it is
# marked installed.
# Returns: A line for the person.
# Errors: InstallError when nothing is pinned for this PC, its download is not the pinned one,
#   has no Chrome archive, or what it holds fails the signature check (nothing is installed);
#   network and OSError propagate.
def _install_chrome_windows() -> str:
    decl = toolchains.declared().get("browser") or {}
    _require_pin("Google Chrome", decl)
    why = chrome_unavailable()
    if why:
        _refuse(f"refused: Google Chrome cannot be installed on this PC: {why}")
    have = resolve_chrome_app()
    if have is not None:
        return f"Google Chrome is installed at {have}"
    seven = install_seven_zip()
    dest = windows_chrome_home(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    pinned = int(decl.get("size") or 0)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".chrome-") as tmp:
        given, out, kept = Path(tmp) / "given", Path(tmp) / "out", Path(tmp) / "kept"
        for folder in (given, out, kept):
            folder.mkdir()
        archive = given / "chrome.7z"

        # Downloads the installer from ``url``, keeping only its Chrome archive, and checks the
        # whole download against the pinned sha256 and size.
        def attempt(url: str) -> None:
            digest, size, head, where = hashlib.sha256(), 0, b"", None
            with urllib.request.urlopen(url, timeout=900) as resp, open(archive, "wb") as fh:
                while chunk := resp.read(1 << 20):
                    start = size
                    size += len(chunk)
                    digest.update(chunk)
                    if size > pinned > 0:
                        _refuse("refused: Google Chrome's installer is larger than pinned")
                    if where is None:
                        # Its resource folder is at its start: found once enough of it is here.
                        head += chunk
                        if len(head) >= (4 << 20) or size >= pinned:
                            where = _pe_resource(head, "CHROME.7Z")
                            if where is None:
                                _refuse("refused: Google Chrome's installer holds no Chrome "
                                        "archive (CHROME.7Z)")
                            chunk, start, head = head, 0, b""
                        else:
                            continue
                    off, length = where
                    lo, hi = max(off, start), min(off + length, start + len(chunk))
                    if lo < hi:
                        fh.write(chunk[lo - start:hi - start])
            if digest.hexdigest() != decl["sha256"] or (pinned and size != pinned):
                _refuse(f"refused: Google Chrome's installer has sha256 {digest.hexdigest()} "
                        f"({size} bytes), not the pinned {decl['sha256']}")

        came = _original_or_mirror(decl["url"], decl["sha256"], attempt)
        # Unpacked in Windows' sandbox (reading only the archive's folder, writing only its own),
        # then each plain file copied out and the sandbox's own deleted as it goes: a file the
        # sandbox wrote carries the low integrity label, and a program so labelled runs at low
        # integrity; a copy is labelled as its new folder is.
        run_confined([seven, "x", "-y", "-bd", "-snl-", f"-o{out}", str(archive)], [out], [given],
                     "unpacking Google Chrome's archive", timeout=1800)
        archive.unlink()
        for root, _dirs, files in os.walk(out):
            for f in files:
                src = Path(root) / f
                if src.is_symlink():
                    _refuse(f"refused: Google Chrome's archive holds a link, {f!r}")
                to = kept / src.relative_to(out)
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, to)
                src.unlink()
        exe = kept / str(decl["binary"])
        if not exe.is_file():
            _refuse(f"refused: Google Chrome's archive does not hold {decl['binary']}")
        if _verified_windows_folder(exe.parent, decl) is None:
            _refuse(f"refused: what Google Chrome's installer holds is not all validly signed by "
                    f"{decl['signer']}; nothing was installed")
        _VERIFIED.pop(str(exe.parent), None)
        (kept / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(kept, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        kept.rename(dest)
        _inherit(dest)
    return (f"Google Chrome {decl['version']} installed at {dest} (Google's sha256 of its "
            f"installer and {decl['signer']}'s signature on every program and library checked)")


# Downloads url's body, reading at most limit + 1 bytes.
# Returns: The body.
# Retry only interrupted transfers, from byte zero, at most three times. Partial
# bytes never reach digest verification or extraction. HTTP/TLS refusals and
# size violations are not retried; the enclosing setup deadline is unchanged.
# Errors: InstallError when the body is larger than limit; final network error propagates.
def _fetch(url: str, *, limit: int) -> bytes:
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=120) as resp:
                data = resp.read(limit + 1)
            if len(data) > limit:
                _refuse(f"refused: {url} is larger than expected")
            return data
        except (http.client.IncompleteRead, ConnectionError, TimeoutError):
            if attempt == 2:
                raise


# Converts an ASCII-armored OpenPGP public key block to the binary packets gpgv reads.
# Returns: The decoded bytes. Armor headers and the checksum line are skipped; the armor
# checksum is not verified (the fingerprint and gpgv checks are what count).
# Errors: InstallError when there is no BEGIN/END PUBLIC KEY BLOCK line; binascii.Error for
# invalid base64.
def _dearmor(armored: str) -> bytes:
    lines = armored.strip().splitlines()
    try:
        start = lines.index("-----BEGIN PGP PUBLIC KEY BLOCK-----")
        end = lines.index("-----END PGP PUBLIC KEY BLOCK-----")
    except ValueError:
        _refuse("refused: Google's signing key is not an OpenPGP public key")
    body = lines[start + 1:end]
    while body and body[0].strip():         # armor headers, up to a blank line
        if ":" not in body[0]:
            break
        body = body[1:]
    data = "".join(x.strip() for x in body if x.strip() and not x.startswith("="))
    return base64.b64decode(data)


# Computes the v4 fingerprint of the first OpenPGP packet (a key file's primary public key).
# Returns: The SHA-1 fingerprint in upper-case hex. The packet tag and key version are not
# checked; a malformed packet gives a fingerprint that does not match the pin.
# Errors: InstallError for an old-format packet of indeterminate length; IndexError for empty
# input.
def _primary_fingerprint(packets: bytes) -> str:
    tag = packets[0]
    if tag & 0x40:                          # new-format length
        first = packets[1]
        if first < 192:
            size, at = first, 2
        elif first < 224:
            size, at = ((first - 192) << 8) + packets[2] + 192, 3
        else:
            size, at = int.from_bytes(packets[2:6], "big"), 6
    else:                                   # old format: length type in the low bits
        kind = tag & 0x03
        n = {0: 1, 1: 2, 2: 4}.get(kind)
        if n is None:
            _refuse("refused: Google's signing key could not be read")
        size, at = int.from_bytes(packets[1:1 + n], "big"), 1 + n
    body = packets[at:at + size]
    return hashlib.sha1(b"\x99" + len(body).to_bytes(2, "big") + body).hexdigest().upper()


# Finds package name in a Debian Packages list.
# Returns: The fields of the last stanza whose Package is name, or {} when there is none.
# Continuation lines are ignored.
def _stanza(packages: str, name: str) -> dict:
    best: dict = {}
    for block in packages.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines()
                      if ": " in line and not line.startswith(" "))
        if fields.get("Package") == name:
            best = fields
    return best


# Returns {path: (sha256, size)} from the SHA256 section of a Debian Release file only: the
# section ends at the next field (SHA512:, whose lines would otherwise replace these). {} when
# there is no SHA256 section.
def _sha256_section(index: str) -> dict[str, tuple[str, int]]:
    _head, found, rest = ("\n" + index).partition("\nSHA256:")
    listed: dict[str, tuple[str, int]] = {}
    for line in rest.splitlines()[1:] if found else []:
        if line and not line[0].isspace():
            break
        parts = line.split()
        if len(parts) == 3 and parts[1].isdigit():
            listed[parts[2]] = (parts[0], int(parts[1]))
    return listed


# Debian's architecture name for each machine Google publishes Chrome for.
_DEB_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}


# Downloads and verifies Google Chrome's package from the declared repository.
# Inputs: dest_dir receives the keyring, InRelease, the verified Release and the .deb.
# Returns: (path of the .deb, its Version field). The package is the last
# google-chrome-stable stanza in the signed list; the version is not pinned.
# Errors: InstallError when the repository or key is not pinned, gpgv is missing, the key's
# primary fingerprint is not the pinned one, gpgv fails or reports no VALIDSIG whose primary
# key is the pinned fingerprint, the signed index lists no main/binary-<arch>/Packages.gz
# (amd64 or arm64, _DEB_ARCH) or
# its sha256 differs, the list has no google-chrome-stable, or the .deb's sha256 (or declared
# size) differs. Size caps: key 200 KB, InRelease 1 MB, package list 10 MB; the .deb itself is
# not capped. Network errors propagate.
# Side effects: Network downloads; writes files into dest_dir; runs gpgv.
# The index is parsed from gpgv's verified output, not from the downloaded InRelease.
def download_chrome(dest_dir: Path) -> tuple[Path, str]:
    decl = toolchains.declared().get("browser") or {}
    repo, want = decl.get("repository", ""), decl.get("signing_key_fingerprint", "").upper()
    if not (repo and want and decl.get("signing_key")):
        _refuse("config/toolchains.yaml pins no repository or signing key for Google Chrome")
    gpgv = shutil.which("gpgv")
    if gpgv is None:
        _refuse("gpgv is not installed, so Google's repository cannot be checked (install gpgv)")
    key = _dearmor(_fetch(decl["signing_key"], limit=200_000).decode("ascii", "replace"))
    have = _primary_fingerprint(key)
    if have != want.replace(" ", ""):
        _refuse(f"refused: Google's signing key has fingerprint {have}, not the pinned {want}")
    keyring = dest_dir / "google.gpg"
    keyring.write_bytes(key)
    inrelease = dest_dir / "InRelease"
    inrelease.write_bytes(_fetch(f"{repo}/dists/stable/InRelease", limit=1_000_000))
    release = dest_dir / "Release"
    check = subprocess.run([gpgv, "--status-fd", "1", "--keyring", str(keyring), "--output",
                            str(release), str(inrelease)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, check=False, env=subprocess_env())
    # VALIDSIG <signing subkey> ... <primary key>: the primary is the pinned one.
    signers = [line.split()[-1] for line in check.stdout.splitlines()
               if line.startswith("[GNUPG:] VALIDSIG ")]
    if check.returncode != 0 or want.replace(" ", "") not in signers:
        _refuse("refused: Google's repository index is not signed by the pinned key")
    listed = _sha256_section(release.read_text(encoding="utf-8"))
    arch = _DEB_ARCH.get(toolchains.machine(), "amd64")
    path = f"main/binary-{arch}/Packages.gz"
    if path not in listed:
        _refuse(f"refused: Google's repository index lists no {arch} package list")
    raw = _fetch(f"{repo}/dists/stable/{path}", limit=10_000_000)
    if hashlib.sha256(raw).hexdigest() != listed[path][0]:
        _refuse("refused: Google's package list does not match its signed index")
    found = _stanza(gzip.decompress(raw).decode("utf-8", "replace"), "google-chrome-stable")
    if not (found.get("Filename") and found.get("SHA256")):
        _refuse("refused: Google's package list has no google-chrome-stable")
    deb = dest_dir / Path(found["Filename"]).name
    size = int(found.get("Size") or 0)
    with urllib.request.urlopen(f"{repo}/{found['Filename']}", timeout=300) as resp, \
            open(deb, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    got = hashlib.sha256(deb.read_bytes()).hexdigest()
    if got != found["SHA256"] or (size and deb.stat().st_size != size):
        _refuse(f"refused: the Chrome package has sha256 {got}, not the {found['SHA256']} "
                "Google's signed index gives")
    return deb, found.get("Version", "")


# Installs Google Chrome unless chrome_installed(): on a Mac into the toolchains (_install_chrome_mac),
# on Windows into the toolchains from Google's pinned offline installer, never run
# (_install_chrome_windows), elsewhere with sudo apt-get.
# Returns: A line for the person.
# Errors: InstallError when the machine is not x86_64 or aarch64 Debian or Ubuntu with apt-get, sudo is
# missing, apt fails or Chrome is still not found afterwards; and through download_chrome.
# Side effects: Downloads into a temporary directory (made 0755 so apt's own user can read
# the package), prints a line, and runs sudo apt-get install -y --no-install-recommends with
# this process's stdin, so sudo may ask for a password, after sudo apt-get update. Installs a
# system package.
def install_chrome() -> str:
    if toolchains.is_darwin():
        return _install_chrome_mac()
    if sys.platform == "win32":
        return _install_chrome_windows()
    if chrome_installed():
        return "Google Chrome is installed"
    if toolchains.machine() not in _DEB_ARCH or not (Path("/etc/debian_version").exists()
                                              and shutil.which("apt-get")):
        _refuse("setup installs Google Chrome on Debian and Ubuntu; on this system install it "
                "from google.com/chrome (Chromium does not do)")
    if shutil.which("sudo") is None:
        _refuse("installing Google Chrome needs sudo, which is not installed")
    with tempfile.TemporaryDirectory(prefix="haskap-chrome-") as tmp:
        os.chmod(tmp, 0o755)                # apt reads the package as its own user
        deb, version = download_chrome(Path(tmp))
        os.chmod(deb, 0o644)
        print(f"    Google Chrome {version}: checked; installing with apt (sudo may ask for "
              "your password)", flush=True)
        # Chrome's dependencies come from the system's repositories, whose lists a fresh
        # or slimmed system (a container image) may not have yet.
        subprocess.run(["sudo", "apt-get", "update", "-qq"], stdin=sys.stdin, check=False,
                       env=subprocess_env())
        done = subprocess.run(["sudo", "apt-get", "install", "-y", "--no-install-recommends",
                               str(deb)], stdin=sys.stdin, check=False, env=subprocess_env())
    if done.returncode != 0 or not chrome_installed():
        _refuse("apt did not install Google Chrome (its output is above)")
    return f"Google Chrome {version} installed (checked against Google's pinned signing key)"


# Installs the document readers (harness.documents.install.install_documents).
# Returns: A line for the person.
# Errors: InstallError and the rest through harness.documents.install.install_documents.
def install_documents() -> str:
    from harness.documents.install import install_documents as put

    return put()


# Builds Haskap's own git (harness.runtime.own_git.install).
# Returns: A line for the person.
# Errors: InstallError and the rest through harness.runtime.own_git.install.
def install_git() -> str:
    from harness.runtime import own_git

    return own_git.install()


# Installs voice input's speech engine and model (harness.voice.install), on request only.
# Returns: A line for the person.
# Errors: InstallError and the rest through harness.voice.install.install_voice.
def install_voice() -> str:
    from harness.voice.install import install_voice as put

    return put()


# Installs the map of the person's machines (harness.machines.map_app.install: Homelab Diagram's own
# web build, checked by its size and sha256). Returns: A line for the person.
# Errors: InstallError and OSError (see harness.machines.map_app.install).
def install_machine_map() -> str:
    from harness.machines import map_app

    return map_app.install()


# Installs tool search's runtime and model and builds its index (harness.tool_search.install).
# Returns: A line for the person.
# Errors: InstallError and the rest through harness.tool_search.install.install_tool_search.
def install_tool_search() -> str:
    from harness.tool_search.install import install_tool_search as put

    return put()


# The files of Haskap's own FFmpeg taken from its build archive (the wheel's member): the
# program, its licence and where its corresponding source is.
FFMPEG_FILES = ("ffmpeg", "FFmpeg-GPL-3.0.txt", "SOURCE.txt")


# Installs Haskap's own FFmpeg (config/toolchains.yaml ffmpeg: its wheel for this machine)
# unless toolchains.ffmpeg() reports it: the wheel downloaded to a temporary folder beside
# the destination, its size and sha256 checked, then its build archive (``member``, a
# tar.xz) read from it and only FFMPEG_FILES taken out of that (regular files, no link, no
# other member), the program checked against its pinned ffmpeg_sha256, the marker written
# and the folder renamed into place.
# Returns: A line for the person.
# Errors: InstallError when the build is not pinned for this machine, the download is not
#   the pinned one, it holds no build archive or no ffmpeg program, or that program is not
#   the pinned one.
def install_ffmpeg() -> str:
    found = toolchains.ffmpeg()
    decl = toolchains.ffmpeg_decl()
    if found is not None:
        return f"FFmpeg {decl['version']} is installed at {found}"
    if toolchains.is_darwin():
        _refuse("refused: Haskap's own FFmpeg is pinned for Linux only")
    _require_pin("ffmpeg", decl)
    dest = toolchains.ffmpeg_home_dir()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        wheel = Path(tmp) / "ffmpeg.whl"

        def attempt(url: str) -> None:
            size = 0
            h = hashlib.sha256()
            with urllib.request.urlopen(url, timeout=300) as resp, open(wheel, "wb") as fh:
                for chunk in iter(lambda: resp.read(1 << 20), b""):
                    size += len(chunk)
                    if size > int(decl.get("size") or 0):
                        _refuse(f"refused: {url} is larger than its pinned size")
                    h.update(chunk)
                    fh.write(chunk)
            if size != int(decl.get("size") or 0) or h.hexdigest() != decl["sha256"]:
                _refuse(f"refused: {Path(url).name} is not the pinned build "
                        f"(sha256 {h.hexdigest()})")

        came = _original_or_mirror(decl["url"], decl["sha256"], attempt)
        archive = Path(tmp) / "ffmpeg.tar.xz"
        try:
            with zipfile.ZipFile(wheel) as z, z.open(str(decl.get("member") or "")) as src, \
                    open(archive, "wb") as out:
                shutil.copyfileobj(src, out)
        except (KeyError, zipfile.BadZipFile) as exc:
            _refuse(f"refused: the pinned FFmpeg wheel holds no build archive "
                    f"{decl.get('member')!r} ({exc}); nothing was installed")
        unpacked = Path(tmp) / "unpacked"
        unpacked.mkdir()
        taken = set()
        with tarfile.open(archive, "r:xz") as tar:
            for member in tar:
                name = member.name.removeprefix("./")
                if name in FFMPEG_FILES and member.isfile():
                    with tar.extractfile(member) as src, open(unpacked / name, "wb") as out:
                        shutil.copyfileobj(src, out)
                    taken.add(name)
        if "ffmpeg" not in taken:
            _refuse("refused: the pinned FFmpeg build holds no ffmpeg; nothing was installed")
        got = toolchains.file_sha256(unpacked / "ffmpeg")
        if got != decl.get("ffmpeg_sha256"):
            _refuse(f"refused: the pinned FFmpeg build's ffmpeg has sha256 {got}, not the "
                    f"pinned {decl.get('ffmpeg_sha256')}; nothing was installed")
        (unpacked / "ffmpeg").chmod(0o755)
        (unpacked / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(unpacked, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        unpacked.rename(dest)
        _inherit(dest)
    return (f"FFmpeg {decl['version']} installed at {dest} (the wheel's size and sha256, and "
            "its ffmpeg's sha256, checked)")


# The machines layer's pinned Incus client and Ansible (harness.machines.install).
def install_incus() -> str:
    from harness.machines.install import install_incus as put

    return put()


def install_ansible() -> str:
    from harness.machines.install import install_ansible as put

    return put()


# Installs the Experiments (Crews, voice calls, custom entries: harness.experiments): voice input when
# missing, the voices and the stage's tools. Returns: A line for the person.
def install_experiments() -> str:
    from harness import experiments

    return experiments.install()


INSTALLERS = {"uv": install_uv, "node": install_node, "codex": install_codex, "kimi-code": install_kimi_code,
              "claude-code": install_claude_code, "chrome": install_chrome,
              "documents": install_documents,
              "git": install_git, "voice": install_voice, "ffmpeg": install_ffmpeg,
              "incus": install_incus, "ansible": install_ansible,
              "tool-search": install_tool_search, "copilot": install_copilot,
              "antigravity": install_antigravity, "machine-map": install_machine_map,
              "experiments": install_experiments, "busybox": install_busybox,
              "pwsh": install_pwsh, "ttyd": install_ttyd}
