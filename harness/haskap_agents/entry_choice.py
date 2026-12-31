# harness/haskap_agents/entry_choice.py
# Purpose: What Haskap's planner chooses between entries by, side by side (its compare_entries
#   tool): for each entry what it is best at and when another one is the better choice (its
#   manifest's choose: harness.entries.manifest.Choose), what it needs that takes time, whether it
#   is installed and its accounts are connected, and how long it really took in the person's past
#   runs; and, once for all of them, what is going on now: the runs under way, the steps working
#   on each plan of the person's against how many may, this PC and the machines. Read only: it
#   chooses nothing, and starts nothing. And the needs a plan says no entry fits, checked (unmet).
# Used by: harness.haskap_agents.tools (compare_entries), harness.haskap_agents.planner (unmet),
#   tests/haskap_agents/test_entry_choice.py.
#
# Every number is read where Haskap already keeps it: times from the runs' own records
# (harness.host.step_time), runs from their folders (harness.host.runs, harness.ui.host_runs), a
# plan's places from their lock files (harness.subscription.account_slots), machines as last read
# (harness.haskap_agents.machines_view). What nobody measured is said to be unknown, never guessed.

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from harness.entries import overlaps, registry, support

# The most entries one answer compares (the planner names those of every need of the job in one call),
# and the most of them it is told of without naming them.
MOST = 16
MOST_ADDED = 4
# The most running runs told one by one; the rest are only counted.
MOST_RUNS = 6
# What a past run's time is told to come from (step_time.usual's basis).
_BASIS = {"your runs": "median of {n} of the person's own runs",
          "Haskap's tests": "in Haskap's tests, not on this computer"}


# ------------------------------------------------------------------ one entry

# Returns: How long each entry point of manifest ``m`` a plan may use took: {entry point: "about 12
#   min (median of 3 of the person's own runs)"} for those that were measured, "not measured" for
#   the others, together under "others" when some were; "not measured" when none was. ``root`` is
#   the runs folder, ``model`` the model a step would run on (its own runs count first).
def times_of(m, root: Path | None, model: str = "") -> dict | str:
    from harness.haskap_agents import catalog_view
    from harness.host import step_time

    out, unknown = {}, False
    for ep in catalog_view.plannable(m):
        got = step_time.usual(root, "", m.id, ep.id, model, m)
        if got is None:
            unknown = True
            continue
        out[ep.id] = (f"{step_time.words(got['seconds'])} "
                      f"({_BASIS[got['basis']].format(n=got['runs'])})")
    if not out:
        return "not measured"
    return {**out, **({"others": "not measured"} if unknown else {})}


# Returns: What about manifest ``m`` takes time or room, in short phrases: where it can run, the
#   containers it starts, its memory and its GPU, read from the manifest's own fields, then what
#   its facts add (choose.takes).
def _takes(m) -> list[str]:
    needs = set(m.sandbox.needs)
    out = []
    if not m.compute.local:
        out.append("runs only on a machine the person added, never on this PC")
    if "service-stack" in needs:
        out.append("starts its own services in containers for each run")
    elif needs & {"container-engine", "container-daemon"}:
        out.append("starts containers of its own")
    if m.compute.gpu != "none":
        out.append("needs a GPU" if m.compute.gpu == "required" else "uses a GPU when there is one")
    out.append(f"may use {m.compute.memory_mb / 1024:g} GB of memory")
    return out + list(m.choose.takes if m.choose is not None else ())


# Returns: What the planner compares entry ``e`` by, on ``connection`` (a connection kind, None for
#   none): only what differs between entries, so a field is left out when there is nothing to say.
def row_of(e, connection: str | None, root: Path | None, model: str = "") -> dict:
    from harness.entries import areas
    from harness.entries.manifest import calls_model
    from harness.haskap_agents import catalog_view
    from harness.ui.words import in_english

    m = e.manifest
    points = catalog_view.plannable(m)
    out = {"id": m.id}
    if m.choose is not None:
        out["best_at"] = m.choose.best_at
        out["choose_another"] = {x.entry: x.when for x in m.choose.instead}
    else:
        out["best_at"] = " ".join(m.summary.split())
    out["takes"] = _takes(m)
    out["time"] = times_of(m, root, model)
    free = [p.id for p in points if not calls_model(m, p)]
    if free:
        out["calls_no_model"] = True if len(free) == len(points) else free
    checks = [p.id for p in points if p.check is not None]
    if checks:
        out["acts_as_check"] = checks
    here = catalog_view.install_state(e)
    out["installed"] = here["installed"] or f"no ({here['size']})" + (
        f", {here['installing']}" if here.get("installing") else "")
    missing = [a["name"] for a in catalog_view.accounts_of(m, required=True) if not a["connected"]]
    if missing:
        out["accounts_to_connect"] = missing
    with in_english():
        lic = areas.facts(m)
    if lic["area"] != areas.MAIN:
        out["licence"] = f"{lic['licence_line']}: {lic['allows']}"
    if connection:
        where = "local" if m.compute.local else "machine"
        try:
            why = support.refusal(m, connection, where)
        except ValueError as exc:
            why = str(exc)
        if why:
            out["does_not_work"] = why
    return out


