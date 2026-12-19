# adapters/_shared/injail/meter_hook.py
# Purpose: A Claude Code hook (PostToolUse and PostToolUseFailure on every tool, Stop,
#   SubagentStop and SessionEnd) that counts the model requests of the session it runs in,
#   its sub-agents' included, for Haskap's meter
#   (harness.entries.meter_service, at the socket it is given): each assistant message's id,
#   usage and model, read from the session's own transcript (the ``transcript_path`` Claude
#   Code hands every hook) and from each of its sub-agents' transcripts (the
#   ``agent_transcript_path`` a SubagentStop names, and every file of the session's
#   ``subagents`` folder beside its transcript). Haskap keeps the count outside the jail, adds
#   only requests it has not counted, never lowers it, and stops the run past its bound, so a
#   sub-agent's requests count against the run's bound exactly as its parent's do.
#   It never blocks or changes anything: it prints nothing and always exits 0.
# Used by: adapters/claude_code_adapter/runner.py. Standard library only, run with the
#   system python and -I.
#   Its native form, haskap-helper (native/helpers/src/meter.rs), does exactly what this does and is started in
#   its place where it is built (injail/helper_bin.py): this script is the reference, and a
#   change here is a change there too (tests/entries/test_native_helpers.py compares them;
#   the binary runs this script instead while they differ).

import glob
import json
import os
import sys

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client

USAGE = ("input_tokens", "output_tokens", "cache_creation_input_tokens",
         "cache_read_input_tokens")


# Adds each assistant message of the transcript at ``path`` to ``seen`` (its id: its usage,
#   the last line's when a message is logged as several) and its model to ``models``.
def tally(path: str, seen: dict, models: set) -> None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return
    for line in lines:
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


# Returns: The transcripts of the session a hook ``event`` came from: its own, the sub-agent's
#   a SubagentStop names, and every sub-agent transcript beside the session's.
def transcripts(event: dict) -> list:
    out = []
    main = str(event.get("transcript_path") or "")
    if main:
        out.append(main)
        stem = main.removesuffix(".jsonl")
        out += sorted(glob.glob(os.path.join(glob.escape(stem), "subagents", "*.jsonl")))
    agent = str(event.get("agent_transcript_path") or "")
    if agent and agent not in out:
        out.append(agent)
    return [p for p in out if os.path.isfile(p)]


# Sends one request to Haskap's meter at ``sock``. Returns: its answer ({} when none).
def ask(sock: str, req: dict) -> dict:
    with unix_client.connect(sock, 20) as s:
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
        session = "".join(c for c in str(event.get("session_id") or "")
                          if c.isalnum() or c in "-_")
        paths = transcripts(event)
        if not session or not paths:
            return 0
        seen: dict = {}
        models: set = set()
        for p in paths:
            tally(p, seen, models)
        if seen:
            ask(meter, {"op": "add", "session": session, "role": "claude-code",
                        "ids": list(seen), "usage": seen, "models": sorted(models)})
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
