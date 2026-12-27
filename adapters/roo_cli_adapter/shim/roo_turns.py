# adapters/roo_cli_adapter/shim/roo_turns.py
# Purpose: Drives one of Roo Code CLI's own headless runs (own_runs.py) in its jail by its
#   documented control stream (--stdin-prompt-stream: a JSON command a line on its input, an
#   event a line on its output):
#   * the task's words are its first command (a new task started, or a message to the one it goes
#     on with), and its input is closed once it said its result, so it has saved its last answer;
#   * its questions (ask_followup_question) go to the person through Haskap
#     (harness.entries.ask_person's socket), and the answer goes back to it as a message. Its
#     print mode has nobody to ask: it takes the first answer Roo Code suggests, and so does this
#     when the person does not answer or this run cannot ask. When it stopped after too many
#     mistakes in a row it asks for guidance, and the person's words are that too.
#   Its events are kept whole in HASKAP_STREAM.
#   python roo_turns.py SPEC -- roo...: SPEC is a JSON file {"command": its first command, "ask":
#   the socket the person is asked through | ""}. It exits as Roo Code does.
# Used by: adapters/roo_cli_adapter/runner.py. Standard library only.

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys

# What it is told when there is neither an answer nor a suggestion.
NOBODY = "Nobody can answer that now. Decide for yourself, and go on."


# Returns: The person's answer to ``question``, or None when none came or this run cannot ask
#   (``where`` is ""). ``choices``: [{"label", "detail"}]; their own words are taken too.
def ask(where: str, question: str, choices: list[dict]) -> str | None:
    if not where:
        return None
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(where)
            s.sendall(json.dumps({"op": "ask", "question": question, "choices": choices,
                                  "other": True}).encode() + b"\n")
            got = b""
            while not got.endswith(b"\n"):
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                got += chunk
        answer = json.loads(got or b"{}")
    except (OSError, ValueError):
        return None
    return str(answer.get("answer") or "") if answer.get("answered") else None


# Returns: What Roo Code is answered for its event ``event``, or None when it asks nothing.
def answer(event: dict, where: str) -> str | None:
    if event.get("type") != "assistant" or not event.get("done"):
        return None
    text = str(event.get("content") or "")
    if event.get("subtype") == "mistake_limit_reached":
        return ask(where, "Roo Code made several mistakes in a row and stopped. How should it go "
                          f"on? {text}", [])
    if event.get("subtype") != "followup":
        return None
    try:
        asked = json.loads(text)
    except ValueError:
        asked = {}
    asked = asked if isinstance(asked, dict) else {}
    suggested = [str(s.get("answer")) for s in asked.get("suggest") or ()
                 if isinstance(s, dict) and s.get("answer")]
    said = ask(where, str(asked.get("question") or text),
               [{"label": s, "detail": ""} for s in suggested])
    return said or (suggested[0] if suggested else NOBODY)


# Runs it. Returns: its exit status.
def main(argv: list[str]) -> int:
    with open(argv[0], encoding="utf-8") as f:
        spec = json.load(f)
    proc = subprocess.Popen(argv[argv.index("--") + 1:], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")

    # Gives it ``command`` (it may have ended: its exit status says so then).
    def send(command: dict) -> None:
        try:
            proc.stdin.write(json.dumps(command) + "\n")
            proc.stdin.flush()
        except (OSError, ValueError):
            pass

    # Closes its input: there is nothing more to say to it.
    def close() -> None:
        try:
            proc.stdin.close()
        except OSError:
            pass

    send(spec["command"])
    with open(os.environ["HASKAP_STREAM"], "w", encoding="utf-8") as kept:
        for line in proc.stdout:
            kept.write(line)
            kept.flush()
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            said = answer(event, spec.get("ask") or "")
            if said is not None:
                send({"command": "message", "requestId": "haskap", "prompt": said or NOBODY})
            elif event.get("type") == "result" or event.get("subtype") == "mistake_limit_reached":
                close()
    close()
    return proc.wait()


if __name__ == "__main__":
    code = main(sys.argv[1:])
    sys.exit(code if code >= 0 else 128 - code)
