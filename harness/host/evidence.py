# harness/host/evidence.py
# Purpose: What a finished step really did, read from Haskap's own records of it and never from what
#   its agent says: whether the project the step was told to use ran (project_ran), and whether the
#   step made what it promised (made). What the records cannot tell is said to be not known.
# Used by: harness.host.subcycle, tests/host/test_subcycle.py.
#
# Whether the project ran, by the kind of catalog entry:
#   * an entry that is a program of its own (own-client), a host agent, and an extracted agent: the
#     project is the program Haskap itself started in the jail, so "yes" once it made a model request
#     or made something, else "not known" (it may have ended before it did anything);
#   * a skill pack is only offered to a host agent, which may leave it alone. "yes" when a tool call in
#     the agent's own record of events, or a command Haskap's risk check or exec guard saw, names the
#     pack: one of its skills, its folder, its programs or its tools' server. "no" only when the agent's record is of a form read here (AGENTS), it has the
#     agent's own turns, none of its tool calls names the pack, and nothing else could have given it
#     the pack's words (its own hooks), or let it work with no such call. Else "not known": Codex keeps no such record of
#     a run, and a host's record that cannot be read proves nothing.

from __future__ import annotations

import contextlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

YES, NO, UNKNOWN = "yes", "no", "not known"
# The host agents whose stream of events, kept in the step's scratch, has each tool call whole.
AGENTS = {"claude-code": "claude-stream.jsonl", "opencode": "opencode-events.jsonl",
          "gemini-cli": "gemini-events.jsonl", "qwen-code": "qwen-events.jsonl",
          "kimi-cli": "kimi-events.jsonl", "copilot-cli": "copilot-events.jsonl",
          "roo-cli": "roo-events.jsonl", "pi": "pi-events.jsonl"}
# What an event of a tool being called is named, in the streams above.
_CALL = re.compile(r"tool[_\-. ]?(?:use|call|execution)|function[_-]?call|command[_-]?execution",
                   re.IGNORECASE)
_RESULT = re.compile(r"result|output|response|complete|end$|finish", re.IGNORECASE)
# The keys of a tool call that hold what came back, not what was asked.
_BACK = frozenset({"output", "result", "results", "response", "content", "aggregated_output",
                   "stdout", "stderr", "error", "metadata"})
MAX_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class Ran:
    ran: str        # YES, NO or UNKNOWN
    why: str        # in plain words, for the run's record


# Returns: Every string in ``v``, but for what a tool gave back.
def _strings(v, depth: int = 0) -> list[str]:
    if isinstance(v, str):
        return [v]
    if depth > 8:
        return []
    if isinstance(v, dict):
        return [s for k, x in v.items() if k not in _BACK for s in _strings(x, depth + 1)]
    if isinstance(v, list):
        return [s for x in v for s in _strings(x, depth + 1)]
    return []


# Returns: What each tool call in event ``e`` asked (its name and arguments, as one text).
def _calls(e, depth: int = 0) -> list[str]:
    if depth > 8:
        return []
    if isinstance(e, list):
        return [c for x in e for c in _calls(x, depth + 1)]
    if not isinstance(e, dict):
        return []
    kind = str(e.get("type") or e.get("event") or e.get("kind") or "")
    if _CALL.search(kind) and not _RESULT.search(kind) \
            or isinstance(e.get("function"), dict) and "arguments" in e["function"]:
        return ["\n".join(_strings(e))]
    return [c for k, v in e.items() if k not in ("output", "result", "tools", "mcp_servers", "skills")
            for c in _calls(v, depth + 1)]


# Returns: (the tool calls of the agent's record at ``path``, whether it holds turns of the agent's).
def tool_calls(path: Path) -> tuple[list[str], bool]:
    calls, turns = [], False
    try:
        if path.is_symlink() or path.stat().st_size > MAX_BYTES:
            return [], False
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                with contextlib.suppress(ValueError, RecursionError):
                    e = json.loads(line)
                    if not isinstance(e, dict) or str(e.get("type")) in ("system", "init", "session"):
                        continue
                    got = _calls(e)
                    calls += got
                    turns = turns or bool(got) or "assistant" in line[:4000] \
                        or str(e.get("type")) in ("text", "result", "message")
    except OSError:
        return [], False
    return calls, turns


# Returns: The commands Haskap's own guards saw run ``run_dir`` run since each record was
#   ``since[record]`` bytes long.
def _guarded(run_dir: Path, since: dict[str, int]) -> list[str]:
    out = []
    for name in ("risk-checks.jsonl", "execve-audit.jsonl"):
        path = Path(run_dir) / name
        with contextlib.suppress(OSError, ValueError), open(path, "rb") as f:
            f.seek(int(since.get(name) or 0))
            for line in f.read(MAX_BYTES).decode("utf-8", "replace").splitlines():
                with contextlib.suppress(ValueError):
                    out.append("\n".join(_strings(json.loads(line))))
    return out


