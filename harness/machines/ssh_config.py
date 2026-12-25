# harness/machines/ssh_config.py
# Purpose: The computers the person's own SSH settings (~/.ssh/config) name, offered to be added to
#   Haskap: each Host entry that names one machine, with the address, user and port ssh would use for it.
#   The file is read here, never by ssh (`ssh -G` runs the commands of a Match block and prints where the
#   keys are). Only Host, Match, Include, HostName, User and Port are looked at, and whether a way through
#   another machine is set (ProxyJump, ProxyCommand) or the machine's key is kept under another name
#   (HostKeyAlias): Haskap reaches a machine by its address alone, with no SSH settings file
#   (harness.machines.tunnel), so such a one could not be added and is not offered. Every other option,
#   the key files among them, is passed over unread. Nothing is contacted, and a file that is missing or
#   not right offers nothing.
# Used by: harness.ui.server (GET /api/machines/found, for the person's own page on this PC),
#   tests/machines/test_ssh_config.py.
#
# The names and addresses are private: they are for the person's own page, never in a log or in what a
# model is given.

from __future__ import annotations

import getpass
import glob
import os
import re
import shlex
import socket
from pathlib import Path

from harness.machines import registry
from harness.machines.registry import MachineError

# Places that keep code, which take git over SSH and give no computer to run on (and what is under them).
CODE_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org", "git.sr.ht", "gitee.com",
              "dev.azure.com", "visualstudio.com", "hf.co", "aur.archlinux.org")
# How deep files may include one another, as in ssh.
DEEPEST = 16
# What is kept of a file: how blocks begin, and the options that say how a machine is reached.
_BLOCKS = ("host", "match", "include")
_KEPT = {"hostname": "host", "user": "user", "port": "port", "proxyjump": "way", "proxycommand": "way",
         "hostkeyalias": "alias"}


# A settings file ssh itself would refuse.
class _Wrong(ValueError):
    pass


# Returns: The person's own SSH settings file.
def file() -> Path:
    return Path.home() / ".ssh" / "config"


# Returns: The lines of settings file ``path`` that are looked at, in order: (keyword, its words), an
#   Include's words being the same of each file it names. ``within`` are the files it is included from.
# Errors: _Wrong for a file ssh would refuse; OSError when it cannot be read.
def _lines(path: Path, within: tuple[Path, ...] = ()) -> list[tuple[str, list]]:
    if path in within or len(within) > DEEPEST:
        raise _Wrong("included too deep")
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"\s*([A-Za-z]+)(?:\s*=\s*|\s+)(.*)", line)
        word = m.group(1).lower() if m else ""
        if word not in _BLOCKS and word not in _KEPT:
            continue
        # (A way through another machine is kept as whether there is one, not as what it is.)
        if _KEPT.get(word) in ("way", "alias"):
            out.append((word, ["none" if m.group(2).strip().strip('"').lower() == "none" else "set"]))
            continue
        try:
            # (As in ssh, a backslash stands for itself but before a quote, a space or another: C:\Users.)
            words = shlex.split(re.sub(r"""\\(?![\\"' ])""", r"\\\\", m.group(2)), comments=True)
        except ValueError:
            raise _Wrong("a quote is not closed") from None
        if not words:
            raise _Wrong("a line says nothing")
        out.append((word, _included(words, (*within, path)) if word == "include" else words))
    return out


# Returns: The lines (_lines) of each file the patterns ``names`` of an Include name; one that is not there
#   or cannot be read is passed over, as ssh does.
def _included(names: list[str], within: tuple[Path, ...]) -> list[list]:
    out = []
    for name in names:
        full = os.path.join(file().parent, os.path.expanduser(name))
        for found in sorted(glob.glob(full)):
            if os.path.isfile(found):
                try:
                    out.append(_lines(Path(found), within))
                except OSError:
                    continue
    return out


# Returns: Whether ``name`` fits one of ssh's patterns (* and ?), and none of those after a "!".
def _fits(name: str, patterns: list[str]) -> bool:
    hit = False
    for p in patterns:
        body = p.removeprefix("!")
        if re.fullmatch("".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in body), name):
            if p != body:
                return False
            hit = True
    return hit


