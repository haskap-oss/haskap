# harness/machines/registry.py
# Purpose: The machines Haskap can place steps on (this PC, and each machine added to it) and
#   the one-time join codes of machines being added, in one file (<settings>/machines.json,
#   0600), every change a read, change and write under one file lock.
# Used by: harness.machines.{join,placement,setup}, harness.entries.support, harness.compute,
#   harness.ui.server, harness.cli, tests/machines.
#
# A machine record holds no secret: its SSH address (user, host, port; the person's own SSH
# agent logs in, and Haskap never stores a private key), the host keys pinned when it was
# added, the name of its Incus remote in Haskap's own client configuration (whose client
# certificate is what that machine trusts, only for the "haskap" project), the local port its
# tunnel listens on, and the facts last read from it (CPUs, memory, GPU). A machine reached by
# SSH alone (kind "ssh", harness.machines.ssh_machine) has no Incus remote or tunnel port: its
# SSH user is Haskap's unprivileged user there, and "owner" the person's own. This PC's Linux VM
# (harness.machines.kvm_vm) is one of those with "vm": "kvm": on this PC's loopback, logged in
# to by its own key (kept by kvm_vm in Haskap's settings folder, not in its record). A join
# code is kept only as its sha256; the code itself is shown once (in the cloud-init snippet or
# given to the playbook) and is spent when the machine joins.

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import tempfile
import time
import uuid
from pathlib import Path

from harness.machines import incus
from harness.runtime import file_lock
from harness.ui.words import Said

LOCAL_ID = "this-pc"
# How long a join code may wait for its machine.
JOIN_TTL = 7 * 24 * 3600
_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                   r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_IPV4 = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
_USER = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")


# A machine's refusal, kept as its saying (harness.ui.words.Said): str() its English (what a log,
#   a model or code reads), said_error_text(exc) the person's language (the Machines page). A
#   text or value kept with its saying (a SaidStr: language.kept) is said in that language too.
class MachineError(Said, ValueError):
    def __init__(self, text="", /, **values):
        super().__init__(_said(text), **{k: _said(v) for k, v in values.items()})


# Returns: v's saying when it keeps one (a SaidStr), else v as it is.
def _said(v):
    say = getattr(v, "say", None)
    return say if isinstance(say, dict) else v


# Returns: A machine record's line (its "detail") with its saying: {"detail": its English,
#   "detail_say": the saying of text kept with one (language.kept), else None}; the Machines
#   page shows it in the person's language (detail_shown).
def detail(text) -> dict:
    say = getattr(text, "say", None)
    return {"detail": str(text or ""), "detail_say": say if isinstance(say, dict) else None}


# Returns: Record ``m``'s line as the person reads it: its saying in their language when it
#   keeps one (detail), else its English as it is.
def detail_shown(m) -> str:
    from harness.ui.words import saying_text

    say = (m or {}).get("detail_say")
    return (saying_text(say) or str(m.get("detail") or "")) if isinstance(say, dict) \
        else str((m or {}).get("detail") or "")


# Returns: The registry's path.
def path() -> Path:
    from harness.paths import config_dir

    return config_dir() / "machines.json"


def _read() -> dict:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {"machines": [m for m in data.get("machines") or [] if isinstance(m, dict)],
            "joins": [j for j in data.get("joins") or [] if isinstance(j, dict)]}


@contextlib.contextmanager
def _locked():
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_name(p.name + ".lock"), "a", encoding="utf-8") as lock:
        file_lock.flock(lock, file_lock.LOCK_EX)
        data = _read()
        yield data
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".machines-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1, sort_keys=True)
            os.chmod(tmp, 0o600)
            file_lock.replace(tmp, p)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


# Returns: The machines added (not this PC), each a copy.
def load() -> list[dict]:
    return [dict(m) for m in _read()["machines"]]


# Returns: The machine named ``key`` (its id or, case-insensitively, its label).
# Errors: MachineError when there is none or the label names more than one.
def get(key: str) -> dict:
    ms = load()
    for m in ms:
        if m.get("id") == key:
            return m
    named = [m for m in ms if str(m.get("label", "")).casefold() == str(key).casefold()]
    if len(named) != 1:
        raise MachineError("no machine named {key}", key=repr(key))
    return named[0]


# Checks an SSH address the person typed.
# Returns: (user, host, port).
# Errors: MachineError naming what is wrong, in plain words.
def check_address(user: str, host: str, port: int | str = 22) -> tuple[str, str, int]:
    user, host = str(user or "").strip(), str(host or "").strip()
    if not _USER.match(user):
        raise MachineError("Give the user name you log in to that machine with.")
    if not (_HOST.match(host) or _IPV4.match(host)) or host.startswith("-"):
        raise MachineError("Give the machine's name or IPv4 address, without a user or port.")
    try:
        port = int(port)
    except (TypeError, ValueError):
        port = -1
    if not 0 < port < 65536:
        raise MachineError("The SSH port is a number from 1 to 65535 (usually 22).")
    return user, host, port


