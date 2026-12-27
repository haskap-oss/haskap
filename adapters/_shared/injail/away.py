# adapters/_shared/injail/away.py
# Purpose: A run's working copy worked on in a sandbox elsewhere, in the person's own account with a
#   service (Modal, Daytona): asks them once a run before one is started, unpacks what came back and
#   lays it over the working copy.
# Used by: adapters/mini_swe_agent_adapter/shim/haskap_mswea_modal.py,
#   adapters/hermes_agent_adapter/startup/haskap_away.py. Standard library only (the question goes
#   through haskap_ask_mcp.py beside it).

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sys
import tarfile
import threading
from pathlib import Path

YES = "Yes, start it"

_asked: dict[str, bool] = {}
_asking = threading.Lock()


# Asks the person, once a run (one process of it), whether ``program`` may start a sandbox of
# ``image`` in their account with ``service``, and send it ``folder`` when one is given.
# Returns: Whether they said yes (False when no answer came).
def asked(program: str, service: str, image: str, folder: str) -> bool:
    import haskap_ask_mcp

    with _asking:
        if service not in _asked:
            what = ""
            if folder:
                files = [p for p in Path(folder).rglob("*") if p.is_file() and not p.is_symlink()]
                size = sum(p.stat().st_size for p in files) / 1e6
                what = f" Your working copy is sent there: {len(files)} files, {size:.1f} MB."
            got = haskap_ask_mcp.ask(
                f"{program} will work in a sandbox in your {service} account, made from the image "
                f"{image}. {service} bills it to you.{what} Start it?", [YES, "No"], False)
            _asked[service] = bool(got.get("answered")) and got.get("answer") == YES
        return _asked[service]


# Unpacks ``packed`` into the new folder ``to``: files, folders and links that stay in it.
def unpack(packed: Path, to: Path) -> None:
    to.mkdir()
    with tarfile.open(packed) as tar:
        for member in tar:
            try:
                tar.extract(member, to, filter="data")
            except tarfile.FilterError as exc:
                print(f"Not brought back from the sandbox: {member.name}: {exc}", file=sys.stderr)


# Returns: {each path of ``folder``, relative: what it holds ("folder", a link's target, or a file's
#   sha256 and whether it may be run: the rest of its permissions change on the way)}.
def held(folder: Path) -> dict[str, str]:
    out = {}
    for path in folder.rglob("*"):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            out[name] = f"link {os.readlink(path)}"
        elif path.is_dir():
            out[name] = "folder"
        elif path.is_file():
            with path.open("rb") as f:
                out[name] = (f"file {hashlib.file_digest(f, 'sha256').hexdigest()} "
                             f"{path.stat().st_mode & 0o100:o}")
    return out


# Lays ``new`` over the folder ``there``: what was changed, added or taken out in it since it held
# ``sent`` (held(); what ``there`` holds now when not given), and nothing else.
def into(new: Path, there: Path, sent: dict[str, str] | None = None) -> None:
    before, after = held(there) if sent is None else sent, held(new)
    changed = {n for n in {*before, *after} if before.get(n) != after.get(n)}
    for name in sorted(changed, key=lambda n: n.count("/"), reverse=True):
        to = there / name
        if to.is_dir() and not to.is_symlink():
            # (One that holds what came from elsewhere since stays.)
            if after.get(name) != "folder":
                with contextlib.suppress(OSError):
                    to.rmdir()
        else:
            to.unlink(missing_ok=True)
    for name in sorted(changed & after.keys()):
        to = there / name
        to.parent.mkdir(parents=True, exist_ok=True)
        if after[name] == "folder":
            to.mkdir(exist_ok=True)
        elif after[name].startswith("link "):
            os.symlink(os.readlink(new / name), to)
        else:
            shutil.copy2(new / name, to)
