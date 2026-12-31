# harness/runtime/display.py
# Purpose: A virtual X display for one catalog entry run (manifest sandbox.needs
#   "display"), so a program with a window (Blender, Godot's editor, a browser that is not
#   headless) runs with no screen: an Xvfb X server started in a bubblewrap jail of its own
#   (no network, an empty home, the host's system places read-only), listening only on a
#   Unix socket in a private folder that is bound into the entry's jail at /tmp/.X11-unix,
#   and stopped, its folder removed, when the entry ends. Also: finding the X server, and
#   installing the pinned copy config/sandbox_tools.yaml declares.
# Used by: harness.entries.broker (one Display per entry run that needs one),
#   harness.entries.needs (whether the need is available here; installing the server),
#   tests/entries.
#
# macOS has no X server (Xvfb comes only with XQuartz, whose installer needs an administrator):
# there ``problem`` and ``install`` refuse with harness.entries.needs.MAC_REFUSALS["display"].
#
# Windows has no X server either, and needs none: a program's window goes on a desktop made for
# its launch alone (WindowsDesktop; harness.platform.windows.windows_sandbox.new_desktop), never shown on
# the person's own, with the GPU's OpenGL and Direct3D as on any desktop.
#
# Only the entry's jail is given the socket: the server listens on no TCP port and on no
# abstract socket (which any process on the host's network namespace could reach), and
# its own jail has a network namespace of its own. Rootless throughout.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import yaml

from harness.platform import native
from harness.runtime import file_lock, no_core
from harness.runtime.data_copy import deepcopy

# config/sandbox_tools.yaml as last read, kept until the file changes.
_READ = native.part("pins").OfFile()

# The display number inside the entry's jail (the server's own jail has its own /tmp and
# network, so every run can use the same one), and the screen it has.
NUMBER = 99
SCREEN = "1920x1080x24"
SYSTEM_XVFB = Path("/usr/bin/Xvfb")
MARKER = ".haskap-pinned.json"
START_TIMEOUT = 20.0
STOP_GRACE = 5.0


class DisplayError(RuntimeError):
    pass


# The X server a display runs: its ``binary`` and the folders its jail must be able to
# read for it (a pinned copy's folder; nothing for the system's own); ``version`` is shown.
@dataclass(frozen=True)
class Server:
    binary: Path
    binds: tuple[Path, ...] = ()
    version: str = "system"


