# harness/entries/target.py
# Purpose: The address of the person's own app a step works on (manifest network.target: app: a
#   scanner, a penetration tester, a page check), from the words the person started it with. A run
#   opens exactly that one address, a private one or this computer's included, so it is never read
#   from what an earlier step or an agent wrote: whoever starts the run puts it on the step
#   (harness.host.workflow.EntryNode.target), the person confirms it before the run starts
#   (harness.ui.before_merge, harness.ui.plan_runs), and the step hands it to its entry as its
#   "target" input (harness.entries.step).
# Used by: harness.haskap_agents.planner, workflow_recipes, driving and catalog_view,
#   harness.ui.host_runs, before_merge and plan_runs, harness.crews.runs, harness.entries.step,
#   tests/entries/test_target.py.

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from urllib.parse import urlsplit

# The input of an entry point that takes it.
INPUT = "target"
_URL = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
# A line that names it outright. "url:" does too where the entry point needs a target; where it is
# optional, "url:" lines name public pages.
_NAMED = re.compile(r"^\s*target:\s*(\S+)\s*$", re.MULTILINE | re.IGNORECASE)
_URL_LINE = re.compile(r"^\s*url:\s*(\S+)\s*$", re.MULTILINE | re.IGNORECASE)
# An address given without its scheme, as a person writes their own app's.
_BARE = re.compile(r"(?:localhost|\d{1,3}(?:\.\d{1,3}){3}|\[::1\]):\d{1,5}(?:/\S*)?", re.IGNORECASE)


# Returns: How entry point ``point`` of manifest ``m`` takes the person's app: "required",
#   "optional", or "" (it takes none). A skill pack whose network is a target app takes one in its
#   task, where a run without one has no app to reach.
def takes(m, point) -> str:
    if m is None or point is None or getattr(getattr(m, "network", None), "target", "none") != "app":
        return ""
    port = next((p for p in point.inputs if p.name == INPUT and p.kind == "task"), None)
    if port is not None:
        return "required" if port.required else "optional"
    return "required" if m.pack is not None else ""


# Returns: ``word`` as an http(s) address with a host and a readable port, or "".
def _web(word: str) -> str:
    word = word.strip().rstrip(".,;:!?)]}>\"'") if not word.endswith("]") else word.strip()
    if _BARE.fullmatch(word):
        word = "http://" + word
    try:
        u = urlsplit(word)
        return word if u.scheme.lower() in ("http", "https") and u.hostname and u.port != 0 else ""
    except ValueError:
        return ""


# Returns: Whether address ``url`` is on this computer or a private network.
def _own(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


# Returns: The address entry point ``point`` of ``m`` works on, as ``text`` (the person's words)
#   names it, or "": its "target:" line; where it needs one, else its "url:" line, else an address
#   on this computer or a private network, else the first address.
def address(m, point, text: str) -> str:
    how = takes(m, point)
    if not how:
        return ""
    named = [a for a in map(_web, _NAMED.findall(text or "")) if a]
    if named or how == "optional":
        return named[0] if named else ""
    lines = [a for a in map(_web, _URL_LINE.findall(text or "")) if a]
    found = [a for a in map(_web, _URL.findall(text or "")) if a]
    return next(iter([*lines, *filter(_own, found), *found]), "")


# Returns: The address plan or workflow step ``s`` ({"entry", "entry_point", "does", "target"?}) works
#   on, or "": the one it has, else as its own words name it, else as ``goal`` does (the person's
#   own words of what the plan is for).
def of_step(s: dict, goal: str = "") -> str:
    from harness.entries import registry

    if s.get("target"):
        return _web(str(s["target"]))
    try:
        e = registry.get(str(s.get("entry") or ""))
    except ValueError:
        return ""
    if e is None or s.get("agent") or s.get("saved_agent"):
        return ""
    points = e.manifest.entry_points
    point = next((p for p in points if p.id == s.get("entry_point")), None) \
        if s.get("entry_point") else next(iter(points), None)
    return address(e.manifest, point, str(s.get("does") or "")) or address(e.manifest, point, goal)


# Puts on each entry step of host workflow ``wf`` (as data) that names none the address its own words,
#   else ``words`` (the person's), name.
# Returns: ``wf``.
def fill(wf: dict, words: str = "") -> dict:
    for n in wf.get("nodes") or []:
        if n.get("type") == "entry" and not n.get("target"):
            got = of_step({**n, "does": n.get("task") or n.get("label")}, words)
            if got:
                n["target"] = got
    return wf


# Returns: The addresses the steps of host workflow ``wf`` (as data) open, by the entry that does,
#   a second agent that tries one of them included: {entry id: [address]}.
def opened(wf: dict) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for n in wf.get("nodes") or []:
        if n.get("type") != "entry" or not n.get("target"):
            continue
        race = n.get("race") or {}
        for s in (n, race if race.get("entry") and not race.get("agent") else None):
            entry = str((s or {}).get("entry") or "")
            if entry and of_step({"entry": entry, "entry_point": s.get("entry_point"),
                                  "does": f"target: {n['target']}"}):
                got = out.setdefault(entry, [])
                got += [n["target"]] if n["target"] not in got else []
    return out


# Writes the "target" input of a run of ``point`` of ``m`` into ``folder``: the address ``given``
#   alone where its words have an input of their own, else with the step's words ``text`` after it;
#   those words alone when it needs a target and has no address (Strix reads "target: ." as the
#   working copy).
# Returns: {"target": the file}, or {}.
def files(m, point, given: str, text: str, folder: Path) -> dict[str, Path]:
    how, given = takes(m, point), _web(given)
    if not how or (not given and how == "optional"):
        return {}
    alone = m.pack is not None or any(p.name == "task" for p in point.inputs)
    if not given and alone:
        return {}
    path = Path(folder) / f"{INPUT}.md"
    path.write_text("\n".join(x for x in (given, "" if alone else text) if x) + "\n", encoding="utf-8")
    return {INPUT: path}
