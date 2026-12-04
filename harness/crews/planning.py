# harness/crews/planning.py
# Purpose: What Haskap knows and checks when it plans in a crew's conversation on its host's
#   Haskap: the crew note given with each turn (who is in the crew, what each person's Haskap can
#   run, the crew's rules), and each plan step's owner (the person whose Haskap runs it): a
#   person in the crew whose Haskap has the step's entry installed, or nobody (the step runs on
#   the host's Haskap). The yes a new plan version needs before it starts is here too
#   (needed_yes), by the crew's "Changing the plan" rule.
# Used by: harness.haskap_agents.conversation (the note), harness.haskap_agents.planner
#   (propose_task: owners), harness.ui.plan_runs (Start waits for the yes), tests/crews.

from __future__ import annotations

from harness.crews import crew as crew_mod
from harness.crews import rules as crew_rules

# The most entry ids of one person's Haskap the note names.
NOTE_ENTRIES = 80


# Returns: (crew record, node) of conversation ``doc`` when it is a crew this Haskap hosts,
#   else (None, None).
def hosted(doc: dict):
    crew = doc.get("crew") if isinstance(doc.get("crew"), dict) else None
    if not crew or crew.get("role") != "host":
        return None, None
    from harness.crews import node as node_mod

    node = node_mod.current()
    if node is None:
        return None, None
    rec = node.place.crew_doc(str(crew.get("id") or ""))
    if not rec or rec.get("role") != "host" or rec.get("state") != "open":
        return None, None
    return rec, node


# Returns: The crew note for conversation ``doc`` (a crew this Haskap hosts), "" otherwise.
def note(doc: dict) -> str:
    rec, node = hosted(doc)
    if rec is None or len(rec.get("members") or []) < 2:
        return ""
    me = node.place.my_id()
    lines = []
    for m in rec["members"]:
        tags = [t for t, on in (("you", m["id"] == me), ("host", m["id"] == rec["host"]),
                                ("lead", m["id"] == rec["lead"])) if on]
        who = m["name"] + (f" ({', '.join(tags)})" if tags else "")
        if m["id"] == me:
            lines.append(f"- {who}: this Haskap; a step with no owner runs here.")
            continue
        info = node.peers.get(m["id"])
        if info is None:
            lines.append(f"- {who}: their Haskap has not said what it can run yet; give them "
                         "a step only when the person asks, and say it is not confirmed.")
            continue
        can = list(info.get("can") or [])
        shown = ", ".join(can[:NOTE_ENTRIES]) + (f" and {len(can) - NOTE_ENTRIES} more"
                                                 if len(can) > NOTE_ENTRIES else "")
        conns = ", ".join(info.get("connections") or []) or "none"
        lines.append(f"- {who}: entries installed: {shown or 'none'}; connections: {conns}.")
    paused = (rec.get("pause") or {})
    pause = (" Everything is paused now." if paused.get("all") else "")
    words = "; ".join(f"{r['name']}: {crew_rules.words(r['key'], rec['rules'].get(r['key'], r['default']))}"
                      for r in crew_rules.RULES)
    return ("[This conversation is a crew, " + rec["name"] + ", that people share, each on "
            "their own Haskap. Who is in it, and what each Haskap can run:\n" + "\n".join(lines)
            + "\nWhen you propose a plan, give each step an owner (a plan step's owner: their "
            "name) whose Haskap has its entry installed, sharing the work out as the people "
            "ask; a step with no owner runs on this Haskap. A step done by a saved agent of "
            "yours, a step on a machine, and a check run here. Each person's "
            "Haskap runs their steps on their own connections and asks them first as they "
            "choose. The crew's rules: " + words + "." + pause + "]\n\n")


# Returns: The member of ``rec`` that ``said`` names (their id, or their whole name, or a first
#   name only one of them has, case ignored), or None.
def member_named(rec: dict, said: str) -> dict | None:
    said = " ".join(str(said or "").split()).lower()
    if not said:
        return None
    members = rec.get("members") or []
    for m in members:
        if said in (m["id"], m["name"].lower()):
            return m
    firsts = [m for m in members if m["name"].split()[0].lower() == said]
    return firsts[0] if len(firsts) == 1 else None