# Returns: config/sandbox_tools.yaml's declaration of ``name`` ({} when there is none).
def declared(name: str = "xvfb") -> dict:
    from harness.paths import harness_root

    path = harness_root() / "config" / "sandbox_tools.yaml"
    try:
        data = _READ.get(path, lambda: yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except (OSError, yaml.YAMLError):
        return {}
    return deepcopy(dict(data.get(name) or {}))


# Returns: This machine's pin of ``decl`` (url, sha256, size), or {} when it has none.
def _machine_pin(decl: dict) -> dict:
    return dict(decl.get(platform.machine()) or {})


# Returns: The folder the pinned copy of ``decl`` is (or would be) installed in.
def pinned_dir(decl: dict) -> Path:
    from harness.runtime import toolchains

    pin = _machine_pin(decl)
    return (toolchains.install_root() / "sandbox-tools" / "xvfb"
            / str(pin.get("sha256", "none"))[:16])


# Returns: Whether this system is the one ``decl``'s pinned build is for (os-release).
def _distro_matches(decl: dict, os_release: Path = Path("/etc/os-release")) -> bool:
    want = decl.get("distro") or {}
    try:
        lines = os_release.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    have = {}
    for line in lines:
        k, sep, v = line.partition("=")
        if sep:
            have[k.strip()] = v.strip().strip('"')
    return (have.get("ID") == want.get("id")
            and have.get("VERSION_ID") == str(want.get("version_id")))


# Returns: The pinned copy, when it is installed exactly as pinned; else None.
def pinned() -> Server | None:
    decl = declared()
    pin = _machine_pin(decl)
    if not pin:
        return None
    d = pinned_dir(decl)
    try:
        marker = json.loads((d / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    binary = d / str(decl.get("binary") or "usr/bin/Xvfb")
    if marker.get("sha256") != pin.get("sha256") or not os.access(binary, os.X_OK):
        return None
    return Server(binary=binary, binds=(d,), version=str(decl.get("version") or ""))


# Returns: The X server displays run here: the pinned copy when installed, else the
#   system's /usr/bin/Xvfb; None when there is neither.
def server() -> Server | None:
    found = pinned()
    if found is not None:
        return found
    if SYSTEM_XVFB.is_file() and os.access(SYSTEM_XVFB, os.X_OK):
        return Server(binary=SYSTEM_XVFB)
    return None


# Returns: Why a virtual display cannot be given here, or "" when it can.
def problem() -> str:
    import sys

    if sys.platform == "darwin":
        from harness.entries.needs import MAC_REFUSALS

        return MAC_REFUSALS["display"]
    if not shutil.which("bwrap"):
        return "needs a virtual display, and bubblewrap (bwrap) is not installed to run it"
    if server() is not None:
        return ""
    decl = declared()
    if _machine_pin(decl) and _distro_matches(decl) and shutil.which("dpkg-deb"):
        return ("needs a virtual display, and Xvfb is not installed here: installing the "
                f"entry installs the pinned Xvfb {decl.get('version')}, or install the "
                "system's xvfb package")
    return ("needs a virtual display, and Xvfb is not installed here: install the "
            "system's Xvfb package (xvfb on Debian and Ubuntu, xorg-x11-server-Xvfb on "
            "Fedora)")


# Installs the pinned Xvfb (config/sandbox_tools.yaml) unless an X server is already here.
# Returns: A line for the person.
# Errors: DisplayError when this machine or system has no pin, the download's size or
#   sha256 is not the pinned one (nothing unpacked), or the unpacked server lacks a
#   library this system does not have (nothing kept); OSError.
def install(*, fetch=None) -> str:
    import sys

    if sys.platform == "darwin":
        from harness.entries.needs import MAC_REFUSALS

        raise DisplayError("this entry " + MAC_REFUSALS["display"])
    found = server()
    if found is not None:
        return f"Xvfb ({found.version}) is already installed: {found.binary}"
    decl = declared()
    pin = _machine_pin(decl)
    if not pin:
        raise DisplayError(f"no pinned Xvfb for this machine ({platform.machine()}); "
                           "install the system's Xvfb package")
    if not _distro_matches(decl):
        want = decl.get("distro") or {}
        raise DisplayError(f"the pinned Xvfb is built for {want.get('id')} "
                           f"{want.get('version_id')}; install this system's Xvfb package")
    dpkg_deb = shutil.which("dpkg-deb")
    if not dpkg_deb:
        raise DisplayError("installing the pinned Xvfb needs dpkg-deb, which is not here")
    dest = pinned_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".partial-", dir=dest.parent))
    try:
        deb = work / "xvfb.deb"
        _download(str(pin["url"]), deb, int(pin["size"]), str(pin["sha256"]), fetch=fetch)
        tree = work / "tree"
        from harness.runtime.run_env import subprocess_env

        subprocess.run([dpkg_deb, "-x", str(deb), str(tree)], check=True,
                       capture_output=True, timeout=300, env=subprocess_env(harness_tools=False))
        binary = tree / str(decl.get("binary") or "usr/bin/Xvfb")
        missing = _missing_libraries(binary)
        if missing:
            raise DisplayError("the pinned Xvfb needs libraries this system lacks: "
                               + ", ".join(missing) + "; install the system's xvfb package")
        (tree / MARKER).write_text(json.dumps({"sha256": pin["sha256"],
                                               "version": decl.get("version")}) + "\n",
                                   encoding="utf-8")
        if dest.exists():
            file_lock.rmtree(dest)
        tree.rename(dest)
    finally:
        file_lock.rmtree(work, ignore_errors=True)
    return f"Xvfb {decl.get('version')} installed at {dest} (size and sha256 checked)"


# Writes ``url`` to ``dest``, checking its size and sha256 as it streams.
# Errors: DisplayError (the file removed) when either is not the pinned one, or the URL is
#   not https.
def _download(url: str, dest: Path, size: int, sha256: str, *, fetch=None) -> None:
    if not url.startswith("https://"):
        raise DisplayError(f"refused: {url} is not https")
    h = hashlib.sha256()
    n = 0
    opener = fetch or (lambda u: urllib.request.urlopen(u, timeout=120))
    try:
        with opener(url) as resp, open(dest, "wb") as out:
            while chunk := resp.read(1 << 20):
                n += len(chunk)
                if n > size:
                    raise DisplayError(f"refused: {url} is larger than pinned ({size} bytes)")
                h.update(chunk)
                out.write(chunk)
        if n != size or h.hexdigest() != sha256:
            raise DisplayError(f"refused: {url} arrived as {n} bytes with sha256 "
                               f"{h.hexdigest()}, not the pinned {size} bytes {sha256}")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


# Returns: The libraries ``binary`` needs that this system does not have (from ldd).
def _missing_libraries(binary: Path) -> list[str]:
    ldd = shutil.which("ldd")
    if not ldd:
        return []
    from harness.runtime.run_env import subprocess_env

    out = subprocess.run([ldd, str(binary)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                         check=False, env=subprocess_env(harness_tools=False)).stdout
    return sorted({line.split("=>")[0].strip() for line in out.splitlines()
                   if "not found" in line})


# One virtual display: a private socket folder, the X server jail serving it, and what the
# entry's jail needs to use it (``mounts``, ``env``). ``start`` starts the server and
# waits until it answers; ``close`` stops it and removes the folder.
class Display:

    def __init__(self, found: Server, *, parent: Path | None = None,
                 screen: str = SCREEN) -> None:
        self.server = found
        self.screen = screen
        self.dir = Path(tempfile.mkdtemp(prefix="haskap-x11-", dir=str(parent or "/tmp")))
        os.chmod(self.dir, 0o700)
        self.socket = self.dir / f"X{NUMBER}"
        self.proc: subprocess.Popen | None = None
        self._tail: list[bytes] = []

    # Returns: The bubblewrap argument groups that give an entry's jail this display.
    def mounts(self) -> tuple[tuple[str, ...], ...]:
        return (("--bind", str(self.dir), "/tmp/.X11-unix"),)

    # Returns: The environment variables that point an X client at this display.
    def env(self) -> dict[str, str]:
        return {"DISPLAY": f":{NUMBER}"}

    # Returns: The X server's jail command: no network, the socket folder writable at
    #   /tmp/.X11-unix, a pinned server's folder read-only.
    # Errors: DisplayError when bubblewrap is missing; through confine_check.jailed.
    def argv(self) -> list[str]:
        from harness.runtime import jail

        mounts = (("--unshare-net",), ("--bind", str(self.dir), "/tmp/.X11-unix"),
                  *(jail.ro(b) for b in self.server.binds))
        inner = [str(self.server.binary), f":{NUMBER}", "-screen", "0", self.screen,
                 "-nolisten", "tcp", "-nolisten", "local", "-noreset"]
        return jail.argv(jail.JailSpec(chdir=Path("/"), mounts=mounts), inner,
                         missing=DisplayError("bubblewrap (bwrap) is not installed, so the "
                                              "display cannot be kept in a sandbox"))

    # Starts the X server and waits until its socket accepts a connection.
    # Errors: DisplayError (everything stopped) when it exits or does not answer in time.
    def start(self, timeout: float = START_TIMEOUT) -> Display:
        self.proc = subprocess.Popen(self.argv(), env={"PATH": "/usr/bin:/bin"},
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, start_new_session=True,
                                     preexec_fn=no_core.off)  # noqa: PLW1509 - see no_core
        threading.Thread(target=self._drain, daemon=True).start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            if self.socket.exists():
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    try:
                        s.connect(str(self.socket))
                        return self
                    except OSError:
                        pass
            time.sleep(0.05)
        tail = b"".join(self._tail).decode("utf-8", "replace").strip()[-800:]
        self.close()
        raise DisplayError(f"the virtual display did not start: {tail or 'no answer'}")

    def _drain(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        for line in self.proc.stdout:
            self._tail.append(line)
            del self._tail[:-20]

    # Stops the X server and removes the socket folder. The server's jail dies with its
    # bubblewrap (--die-with-parent, a pid namespace of its own), so ending that ends all.
    def close(self) -> None:
        p = self.proc
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=STOP_GRACE)
            except subprocess.TimeoutExpired:
                p.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.wait(timeout=STOP_GRACE)
        file_lock.rmtree(self.dir, ignore_errors=True)


# The display of one run on Windows: a desktop of its own, made by the launcher with the run's
# AppContainer (harness.platform.windows.windows_launch) and gone with it, asked for by one mount group
# the Windows jail reads (windows_jail.DESKTOP_MOUNT). Nothing runs beside the entry for it, so
# ``start`` and ``close`` have nothing to do, and its programs need no variable to find it.
class WindowsDesktop:

    # Returns: The mount group that asks the Windows jail for a desktop of its own.
    def mounts(self) -> tuple[tuple[str, ...], ...]:
        from harness.platform.windows.windows_jail import DESKTOP_MOUNT

        return ((DESKTOP_MOUNT,),)

    def env(self) -> dict[str, str]:
        return {}

    def start(self, timeout: float = START_TIMEOUT) -> WindowsDesktop:
        return self

    def close(self) -> None:
        pass
