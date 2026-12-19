# harness/entries/copilot_sessions.py
# Purpose: Haskap's sealed copies for a GitHub Copilot CLI session an orchestrator starts in
#   its jail (adapters/_shared/host_agents.py, injail/project_session.py). Every program in an
#   orchestrator's jail is the same user, so a file Haskap's session-start step wrote there
#   could be changed by another session's agent in the instant before Copilot CLI reads it.
#   Instead the step sends what the session is to read, and Haskap writes it here, outside the
#   jail, into a folder the jail sees read-only (the orchestrator's LaunchPlan.offered_skills,
#   sealed; the request comes over the skill service's socket, harness.entries.rendered_skills):
#   * the session's own Copilot home (its settings.json, Haskap's with the folder's hooks, each
#     line by Haskap's checked shell; links to the shared home's entries, and to a folder of the
#     session's own for what Copilot CLI writes: injail/project_config.copilot_session_home);
#   * a copy of each plugin the session's folder turns on (its files as the step read them from
#     a marketplace Haskap fetched and pinned before the orchestrator started, or one in the
#     folder), made in a folder of Haskap's own and rewritten here so that what in it starts
#     programs runs through Haskap's checked shell and server
#     (adapters/copilot_cli_adapter/plugins.py rewrite), only then put where the jail reads it.
#   Nothing is read from the jail's files here, and nothing is fetched: a request only gives
#   bytes to write, so one sent by any program in the jail writes no more than a read-only copy
#   that only a Copilot CLI it started itself (which holds no grant) would read.
# Used by: harness.entries.rendered_skills (SkillService.decide), tests/entries.

from __future__ import annotations

import base64
import os
import re
import sys
from pathlib import Path, PurePosixPath

# The most one request may hold (its files, their bytes).
MAX_FILES = 4000
MAX_BYTES = 128 * 1024 * 1024
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")


class Refused(ValueError):
    pass


# A Windows path from its drive (C:\...), normal (os.path.normpath gives it back unchanged).
_WINDOWS_PATH = re.compile(r"[A-Za-z]:\\[^/]*")


# Returns: ``raw`` as an absolute, normal path with no line break (on Windows, one from its
#   drive).
# Errors: Refused otherwise.
def _path(raw, what: str) -> str:
    absolute = isinstance(raw, str) and (
        _WINDOWS_PATH.fullmatch(raw) if sys.platform == "win32" else raw.startswith("/"))
    if not absolute or os.path.normpath(raw) != raw or any(c in raw for c in "\n\r\0"):
        raise Refused(f"its {what} is not an absolute path")
    return raw


# Makes ``link`` lead to ``target``: a symbolic link. On Windows, where only an administrator or
#   Developer Mode makes one, a junction for a folder and a hard link for a file; each is opened
#   with the reader's own rights as a symbolic link is (a hard link's file keeps its own
#   permissions, not this folder's), and nothing is read from it here. There a target that is not
#   there yet is not linked (the session's step makes its own state files first:
#   injail/project_config.copilot_session_home).
# Errors: Refused for a file Windows will not link (one on another drive).
def _link(target: str, link: Path) -> None:
    if sys.platform != "win32":
        os.symlink(target, link)
        return
    import _winapi

    if os.path.isdir(target):
        _winapi.CreateJunction(target, str(link))
    elif os.path.isfile(target):
        try:
            os.link(target, link)
        except OSError as exc:
            raise Refused(f"its home's link {link.name} could not be made ({exc.strerror})") \
                from exc


# Returns: ``rel`` as the parts of a path inside a folder.
# Errors: Refused for one that would leave it.
def _parts(rel) -> tuple[str, ...]:
    parts = PurePosixPath(str(rel)).parts if isinstance(rel, str) else ()
    if not parts or rel.startswith("/") or any(p in ("", ".", "..") or "\0" in p
                                                for p in parts):
        raise Refused(f"{str(rel)[:200]!r} is not a path inside its folder")
    return parts


# Writes ``data`` as a new file at ``path`` (no link followed, none there before).
def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o644)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