# Returns: The ids to compare when the planner names ``ids``: those listed, in its order, then the
#   ones their facts name as the better choice in some case for the same need, so a near entry it
#   did not think of is compared too; at most MOST_ADDED of those, and MOST in all.
def widened(ids: list[str], manifests: dict) -> list[str]:
    named = list(dict.fromkeys(i for i in ids if i in manifests))[:MOST]
    out, most = list(named), min(MOST, len(named) + MOST_ADDED)
    for i in named:
        m = manifests[i]
        close = set(overlaps.near(m, manifests))
        for x in m.choose.instead if m.choose is not None else ():
            if x.entry in close and x.entry not in out and len(out) < most:
                out.append(x.entry)
    return out


# ------------------------------------------------------------------ what is going on now

# The events _waiting_places reads of a run's record (the log lines are most of it).
_PLACES = ("adapter_control", "adapter_started", "adapter_finished", "host_step")


# Returns: The steps of a run whose records are ``audit`` that wait for a place on a plan, by
#   node: {step id: the plan's name} (harness.entries.run._plan_places).
def _waiting_places(audit: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for r in audit:
        node = str(r.get("state") or r.get("node") or "")
        if r.get("event") == "adapter_control" and r.get("control") == "plan_place":
            out[node] = str(r.get("reason") or "")
        elif r.get("control") == "plan_place_taken" or r.get("event") in (
                "adapter_started", "adapter_finished", "host_step"):
            out.pop(node, None)
    return out


# Returns: The runs under ``root`` that are not over: {"running": [{"run", "steps" (each working
#   now: its entry and machine), "steps_waiting_for_a_plan" ({plan: how many}), "steps_to_come"}],
#   "more_running", "waiting_for_the_person", "paused"}, each only when there is one;
#   {"running": []} when none is.
def runs_now(root: Path | None = None) -> dict:
    from harness.host import estimate, run_files, runs
    from harness.ui import host_runs

    out: dict = {"running": []}
    held = {"waiting": 0, "paused": 0}
    live = []
    for r in runs.list_runs(root):
        if r["state"] == "running":
            live.append(r)
        elif r["state"] in held:
            held[r["state"]] += 1
    for r in live[:MOST_RUNS]:
        folder = Path(r["folder"])
        wf = run_files.read_json(folder / run_files.HOST_DIR / run_files.WORKFLOW)
        machine = {s["id"]: s["machine"] for s in host_runs.flow_of(wf)}
        stages = [s for s in host_runs.stages_of(folder, wf, "running") if s["id"] in machine]
        queued = _waiting_places(estimate._jsonl(folder / "audit.jsonl", events=_PLACES))
        out["running"].append({
            "run": (r["workflow"] or r["goal"] or r["run_id"])[:80],
            "steps": [s["entry"] + (f" on {machine[s['id']]}" if machine[s["id"]] not in (
                "", "local") else "") for s in stages
                if s["state"] == "running" and s["id"] not in queued],
            **({"steps_waiting_for_a_plan": dict(Counter(queued.values()))} if queued else {}),
            "steps_to_come": sum(1 for s in stages if s["state"] == "planned"
                                 and s["id"] not in queued)})
    if len(live) > MOST_RUNS:
        out["more_running"] = len(live) - MOST_RUNS
    if held["waiting"]:
        out["waiting_for_the_person"] = held["waiting"]
    if held["paused"]:
        out["paused"] = held["paused"]
    return out


# Returns: Each plan of the person's a step could run on now, or one is running on: {"name",
#   "steps_now", "steps_at_once" (how many may work on it at once: Settings, Models)}.
#   ``connection`` is the conversation's own, always told when it is a plan.
def plans_now(connection: str | None) -> list[dict]:
    from harness import providers
    from harness.entries import rehost
    from harness.subscription import account_slots

    most, out = account_slots.cap(), []
    for kind, (route, _provider) in rehost.PLANS.items():
        used = account_slots.in_use(account_slots.account_of(route))
        if used or kind == connection:
            out.append({"name": providers.adapter(route).name, "steps_now": used,
                        "steps_at_once": most})
    return out


# Returns: The entries being installed or waiting for it, with how far each is: ["Strix:
#   installing 40%"].
def installs_now() -> list[str]:
    from harness.entries import install_queue

    return [f"{entry}: {j['state']}" + (f" {j['percent']}%" if j.get("percent") is not None else "")
            for entry, j in install_queue.views().items() if j["state"] in ("queued", "installing")]


# Returns: This PC and each machine that can take a step, with what is free there as last read
#   ("free_memory_gb" of this PC: now); a machine that is not ready says why.
def machines_now() -> list[dict]:
    from harness.haskap_agents import machines_view
    from harness.tool_search import worker

    out = []
    for r in machines_view.machines():
        if r["kind"] == "this PC":
            free = worker.available_mb()
            row = {"id": r["id"], "cpus": r["cpus"], "memory_gb": r["memory_gb"],
                   "free_memory_gb": round(free / 1024, 1) if free is not None else "not known"}
        elif not r["ready"]:
            row = {"id": r["id"], "label": r["label"], "not_ready": r["why_not_ready"]}
        else:
            share = r["haskaps_share"] if isinstance(r["haskaps_share"], dict) else {}
            row = {"id": r["id"], "label": r["label"], "cpus": share.get("cpus") or r["cpus"],
                   "memory_gb": share.get("memory_gb") or r["memory_gb"],
                   "free_memory_gb": (r.get("free_now") or {}).get("memory_gb") or "not known",
                   **({"steps_at_once": share["steps_at_once"]} if share.get("steps_at_once") else {})}
        if r.get("gpu") and r["gpu"] != "not known":
            row["gpu"] = True if r["kind"] == "this PC" else r["gpu"]["name"]
        out.append(row)
    return out


# Returns: What is going on through Haskap now: {"runs", "plans", "installing", "machines"}. A
#   part that cannot be read is "not known": never a reason the planner cannot choose.
def now(connection: str | None, root: Path | None = None) -> dict:
    # One part of the answer, or that it is not known.
    def part(read, *args):
        try:
            return read(*args)
        except Exception:  # noqa: BLE001 - see above
            return "not known"

    installing = part(installs_now)
    return {"runs": part(runs_now, root), "plans": part(plans_now, connection),
            **({"installing": installing} if installing else {}), "machines": part(machines_now)}


# ------------------------------------------------------------------ a need nothing fits

# Returns: (the needs of a job no catalog entry fits, as propose_task named them in ``raw`` for a plan
#   of ``steps`` steps, the problems found): each {"need" (in the person's language), "why" (what the
#   nearest entries lack), "step" (the number of the step that does it instead, when one does)}. A
#   plan's task keeps them as "no_entry_fits", left out when every need has its entry.
def unmet(raw, steps: int) -> tuple[list[dict], list[str]]:
    from harness.haskap_agents.tools import NEEDS_MAX

    if raw in (None, []):
        return [], []
    if not isinstance(raw, list) or len(raw) > NEEDS_MAX:
        return [], [f"no_entry_fits is a list of at most {NEEDS_MAX} needs"]
    out, problems = [], []
    for k, x in enumerate(raw, 1):
        x = x if isinstance(x, dict) else {}
        need, why = (" ".join(str(x.get(f) or "").split()) for f in ("need", "why"))
        step = x.get("step")
        if not need or not why or len(need) > 160 or len(why) > 400:
            problems.append(f"no_entry_fits {k} needs a need (at most 160 characters) and why no "
                            "entry fits it (at most 400)")
        elif step is not None and (isinstance(step, bool) or not isinstance(step, int)
                                   or not 1 <= step <= steps):
            problems.append(f"no_entry_fits {k}: the plan has no step {step!r}")
        else:
            out.append({"need": need, "why": why, **({"step": step} if step is not None else {})})
    return out, problems


# ------------------------------------------------------------------ the tool

# Returns: The comparison of the entries ``ids`` on ``connection``: {"entries": [row_of()],
#   "added" (those compared though not named), "now"}, and the names that are no listed entry's.
def compare(ids: list[str], connection: str | None, root: Path | None = None,
            model: str = "") -> tuple[dict, list[str]]:
    from harness.custom_entries import planning

    # (The person's custom entries are compared when they are named, their makers' text apart.)
    own = planning.usable() if any(i.startswith("custom-") for i in ids) else {}
    listed = {**registry.entries(), **own}
    unknown = [i for i in ids if i not in listed]
    these = widened(ids, {i: e.manifest for i, e in listed.items()})
    added = [i for i in these if i not in ids]
    rows = [row_of(listed[i], connection, root, model) for i in these]
    rows = [planning.marked(own[r["id"]], r) if r["id"] in own else r for r in rows]
    return {**({"note": planning.NOTE} if any(i in own for i in these) else {}), "entries": rows,
            **({"added": added} if added else {}), "now": now(connection, root)}, unknown


# compare_entries: the entries near each other, and what is going on now.
# Returns: (the text the agent is told, is_error).
def tool(a: dict, connection: str | None, model: str = "") -> tuple[str, bool]:
    from harness.host import cli

    ids = [str(i).strip() for i in a.get("entries") or [] if str(i).strip()]
    if not ids:
        return "Name the entries to compare, by their ids (list_entries has them).", True
    got, unknown = compare(ids, connection, cli.runs_root(), model)
    if unknown:
        return (f"There is no catalog entry {', '.join(map(repr, unknown))}; call list_entries.",
                True)
    left = [i for i in dict.fromkeys(ids) if i not in {r["id"] for r in got["entries"]}]
    if left:
        got["not_compared"] = left
    return json.dumps(got, ensure_ascii=False, separators=(",", ":")), False
