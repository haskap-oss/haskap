# harness/ui/before_merge.py
# Purpose: Runs the saved workflow a repository's changes go through before they are merged
#   (harness.record.before_merge: "develop in Python, then translate what changed to Rust and audit
#   it"). Once a pull request Haskap opened is ready (its checks passed, no changes asked for), the
#   workflow runs on it once, as a round of its own: from the pull request's head, told that the
#   project's own files stay the source and which of them changed since it last ran, pushing what it
#   makes to the same pull request once the person approves it. Merge and a standing "merge it when
#   it's green" wait until it finished on the head that is merged; a newer head ends a round begun on
#   the older one, and it runs again. It also runs, when the person chose so, on the pull requests
#   they push themselves: those of the connected account, on a branch of the same repository. Those
#   are merged on GitHub, so nothing is held; how each stands is on the Workflows tab.
# Used by: harness.ui.run_finish (the finish card, the watch, the merge), harness.ui.host_runs
#   (publish_step's merge), harness.ui.entries_routes (its routes), harness.ui.server (watch_pushes),
#   harness.ui.notifications_routes (pushed),
#   page/before_merge.js, tests/ui/test_before_merge.py, tests/ui/test_before_merge_ui.py.
#
# Where it stands is kept with the pull request's watch (harness.host.publish WATCH, "before"):
#   {"workflow" (the saved workflow's id), "name", "head" (the commit it is about), "state": next |
#   running | passed | failed | blocked | skipped | handed, "run_id" (its round), "waiting" (the round
#   waits for the person's decision), "why", "confirm" ([{"entry", "name", "text"}]: what the person
#   confirms before a dual-use entry runs)}.
# A round is known by its started.json "before": {"of" (the run whose pull request it is; "" for one
#   the person pushed), "workflow", "name", "head", "number", "url"}.
# Pull requests the person pushed: <host runs>/<window folder>/before-merge-pushes.json
#   {"<owner/name, lower case>#<n>": {"repo", "number", "title", "url", "workflow", "name", "head",
#   "state" (as above, but "passed" and "handed" are both the end of a round that finished), "run_id",
#   "waiting", "why", "confirm", "last" (the commit it last finished on), "bare_at" (when that head was
#   first seen with no checks), "at"}}, for the open ones.
#
# Routes: GET /api/before-merge  {"repos": [{"repo", "path", "protected" (the files a run there may not change, as
#                                 given last)}], "chosen": [{"repo", "workflow", "name",
#                                 "inputs", "pushes", "protected", "missing"}], "pushed": (pushed)}
#         POST /api/before-merge {repo, workflow, inputs, pushes, protected} | {repo, off: true}  {"ok"}
#                                | {repo, protected, press: look}  {"unmatched"}
#                                | {repo, number, press: run {confirmed} | skip}  (press_pushed)
# Its card's presses go through POST /api/entry-runs/<id>/finish (before_run, before_skip).

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from pathlib import Path

from harness.record import before_merge as store
from harness.ui.words import tr

# The phases of a pull request the workflow starts in: green, whether or not GitHub still waits for
# a review (the reviewer then reads what will be merged).
READY = ("ready", "review")
# The phases that end a round under way: what it began on will change or is gone.
OUTDATED = ("failed", "changes", "conflict", "merged", "closed")
# How often a round under way is looked at, and the person's own pull requests are, in seconds.
ROUND_POLL = 5.0
PUSH_POLL = 120.0
# How long a round that is to end is tried again, in seconds: one that is only starting, or whose
# process is just going, can neither be stopped nor turned down yet.
ENDING_FOR = 180.0
PUSHES = "before-merge-pushes.json"
# The most changed files a round's task names (the rest are counted).
MAX_FILES = 40
_LOOKED: dict[str, float] = {}
# One at a time changes what is kept of the person's own pull requests.
_PUSHES_MU = threading.RLock()


# ------------------------------------------------------------------ what is chosen

# Returns: The saved workflow choice ``setting`` names (harness.record.saved_workflows), or None
#   when it was deleted.
def _workflow(setting: dict) -> dict | None:
    from harness.record import saved_workflows

    return next((r for r in saved_workflows.every() if r["id"] == setting.get("workflow")), None)


# Returns: The name of the workflow choice ``setting`` names; a deleted one's as Trash has it.
def name_of(setting: dict) -> str:
    from harness.record import saved_workflows

    rec = _workflow(setting) or saved_workflows.in_trash(str(setting.get("workflow") or ""))
    return str((rec or {}).get("name") or tr("A deleted workflow"))


# Returns: The GitHub repositories the person can choose for: [{"repo", "path"}], the window's
#   project first, then those of their conversations and those already chosen for.
def repositories(state) -> list[dict]:
    from harness.ui import host_runs

    out: dict[str, dict] = {}

    # Lists repository ``full`` at ``path`` once, keeping the first folder known.
    def add(full, path=""):
        if full:
            row = out.setdefault(str(full).lower(), {"repo": str(full), "path": ""})
            row["path"] = row["path"] or str(path or "")

    project = host_runs._project(state)
    if project:
        add(state._origin(project["path"]).get("repo"), project["path"])
    with contextlib.suppress(Exception):     # conversations that cannot be read offer nothing
        from harness.ui import conversation_list

        for c in conversation_list._planner_found(state):
            add(c["repo"], c["workspace"])
    for r in store.every():
        add(r.get("repo"), r.get("path"))
    return list(out.values())


# ------------------------------------------------------------------ whether it can start

# Returns: The catalog's entries, with the person's own ones that ``steps`` name: {id: entry}.
def _entries_of(steps: list[dict]) -> dict:
    from harness.ui import entries_routes

    good, _bad = entries_routes._entries()
    if any(str(s.get("entry") or "").startswith("custom-") for s in steps):
        from harness.custom_entries import registry as custom_registry

        good = dict(good)
        custom_registry.add_to(good, {}, (s["entry"] for s in steps if s.get("entry")))
    return good


