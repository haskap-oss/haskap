# harness/machines/ssh_config.py
# Purpose: The computers the person's own SSH settings (~/.ssh/config) name, offered to be added to
#   Haskap: each Host entry that names one machine, with the address, user and port ssh would use for it.
#   The file is read here (in Rust: harness/platform/shared/native/src/machines/ssh_config.rs), never by ssh (`ssh -G` runs the commands of a Match block and prints where the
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
import socket
from pathlib import Path

from harness.machines import registry
from harness.machines.registry import MachineError
from harness.platform import native

# Places that keep code, which take git over SSH and give no computer to run on (and what is under them).
CODE_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org", "git.sr.ht", "gitee.com",
              "dev.azure.com", "visualstudio.com", "hf.co", "aur.archlinux.org")
_RUST = native.part("ssh_config")


# Returns: The person's own SSH settings file.
def file() -> Path:
    return Path.home() / ".ssh" / "config"


# Returns: The lines of settings file ``path`` that are looked at, in order: (keyword, its words), an
#   Include's words being the same of each file it names.
# Errors: ValueError for a file ssh would refuse; OSError when it cannot be read.
_lines = _RUST.lines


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
        reached = _RUST.reached(file()) if file().is_file() else []
    except (OSError, ValueError, RuntimeError):
        return []
    have = registry.load()
    at = {registry.address_of(m) for m in have}
    called = {str(v or "").casefold() for m in have for v in (m.get("label"), (m.get("ssh") or {}).get("host"))}
    out = []
    for name, address, own, port in reached:
        try:
            user, host, port = registry.check_address(own or "x", address, port or 22)
        except MachineError:
            continue
        if (host.lower(), port) in at or name.casefold() in called or _not_a_machine(host, port, user):
            continue
        at.add((host.lower(), port))
        out.append({"name": name, "user": own or _me(), "host": host, "port": port})
    return out


# Returns: The name ssh logs in with when the settings give none, the person's own here; "" when a machine's
#   user could not be called that.
def _me() -> str:
    try:
        return registry.check_address(getpass.getuser(), "x")[0]
    except (MachineError, OSError, KeyError, ImportError):
        return ""


__all__ = ("CODE_HOSTS", "file", "found")
