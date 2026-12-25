# harness/crews/planning.py
# Purpose: What Haskap knows and checks when it plans in a crew's conversation on its host's
#   Haskap: the crew note given with each turn (who is in the crew, what each person's Haskap can
#   run, the crew's rules), and each plan step's owner (the person whose Haskap runs it): a
#   person in the crew, or nobody (the step runs on the host's Haskap). By the crew's "When
#   someone doesn't have the agent a step needs" rule, a step given to someone whose Haskap
#   doesn't have its entry uses one like it that theirs has (stand_in: a coding agent for a
#   coding agent), or runs where its entry is installed, and nobody waits (the default); or it
#   stays theirs, they are asked to install it, and the step waits for them as the crew's rule
#   says. The yes a new plan version needs before it starts is
#   here too (needed_yes), by the crew's "Approving a new plan" rule, and what the plan card says of
#   the steps waiting for an install (install_waits on the host, mine_to_install on a member's).
# Used by: harness.haskap_agents.conversation (the note), harness.haskap_agents.planner
#   (propose_task: owners), harness.ui.plan_runs (Start waits for the yes), tests/crews.

from __future__ import annotations

import contextlib

from harness.crews import capabilities
from harness.crews import crew as crew_mod
from harness.crews import rules as crew_rules

# The most entry ids of one person's Haskap the note names.
NOTE_ENTRIES = 80
# The catalog groups whose entries stand in for each other, by entry point: any coding agent's
# "change" makes the change its task asks for in the working copy, whichever agent it is. (Other
# groups' entries share entry point names without doing the same thing: ruff's and
# shellcheck's "check" read different languages.)
INTERCHANGEABLE = {"coding-agents": ("change",)}


# Returns: The id of an entry of ``have`` (entry ids) that can do the step that entry ``entry``'s
#   entry point ``point`` does, in its place: an entry of the same INTERCHANGEABLE group with an
#   entry point of the same name, taking the same required inputs and making what that one
#   must make, which Haskap can plan; the first in the catalog's order. "" when none.
def stand_in(entry: str, point: str, have) -> str:
    from harness.entries import registry
    from harness.haskap_agents import catalog_view

    have = set(have or ())
    e = registry.get(entry)
    if e is None or entry in have:
        return ""
    group = e.manifest.group
    if point not in INTERCHANGEABLE.get(group, ()):
        return ""
    ep = next((p for p in e.manifest.entry_points if p.id == point), None)
    if ep is None:
        return ""
    need_in = sorted(i.kind for i in ep.inputs if i.required)
    need_out = {o.kind for o in ep.outputs if o.required}
    for eid, other in registry.entries().items():
        if eid not in have or other.manifest.group != group:
            continue
        op = next((p for p in other.manifest.entry_points if p.id == point), None)
        if (op is None or sorted(i.kind for i in op.inputs if i.required) != need_in
                or not need_out <= {o.kind for o in op.outputs}
                or catalog_view.step_refusal(eid, point)):
            continue
        return eid
    return ""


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


# Returns: (crew record, node) of conversation ``doc`` when it is a crew open on this Haskap
#   (its host's or a member's copy), else (None, None).
def crew_of(doc: dict):
    crew = doc.get("crew") if isinstance(doc.get("crew"), dict) else None
    if not crew:
        return None, None
    from harness.crews import node as node_mod

    node = node_mod.current()
    if node is None:
        return None, None
    rec = node.place.crew_doc(str(crew.get("id") or ""))
    if not rec or rec.get("state") != "open":
        return None, None
    return rec, node


# Returns: The entry ids installed on this Haskap (as its hello says them); None when it cannot
#   say.
def _can(node) -> set[str] | None:
    try:
        can = (node.capabilities() or {}).get("can")
    except Exception:  # noqa: BLE001 - what cannot be read is not known
        return None
    return None if can is None else set(can)


# Returns: The entry ids installed on this Haskap (none when it cannot say).
def _here(node) -> set[str]:
    return _can(node) or set()