# Returns: What the person confirms before the entries of ``steps`` run, those of a second agent that
#   tries one of them included: a dual-use one's own words as they are now, and the addresses of the
#   person's app each opens (``apps``: apps_of): [{"entry", "name", "text"}].
def to_confirm(steps: list[dict], apps: dict[str, list[str]] | None = None) -> list[dict]:
    from harness.haskap_agents import catalog_view

    steps = catalog_view.every_agent(steps)
    good = _entries_of(steps)
    found = [good[i].manifest for i in dict.fromkeys(str(s.get("entry") or "") for s in steps)
             if i in good]
    rows = [{"entry": m.id, "name": m.name, "text": confirm_text(m, (apps or {}).get(m.id))}
            for m in found]
    return [r for r in rows if r["text"]]


# Returns: What the person confirms before the entry of manifest ``m`` runs, "" for nothing: its own
#   words (risk.confirm), and the addresses of their app ``apps`` it opens (harness.entries.target).
# Used by: to_confirm, harness.ui.plan_runs, harness.crews.runs.
def confirm_text(m, apps: list[str] | None = None) -> str:
    own = " ".join(m.risk.confirm.split())
    opens = tr("It opens {address}. Confirm that is your own app, or one you may test.",
               address=", ".join(apps)) if apps else ""
    return " ".join(x for x in (own, opens) if x)


# Returns: The addresses of the person's app the steps ``steps`` (checked) of saved workflow ``rec`` open
#   with its inputs ``values`` ({entry: [address]}); {} when none of its entries takes one.
def apps_of(rec: dict, steps: list[dict], values: list[dict]) -> dict[str, list[str]]:
    from harness.entries import target
    from harness.haskap_agents import catalog_view

    good = _entries_of(catalog_view.every_agent(steps))
    if not any(target.takes(e.manifest, p) for e in good.values() for p in e.manifest.entry_points
               if any(s.get("entry") == e.id for s in catalog_view.every_agent(steps))):
        return {}
    if any("n" not in s for s in steps):
        steps = catalog_view.check_plan(steps)[0]
    return target.opened(_workflow_of(rec, "", values, steps)[0] or {})


# Returns: What starting saved workflow ``rec`` on the project at ``path`` needs, on ``model`` and
#   ``second`` when its steps can use them, on machine ``compute`` when they can run there: {"steps"
#   (checked), "model", "second_model", "compute", "why" (why it cannot start, ""), "confirm" (what
#   the person confirms for each run of a dual-use entry), "connections" (plan_runs.shared_connections'
#   for the steps that call a model; [] when none does), "code" and "files" (whether a step changes
#   code, and works on files at all), "bills" (its web search bills a key), "needs_model"}. ``exact``: on ``model``
#   itself, never another; why it cannot be used is then left to the caller.
def _can_start(rec: dict, path: str, model: str, second: str, compute: str, *,
               exact: bool = False, inputs: dict | None = None) -> dict:
    from harness.entries import manifest as manifest_mod
    from harness.entries import setup, vendor_signins
    from harness.haskap_agents import catalog_view, planner, workflow_recipes
    from harness.ui import entries_routes, host_runs, plan_runs

    out = {"steps": [], "model": "", "second_model": "", "compute": "local", "why": "",
           "confirm": [], "connections": [], "code": False, "files": False, "bills": False,
           "needs_model": False}
    gone = workflow_recipes.missing_agents(rec)
    if gone:
        return {**out, "why": " ".join(gone)}
    steps, problems = catalog_view.check_plan(rec["steps"]
                                              or workflow_recipes.steps_of(rec["workflow"]))
    if problems:
        return {**out, "why": "; ".join(problems)}
    out["steps"] = steps
    out["confirm"] = to_confirm(steps, apps_of(rec, steps, store.filled(rec, inputs)[0]))
    # (Both agents of a step two try.)
    agents = catalog_view.every_agent(steps)
    good = _entries_of(agents)
    models, manifests, why = [], [], []
    for s in agents:
        e = good.get(s["entry"])
        if e is None:
            why.append(tr("{name} is not in the catalog any more.", name=s["entry"]))
            continue
        m = e.manifest
        point = next((p for p in m.entry_points if p.id == (s.get("entry_point") or "")), None)
        out["code"] = out["code"] or bool(point is not None and host_runs._code(point))
        out["files"] = out["files"] or manifest_mod.workspace_of(m, point) != "none"
        if m.id in {x.id for x in manifests}:
            continue
        manifests.append(m)
        if not setup._installed(e):
            why.append(tr("{name} is not installed on this computer.", name=m.name))
        said = vendor_signins.blocker(e)
        if said:
            why.append(said)
        if entries_routes.card(e)["needs_model"]:
            models.append((m, host_runs.connections_for(m)))
    for n in plan_runs.accounts_missing(m.id for m in manifests):
        why.append(tr("Connect {accounts} first: {name} needs it.",
                      accounts=", ".join(a["name"] for a in n["accounts"]), name=n["name"]))
    why += planner.licence_blockers({"plan": steps, "project": {
        "path": path, "name": Path(path).name} if path else None})
    if models:
        out["needs_model"] = True
        out["connections"] = plan_runs.shared_connections(models)
        works = [c["ref"] for c in out["connections"] if c["works"]]
        if exact:
            out["model"] = model if model in works else ""
        elif not works:
            why.append(tr("None of your connections can run every step of it."))
        else:
            out["model"] = model if model in works else works[0]
            two = [o for m, o in models if m.models is not None and m.models.max_connections > 1]
            if second and second != out["model"] and two and all(
                    any(x["ref"] == second and x["works"] for x in o) for o in two):
                out["second_model"] = second
    places = [c["id"] for c in plan_runs.compute_of_plan(manifests) if c["startable"]] \
        if manifests else []
    if manifests and not places:
        why.append(tr("Its steps cannot all run on this computer or on one machine."))
    elif places:
        out["compute"] = compute if compute in places else places[0]
    out["bills"] = bool(host_runs.search_bills(manifests)) if manifests else False
    return {**out, "why": " ".join(why)}


# ------------------------------------------------------------------ its round

# Returns: The project's files changed between commits ``since`` and ``head`` of the repository at
#   ``path``, [] when git cannot say.
def _changed(path: str, since: str, head: str) -> list[str]:
    from harness.runtime import host_git

    if not path or not re.fullmatch(r"[0-9a-f]{40}", since or ""):
        return []
    try:
        got = host_git.run_confined(Path(path), "diff", "--name-only", "--no-ext-diff", "-z",
                                    since, head, persons=True)
    except Exception:  # noqa: BLE001 - files that cannot be listed are not named
        return []
    return [f for f in got.stdout.split("\0") if f] if got.returncode == 0 else []


