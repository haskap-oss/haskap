# adapters/_shared/injail/risk_client.py
# Purpose: Asks Haskap's supervisor, before a command runs, whether it may: one JSON line
#   over the Unix socket bound into the jail (HASKAP_RISK_SOCKET), one JSON line back.
#   Fails closed: no socket, no answer in time, or an answer it cannot read all mean the
#   command does not run.
# Used by: entry shims inside their jails (e.g. adapters/mini_swe_agent_adapter/shim/),
#   under the entry's own Python. Standard library only; imports nothing from Haskap but
#   unix_client beside it.
#   haskap-helper, the native form of the hooks and shells that use it, does what ask() and
#   ask_with_note() do (native/helpers/src/risk.rs): a change here is a change there too
#   (tests/entries/test_native_helpers.py).

from __future__ import annotations

import json
import os
import sys

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client

ENV = "HASKAP_RISK_SOCKET"
MAX_ANSWER = 64 * 1024


# Returns: (allowed, reason) for ``command`` run in ``cwd``. Never raises: every failure
#   is (False, why).
def ask(command: str, cwd: str = "", *, path: str | None = None,
        timeout: float = 90.0) -> tuple[bool, str]:
    where = path or os.environ.get(ENV, "")
    if not where:
        return False, "Haskap's safety check is not reachable from this sandbox."
    try:
        with unix_client.connect(where, timeout) as s:
            s.sendall(json.dumps({"command": command, "cwd": cwd}).encode() + b"\n")
            data = b""
            while b"\n" not in data and len(data) < MAX_ANSWER:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        answer = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except (OSError, ValueError) as exc:
        return False, f"Haskap's safety check did not answer ({type(exc).__name__})."
    if not isinstance(answer, dict) or not isinstance(answer.get("allowed"), bool):
        return False, "Haskap's safety check answered in a shape it does not know."
    return answer["allowed"], str(answer.get("reason") or "")


# Returns: (allowed, reason, note) as ask, with the steering note Haskap's answer carries for
#   the model ("" for none: harness.entries.risk_service gives one only with an allowed
#   command, on a connection whose requests do not pass Haskap's proxy).
def ask_with_note(command: str, cwd: str = "", **kw) -> tuple[bool, str, str]:
    where = kw.pop("path", None) or os.environ.get(ENV, "")
    timeout = kw.pop("timeout", 90.0)
    if not where:
        return False, "Haskap's safety check is not reachable from this sandbox.", ""
    try:
        with unix_client.connect(where, timeout) as s:
            # It can give the model a note: Haskap's answer may carry one.
            s.sendall(json.dumps({"command": command, "cwd": cwd, "notes": True}).encode()
                      + b"\n")
            data = b""
            while b"\n" not in data and len(data) < MAX_ANSWER:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        answer = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except (OSError, ValueError) as exc:
        return False, f"Haskap's safety check did not answer ({type(exc).__name__}).", ""
    if not isinstance(answer, dict) or not isinstance(answer.get("allowed"), bool):
        return False, "Haskap's safety check answered in a shape it does not know.", ""
    note = answer.get("note") if answer["allowed"] else ""
    return answer["allowed"], str(answer.get("reason") or ""), str(note or "")
