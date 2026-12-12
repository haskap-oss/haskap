# harness/machines/incus.py
# Purpose: The pinned Incus client (config/toolchains.yaml incus:, installed by
#   harness.machines.install) and how Haskap runs it: always that binary, always with Haskap's
#   own client configuration (INCUS_CONF: its client certificate and its remotes, apart from any
#   incus the person uses themselves), never through a shell, never with a credential in its
#   environment. Also reads an Incus trust token (what it names: the server's certificate
#   fingerprint, its addresses, when it expires) so the server a tunnel reaches is checked
#   against the token before Haskap's certificate is sent its secret.
# Used by: harness.machines.{join,placement,registry}, tests/machines.

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import subprocess
from pathlib import Path

from harness.runtime import toolchains

# The project Haskap's certificate is trusted for on a remote machine (set up there by
# adapters/_shared/machines/prepare_incus.sh); on this PC the incus-user daemon gives each user
# a project of its own (user-<uid>), which Incus picks itself.
PROJECT = "haskap"
# Where a machine's Incus listens: its loopback alone, reached through the SSH tunnel.
REMOTE_API = "127.0.0.1:8443"
# This PC's Incus sockets: the admin one (members of incus-admin) and the per-user one
# (members of incus: each user confined to a project of their own).
LOCAL_SOCKETS = (Path("/var/lib/incus/unix.socket"), Path("/var/lib/incus/unix.socket.user"))
# The name of this PC's own Incus in Haskap's client configuration.
LOCAL_REMOTE = "this-pc"
# The time one client call may take (a step's own run is a session, not a call).
TIMEOUT = 120.0
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")


class IncusError(RuntimeError):
    pass


# Returns: The pinned client's declaration for this machine (its aarch64 build there).
def decl() -> dict:
    d = dict(toolchains.declared().get("incus") or {})
    if toolchains.machine() == "aarch64" and isinstance(d.get("aarch64"), dict):
        d.update(d["aarch64"])
    return d


# Returns: The folder the pinned client is installed in.
def home() -> Path:
    d = decl()
    return toolchains.install_root() / f"incus-{d.get('version', '')}-{toolchains.machine()}"


# Returns: The pinned client when it is installed and its marker is the pinned sha256, else None.
def client() -> Path | None:
    d = decl()
    binary = home() / str(d.get("binary") or "incus")
    if toolchains.is_darwin() or not d.get("version") or not binary.is_file():
        return None
    try:
        marker = (home() / toolchains.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return binary if marker == d.get("sha256") else None


# Returns: Haskap's own client configuration folder (0700), made when missing.
def conf_dir() -> Path:
    from harness.paths import config_dir

    d = config_dir() / "incus"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# Returns: The client's environment: subprocess_env (no credentials), Haskap's INCUS_CONF, no
#   proxy (the API is reached through the tunnel on the loopback), and a fixed locale.
def subprocess_env() -> dict[str, str]:
    from harness.runtime import run_env

    out = run_env.subprocess_env(harness_tools=False)
    for k in [k for k in out if k.lower().endswith("_proxy") or k.startswith("INCUS_")]:
        out.pop(k)
    out["INCUS_CONF"] = str(conf_dir())
    out["LC_ALL"] = "C.UTF-8"
    out["NO_PROXY"] = "127.0.0.1,localhost"
    return out


# Returns: The argv of the pinned client running ``args`` (``binary`` instead of the pinned
#   one only for tests).
# Errors: IncusError when the pinned client is not installed.
def argv(*args: str, binary: Path | None = None) -> list[str]:
    exe = binary or client()
    if exe is None:
        raise IncusError("the pinned Incus client is not installed (./setup.sh install incus)")
    return [str(exe), *[str(a) for a in args]]


# Runs the pinned client with ``args``; ``input`` is given on its standard input.
# Returns: The CompletedProcess (text).
# Errors: IncusError when it is not installed, cannot start, takes longer than ``timeout`` or
#   (with ``check``) fails; its own last line of error is the reason.
def run(*args: str, input: str | None = None, timeout: float = TIMEOUT, check: bool = True,
        binary: Path | None = None) -> subprocess.CompletedProcess:
    cmd = argv(*args, binary=binary)
    try:
        p = subprocess.run(cmd, input=input, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           env=subprocess_env(), check=False)
    except subprocess.TimeoutExpired:
        raise IncusError(f"Incus did not answer in {timeout:g} s ({args[0]})") from None
    except OSError as exc:
        raise IncusError(f"the Incus client could not start: {exc}") from None
    if check and p.returncode != 0:
        raise IncusError(last_line(p.stderr) or f"incus {args[0]} failed (exit {p.returncode})")
    return p


# Returns: The last non-empty line of ``text`` without Incus's "Error: " prefix ("" for none).
def last_line(text: str | None) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1].removeprefix("Error: ")[:300] if lines else ""


# Returns: Whether ``name`` may name a remote or an instance (lower-case, digits, dashes).
def valid_name(name: str) -> bool:
    return bool(_NAME.match(name or ""))


# Returns: The parts of an Incus trust token ("client_name", "fingerprint" of the server's
#   certificate, "addresses", "secret", "expires_at").
# Errors: ValueError for a string that is not a trust token.
def read_token(token: str) -> dict:
    try:
        data = json.loads(base64.b64decode(token.strip(), validate=True))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise ValueError("not an Incus trust token") from None
    if not isinstance(data, dict) or not re.fullmatch(r"[0-9a-f]{64}",
                                                       str(data.get("fingerprint") or "")) \
            or not data.get("secret"):
        raise ValueError("not an Incus trust token")
    return data


# Returns: The usable socket of this PC's own Incus (the admin one when this user may use it,
#   else the per-user one), or None when this PC has no Incus this user can reach.
def local_socket() -> Path | None:
    for sock in LOCAL_SOCKETS:
        try:
            if sock.is_socket() and os.access(sock, os.R_OK | os.W_OK):
                return sock
        except OSError:
            continue
    return None