# Returns: What every step of the workflow is told of the pull request it runs on: number ``n``,
#   ``title``, the files changed (``files``) since it last ran there (``again``) or since its base.
def _goal(n: int, title: str, files: list[str], again: bool) -> str:
    said = f'Pull request #{n}' + (f' ("{title}")' if title else "") + (
        " is about to be merged. You work on a copy that holds its change. Do your step for that "
        "change only, not for the whole project.\n\nThe project's own files are the source, and "
        "they stay so: never replace, move or delete them, or port them away. What you make from "
        "them (a translation to another language, generated code) goes beside them and must behave "
        "as they do, checked against them. Change a source file only to fix a real problem your "
        "step finds in it, and say so.\n\nHaskap checks what you make before the person sees it, "
        "and turns it down unless its tests are in test files of their own (for Rust, in the "
        "crate's tests/ folder, not inside its source files) and it adds no dependency lockfile "
        "(Cargo.lock, uv.lock and such): have .gitignore leave those out. A package it adds must be "
        "a public one from its registry, in a release with no known vulnerability. Haskap runs the "
        "project's tests and, for each Rust crate the change touches, that crate's own (cargo test); "
        "with your change taken out, a test of each must fail.")
    if files:
        more = len(files) - MAX_FILES
        said += ("\n\nThis workflow already ran on an earlier version of the pull request, and "
                 "what it made is in your copy: bring it up to date for the files changed since:"
                 if again else "\n\nThe files it changes:") + "".join(
            f"\n- {f}" for f in files[:MAX_FILES]) + (f"\n- and {more} more" if more > 0 else "")
    return said


# Returns: (the workflow (haskap-host/1) saved workflow ``rec`` runs as here, with ``goal``, its
#   inputs ``values`` and checked ``steps``; why it cannot run, ""). A round may find nothing to
#   change, so no check asks for a change. ``shared``: its steps work in the run's one copy of the
#   project, else each in a folder of its own.
def _workflow_of(rec: dict, goal: str, values: list[dict], steps: list[dict], *,
                 shared: bool = True) -> tuple[dict | None, str]:
    from harness.haskap_agents import planner, workflow_recipes
    from harness.ui import host_runs

    # (The goal can have a pull request's own words in it, which never say what a step may open.)
    task = {"title": rec["name"], "goal": goal, "done_when": list(rec.get("delivers") or []),
            "kill_criteria": list(rec.get("checks") or []), "inputs": values,
            "app": workflow_recipes.inputs_text(values)}
    if rec.get("shape") == "own":
        wf, _sha, problems = workflow_recipes.for_run({"rec": rec, "values": values}, task, steps)
        if wf is None:
            return None, "; ".join(problems)
        for n in wf["nodes"]:
            if n.get("type") == "check":
                n["kinds"] = [k for k in n.get("kinds") or [] if k != "files"]
    else:
        wf = planner.plan_to_workflow(task, steps, shared=shared, code=False,
                                      revisions=host_runs.REVISIONS)
    wf, _sha, problems = planner.checked(wf)
    return wf, "; ".join(problems)


# Starts the workflow choice ``setting`` names as a round on the pull request ``follow`` names
#   (harness.host.publish's follow-up), from commit ``start_ref`` of the project at ``path``: ``of``
#   the run whose pull request it is ("" for one the person pushed), ``source`` that run's
#   started.json (its models, machine, limit and conversation), ``title`` the pull request's,
#   ``files`` what changed, ``again`` whether it ran there before.
# Returns: {"state": "running", "run_id"} or {"state": "blocked", "why", "confirm"}.
def _launch(state, setting: dict, follow: dict, *, path: str, start_ref: str, of: str = "",
            source: dict | None = None, title: str = "", files: list[str] = (),
            again: bool = False, confirmed: list[str] = ()) -> dict:
    from harness.ui import host_runs

    source, rec = source or {}, _workflow(setting)
    if rec is None:
        return {"state": "blocked", "why": tr("It was deleted. Restore it from Trash, or choose "
                                              "another one on the Workflows tab.")}
    values, missing = store.filled(rec, setting.get("inputs"))
    if missing:
        return {"state": "blocked", "why": tr("It asks for {names}. Fill it in on the Workflows "
                                              "tab.", names=", ".join(missing))}
    can = _can_start(rec, path, str(source.get("model") or ""),
                     str(source.get("second_model") or ""),
                     str(source.get("compute") or "local"), inputs=setting.get("inputs"))
    if can["why"]:
        return {"state": "blocked", "why": can["why"]}
    if any(c["entry"] not in confirmed for c in can["confirm"]):
        return {"state": "blocked", "why": "", "confirm": can["confirm"]}
    n = int(follow["number"])
    wf, why = _workflow_of(rec, _goal(n, title, list(files), again), values, can["steps"])
    if wf is None:
        return {"state": "blocked", "why": tr("The workflow cannot run: {problems}", problems=why)}
    new = host_runs.new_run_id()
    ui = host_runs._ui_dir(state, new)
    plan = source.get("plan") if isinstance(source.get("plan"), dict) else {}
    usd = float(source.get("max_usd") or 0) or host_runs.DEFAULT_USD
    follow = {**follow, "may_change_nothing": True}
    record = {"run_id": new, "request_id": "", "entry": can["steps"][0]["entry"],
              "works_on": "project", "model": can["model"], "second_model": can["second_model"],
              "compute": can["compute"], "max_usd": usd, "memory": False,
              "plan": {**({"conversation": plan.get("conversation"),
                           "task_version": plan.get("task_version")}
                          if plan.get("conversation") else {}),
                       "workflow": "before_merge", "title": rec["name"]},
              "follow_up": follow, "start_ref": start_ref,
              "fixes": {"number": n, "kind": "before", "name": rec["name"]},
              "before": {"of": of, "workflow": rec["id"], "name": rec["name"],
                         "head": follow["head_sha"], "number": n, "url": follow.get("url")}}
    if can["confirm"]:
        # What the person confirmed for this run, in the words they were shown.
        record["confirmed"] = {c["entry"]: c["text"] for c in can["confirm"]}
    tests = host_runs.project_test_command(state, path)
    if tests:
        record["test_command"] = tests
    # (What the run that made the pull request may not change, this may not either, with what is set for the workflow.)
    record.update(host_runs.may_not_change(path, ("pull_request", source.get("protected") or [] if of else None),
                                           ("workflow", setting.get("protected"))))
    try:
        host_runs._write(ui / "started.json", {**record, "at": time.time(), "prepared": False})
        host_runs._write(ui / "workflow.json", wf)
    except OSError as exc:
        return {"state": "blocked", "why": tr("The run could not be prepared: {error}.",
                                              error=type(exc).__name__)}
    code, out = host_runs.launch(
        state, new, record, model=can["model"] or host_runs.NO_MODEL, usd=usd,
        goal=f"{rec['name']} before #{n} is merged"[:200], repo=path, second=can["second_model"],
        machine="" if can["compute"] in ("local", "this_pc") else can["compute"],
        test_command=tests,
        # (No ``asked``: its steps are told the title and the files of the pull request, which others wrote.)
        extra=("--start-ref", start_ref, "--follow-up", json.dumps(follow)))
    if code != 202:
        return {"state": "blocked", "why": str(out.get("error") or tr("It did not start."))}
    if plan.get("conversation"):
        with contextlib.suppress(Exception):    # the round runs even when it is not recorded
            from harness.haskap_agents import planner

            planner.record_run(str(plan["conversation"]), {
                "run_id": new, "at": time.time(), "folder": str(host_runs.root_of(state) / new),
                "task_version": plan.get("task_version"), "workflow": rec["name"],
                "connection": can["model"], "max_usd": usd, "works_on": "project",
                "memory": False, "fixes": n, "before_merge": rec["name"]})
    return {"state": "running", "run_id": new}


