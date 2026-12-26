# adapters/_shared/injail/session_notes.py
# Purpose: Runs a host agent that reads its turns as stream-json on stdin (Claude Code's
#   `--input-format stream-json`), inside its jail, so that a steering note from the person or
#   Haskap reaches it as a real user turn of its own session, never as tool or hook output it
#   may set aside (harness.entries.steering, injection point "user-turn"). It starts the
#   program with its stdin a pipe and its stdout written whole to the stream file (as
#   `exec "$@" > "$HASKAP_STREAM"` did), gives it the task as the first user message, asks
#   Haskap's risk socket in the jail (HASKAP_RISK_SOCKET, op "notes") for the notes written
#   since, every POLL_S, and gives each as a user message while it works (it takes one at the
#   next point it can, within the turn it is in, or as its next turn). It echoes each message
#   it takes (`--replay-user-messages`: a user message with isReplay); once it has taken every
#   message given and a turn's result follows, with no note waiting, its stdin is closed, so it
#   ends as a one-shot run does; its exit status is this program's. (A program that echoes
#   nothing is done once it has a result for each message given.) As it works it says on its own
#   output, one plain line each, when the program goes on to its next step and when it starts a
#   sub-agent: on the Claude plan nothing else shows Haskap's live graph either.
# Used by: adapters/claude_code_adapter/runner.py (on the Claude plan, where its requests do
#   not pass Haskap's proxy). Standard library only, run with the system python and -I.
#
#   session_notes.py <stream file> <task file> -- <program> <arguments...>

import json
import os
import subprocess
import sys
import threading
import time

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client

POLL_S = 1.0
MAX_ANSWER = 256 * 1024


def _turn(text: str) -> bytes:
    return (json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "text", "text": text}]}}) + "\n").encode()


# Returns: The notes waiting for this step, as the texts to give (each marked by Haskap);
#   [] when none or when the socket cannot be asked (a note then waits for the next ask).
def _notes() -> list:
    where = os.environ.get("HASKAP_RISK_SOCKET", "")
    if not where:
        return []
    try:
        with unix_client.connect(where, 10) as s:
            s.sendall(json.dumps({"op": "notes"}).encode() + b"\n")
            data = b""
            while b"\n" not in data and len(data) < MAX_ANSWER:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except (OSError, ValueError):
        return []
    notes = got.get("notes") if isinstance(got, dict) else None
    return [str(n) for n in notes if isinstance(n, str) and n] if isinstance(notes, list) else []


# Returns: The lines that say what the stream's message ``doc`` begins: the program's own next
#   step once a tool of its has answered (its first: once its session is up), and each
#   sub-agent it starts. [] for anything else, a sub-agent's own messages among them.
def begins(doc) -> list:
    if not isinstance(doc, dict) or doc.get("parent_tool_use_id") or doc.get("isReplay"):
        return []
    if doc.get("type") == "system":
        return ["Choosing its next step"] if doc.get("subtype") == "init" else []
    message = doc.get("message")
    parts = message.get("content") if isinstance(message, dict) else None
    parts = [p for p in parts if isinstance(p, dict)] if isinstance(parts, list) else []
    if doc.get("type") == "user":
        return ["Choosing its next step"] if any(p.get("type") == "tool_result"
                                                 for p in parts) else []
    if doc.get("type") != "assistant":
        return []
    return ["Its sub-agent starts: "
            + " ".join(str((p.get("input") or {}).get("description") or "its part").split())[:120]
            for p in parts if p.get("type") == "tool_use" and p.get("name") in ("Agent", "Task")
            and isinstance(p.get("input") or {}, dict)]


def main() -> int:
    if len(sys.argv) < 5 or sys.argv[3] != "--":
        print("usage: session_notes.py STREAM TASK -- PROGRAM ARGS...", file=sys.stderr)
        return 2
    stream, task, argv = sys.argv[1], sys.argv[2], sys.argv[4:]
    with open(task, encoding="utf-8") as f:
        first = f.read()
    out = open(stream, "wb")
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    # Held while notes are asked for and given, so none is taken once stdin is closed.
    lock = threading.RLock()
    state = {"given": 0, "results": 0, "taken": 0, "echoes": False, "closed": False}

    def give(text: str) -> None:
        with lock:
            if state["closed"]:
                return
            try:
                proc.stdin.write(_turn(text))
                proc.stdin.flush()
                state["given"] += 1
            except (OSError, ValueError):
                state["closed"] = True

    def close() -> None:
        with lock:
            if not state["closed"]:
                state["closed"] = True
                try:
                    proc.stdin.close()
                except OSError:
                    pass

    def poll() -> None:
        with lock:
            if state["closed"]:
                return
            for text in _notes():
                give(text)

    give(first)

    def watch() -> None:
        while proc.poll() is None and not state["closed"]:
            time.sleep(POLL_S)
            poll()

    threading.Thread(target=watch, daemon=True).start()
    for line in iter(proc.stdout.readline, b""):
        out.write(line)
        out.flush()
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        for said in begins(doc):
            print(said, flush=True)
        if isinstance(doc, dict) and doc.get("type") == "user" and doc.get("isReplay") is True:
            with lock:
                state["taken"] += 1
                state["echoes"] = True
        if isinstance(doc, dict) and doc.get("type") == "result":
            with lock:
                state["results"] += 1
                # A note written as it finished goes in as its next turn.
                poll()
                seen = state["taken"] if state["echoes"] else state["results"]
                if seen >= state["given"]:
                    close()
    close()
    code = proc.wait()
    out.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