# Returns: Whether a Match block with the criteria ``words`` applies to ``alias``, whose address so far is
#   ``host``: None when that is not known without asking ssh (a command to run, a user, a network).
def _match(words: list[str], alias: str, host: str) -> bool | None:
    known: bool | None = True
    left = list(words)
    while left:
        word, eq, rest = left.pop(0).partition("=")
        if eq:
            left.insert(0, rest)
        word = word.lower()
        no, word = word.startswith("!"), word.removeprefix("!")
        if word == "all":
            hit = True
        elif word in ("host", "originalhost") and left:
            hit = _fits(host if word == "host" else alias, left.pop(0).split(","))
        else:
            known = None
            if left and word not in ("canonical", "final"):
                left.pop(0)
            continue
        if hit == no:
            return False
    return known


# Puts into ``got`` what ``lines`` say of ``alias``, the first word on each thing counting, as in ssh: its
# "host", "user" and "port", its "way" and "alias" ("set" or "none"), "named" when a Host entry names it as it
# is, and "unsure" when a block that may or may not apply would have said something. ``within``: whether what
# the lines stand in applies (None: not known), which each block of theirs needs too.
def _read(lines: list[tuple[str, list]], alias: str, got: dict, within: bool | None = True) -> None:
    on = within
    for word, words in lines:
        if word == "host":
            on = within if _fits(alias, words) else False
            if on is not False and alias in words:
                got["named" if on else "unsure"] = "yes"
        elif word == "match":
            hit = _match(words, alias, _address(alias, got))
            on = False if within is False or hit is False else True if within and hit else None
        elif word == "include":
            for inner in words:
                _read(inner, alias, got, on)
        elif on is not False and _KEPT[word] not in got:
            got["unsure" if on is None else _KEPT[word]] = words[0]


# Returns: The address ssh goes to for ``alias``: its HostName with %h the alias, else the alias.
def _address(alias: str, got: dict) -> str:
    return re.sub("%[h%]", lambda m: alias if m.group() == "%h" else "%", got.get("host") or alias)


# Returns: Every name the Host entries of ``lines`` give that is one machine, not a pattern, in order.
def _names(lines: list[tuple[str, list]]) -> list[str]:
    out: list[str] = []
    for word, words in lines:
        if word == "host":
            out += [w for w in words if not re.search(r"[*?!]", w)]
        elif word == "include":
            for inner in words:
                out += _names(inner)
    return list(dict.fromkeys(out))


# Returns: Whether ``host`` on ``port`` is a place for code, or this PC itself.
def _not_a_machine(host: str, port: int, user: str) -> bool:
    name = host.lower().rstrip(".")
    if user == "git" or any(name == h or name.endswith("." + h) for h in CODE_HOSTS):
        return True
    return port == 22 and (name in ("localhost", socket.gethostname().lower()) or name.startswith("127."))


# Returns: The computers the person's SSH settings name that Haskap could add and has not yet, in the file's
#   order: [{"name" (the Host entry's), "user" ("" when it is not known), "host", "port"}]. [] when there is
#   no such file, or it is not right.
def found() -> list[dict]:
    try:
        lines = _lines(file()) if file().is_file() else []
    except (OSError, ValueError, RuntimeError):
        return []
    have = registry.load()
    at = {registry.address_of(m) for m in have}
    called = {str(v or "").casefold() for m in have for v in (m.get("label"), (m.get("ssh") or {}).get("host"))}
    out = []
    for name in _names(lines):
        got: dict = {}
        _read(lines, name, got)
        if "named" not in got or "unsure" in got or "set" in (got.get("way"), got.get("alias")):
            continue
        try:
            user, host, port = registry.check_address(got.get("user") or "x", _address(name, got), got.get("port") or 22)
        except MachineError:
            continue
        if (host.lower(), port) in at or name.casefold() in called or _not_a_machine(host, port, user):
            continue
        at.add((host.lower(), port))
        out.append({"name": name, "user": got["user"] if got.get("user") else _me(), "host": host, "port": port})
    return out


# Returns: The name ssh logs in with when the settings give none, the person's own here; "" when a machine's
#   user could not be called that.
def _me() -> str:
    try:
        return registry.check_address(getpass.getuser(), "x")[0]
    except (MachineError, OSError, KeyError, ImportError):
        return ""


__all__ = ("CODE_HOSTS", "file", "found")