# Returns: A run's started.json as this window keeps it, {} when it cannot be read.
def _started(state, rid: str) -> dict:
    from harness.ui import host_runs

    got = host_runs._read(host_runs._ui_dir(state, rid) / "started.json") if rid else None
    return got if isinstance(got, dict) else {}


# Returns: What run ``rid``'s record says of the pull request it runs the workflow before (its
#   started.json "before"), or {} for any other run.
def round_of(state, rid: str) -> dict:
    got = _started(state, rid).get("before")
    return got if isinstance(got, dict) else {}


# Returns: How round ``rid`` goes: {"state": running (with "waiting": it waits for the person) |
#   passed (finished, nothing to change) | handed (it pushed to the pull request) | failed, "why"}.
def _round(state, rid: str) -> dict:
    from harness.host import needs_you
    from harness.ui import host_runs, run_finish

    folder = host_runs.run_dir(state, rid)
    if folder is None:
        if host_runs._busy(rid) or time.time() - float(_started(state, rid).get("at") or 0) < 60:
            return {"state": "running", "waiting": False}
        return {"state": "failed", "why": tr("It did not start.")}
    if run_finish._pr_rec(folder) is not None:
        return {"state": "handed"}
    d = host_runs._describe(folder) or {}
    st, status = d.get("state"), d.get("status") or {}
    if host_runs._busy(rid) or st in ("running", "starting", "waiting", "paused") or d.get("applied"):
        return {"state": "running", "waiting": st == "waiting" or bool(d.get("applied"))}
    if st != "ended":
        return {"state": "failed", "why": tr("It stopped before it finished.")}
    if run_finish._last_decision(folder) == "reject":
        why = run_finish._approval_not_applied(folder)
        return {"state": "failed", "why": why or tr("You rejected what it made.")}
    if status.get("outcome") == "completed":
        return {"state": "passed", "why": ""}
    why = needs_you.reasons(folder) or [str(status.get("detail") or "")]
    return {"state": "failed", "why": str(why[0])[:300]}


# Ends round ``rid``, begun on a head that is no longer the one to merge (or no longer wanted): a
#   running one is stopped, one that waits for the person is turned down, and its card says why.
#   ``over``: nothing asks for it any more (merged, closed, skipped or no longer chosen), so it does not
#   run again.
def _end(state, rid: str, *, over: bool = False) -> None:
    from harness.ui import run_finish

    if not rid or _round(state, rid)["state"] != "running":
        return
    run_finish._set_intent(state, rid, outdated=True, over=over)
    if not _end_now(state, rid) and ENDING_FOR:
        threading.Thread(target=_keep_ending, args=(state, rid), name=f"end-{rid}", daemon=True).start()


# Stops round ``rid`` or turns it down, whichever it can take now.  Returns: True when it is at its end
#   (or paused: nothing of it is at work, and only the person takes it on).
def _end_now(state, rid: str) -> bool:
    from harness.ui import host_runs

    if _round(state, rid)["state"] != "running":
        return True
    code, v = host_runs.view(state, rid)
    if code != 200 or v.get("state") == "paused":
        return True
    if (v.get("can") or {}).get("stop"):
        host_runs.stop(state, rid)
    elif (v.get("can") or {}).get("decide"):
        host_runs.decide(state, rid, {"decision": "reject"})
    return False


# _end_now again every second until round ``rid`` is at its end, for ENDING_FOR seconds.
def _keep_ending(state, rid: str) -> None:
    until = time.time() + ENDING_FOR
    while time.time() < until:
        time.sleep(1)
        with contextlib.suppress(Exception):    # a record half written: read again
            if _end_now(state, rid):
                return


# Goes on ending the rounds that Haskap was ending when its server last stopped (the newest 50 runs).
def _end_left_over(state) -> None:
    from harness.host import runs
    from harness.ui import host_runs, run_finish

    for r in runs.list_runs(host_runs.root_of(state))[:50]:
        intent = run_finish._intent(state, r["run_id"])
        if intent.get("outdated") and round_of(state, r["run_id"]):
            _end(state, r["run_id"], over=bool(intent.get("over")))


# ------------------------------------------------------------------ a pull request's gate

# Returns: The commit run ``rid``'s pull request had when the workflow last finished on it, before
#   what changed since, and whether it did: walks back the rounds that pushed to the pull request;
#   else the commit its first run began from.
def _since(state, rid: str) -> tuple[str, bool]:
    from harness.host import publish
    from harness.ui import host_runs

    base, seen = "", set()
    while rid and rid not in seen:
        seen.add(rid)
        folder = host_runs.run_dir(state, rid)
        if folder is None:
            break
        applied = host_runs._read(folder / "host" / "applied.json") or {}
        if base and (round_of(state, rid) or (publish.watched(folder).get("before") or {}).get(
                "state") == "passed"):
            return str(applied.get("commit") or base), True
        base = str(applied.get("base") or base)
        rid = str((_started(state, rid).get("follow_up") or {}).get("run_id") or "")
    return base, False


