# adapters/gastown_adapter/shim/haskap_gastown_meter.py
# Purpose: A Claude Code hook (PostToolUse and Stop) that Gas Town's adapter gives each of its
#   agents: it reads the model requests of the session it runs in (each assistant message's
#   id, its usage and model) from the session's own transcript (the ``transcript_path`` Claude
#   Code hands every hook), and reports them to Haskap's meter (harness.entries.meter_service,
#   at the socket it is given), which keeps the count outside the jail, adds only requests it
#   has not counted, never lowers or resets the count, and stops the run past its bound. The
#   collaborate program reads the count from there: an interactive session has no turn limit
#   and reports no stream of its own.
#   It never blocks or changes anything: it prints nothing and always exits 0.
# Used by: adapters/gastown_adapter/runner.py (hooks given through
#   adapters/_shared/host_agents.py), shim/haskap_gastown_collaborate.py (reads the records).
#   Standard library only, run with the system python and -I.

import json
import os
import sys

USAGE = ("input_tokens", "output_tokens", "cache_creation_input_tokens",
         "cache_read_input_tokens")


# Returns: {"requests", "usage", "models", "ids"} of the transcript at ``path``: one request
#   per distinct assistant message (its parts are logged as several lines with the same message
#   id), each message's usage counted once (its last line's: "ids" maps each id to it), and the
#   models that answered.
def tally(path: str) -> dict:
    seen: dict[str, dict] = {}
    models: set[str] = set()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            msg = row.get("message") if isinstance(row, dict) else None
            if row.get("type") != "assistant" or not isinstance(msg, dict):
                continue
            key = str(msg.get("id") or row.get("requestId") or row.get("uuid"))
            seen[key] = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
            if isinstance(msg.get("model"), str):
                models.add(msg["model"])
    usage = {k: sum(int(u.get(k) or 0) for u in seen.values()) for k in USAGE}
    return {"requests": len(seen), "usage": usage, "models": sorted(models), "ids": seen}


# Sends one request to Haskap's meter at ``sock``. Returns: its answer ({} when none).
def ask(sock: str, req: dict) -> dict:
    import socket

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(20)
        s.connect(sock)
        s.sendall(json.dumps(req).encode() + b"\n")
        data = b""
        while b"\n" not in data:
            chunk = s.recv(1 << 16)
            if not chunk:
                break
            data += chunk
    return json.loads(data or b"{}")


def main() -> int:
    try:
        meter = sys.argv[1]
        event = json.loads(sys.stdin.read() or "{}")
        session = "".join(c for c in str(event.get("session_id") or "") if c.isalnum() or c in "-_")
        path = str(event.get("transcript_path") or "")
        if not session or not path or not os.path.isfile(path):
            return 0
        got = tally(path)
        ask(meter, {"op": "add", "session": session, "role": os.environ.get("GT_ROLE", ""),
                    "ids": list(got["ids"]), "usage": got["ids"], "models": got["models"]})
    except Exception:  # noqa: BLE001, S110 - a meter never stands in the agent's way
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