# Returns: A free TCP port on this PC's loopback for a new machine's tunnel.
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# Returns: The SSH address (host, port) machine record ``m`` is reached at, or None.
def address_of(m: dict) -> tuple[str, int] | None:
    ssh = m.get("ssh") or {}
    try:
        return (str(ssh["host"]).lower(), int(ssh["port"]))
    except (KeyError, TypeError, ValueError):
        return None


# Adds machine ``record`` (made by harness.machines.join) under a new id. A machine already
# added at the same SSH address is the same machine set up again (as Haskap asks when its
# prepared image is out of date, or to change its kind): its record is replaced, and its Incus
# remote, if it had one, removed from Haskap's client; its pinned host keys stay, the new
# record's own. (Two records of one machine under one name made the name name neither.)
# Returns: The record saved.
def add(record: dict) -> dict:
    record = {**record, "id": record.get("id") or "m-" + uuid.uuid4().hex[:10],
              "added": record.get("added") or time.time()}
    # (A machine reached by SSH alone, kind "ssh", has no Incus remote.)
    if record.get("kind") != "ssh" and not incus.valid_name(record.get("remote", "x")):
        raise MachineError("the machine's Incus remote has no usable name")
    at = address_of(record)
    with _locked() as data:
        if any(m.get("id") == record["id"] for m in data["machines"]):
            raise MachineError("that machine is already added")
        replaced = [m for m in data["machines"] if at is not None and address_of(m) == at]
        data["machines"] = [m for m in data["machines"] if m not in replaced]
        data["machines"].append(record)
    for m in replaced:
        if m.get("kind") != "ssh" and m.get("remote") and m.get("remote") != record.get("remote"):
            with contextlib.suppress(incus.IncusError):
                incus.run("remote", "remove", str(m["remote"]))
    return dict(record)


# Changes machine ``mid`` with ``change(record)`` (in place).
# Returns: The record after the change.
def update(mid: str, change) -> dict:
    with _locked() as data:
        for m in data["machines"]:
            if m.get("id") == mid:
                change(m)
                return dict(m)
    raise MachineError("no machine named {key}", key=repr(mid))


# Removes machine ``mid`` from the registry.
# Returns: The record removed.
def remove(mid: str) -> dict:
    with _locked() as data:
        for i, m in enumerate(data["machines"]):
            if m.get("id") == mid:
                return data["machines"].pop(i)
    raise MachineError("no machine named {key}", key=repr(mid))


# ---------------------------------------------------------------- one-time join codes


# Makes a join code for a machine about to be added (``kind`` "existing" or "new").
# Returns: (the join's record, without the code; the code itself, shown once).
def new_join(kind: str, label: str = "", *, now: float | None = None) -> tuple[dict, str]:
    if kind not in ("existing", "new"):
        raise MachineError("a machine is an existing one or a new one")
    now = time.time() if now is None else now
    code = secrets.token_urlsafe(24)
    record = {"id": "j-" + uuid.uuid4().hex[:10], "kind": kind,
              "label": str(label or "").strip()[:60],
              "code_sha256": hashlib.sha256(code.encode()).hexdigest(),
              "created": now, "expires": now + JOIN_TTL, "used": False}
    with _locked() as data:
        data["joins"] = [j for j in data["joins"]
                         if not j.get("used") and float(j.get("expires") or 0) > now]
        data["joins"].append(record)
    return dict(record), code


# Returns: The pending joins (not used, not expired).
def joins(*, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    return [dict(j) for j in _read()["joins"]
            if not j.get("used") and float(j.get("expires") or 0) > now]


# Checks that ``code`` is pending join ``jid``'s code (constant time), without spending it.
# Errors: MachineError as spend_join's.
def check_join(jid: str, code: str, *, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    got = hashlib.sha256(str(code or "").encode()).hexdigest()
    for j in _read()["joins"]:
        if j.get("id") != jid:
            continue
        if j.get("used"):
            raise MachineError("this machine's join code was already used")
        if float(j.get("expires") or 0) <= now:
            raise MachineError("this machine's join code has expired; add it again")
        if not hmac.compare_digest(got, str(j.get("code_sha256") or "")):
            raise MachineError("the machine answered with another join code")
        return dict(j)
    raise MachineError("no machine is waiting to join with that code")


# Spends join ``jid`` when ``code`` is its code: once only, and only before it expires.
# Returns: The join's record.
# Errors: MachineError when there is no such join, it is spent or expired, or the code is
#   another (compared in constant time).
def spend_join(jid: str, code: str, *, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    got = hashlib.sha256(str(code or "").encode()).hexdigest()
    with _locked() as data:
        for j in data["joins"]:
            if j.get("id") != jid:
                continue
            if j.get("used"):
                raise MachineError("this machine's join code was already used")
            if float(j.get("expires") or 0) <= now:
                raise MachineError("this machine's join code has expired; add it again")
            if not hmac.compare_digest(got, str(j.get("code_sha256") or "")):
                raise MachineError("the machine answered with another join code")
            j["used"] = True
            j["used_at"] = now
            return dict(j)
    raise MachineError("no machine is waiting to join with that code")


# Withdraws join ``jid`` (the person cancelled adding that machine).
def drop_join(jid: str) -> None:
    with _locked() as data:
        data["joins"] = [j for j in data["joins"] if j.get("id") != jid]