# Starts the workflow on run ``rid``'s pull request ``pr`` as watched (``watch``).
# Returns: ``old`` (what the watch says of it) with where it stands now.
def _begin(state, rid: str, folder: Path, pr: dict, watch: dict, setting: dict, old: dict,
           confirmed: list[str] = ()) -> dict:
    from harness.ui import host_runs

    applied = host_runs._read(folder / "host" / "applied.json") or {}
    commit, path = str(applied.get("commit") or ""), str(applied.get("repo") or "")
    since, again = _since(state, rid)
    follow = {"run_id": rid, "repo": pr.get("repo"), "branch": pr.get("branch"),
              "number": int(pr["number"]), "url": pr.get("url"), "head_sha": pr.get("head_sha"),
              "base_branch": watch.get("base") or pr.get("base")}
    got = _launch(state, setting, follow, path=path, start_ref=commit, of=rid,
                  source=_started(state, rid), title=str(pr.get("title") or ""),
                  files=_changed(path, since, commit), again=again, confirmed=confirmed)
    keep = {k: old.get(k) for k in ("workflow", "name", "head")}
    return {**keep, "waiting": False, "why": "", **got}


# Brings the workflow before the merge of run ``rid``'s pull request ``pr`` up to what GitHub said
#   last (``watch``, changed in place: "before", and "phase" once its round pushed there): starts it
#   once the pull request is ready, reads its round, ends one whose head moved. Called under the
#   run's lock (harness.ui.run_finish.poll).
def follow(state, rid: str, folder: Path, pr: dict, watch: dict) -> None:
    setting, old = store.of(str(pr.get("repo") or "")), dict(watch.get("before") or {})
    if setting is None:
        if old.get("state") == "running":
            _end(state, old.get("run_id"), over=True)
        watch.pop("before", None)
        return
    head, phase = str(pr.get("head_sha") or ""), str(watch.get("phase") or "")
    if old.get("head") != head or old.get("workflow") != setting["workflow"]:
        if old.get("state") == "running":
            _end(state, old.get("run_id"))
        # (The round that pushed this head was the workflow itself.)
        mine = round_of(state, rid).get("workflow") == setting["workflow"]
        old = {"workflow": setting["workflow"], "head": head, "state": "passed" if mine else "next"}
    old["name"] = name_of(setting)
    if old["state"] in ("running", "failed") and old.get("run_id"):
        old.update({"why": "", **_round(state, old["run_id"])})
    moved = str(watch.get("pr_head") or head) != head
    # (The person pushed on top, and the round on what they pushed has finished: it goes on from there.)
    newer = _kept(state).get(_key(str(pr.get("repo")), int(pr["number"]))) or {} if moved else {}
    if newer.get("state") in ("handed", "passed") and newer.get("run_id") not in ("", None, rid):
        if old["state"] == "running":
            _end(state, old.get("run_id"))
        old.update(state="handed", run_id=newer["run_id"], waiting=False, why="")
    if old["state"] == "handed":
        watch.update(phase="fixing", fix_run=old["run_id"])
    elif old["state"] == "running" and (phase in OUTDATED or moved):
        _end(state, old["run_id"], over=phase in ("merged", "closed"))
        old.update(state="next", run_id="")
    elif phase in READY and not moved and (
            old["state"] == "next" or (old["state"] == "blocked" and not old.get("confirm"))):
        old = _begin(state, rid, folder, pr, watch, setting, old)
    watch["before"] = old


# Returns: Whether run ``rid``'s round (its ``watch``) has moved on since the watch was written, looked
#   at every ROUND_POLL seconds while it runs: the pull request is then read at once.
def moved_on(state, rid: str, watch: dict, now: float) -> bool:
    b = watch.get("before") or {}
    if b.get("state") != "running" or now - _LOOKED.get(rid, 0) < ROUND_POLL:
        return False
    _LOOKED[rid] = now
    got = _round(state, str(b.get("run_id") or ""))
    return got["state"] != "running" or bool(got.get("waiting")) != bool(b.get("waiting"))


# Returns: The name of the workflow that has yet to finish on pull request ``pr``'s head (``watch``: as
#   watched) before it is merged, or "" when none does.
def holds(pr: dict, watch: dict) -> str:
    setting = store.of(str(pr.get("repo") or ""))
    if setting is None:
        return ""
    b = watch.get("before") or {}
    done = b.get("head") == pr.get("head_sha") and b.get("workflow") == setting["workflow"] \
        and b.get("state") in ("passed", "skipped")
    return "" if done else name_of(setting)


# Returns: What the finish card says of it: {"name", "state", "run_id", "waiting", "why", "confirm"},
#   or None when none is chosen.
def card(pr: dict, watch: dict) -> dict | None:
    setting = store.of(str(pr.get("repo") or ""))
    if setting is None:
        return None
    b = watch.get("before") or {}
    if b.get("head") != pr.get("head_sha") or b.get("workflow") != setting["workflow"]:
        b = {"state": "next"}
    return {"name": name_of(setting), "state": b.get("state") or "next",
            "run_id": str(b.get("run_id") or ""), "waiting": bool(b.get("waiting")),
            "why": str(b.get("why") or ""), "confirm": list(b.get("confirm") or [])}