# Returns: On the host (crew ``rec``), each step of ``plan`` whose owner's Haskap said it does
#   not have the step's entry, as the plan card says it: [{"n", "entry", "owner": {"id",
#   "name"}, "others": [{"id", "name"}] (members whose Haskap has it, neither its owner nor the
#   host), "here" (this Haskap has it), "stuck" (no one can run it if its owner does not
#   install it), "wait" (the crew's rule, in words) and "after" (what it then does, as a sentence)}].
def install_waits(rec: dict, node, plan: list[dict]) -> list[dict]:
    me = node.place.my_id()
    here = _here(node)
    rules = rec.get("rules") or {}
    out = []
    for s in plan or []:
        owner = s.get("owner") if isinstance(s.get("owner"), dict) else None
        if not owner or owner.get("id") == me or crew_mod.member(rec, owner.get("id")) is None:
            continue
        info = node.peers.get(owner["id"])
        said = capabilities.said_as(s.get("entry"))
        if info is None or said in set(info.get("can") or []):
            continue
        others = [{"id": m["id"], "name": m["name"]} for m in rec["members"]
                  if m["id"] not in (owner["id"], me)
                  and said in set((node.peers.get(m["id"]) or {}).get("can") or [])]
        from harness.crews import runs

        out.append({"n": s.get("n"), "entry": s.get("entry"),
                    "entry_name": runs._entry_name(str(s.get("entry") or "")),
                    "owner": {"id": owner["id"], "name": str(owner.get("name") or "")},
                    "others": others, "here": said in here,
                    "stuck": not others and said not in here,
                    "wait": crew_rules.words_shown("wait_start", rules.get("wait_start", "1h")),
                    "after": crew_rules.says_shown("after_wait",
                                                   rules.get("after_wait", "here"))})
    return out


# Returns: On a member's Haskap (crew ``rec``), the numbers of the steps of ``plan`` that are
#   this Haskap's and whose entry is not installed here.
def mine_to_install(rec: dict, node, plan: list[dict]) -> list[int]:
    me = node.place.my_id()
    here = _can(node)
    if here is None:
        return []
    return [s.get("n") for s in plan or []
            if isinstance(s.get("owner"), dict) and s["owner"].get("id") == me
            and (s["owner"].get("entry") or s.get("entry")) not in here]


# The host gives step ``n`` of version ``version`` of crew ``cid``'s plan to the person ``to``
#   (a member's id; "" or the host's own id runs it on the host's Haskap), as a new version of
#   the plan, said in the crew's chat. Returns: the crew's view.
# Errors: store.CrewsError, said (not the host, no such person, the version not current).
def reown(node, cid: str, version: int, n: int, to: str) -> dict:
    from harness.crews import store
    from harness.haskap_agents import planner
    from harness.haskap_agents.conversation import AgentError

    rec = node.place.crew_doc(cid)
    if not rec or rec.get("role") != "host" or rec.get("state") != "open":
        raise store.CrewsError("Only the crew's host changes who runs a step.")
    owner = None
    if to and to != rec["host"]:
        m = crew_mod.member(rec, to)
        if m is None:
            raise store.CrewsError("Choose someone in the crew.")
        owner = _owned(rec, m, _entry_of(node, rec, n))
        info = node.peers.get(m["id"])
        if info is not None and capabilities.said_as(_entry_of(node, rec, n)) not in set(
                info.get("can") or []):
            owner["needs_install"] = True
    try:
        planner.reown_step(rec["conversation"], version, n, owner, root=node.conversations)
    except AgentError as exc:
        raise store.CrewsError(store.saying_of(exc)) from None
    from harness.ui.words import saying

    with contextlib.suppress(Exception):
        node._crew_line(rec, saying("{name} gave step {n} to {to}'s Haskap: plan version "
                                    "{version}.", name=node.me["name"], n=n,
                                    to=owner["name"] if owner else node.me["name"],
                                    version=version + 1))
    return node.crew_view(cid)


def _entry_of(node, rec: dict, n: int) -> str:
    from harness.crews import chat

    try:
        conv = chat._read(node.conversations, rec["conversation"])
    except (OSError, ValueError):
        return ""
    return str(next((s.get("entry") for s in conv.get("plan") or [] if s.get("n") == n), ""))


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
        # (A custom entry by its id here; one this Haskap does not have is no one's to plan.)
        can = [x for x in map(capabilities.here, info.get("can") or []) if x]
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
            "name), sharing the work out as the people ask, " + _missing_words(rec)
            + " A step with no owner "
            "runs on this Haskap. A step done by a saved agent of "
            "yours, a step on a machine, and a check run here. Each person's "
            "Haskap runs their steps on their own connections and asks them first as they "
            "choose. The crew's rules: " + words + "." + pause + "]\n\n")


