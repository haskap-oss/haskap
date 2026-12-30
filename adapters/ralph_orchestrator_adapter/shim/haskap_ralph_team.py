# adapters/ralph_orchestrator_adapter/shim/haskap_ralph_team.py
# Purpose: What Claude Code's helper agents do in a plan or code task of Ralph's started with --teams,
#   read from the record Claude Code keeps of each beside its own session: in the run's outputs,
#   team/<name>.json as a helper starts (what it is asked for), and team/<name>.md once none of them
#   works any more (its last words and its model requests). Haskap's run page follows these files:
#   its graph shows the helpers at work (the adapter's manifest, signals), on every connection, and
#   the person keeps what each one reported.
# Used by: shim/haskap_ralph_build.py (its terminal). Standard library only.

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

# Seconds between two looks.
EVERY = 1.0


# Returns: The JSON object in ``text``, or {}.
def _object(text: str) -> dict:
    try:
        got = json.loads(text)
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


# Returns: What the helper whose record is ``path`` (Claude Code's agent-<id>.jsonl) did so far:
#   {"requests", "words" (the last it wrote), "working"}.
def done(path: Path) -> dict:
    ids, words, working = set(), "", True
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        row = _object(line)
        message = row.get("message")
        if row.get("type") not in ("user", "assistant") or not isinstance(message, dict):
            continue
        if row["type"] == "user":
            working = True
            continue
        ids.add(message.get("id"))
        working = message.get("stop_reason") in (None, "tool_use")
        said = "\n".join(str(b.get("text") or "") for b in message.get("content") or []
                         if isinstance(b, dict) and b.get("type") == "text").strip()
        words = said or words
    return {"requests": len(ids), "words": words, "working": working}


# Follows the helper agents of the sessions named in the file ``record`` (one path of a session's
# transcript a line: adapters/_shared/injail/team_call.py) and writes what they do in ``out``/team.
class Team:

    def __init__(self, record: Path, out: Path) -> None:
        self.record, self.out = record, out / "team"
        self.names: dict[Path, str] = {}
        self.told: dict[Path, int] = {}

    # Returns: The records of every helper so far, those that started first before.
    def helpers(self) -> list[Path]:
        try:
            sessions = self.record.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        found = [m for s in sessions
                 for m in (Path(s.removesuffix(".jsonl")) / "subagents").glob("agent-*.meta.json")]
        return sorted(found, key=lambda p: p.stat().st_mtime)

    # Returns: The file name of the helper ``meta`` is about, its own among them.
    def _named(self, meta: Path, about: dict) -> str:
        name = re.sub(r"[^A-Za-z0-9_-]+", "-", str(about.get("name") or about.get("agentType")
                                                   or "helper")).strip("-")[:60] or "helper"
        n = sum(1 for x in self.names.values() if re.fullmatch(re.escape(name) + r"(-\d+)?", x))
        return f"{name}-{n + 1}" if n else name

    # Looks once; ``last``: the session is over, and a helper that still worked says so.
    def look(self, last: bool = False) -> None:
        now = {}
        for meta in self.helpers():
            about = _object(meta.read_text(encoding="utf-8", errors="replace"))
            if not about:
                continue
            if meta not in self.names:
                self.names[meta] = self._named(meta, about)
                self.out.mkdir(parents=True, exist_ok=True)
                (self.out / f"{self.names[meta]}.json").write_text(json.dumps({
                    "name": self.names[meta], "asked_for": about.get("description") or "",
                    "kind": about.get("spawnedAgentType") or about.get("agentType") or "",
                    "model": about.get("model") or ""}, indent=2), encoding="utf-8")
            now[meta] = (about, done(meta.with_name(
                meta.name.removesuffix(".meta.json") + ".jsonl")))
        if not last and any(did["working"] for _, did in now.values()):
            return
        for meta, (about, did) in now.items():
            if self.told.get(meta) == did["requests"]:
                continue
            self.told[meta] = did["requests"]
            (self.out / f"{self.names[meta]}.md").write_text("\n".join((
                f"# {self.names[meta]}", "", str(about.get("description") or ""), "",
                f"Model requests: {did['requests']}", "",
                *(("It was still working when the terminal was closed.", "")
                  if did["working"] else ()),
                did["words"] or "It said nothing.", "")), encoding="utf-8")

    # Looks every second until ``ended`` is set, then once more.
    def follow(self, ended: threading.Event) -> None:
        while True:
            last = ended.wait(EVERY)
            try:
                self.look(last)
            except OSError:
                pass    # (a record that is being written: the next look reads it)
            if last:
                return