# The card's Run it again and Confirm and run it (``skip`` False; ``confirmed``: the entries the person
#   confirmed), or Skip it this time, for the pull request run ``rid`` watches or is a round of.
# Returns: (status, body).
def press(state, rid: str, *, skip: bool, confirmed: list[str] = ()) -> tuple[int, dict]:
    from harness.host import publish
    from harness.ui import run_finish

    rid = round_of(state, rid).get("of") or rid
    with run_finish._run_lock(rid):
        folder = run_finish._folder(state, rid)
        pr = run_finish._pr_rec(folder) if folder is not None else None
        setting = store.of(str((pr or {}).get("repo") or ""))
        if pr is None or setting is None:
            return 404, {"error": tr("No workflow runs before this is merged.")}
        watch = publish.watched(folder)
        old = {**(watch.get("before") or {}), "workflow": setting["workflow"],
               "head": pr.get("head_sha"), "name": name_of(setting)}
        if skip:
            _end(state, old.get("run_id"), over=True)
            old = {**old, "state": "skipped", "why": "", "confirm": []}
        elif old.get("state") == "running":
            return 409, {"error": tr("It is already running.")}
        elif watch.get("phase") not in READY:
            return 409, {"error": tr("It runs once GitHub's checks have passed.")}
        else:
            old = _begin(state, rid, folder, pr, watch, setting, old, confirmed)
        watch.update(before=old, next_at=0)
        run_finish._write(folder / "host" / publish.PUBLISH / publish.WATCH, watch)
    run_finish.ensure(state, rid)
    if old["state"] == "blocked":
        return 409, {"error": old["why"] or tr("Confirm it first.")}
    return (202, {"run_id": old["run_id"]}) if not skip else (
        200, {"ok": True, "words": tr("Skipped this time.")})


# Has the watch of round ``old_rid``'s pull request follow ``new_rid``, the round started again in its
#   place (harness.ui.run_finish.relaunch).
def again(state, old_rid: str, new_rid: str) -> None:
    from harness.host import publish
    from harness.ui import run_finish

    rid = str(round_of(state, old_rid).get("of") or "")
    if not rid:
        # (A round on a pull request the person pushed.)
        with _PUSHES_MU:
            kept = _kept(state)
            for was in kept.values():
                if was.get("run_id") == old_rid:
                    was.update(state="running", run_id=new_rid, why="", waiting=False, at=time.time())
                    _keep(state, kept)
        return
    folder = run_finish._folder(state, rid)
    if folder is None:
        return
    with run_finish._run_lock(rid):
        watch = publish.watched(folder)
        b = watch.get("before") or {}
        if b.get("run_id") == old_rid:
            watch["before"] = {**b, "state": "running", "run_id": new_rid, "why": "",
                               "waiting": False}
            run_finish._write(folder / "host" / publish.PUBLISH / publish.WATCH, watch)
    run_finish.ensure(state, rid)


# ------------------------------------------------------------------ pull requests the person pushed

# Returns: Where this window keeps what it did with the person's own pull requests.
def _pushes_file(state) -> Path:
    from harness.ui import host_runs

    return host_runs.root_of(state) / host_runs.UI_DIR / PUSHES


# Returns: What is kept of the person's own pull requests, by _key ({} when it cannot be read).
def _kept(state) -> dict[str, dict]:
    from harness.ui import host_runs

    got = host_runs._read(_pushes_file(state))
    return {k: v for k, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}


# Keeps ``kept`` (as _kept gives it).
def _keep(state, kept: dict[str, dict]) -> None:
    from harness.host import run_files

    run_files.write_json(_pushes_file(state), kept)


# Returns: The key pull request ``n`` of repository ``full`` is kept under.
def _key(full: str, n: int) -> str:
    return f"{full.lower()}#{n}"


# Returns: The person's own pull requests the workflow is for, as the Workflows tab and the notices
#   say them: [{"repo", "number", "title", "url", "workflow", "name", "state", "run_id", "waiting",
#   "why", "confirm"}].
def pushed(state) -> list[dict]:
    out = []
    for was in _kept(state).values():
        setting = store.of(str(was.get("repo") or ""))
        if setting is None or not setting.get("pushes") or setting["workflow"] != was.get("workflow"):
            continue
        out.append({"repo": was["repo"], "number": int(was["number"]),
                    "title": str(was.get("title") or ""), "url": str(was.get("url") or ""),
                    "workflow": was["workflow"], "name": name_of(setting),
                    "state": str(was.get("state") or "next"), "run_id": str(was.get("run_id") or ""),
                    "waiting": bool(was.get("waiting")), "why": str(was.get("why") or ""),
                    "confirm": list(was.get("confirm") or [])})
    return out


# Returns: The commits Haskap's own runs put on pull requests of repository ``full``: {(number,
#   commit)}, whatever became of them; one a run is pushing now is named before it is pushed, with
#   number 0 while its pull request is not opened yet.
def _own_heads(state, full: str) -> set[tuple[int, str]]:
    from harness.host import publish, runs
    from harness.ui import host_runs, run_finish

    out: set[tuple[int, str]] = set()
    for r in runs.list_runs(host_runs.root_of(state))[:200]:
        folder = Path(r["folder"])
        records = publish.journal(folder)
        opened = [x for x in records if x.get("event") == "pr_opened"]
        out |= {(int(x["number"]), str(x.get("head_sha") or "")) for x in opened
                if str(x.get("repo") or "").lower() == full.lower()}
        if opened or not records:
            continue
        fu = publish.follow_up_of(host_runs._read(folder / "host" / "run.json") or {})
        if fu or run_finish._intent(state, r["run_id"]).get("open_pr"):
            out |= {(int((fu or {}).get("number") or 0), str(x.get("final_commit") or ""))
                    for x in records if x.get("event") == "prepared"}
    return out


# Runs the workflow on the person's own ready pull requests: for each repository chosen with
#   ``pushes``, the open ones of the connected account on a branch of that repository, not drafts,
#   whose head no run of Haskap's made; once for each head. A round under way ends when its pull
#   request has a newer head, is no longer ready or open, or the choice changed. A repository GitHub
#   does not answer for is looked at next time.
def look_at_pushes(state) -> None:
    from harness.github.client import GitHubError
    from harness.ui import run_finish

    with _PUSHES_MU:
        kept = _kept(state)
        for key, was in list(kept.items()):
            r = store.of(str(was.get("repo") or ""))
            if r is None or not r.get("pushes") or r["workflow"] != was.get("workflow"):
                if was.get("state") == "running":
                    _end(state, was.get("run_id"), over=True)
                del kept[key]
                _keep(state, kept)
        rows = [r for r in store.every() if r.get("pushes") and r.get("path")
                and Path(r["path"]).is_dir()]
        if not rows:
            return
        client, token = run_finish._github(state)
        me = client.viewer().login
        for r in rows:
            with contextlib.suppress(GitHubError):
                _look_at(state, client, token, me, r, kept)


