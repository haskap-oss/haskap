# harness/entries/target.py
# Purpose: The address of the person's own app a step works on (manifest network.target: app: a
#   scanner, a penetration tester, a page check), from the words the person started it with. A run
#   opens exactly that one address, a private one or this computer's included, so it is never read
#   from what an earlier step or an agent wrote: whoever starts the run puts it on the step
#   (harness.host.workflow.EntryNode.target), the person confirms it before the run starts
#   (harness.ui.before_merge, harness.ui.plan_runs), and the step hands it to its entry as its
#   "target" input (harness.entries.step).
#   What a text names, and what a step opens, is decided in Rust
#   (harness/platform/shared/native/src/entries/target.rs); this module gives it the steps and what the
#   catalog says of their entries.
# Used by: harness.haskap_agents.planner, workflow_recipes, driving and catalog_view,
#   harness.ui.host_runs, before_merge and plan_runs, harness.crews.runs, harness.entries.step,
#   tests/entries/test_target.py.

from __future__ import annotations

from pathlib import Path

from harness.platform import native

_RULES = native.part("target")

# The input of an entry point that takes it.
INPUT = "target"


# Returns: How entry point ``point`` of manifest ``m`` takes the person's app: "required",
#   "optional", or "" (it takes none). A skill pack whose network is a target app takes one in its
#   task, where a run without one has no app to reach.
def takes(m, point) -> str:
    if m is None or point is None:
        return ""
    inputs = [{"name": p.name, "kind": p.kind, "required": p.required} for p in point.inputs]
    return _RULES.takes(getattr(getattr(m, "network", None), "target", "none"), inputs, getattr(m, "pack", None) is not None)


# Returns: How each entry point of the catalog's ``entries`` (ids) takes the person's app, first point
#   first: {entry id: {entry point id: takes}}, without the ids the catalog does not have.
def _points(entries) -> dict[str, dict[str, str]]:
    from harness.entries import registry

    out = {}
    for entry in entries:
        try:
            e = registry.get(entry)
        except ValueError:
            continue
        if e is not None:
            out[entry] = {p.id: takes(e.manifest, p) for p in e.manifest.entry_points}
    return out


# Returns: Plan or workflow step ``s``, whose words are ``does``, as the rules take one.
def _step(s: dict, does) -> dict:
    return {"target": native.text(s.get("target") or ""), "entry": native.text(s.get("entry") or ""),
            "entry_point": native.text(s.get("entry_point") or ""), "does": native.text(does or ""),
            "agent": bool(s.get("agent") or s.get("saved_agent"))}


# Returns: The address entry point ``point`` of ``m`` works on, as ``text`` (the person's words)
#   names it, or "": its "target:" line; where it needs one, else its "url:" line, else an address
#   on this computer or a private network, else the first address.
def address(m, point, text: str) -> str:
    return _RULES.address(takes(m, point), native.text(text or ""))


# Returns: The address plan or workflow step ``s`` ({"entry", "entry_point", "does", "target"?}) works
#   on, or "": the one it has, else as its own words name it, else as ``goal`` does (the person's
#   own words of what the plan is for).
def of_step(s: dict, goal: str = "") -> str:
    step = _step(s, s.get("does"))
    return _RULES.of_step(step, native.text(goal or ""), {} if step["target"] else _points([step["entry"]]))


# Puts on each entry step of host workflow ``wf`` (as data) that names none the address its own words,
#   else ``words`` (the person's), name.
# Returns: ``wf``.
def fill(wf: dict, words: str = "") -> dict:
    nodes = [n for n in wf.get("nodes") or [] if n.get("type") == "entry" and not n.get("target")]
    steps = [_step(n, n.get("task") or n.get("label")) for n in nodes]
    found = _RULES.fill(steps, native.text(words or ""), _points({s["entry"] for s in steps}))
    for n, got in zip(nodes, found, strict=True):
        if got:
            n["target"] = got
    return wf


# Returns: The addresses the steps of host workflow ``wf`` (as data) open, by the entry that does,
#   a second agent that tries one of them included: {entry id: [address]}.
def opened(wf: dict) -> dict[str, list[str]]:
    steps, given = [], {}
    for n in wf.get("nodes") or []:
        if n.get("type") == "entry" and n.get("target"):
            own, race = _step(n, ""), n.get("race") or {}
            given.setdefault(own["target"], n["target"])
            steps.append({"target": own["target"], "entry": own["entry"], "entry_point": own["entry_point"],
                          "race_entry": native.text(race.get("entry") or ""),
                          "race_point": native.text(race.get("entry_point") or ""),
                          "race_agent": bool(race.get("agent"))})
    found = _RULES.opened(steps, _points({s[k] for s in steps for k in ("entry", "race_entry")}))
    return {entry: [given[t] for t in targets] for entry, targets in found.items()}


# Writes the "target" input of a run of ``point`` of ``m`` into ``folder``: the address ``given``
#   alone where its words have an input of their own, else with the step's words ``text`` after it;
#   those words alone when it needs a target and has no address (Strix reads "target: ." as the
#   working copy).
# Returns: {"target": the file}, or {}.
def files(m, point, given: str, text: str, folder: Path) -> dict[str, Path]:
    how = takes(m, point)
    alone = bool(how) and (m.pack is not None or any(p.name == "task" for p in point.inputs))
    note = _RULES.note(how, native.text(given), native.text(text), alone)
    if not note:
        return {}
    path = Path(folder) / f"{INPUT}.md"
    path.write_text(note, encoding="utf-8")
    return {INPUT: path}