# Returns: How long Haskap's guards' records of run ``run_dir`` are now, before a step begins.
def mark(run_dir: Path) -> dict[str, int]:
    out = {}
    for name in ("risk-checks.jsonl", "execve-audit.jsonl"):
        with contextlib.suppress(OSError):
            out[name] = (Path(run_dir) / name).stat().st_size
    return out


# Returns: (what a tool call of skill pack ``entry`` would name, whether it can be used with none that
#   does: its own hooks may give a host the pack's words unasked).
def _marks_of(entry) -> tuple[list[str], bool]:
    m = entry.manifest
    pack = getattr(m, "pack", None)
    if pack is None:
        return [], True
    names = [str(s.name) for s in getattr(pack, "skills", ()) or ()]
    for table in ("tools", "adapter_tools", "container_tools", "mcp", "remote_mcp"):
        names += list(getattr(pack, table, None) or {})
    for table in ("platform_tools", "platform_adapter_tools"):
        names += [n for t in (getattr(pack, table, None) or {}).values() for n in t]
    names += [str(m.id), *(str(p).rstrip("/").rsplit("/", 1)[-1] for p in getattr(pack, "plugins", ()) or ())]
    names += [str(getattr(p, "name", "") or "") for p in getattr(pack, "own_programs", ()) or ()]
    for folder in (getattr(entry, "source_dir", None), getattr(entry, "install_dir", None)):
        if folder:
            names.append(str(folder))
    # (A pack with hooks, or that is a Python environment or instructions alone, can be used without
    # any call that names it.)
    unasked = bool(getattr(pack, "plugin", None) or getattr(pack, "plugins", ())
                   or getattr(pack, "python", "") or not getattr(pack, "skills", ()))
    return [n for n in dict.fromkeys(names) if len(n) > 1], unasked


# Returns: Whether one of ``names`` is named, as a word of its own, in ``texts``.
def _named(names, texts) -> bool:
    if not names:
        return False
    find = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(n) for n in names) + r")(?![\w-])",
                      re.IGNORECASE)
    return any(find.search(t) for t in texts)


# Returns: Whether the project step ``rec`` was told to use ran.
# Inputs: entry, its catalog entry; kind, "extracted" for an extracted agent, else the entry's kind;
#   host, the host agent that ran it ("" when it is its own); folder, the step's folder; run_dir, the
#   run's; since, mark()'s before it; requests, how many model requests it made; something, whether it
#   made anything.
def project_ran(entry, kind: str, *, host: str, folder: Path, run_dir: Path, since: dict,
                requests: int, something: bool) -> Ran:
    if kind != "skill-pack":
        if requests or something:
            return Ran(YES, "Haskap started the project itself, and it worked")
        return Ran(UNKNOWN, "the project was started, and nothing shows what it did")
    names, unasked = _marks_of(entry)
    if not names:
        return Ran(UNKNOWN, "nothing it does could be told from the agent's own work")
    if _named([*names, "SKILL.md"], _guarded(run_dir, since)):
        return Ran(YES, "a command Haskap saw names it")
    at = AGENTS.get(host)
    calls, turns = tool_calls(Path(folder) / "scratch" / at) if at else ([], False)
    if _named([*names, "SKILL.md"], calls):
        return Ran(YES, "a tool call of the agent's names it")
    if not turns:
        return Ran(UNKNOWN, "the agent leaves no record of its tool calls that Haskap reads")
    if unasked:
        return Ran(UNKNOWN, "the agent may use it without a tool call that names it")
    return Ran(NO, f"none of the agent's {len(calls)} tool calls names it")


# Returns: What the step promised and did not make, in plain words ("" when it made all of it, or
#   promised nothing): a required output, a change to the working copy, or the file it was to write its
#   verdict in.
# Inputs: point, the entry point; rec, the step's record; shared, whether it works in the run's copy;
#   changed, whether that copy changed; verdict, the file its result is read from ("" for none);
#   workspace, where that file would be.
def missing(point, rec: dict, *, shared: bool, changed: bool, verdict: str, workspace: Path) -> str:
    if verdict:
        return "" if (Path(workspace) / verdict).is_file() else "its verdict"
    have = {str(o.get("name")) for o in rec.get("outputs") or ()}
    for p in getattr(point, "outputs", ()) or ():
        if not getattr(p, "required", False):
            continue
        if p.kind in ("files", "candidate"):
            if shared and not changed:
                return "a change to the project"
        elif p.name not in have:
            return str(p.name)
    return ""


__all__ = ("AGENTS", "NO", "UNKNOWN", "YES", "Ran", "mark", "missing", "project_ran", "tool_calls")