# Looks at the person's own pull requests of the repository choice ``setting`` is for, on the account
#   ``me`` (see look_at_pushes); ``kept`` is changed in place, and kept after each.
def _look_at(state, client, token: str, me: str, setting: dict, kept: dict[str, dict]) -> None:
    full = str(setting["repo"])
    items = client.open_pulls(full)
    # (Read after GitHub's list, so a commit Haskap pushed meanwhile is known as its own.)
    own = _own_heads(state, full)
    listed = set()
    for item in items:
        n, head = int(item.get("number") or 0), str((item.get("head") or {}).get("sha") or "")
        where = str(((item.get("head") or {}).get("repo") or {}).get("full_name") or "")
        if (item.get("user") or {}).get("login") != me or where.lower() != full.lower():
            continue
        key = _key(full, n)
        listed.add(key)
        was = kept.get(key)
        if (n, head) in own or (0, head) in own:
            if was is not None:
                kept[key] = {**was, "last": head, "waiting": False,
                             **(_round(state, was["run_id"]) if was.get("state") == "running" else {})}
                _keep(state, kept)
            continue
        kept[key] = _look_at_one(state, client, token, setting, item, was or {})
        _keep(state, kept)
    for key in [k for k in kept if k.startswith(full.lower() + "#") and k not in listed]:
        # (GitHub lists the newest 100: one it left out is asked for.)
        if client.pull(full, int(kept[key]["number"])).get("state") != "open":
            if kept[key].get("state") == "running":
                _end(state, kept[key].get("run_id"), over=True)
            del kept[key]
            _keep(state, kept)


# Brings the workflow on the person's own open pull request ``item`` (GitHub's) up to its head: ``was``
#   is what was kept of it.
# Returns: What to keep of it.
def _look_at_one(state, client, token: str, setting: dict, item: dict, was: dict) -> dict:
    from harness.github.publishing import read_pr
    from harness.ui import run_finish

    head = str(item["head"]["sha"])
    if was.get("head") != head:
        if was.get("state") == "running":
            _end(state, was.get("run_id"))
        was = {"head": head, "state": "next", "last": was.get("last") or ""}
    now = {**was, "repo": str(setting["repo"]), "number": int(item["number"]),
           "title": str(item.get("title") or ""), "url": str(item.get("html_url") or ""),
           "workflow": setting["workflow"], "name": name_of(setting)}
    if now["state"] in ("running", "failed") and now.get("run_id"):
        now.update({"why": "", "waiting": False, **_round(state, now["run_id"])})
    if now["state"] in ("passed", "handed"):
        now["last"] = head
    begins = now["state"] == "next" or (now["state"] == "blocked" and not now.get("confirm"))
    if now["state"] != "running" and (not begins or item.get("draft")):
        return now
    read = read_pr(client, now["repo"], now["number"])
    phase, _pre = run_finish.phase_of(read, head)
    if now["state"] == "running":
        if phase in OUTDATED:
            _end(state, now["run_id"])
            now.update(state="next", run_id="", waiting=False)
        return now
    if phase not in READY:
        return now
    if read["checks"]["state"] == "none":
        now["bare_at"] = now.get("bare_at") or time.time()
        if time.time() - now["bare_at"] < run_finish.CHECKS_APPEAR:
            return now
    return {**now, "confirm": [], "why": "", "run_id": "", "waiting": False, "at": time.time(),
            **_begin_push(state, setting, item, token, last=str(now.get("last") or ""))}


# Returns: How a round on a pull request the person pushed runs, no run of theirs being behind it, as
#   _launch's ``source``: as the last run they started on the project at ``path`` ({"model",
#   "second_model", "compute", "max_usd"}); else on the model of their last conversation there, or
#   anywhere ({"model"}); {} when there is none.
def _as_before(state, path: str) -> dict:
    from harness.haskap_agents import conversation
    from harness.host import runs
    from harness.ui import host_runs

    here = str(Path(path).resolve())
    for r in runs.list_runs(host_runs.root_of(state))[:200]:
        rec = _started(state, r["run_id"])
        run = host_runs._read(Path(r["folder"]) / "host" / "run.json")
        if rec.get("model") and not rec.get("before") and isinstance(run, dict) \
                and run.get("repo") and str(Path(run["repo"]).resolve()) == here:
            return {k: rec.get(k) for k in ("model", "second_model", "compute", "max_usd")}
    docs = []
    with contextlib.suppress(OSError):
        for f in sorted(conversation.record_files("planner"), key=lambda f: f.stat().st_mtime,
                        reverse=True):
            doc = host_runs._read(f)
            if isinstance(doc, dict) and doc.get("connection"):
                docs.append(doc)
    there = lambda d: str((d.get("project") or {}).get("path") or "") in (path, here)
    doc = next(filter(there, docs), docs[0] if docs else {})
    return {"model": str(doc["connection"])} if doc else {}


# Starts the workflow choice ``setting`` names on the person's own pull request ``item`` (GitHub's),
#   its head fetched into their project under refs/haskap (no branch of theirs is touched). ``last``:
#   the commit the workflow last finished on there; ``confirmed``: the entries the person confirmed.
# Returns: As _launch.
def _begin_push(state, setting: dict, item: dict, token: str, *, last: str = "",
                confirmed: list[str] = ()) -> dict:
    from harness.github.auth import git_auth_env
    from harness.github.remote import git_url
    from harness.runtime import host_git
    from harness.ui import run_finish

    full, path, n = str(setting["repo"]), str(setting["path"]), int(item["number"])
    head, branch = str(item["head"]["sha"]), str(item["head"]["ref"])
    base = str((item.get("base") or {}).get("ref") or "")
    got = host_git.run(Path(path), "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                       git_url(full, base=run_finish._git_base(state)),
                       f"+refs/heads/{branch}:refs/haskap/pulls/{n}",
                       f"+refs/heads/{base}:refs/haskap/bases/{base}",
                       extra_env=git_auth_env(token) if token else None)
    at = host_git.run(Path(path), "rev-parse", "--verify", "--quiet",
                      f"refs/haskap/pulls/{n}^{{commit}}").stdout.strip()
    if got.returncode or at != head:
        return {"state": "blocked", "why": tr("#{number} could not be read from GitHub.", number=n)}
    again = bool(re.fullmatch(r"[0-9a-f]{40}", last)) and host_git.run(
        Path(path), "merge-base", "--is-ancestor", last, head).returncode == 0
    since = last if again else host_git.run(Path(path), "merge-base", head,
                                            f"refs/haskap/bases/{base}").stdout.strip()
    follow = {"run_id": "", "repo": full, "branch": branch, "number": n,
              "url": item.get("html_url"), "head_sha": head, "base_branch": base}
    return _launch(state, setting, follow, path=path, start_ref=head, source=_as_before(state, path),
                   title=str(item.get("title") or ""), files=_changed(path, since, head),
                   again=again, confirmed=confirmed)