# Returns: What the crew note tells Haskap of a step for someone whose Haskap doesn't have its
#   entry, by crew ``rec``'s rule.
def _missing_words(rec: dict) -> str:
    if (rec.get("rules") or {}).get("missing_entry", "use") == "install":
        return ("preferring someone whose Haskap has its entry installed. When the people ask "
                "for someone whose Haskap does not have it, give it to them anyway and tell "
                "them: their Haskap asks them to install it, and the step waits for them as "
                "the crew's rules say.")
    return ("giving a step only to someone whose Haskap has its entry installed: nobody in this "
            "crew is asked to install anything. When the people ask for someone whose Haskap "
            "does not have it, give it to them with an entry like it that their Haskap has (a "
            "coding agent for a coding agent), or else to someone whose Haskap has it, or no "
            "owner, and tell them why. (Haskap does that itself when you don't.)")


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
        step["owner"] = _owned(rec, m, step.get("entry"))
        info = node.peers.get(m["id"])
        if info is None or capabilities.said_as(step.get("entry")) in set(info.get("can") or []):
            continue
        if (rec.get("rules") or {}).get("missing_entry", "use") == "install":
            # Their Haskap without its entry: still theirs. Their Haskap asks them to install
            # it (their yes, their copy of the plan, or the offer itself), and the step waits
            # for them as long as the crew's rule says.
            step["owner"]["needs_install"] = True
            continue
        _without_install(rec, node, step, m, set(info.get("can") or []))
    return problems


# Returns: What a plan's step says of its owner, member ``m`` of crew ``rec``, whose Haskap runs
#   entry ``entry``; a custom entry with its version ("entry"), which their copy of the plan finds
#   it by.
def _owned(rec: dict, m: dict, entry: str) -> dict:
    said = capabilities.said_as(entry)
    return {"id": m["id"], "name": m["name"], "crew": rec["id"],
            **({"entry": said} if capabilities.is_version(said) else {})}


# Step ``step``, given to member ``m`` whose Haskap (its entries ``can``) doesn't have its entry,
#   changed so nobody installs anything or waits: an entry like it that their Haskap has does it
#   (owner["instead_of"]: what it was); else it goes to the host's Haskap when that has the
#   entry, else to another member whose Haskap has it, else to the host's Haskap (whose Start
#   then offers its install, as for any plan). A step that moved says whom it was asked for
#   and where it runs ("asked_for": {"id", "name", "entry_name", "on": {"id", "name"}}).
def _without_install(rec: dict, node, step: dict, m: dict, can: set) -> None:
    from harness.crews import runs
    from harness.entries import registry
    from harness.haskap_agents import catalog_view

    entry = str(step.get("entry") or "")
    sub = "" if step.get("agent") else stand_in(entry, str(step.get("entry_point") or ""), can)
    if sub:
        step["owner"].pop("entry", None)
        step["owner"]["instead_of"] = {"entry": entry, "name": runs._entry_name(entry)}
        step["entry"] = sub
        step["credit"] = catalog_view.credit(registry.get(sub))
        # (Whether it works on the host's connection says nothing of theirs.)
        step.pop("works_here", None)
        return
    me = node.place.my_id()
    step.pop("owner", None)
    step["asked_for"] = {"id": m["id"], "name": m["name"], "entry_name": runs._entry_name(entry),
                         "on": {"id": me, "name": node.me["name"]}}
    said = capabilities.said_as(entry)
    if said in _here(node):
        return
    other = next((x for x in rec["members"] if x["id"] not in (me, m["id"])
                  and said in set((node.peers.get(x["id"]) or {}).get("can") or [])), None)
    if other is not None:
        step["owner"] = _owned(rec, other, entry)
        step["asked_for"]["on"] = {"id": other["id"], "name": other["name"]}


# Returns: The people of crew ``rec`` whose yes version ``version`` of the plan (its steps
#   ``plan``) needs before it starts, by the crew's "Approving a new plan" rule, given the plan run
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
