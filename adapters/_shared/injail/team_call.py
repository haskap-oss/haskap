# adapters/_shared/injail/team_call.py
# Purpose: The PreToolUse hook of a Claude Code session that leads a team of helper agents under an
#   orchestrator (host_agents.with_team), before it or a helper starts an agent or writes to one: a
#   message goes only to the session that leads or to one of its own agents (never to another
#   session, on this computer or of the person's account), and an agent starts only here (never in
#   the cloud). What one of them then does passes the same checks as the rest of the session.
#   Exit 0 lets the call go; exit 2, with the reason on stderr, refuses it, and so does anything
#   that cannot be read. Each session that starts an agent is noted in the file RECORD (its
#   transcript's path, once), where the orchestrator's program finds what its agents do.
# Used by: adapters/_shared/host_agents.py (with_team). Standard library only, run with the system
#   python and -I: team_call.py RECORD.

import glob
import json
import os
import re
import sys

# What the session that leads is called by its agents.
LEAD = ("main", "team-lead")


# Returns: The names and ids of the agents the session of a hook's ``event`` started: what Claude
#   Code keeps of each beside the session's transcript.
def agents(event: dict) -> set:
    path = str(event.get("transcript_path") or "")
    folder = os.path.dirname(path) if os.path.basename(os.path.dirname(path)) == "subagents" \
        else os.path.join(path.removesuffix(".jsonl"), "subagents")
    out = set()
    for meta in glob.glob(os.path.join(glob.escape(folder), "agent-*.meta.json")):
        out.add(os.path.basename(meta)[len("agent-"):-len(".meta.json")])
        try:
            with open(meta, encoding="utf-8") as f:
                kept = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(kept, dict) and kept.get("name"):
            out.add(str(kept["name"]))
    return out


# Returns: Why the call of ``event`` is refused, or "".
def refusal(event: dict) -> str:
    given = event.get("tool_input")
    if not isinstance(given, dict):
        return "its call could not be read"
    if event.get("tool_name") != "SendMessage":
        return "a helper agent works in this run's sandbox, never in the cloud" \
            if given.get("isolation") not in (None, "", "worktree") else ""
    # (A name may carry the short mark a listing prints after it.)
    to = re.sub(r" \[[^\]]*\]$", "", str(given.get("to") or "").strip())
    if to in LEAD or to in agents(event):
        return ""
    return f"a message goes only to an agent of this session's own team; {to!r} is none"


# Notes the session of a hook's ``event`` in the file ``record``.
def note(event: dict, record: str) -> None:
    path = str(event.get("transcript_path") or "")
    if event.get("tool_name") == "SendMessage" or not path or "\n" in path:
        return
    try:
        with open(record, "a+", encoding="utf-8") as f:
            f.seek(0)
            if path not in f.read().splitlines():
                f.write(path + "\n")
    except OSError:
        pass


def main() -> int:
    try:
        event = json.loads(sys.stdin.read())
        why = refusal(event)
        if not why:
            note(event, sys.argv[1])
    except Exception as exc:    # noqa: BLE001 (whatever it is, the call is not let go)
        why = f"its call could not be read ({type(exc).__name__})"
    if why:
        print(f"Haskap: {why}.", file=sys.stderr)
    return 2 if why else 0


if __name__ == "__main__":
    sys.exit(main())