# The Workflows tab's presses for the person's own pull request ``n`` of repository ``full``: Run it
#   again, Try again and Confirm and run it (``skip`` False; ``confirmed``: the entries the person
#   confirmed), or Skip it this time, for the commit it has now.
# Returns: (status, body).
def press_pushed(state, full: str, n: int, *, skip: bool, confirmed: list[str] = ()) -> tuple[int, dict]:
    from harness.github.client import GitHubError
    from harness.github.publishing import read_pr
    from harness.ui import run_finish

    with _PUSHES_MU:
        kept, key = _kept(state), _key(full, n)
        was, setting = kept.get(key), store.of(full)
        if was is None or setting is None:
            return 404, {"error": tr("No workflow runs before this is merged.")}
        if skip:
            if was.get("state") == "running":
                _end(state, was.get("run_id"), over=True)
            kept[key] = {**was, "state": "skipped", "why": "", "confirm": [], "waiting": False}
            _keep(state, kept)
            return 200, {"ok": True, "words": tr("Skipped this time.")}
        if was.get("run_id") and _round(state, was["run_id"])["state"] == "running":
            return 409, {"error": tr("It is already running.")}
        try:
            client, token = run_finish._github(state)
            read = read_pr(client, str(setting["repo"]), n)
        except GitHubError as exc:
            return 409, {"error": str(exc), "recovery": exc.recovery}
        item, head = read["raw"], str(read["pr"].get("head_sha") or "")
        if run_finish.phase_of(read, head)[0] not in READY:
            return 409, {"error": tr("It runs once GitHub's checks have passed.")}
        now = {**was, "head": head, "workflow": setting["workflow"], "name": name_of(setting),
               "confirm": [], "why": "", "run_id": "", "waiting": False, "at": time.time(),
               **_begin_push(state, setting, item, token, last=str(was.get("last") or ""),
                             confirmed=confirmed)}
        kept[key] = now
        _keep(state, kept)
    if now["state"] == "blocked":
        return 409, {"error": now["why"] or tr("Confirm it first.")}
    return 202, {"ok": True, "run_id": now["run_id"]}


# Ends what was left of the rounds being ended, then looks at the person's own pull requests every
# PUSH_POLL seconds, from now on (called once, when the
# server starts); nothing is read from GitHub while no repository is chosen with them, and a look that
# fails is tried again at the next.
def watch_pushes(state) -> None:
    def loop() -> None:
        with contextlib.suppress(Exception):
            _end_left_over(state)
        while True:
            with contextlib.suppress(Exception):    # GitHub not connected or not reached: next time
                look_at_pushes(state)
            time.sleep(PUSH_POLL)

    threading.Thread(target=loop, name="before-merge-pushes", daemon=True).start()


# ------------------------------------------------------------------ routes

# Returns: What GET /api/before-merge answers (see the header).
def listing(state) -> dict:
    from harness.runtime import ui_target

    return {"repos": [{**r, "protected": ui_target.protected(r["path"])} for r in repositories(state)], "pushed": pushed(state), "chosen": [
        {"repo": r["repo"], "workflow": r["workflow"], "name": name_of(r),
         "inputs": r.get("inputs") or {}, "pushes": bool(r.get("pushes")), "protected": r.get("protected"),
         "missing": _workflow(r) is None} for r in store.every()]}


# Chooses the workflow of a repository, or none, or carries out a press on the person's own pull
#   request (POST /api/before-merge).
# Returns: (200 | 202, {"ok"}) or (400 | 404 | 409, {"error"}).
def save(state, body) -> tuple[int, dict]:
    from harness.record import saved_workflows
    from harness.ui import plan_runs

    body = body if isinstance(body, dict) else {}
    full = str(body.get("repo") or "").strip()
    if body.get("press") in ("run", "skip"):
        n, ticked = body.get("number"), body.get("confirmed")
        return press_pushed(state, full, n if isinstance(n, int) else 0, skip=body["press"] == "skip",
                            confirmed=[str(x) for x in ticked] if isinstance(ticked, list) else [])
    known = next((r for r in repositories(state) if r["repo"].lower() == full.lower()), None)
    if known is None:
        return 400, {"error": tr("Choose one of your GitHub projects.")}
    if body.get("press") == "look":
        # Which of the files it may not change match none the project has committed.
        entries, bad = plan_runs.protected_given(body.get("protected"))
        return (400, {"error": bad}) if bad else (
            200, {"unmatched": plan_runs.matching_none(known["path"], entries)})
    if body.get("off") is True:
        store.clear(full)
        return 200, {"ok": True}
    rec = saved_workflows.find(str(body.get("workflow") or ""))
    if rec is None:
        return 409, {"error": tr("That workflow is not there any more.")}
    inputs = body.get("inputs") if isinstance(body.get("inputs"), dict) else {}
    _values, missing = store.filled(rec, inputs)
    if missing:
        return 400, {"error": tr("Fill in {names}.", names=", ".join(missing))}
    kept, bad = body.get("protected"), ""
    if kept is not None:
        kept, bad = plan_runs.protected_given(kept)
    if bad:
        return 400, {"error": bad}
    store.choose(known["repo"], rec["id"], inputs, path=known["path"],
                 pushes=body.get("pushes") is not False, protected=kept)
    return 200, {"ok": True}


# Answers this module's routes. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path != "/api/before-merge":
        return False
    handler._json(200, listing(handler.state))
    return True


def post(handler, path: str, body) -> bool:
    if path != "/api/before-merge":
        return False
    handler._json(*save(handler.state, body))
    return True


__all__ = ("again", "card", "follow", "get", "holds", "listing", "look_at_pushes", "moved_on",
           "name_of", "post", "press", "press_pushed", "pushed", "repositories",
           "round_of", "save", "watch_pushes")
