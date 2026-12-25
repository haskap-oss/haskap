# harness/machines/map_app.py
# Purpose: The program Haskap's map of the person's machines is drawn with: Homelab
#   Diagram's own published web build, unmodified, pinned in config/toolchains.yaml
#   (machine_map) with its source pinned in system_upstream/homelab-diagram. It comes with every
#   install size; where it is missing, opening the map downloads it, with its progress and what
#   went wrong told.
# Used by: harness.install and harness.runtime.toolchain_install (the "machine-map" component),
#   harness.ui.machine_map_frame (the files it serves), harness.ui.machine_map (its state),
#   tests/machines/test_machine_map_app.py.
#
# The build is one zip, taken from its release (or Haskap's mirror) and accepted only with the
# pinned size and sha256. It is unpacked into install_root()/machine-map-<digest>/ and moved into
# place whole, its marker last. Its files are kept as they are; the copies compressed for a web
# server and the debugging maps are left out. Nothing updates itself.

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
from pathlib import Path

from harness.runtime import file_lock, toolchains

PREFIX = "machine-map-"
LAYOUT = 1
# What the build carries that is only for a web server or a debugger.
NOT_KEPT = (".gz", ".br", ".map")


# Returns: The machine_map section of config/toolchains.yaml ({} when none).
def declared() -> dict:
    return toolchains.declared().get("machine_map") or {}


# Returns: The sha256 of the pin (``decl``, default the declared one) and LAYOUT.
def digest(decl: dict | None = None) -> str:
    decl = declared() if decl is None else decl
    return hashlib.sha256(json.dumps([LAYOUT, decl.get("sha256"), decl.get("size")]).encode()).hexdigest()


# Returns: The folder the pinned build is, or would be, installed in.
def home_dir() -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest()[:12]}"


# Returns: The installed build's folder, or None when it is not installed (files only).
def find() -> Path | None:
    home = home_dir()
    try:
        whole = (home / toolchains.MARKER).read_text(encoding="utf-8").strip() == digest()
    except OSError:
        return None
    return home if whole else None


# Installs the pinned build unless it is installed. Inputs: progress(bytes so far).
# Returns: A line for the person. Errors: harness.runtime.toolchain_install.InstallError when what
#   was downloaded is not the pinned file or holds what it should not (nothing is installed);
#   URLError and OSError.
def install(progress=None) -> str:
    from harness.runtime import toolchain_install as ti
    from harness.voice import install as voice_install

    decl = declared()
    if not decl.get("sha256"):
        raise ti.InstallError("refused: config/toolchains.yaml pins no map of the machines")
    dest = home_dir()
    if find() is not None:
        return f"{decl['name']} {decl['version']} is installed at {dest}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".machine-map-") as tmp:
        archive, unpacked = Path(tmp) / "build.zip", Path(tmp) / "unpacked"
        unpacked.mkdir()
        source = ti._original_or_mirror(decl["url"], decl["sha256"], lambda url: voice_install.fetch(
            url, archive, int(decl["size"]), decl["sha256"], progress=progress))
        ti._unzip(archive, unpacked)
        home = unpacked / decl["folder"]
        if not (home / "index.html").is_file():
            raise ti.InstallError(f"refused: {decl['name']}'s build holds no {decl['folder']}/index.html")
        for f in home.rglob("*"):
            if f.suffix in NOT_KEPT and f.is_file():
                f.unlink()
        ti._note_fetched(home, decl["url"], source)
        (home / toolchains.MARKER).write_text(digest() + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
        ti._inherit(dest)
    return f"{decl['name']} {decl['version']} is installed at {dest} (sha256 checked)"


_INSTALL: dict = {}
_LOCK = threading.Lock()


# Returns: {"state": "ready", "installing", "failed" or "not_installed", "done" and "total" (bytes
#   downloaded, of how many), "error" (what went wrong, in the person's language)}.
def state() -> dict:
    total = int(declared().get("size") or 0)
    if find() is not None:
        return {"state": "ready", "done": total, "total": total, "error": ""}
    with _LOCK:
        now = dict(_INSTALL)
    return {"state": "not_installed", "done": 0, "error": "", **now, "total": total}


# Starts installing the build in the background, once. Returns: state().
def start_install() -> dict:
    if find() is not None:
        return state()
    with _LOCK:
        if _INSTALL.get("state") == "installing":
            started = False
        else:
            started = True
            _INSTALL.clear()
            _INSTALL.update(state="installing", done=0, error="")

    # Keeps how much has come so far.
    def seen(n: int) -> None:
        with _LOCK:
            _INSTALL["done"] = n

    # Installs it; what goes wrong is kept for the page.
    def work() -> None:
        from harness.voice import choices

        try:
            install(progress=seen)
        except Exception as exc:  # noqa: BLE001 - every failure is shown to the person
            with _LOCK:
                _INSTALL.update(state="failed", error=choices._plain(exc))
            return
        with _LOCK:
            _INSTALL.clear()

    if started:
        threading.Thread(target=work, name="machine-map-install", daemon=True).start()
    return state()


__all__ = ("declared", "find", "install", "start_install", "state")