# Checks each raw plan step's "owner" against the crew of conversation ``doc``, and puts the
#   owner on its checked step (``steps``, by number) as {"id", "name", "crew"}: only for a
#   teammate;
#   a step its host owns runs here as any step does.
# Returns: The problems, in Haskap's words ([] when every owner is fine).
def owners(doc: dict, raw_plan, steps: list[dict]) -> list[str]:
    raw = [s for s in raw_plan or [] if isinstance(s, dict)]
    named = [(n, s.get("owner")) for n, s in enumerate(raw, 1)
             if isinstance(s.get("owner"), str) and s["owner"].strip()]
    if not named:
        return []
    rec, node = hosted(doc)
    if rec is None:
        return [("only a crew's conversation on its host's Haskap gives steps owners: leave "
                 "owner out")]
    me = node.place.my_id()
    by_n = {s["n"]: s for s in steps}
    problems = []
    for n, said in named:
        step = by_n.get(n)
        if step is None:
            continue
        m = member_named(rec, said)
        if m is None:
            people = ", ".join(x["name"] for x in rec["members"])
            problems.append(f"step {n}: {said!r} is not in the crew (its people: {people})")
            continue
        if m["id"] == me:
            continue
        if step.get("saved_agent"):
            problems.append(f"step {n}: a saved agent of yours runs on this Haskap, so it "
                            f"cannot be {m['name']}'s step")
            continue
        if raw[n - 1].get("machine"):
            problems.append(f"step {n}: a step on a machine runs from this Haskap; leave its "
                            "owner or its machine out")
            continue
        if step.get("check") is not None:
            problems.append(f"step {n}: a check runs on this Haskap, where the run's copy is; "
                            "leave its owner out")
            continue
        if raw[n - 1].get("model"):
            problems.append(f"step {n}: {m['name']}'s Haskap runs it on their own connection: "
                            "leave its model out")
            continue
        info = node.peers.get(m["id"])
        if info is not None and step.get("entry") not in set(info.get("can") or []):
            problems.append(f"step {n}: {m['name']}'s Haskap does not have {step.get('entry')} "
                            "installed; give it to someone whose Haskap has it, or leave its "
                            "owner out to run it here")
            continue
        step["owner"] = {"id": m["id"], "name": m["name"], "crew": rec["id"]}
    return problems


# Returns: The people of crew ``rec`` whose yes version ``version`` of the plan (its steps
#   ``plan``) needs before it starts, by the crew's "Changing the plan" rule, given the plan run
#   before (``before``: its steps, [] when none ran): everyone; only the lead; or the people it
#   affects (whose steps it adds, changes or takes away, and the lead for a plan where nobody
#   but the host has a step). The person starting it counts as a yes.
def needed_yes(rec: dict, plan: list[dict], before: list[dict]) -> list[str]:
    rule = (rec.get("rules") or {}).get("plan_change", "affected")
    members = [m["id"] for m in rec.get("members") or []]
    if rule == "everyone":
        return members
    if rule == "lead":
        return [rec["lead"]]

    def key(s):
        return (s.get("entry"), s.get("entry_point"), s.get("does"), s.get("agent"))

    old = {key(s): (s.get("owner") or {}).get("id") for s in before or []}
    new = {key(s): (s.get("owner") or {}).get("id") for s in plan or []}
    touched = {o for k, o in new.items() if o and old.get(k, "-") != o}
    touched |= {o for k, o in old.items() if o and new.get(k, "-") != o}
    if not before:
        touched = {o for o in new.values() if o}
    out = [m for m in members if m in touched]
    return out or [rec["lead"]]


# Returns: Whether ``pid`` is a member of crew ``rec`` (a check for the routes).
def is_member(rec: dict, pid: str) -> bool:
    return crew_mod.member(rec, pid) is not None