# Returns: The answer to one session's request ``req`` ({"home": {"files": {name: text},
#   "links": {name: target}}, "plugins": [{"name", "market", "entry", "files": {path:
#   base64}}], "shell", "server", "risk_socket", "grant", "cwd"}): {"home": its folder,
#   "plugins": [each copy's folder], "said": [what of them is not given]}, each written under
#   ``dest`` (a new folder in the sealed one).
# Errors: Refused for a request it does not take.
def seal(req: dict, dest: Path) -> dict:
    from adapters.copilot_cli_adapter import plugins

    if not isinstance(req, dict):
        raise Refused("its request is not an object")
    shell = Path(_path(req.get("shell"), "checked shell"))
    server = Path(_path(req.get("server"), "checked server"))
    cwd = Path(_path(req.get("cwd"), "folder"))
    risk = str(req.get("risk_socket") or "")
    grant = str(req.get("grant") or "")
    home_req = req.get("home") if isinstance(req.get("home"), dict) else {}
    plugin_reqs = req.get("plugins") if isinstance(req.get("plugins"), list) else []
    count = len(home_req.get("files") or {}) + sum(
        len(p.get("files") or {}) for p in plugin_reqs if isinstance(p, dict))
    if count > MAX_FILES:
        raise Refused("it is larger than Haskap copies for a session")
    # (A deciding hook's answer is filtered on the jail's Python: on Windows Haskap's own, where
    # there is no /usr/bin/python3.)
    python = _jail_python()
    dest = Path(dest)
    dest.mkdir(parents=True)
    out: dict = {"plugins": [], "said": []}
    if home_req:
        home = dest / "home" / ".copilot"
        home.mkdir(parents=True)
        for name, text in (home_req.get("files") or {}).items():
            if not _NAME.fullmatch(str(name)) or not isinstance(text, str):
                raise Refused(f"its home's file {str(name)[:80]!r} is not one Haskap writes")
            _write(home / name, text.encode("utf-8"))
        for name, target in (home_req.get("links") or {}).items():
            if not _NAME.fullmatch(str(name)):
                raise Refused(f"its home's entry {str(name)[:80]!r} is not one Haskap writes")
            _link(_path(target, "home's link"), home / name)
        out["home"] = str(home)
    total = 0
    for p in plugin_reqs:
        if not isinstance(p, dict) or not _NAME.fullmatch(str(p.get("name"))) \
                or not _NAME.fullmatch(str(p.get("market"))):
            raise Refused("a plugin of its request is not named name@marketplace")
        what = f"its plugin {p['name']}@{p['market']}"
        files: dict[str, bytes] = {}
        for rel, b64 in (p.get("files") or {}).items():
            data = base64.b64decode(str(b64), validate=True)
            total += len(data)
            if total > MAX_BYTES:
                raise Refused("it is larger than Haskap copies for a session")
            files["/".join(_parts(rel))] = data
        entry = p.get("entry") if isinstance(p.get("entry"), dict) else {}
        copy = dest / "plugins" / p["market"] / p["name"]
        try:
            said = plugins.seal_copy(files, entry, copy, shell, server, risk, grant, cwd, python)
        except plugins.Withheld as exc:
            out["said"].append(f"{what} ({exc})")
            continue
        out["said"] += [f"{what}: {s}" for s in said]
        out["plugins"].append(str(copy))
    return out


# Returns: The Python a jail's program runs on: /usr/bin/python3, on Windows the jail's trusted
#   interpreter (harness.subscription.codex_runtime.system_python).
def _jail_python() -> str:
    if sys.platform != "win32":
        return "/usr/bin/python3"
    from harness.subscription import codex_runtime

    return codex_runtime.system_python()


# Returns: The rows the run's record keeps of a sealed request ``req``: each file's sha256.
def record_rows(req: dict) -> list[dict]:
    import hashlib

    rows = []
    home = req.get("home") if isinstance(req, dict) and isinstance(req.get("home"), dict) else {}
    for name, text in (home.get("files") or {}).items():
        rows.append({"copilot": "home", "file": str(name),
                     "sha256": hashlib.sha256(str(text).encode("utf-8")).hexdigest()})
    for p in (req.get("plugins") or []) if isinstance(req, dict) else []:
        if isinstance(p, dict):
            for rel, b64 in (p.get("files") or {}).items():
                try:
                    data = base64.b64decode(str(b64))
                except ValueError:
                    continue
                rows.append({"copilot": f"plugin {p.get('name')}@{p.get('market')}",
                             "file": str(rel), "sha256": hashlib.sha256(data).hexdigest()})
    return rows

