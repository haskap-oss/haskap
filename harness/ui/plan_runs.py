# harness/ui/plan_runs.py
# Purpose: The conversation box's plan flow on the new Task Planner (harness.haskap_agents):
#   which connection a new conversation's planner runs on, the Proposed plan's start form (its
#   catalog steps with their credit and whether each is installed, the workflow that runs it,
#   the connections every step works on, what it works on, the spending limit, the approval
#   mode) and Start, which runs the plan on the LangGraph host exactly as an entry started from
#   its page runs (harness.ui.host_runs.launch: `harness host run`, the same controls, the same
#   run page and decisions), and records the run on the conversation.
# Used by: harness.ui.agents_routes (the paths below, after the owner's session and the
#   same-site rule were checked); harness.ui.server (GET /api/planner's "catalog");
#   harness/ui/page/plan.js and page/new_planner.js; tests/ui/test_plan_on_host.py.
#
# The workflow a plan runs is the plan's own (workflow_of_plan: its steps in order, then
# Haskap's checks of what they made, then the person's decision as the approval mode decides;
# asking for changes runs the steps again with the note, at most host_runs.REVISIONS times),
# or, when the person had the Designer make one from this version of the plan, the Designer's.
# Nothing here runs the old loop engine or a built-in workflow. Each step's task carries the
# text of the project memory facts the planner named for it (harness.memory), as they are when
# the run starts (a fact out of date by then is left out); "don't use memory for this run"
# gives none, and nothing is kept from that run.
#
# Where it runs and a second connection follow an entry's start form's rules
# (harness.ui.host_runs.start): a saved machine is offered when every step's entry can run there
# (`harness host run --machine`), and a second connection when a step's entry takes two, on
# another connection than the first that every such step works on (`--second-model`).
#
# GET  /api/agents/c/<planner id>/plan    the start form of its plan
# POST /api/agents/c/<planner id>/start {task_version, workflow ("plan" | designer id), model,
#                                        second_model, works_on, documents, compute, max_usd,
#                                        memory (false: don't use memory for this run),
#                                        request_id}
#                                                               starts its run (202 {run_id})

from __future__ import annotations

import re
import time

from harness.ui import host_runs

_PLAN = re.compile(r"^/api/agents/c/(planner-[0-9a-f]{16})/(plan|start)$")


# Returns: Which connection a new conversation's Task Planner runs on: {"connection" (a
#   "route/model" reference of a plan Haskap's agents run on, or ""), "why" (why not, or "")}.
#   selected is the Task Planner profile's chosen model (GET /api/planner "selected": {route,
#   model}): on a plan its own client hosts the planner, on an API key, OpenRouter or Kimi
#   Code's membership key Claude Code through Haskap's proxy (harness.haskap_agents.gateway);
#   "why" says when neither can (harness.haskap_agents.hosting.refusal), and then nothing is
#   sent.
def catalog_connection(selected) -> dict:
    from harness import providers
    from harness.haskap_agents import hosting

    if not isinstance(selected, dict) or not selected.get("route") or not selected.get("model"):
        return {"connection": "", "why": "The Task Planner has no model yet."}
    route = str(selected["route"])
    model = providers.split(str(selected["model"]))[1] or str(selected["model"])
    ref = f"{route}/{model}"
    why = hosting.refusal(ref)
    return {"connection": "" if why else ref, "why": why}


# Returns: A node id for plan step s (lower-case letters, digits, - and _; at most 48).
def _nid(s: dict) -> str:
    text = re.sub(r"[^a-z0-9_-]+", "-", f"s{s['n']}-{s['entry']}".lower()).strip("-_")
    return (text or f"s{s['n']}")[:48]


# Returns: The host workflow (haskap-host/1) that runs a Task Planner's plan: each step in
#   order (an entry's entry point, or the agent extracted from it the step names), each given
#   the goal, what it does, what a finished result shows, the earlier steps it uses and the
#   person's note; then Haskap's checks of what they made; then the person's decision (as the
#   approval mode decides). A failed or stopped step, or checks that do not pass, end the run;
#   asking for changes runs the steps again, at most host_runs.REVISIONS times.
#   shared: the steps work in the run's copy of the project or documents (else each in a
#   folder of its own); code: a step makes a code change there (the check then needs one);
#   memory: {step number: the text of the project memory facts it names (harness.memory.
#   step_text)}, added to that step's task.
def workflow_of_plan(task: dict, plan: list[dict], *, shared: bool, code: bool,
                     memory: dict | None = None) -> dict:
    ids = {s["n"]: _nid(s) for s in plan}
    done = "; ".join(task.get("done_when") or [])
    nodes, edges = [], []
    for k, s in enumerate(plan):
        nid = ids[s["n"]]
        text = (f"{task.get('goal') or ''}\n\nThis step: {s.get('does') or ''}"
                + (f"\n\nA finished result shows: {done}" if done else "")
                + (f"\n\n{(memory or {})[s['n']]}" if (memory or {}).get(s["n"]) else "")
                ).strip()
        node = {"id": nid, "type": "entry", "label": s.get("does") or s["entry"],
                "entry": s["entry"], "entry_point": s["entry_point"], "task": text,
                "inputs": [ids[u] for u in s.get("uses") or [] if u in ids] + ["approve"],
                "workspace": "shared" if shared else "own"}
        if s.get("agent"):
            node.update(type="extracted", agent=s["agent"])
            node.pop("entry_point")
        elif s.get("check") is not None:
            # A catalog entry run as a check: of the steps it uses, else the working copy
            # (which it reads in place).
            uses = [ids[u] for u in s.get("uses") or [] if u in ids]
            node["check"] = {"of": uses,
                             "fail_at": str((s["check"] or {}).get("fail_at") or "warning")}
            node["inputs"] = uses
            node["workspace"] = "auto" if uses else "shared"
        nodes.append(node)
        nxt = ids[plan[k + 1]["n"]] if k + 1 < len(plan) else "check"
        edges += [{"from": nid, "to": nxt,
                   "when": ["passed"] if node.get("check") else ["completed"]},
                  {"from": nid, "to": "not-passed" if node.get("check") else "blocked",
                   "when": ["failed"]} if node.get("check") else
                  {"from": nid, "to": "blocked"}]
        if node.get("check"):
            edges.append({"from": nid, "to": "blocked"})
    every = [ids[s["n"]] for s in plan]
    made = [ids[s["n"]] for s in plan if s.get("check") is None] or every
    kill = "; ".join(task.get("kill_criteria") or [])
    nodes += [{"id": "check", "type": "check", "label": "Haskap's checks", "of": made,
               "kinds": ["files"] if code else [],
               "kill_criteria": [str(k) for k in task.get("kill_criteria") or []]},
              {"id": "approve", "type": "person", "label": "Your decision", "of": every,
               "question": ("Is this what you asked for?"
                            + (f" Stop if: {kill}." if kill else ""))},
              {"id": "blocked", "type": "end", "outcome": "external_blocker",
               "detail": "A step of the plan could not finish: it failed or was stopped."},
              {"id": "not-passed", "type": "end", "outcome": "external_blocker",
               "detail": "Haskap's checks of what the plan made did not pass."},
              {"id": "rejected", "type": "end", "outcome": "target_unmet",
               "detail": "You rejected it, or still asked for changes when the rounds were "
                         "used up."}]
    edges += [{"from": "check", "to": "approve", "when": ["passed"]},
              {"from": "check", "to": "not-passed"},
              {"from": "approve", "to": "end", "when": ["accept"]},
              {"from": "approve", "to": every[0], "when": ["revise"],
               "max": host_runs.REVISIONS},
              {"from": "approve", "to": "rejected"}]
    from harness.host import workflow as hw

    steps = (len(plan) + 2) * (host_runs.REVISIONS + 1) + 2
    return {"format": hw.FORMAT, "name": task.get("title") or "Planned task",
            "description": task.get("goal") or "", "start": every[0],
            "max_steps": min(steps, hw.HARD_MAX_STEPS), "nodes": nodes, "edges": edges}


# Returns: The Designer conversations made from planner conversation cid that hold a workflow,
#   newest first: [{"id", "version" (the workflow's), "task_version" (the plan's it was made
#   from), "name", "sha256", "workflow"}].
def designs_of(cid: str) -> list[dict]:
    from harness.haskap_agents import conversation, designer

    out = []
    for row in designer.listing():
        try:
            v = designer.get(str(row.get("id") or ""))
        except conversation.AgentError:
            continue
        if v.get("source") != cid or not isinstance(v.get("workflow"), dict):
            continue
        out.append({"id": v["id"], "version": int(v.get("workflow_version") or 0),
                    "task_version": v.get("source_version"),
                    "name": str(v["workflow"].get("name") or v["id"]),
                    "sha256": str(v.get("workflow_sha256") or ""), "workflow": v["workflow"],
                    "speaking": bool(v.get("speaking"))})
    return out


# Returns: (status, GET /api/agents/c/<id>/plan): {"conversation", "task_version", "title",
#   "goal", "steps": [{"n", "entry", "entry_point", "agent", "name", "does", "credit",
#   "installed", "install_command", "needs_model", "code", "documents"}], "needs_model",
#   "connections": [{"ref", "route", "route_name", "model", "connection_name", "works",
#   "why"}] (works: every step that calls a model works on it), "second_connection" (whether a
#   step's entry takes a second connection), "second_connections" (the refs offered as the
#   second), "second_steps" (those entries' names), "compute" (compute_of_plan), "model" (the
#   one offered
#   first: the planner's own when the plan works on it), "works_on": [{"id", "name", "text",
#   "available", "why"}], "workflows": [{"id" ("plan" or a Designer conversation), "name",
#   "text", "version", "current"}], "project", "max_usd", "max_usd_limit", "approval" (the mode
#   in words), "blockers" (why it cannot start now), "runs" (started from it, newest last)};
#   (404 | 409, {"error"}) for no such conversation or no plan yet.
def plan_form(state, cid: str) -> tuple[int, dict]:
    from harness.haskap_agents import conversation, planner
    from harness.ui import entries_routes

    try:
        v = planner.get(cid)
    except conversation.AgentError:
        return 404, {"error": "There is no such Task Planner conversation."}
    task, plan = v.get("task"), v.get("plan") or []
    if not task or not plan:
        return 409, {"error": "The Task Planner has not proposed a plan yet."}
    good, bad = entries_routes._entries()
    steps, blockers, models, manifests = [], [], [], []
    for s in plan:
        e = good.get(s["entry"])
        if e is None:
            why = bad.get(s["entry"], "it is not in the catalog")
            blockers.append(f"Step {s['n']} names {s['entry']}, which cannot be used: {why[:300]}")
            continue
        m = e.manifest
        manifests.append(m)
        p = next((x for x in m.entry_points if x.id == s["entry_point"]), None)
        card = entries_routes.card(e)
        steps.append({"n": s["n"], "entry": m.id, "entry_point": s["entry_point"],
                      "agent": s.get("agent") or "", "name": m.name, "does": s.get("does") or "",
                      "credit": s.get("credit") or card["credit"],
                      "installed": card["installed"], "install_command": card["install_command"],
                      "needs_model": card["needs_model"],
                      "code": bool(p is not None and host_runs._code(p)),
                      "documents": host_runs._documents_input(p) if p is not None else "",
                      "workspace": m.sandbox.workspace})
        if not card["installed"]:
            blockers.append(f"{m.name} (step {s['n']}) is not installed on this computer: run "
                            f"{card['install_command']}.")
        if card["needs_model"]:
            models.append((m, host_runs.connections_for(m)))
    needs_model = bool(models)
    # A connection works for the plan when every step that calls a model works on it.
    connections: list[dict] = []
    for _m, offered in models:
        for c in offered:
            if c["ref"] in {x["ref"] for x in connections}:
                continue
            row = {k: c[k] for k in ("ref", "route", "route_name", "model", "connection",
                                     "connection_name")} | {"works": True, "why": ""}
            for m2, offered2 in models:
                mine = next((x for x in offered2 if x["ref"] == c["ref"]), None)
                if mine is None or not mine["works"]:
                    row.update(works=False, why=f"{m2.name}: "
                               + ((mine or {}).get("why") or "it cannot use this connection"))
                    break
            connections.append(row)
    working = [c["ref"] for c in connections if c["works"]]
    # A second connection, for the steps whose entry takes two: one every such step works on.
    twos = [(m2, o) for m2, o in models if m2.models is not None and m2.models.max_connections > 1]
    seconds = [c["ref"] for c in connections if c["works"] and all(
        any(x["ref"] == c["ref"] and x["works"] for x in o) for _m2, o in twos)] if twos else []
    compute = compute_of_plan(manifests)
    if needs_model and not working:
        blockers.append("None of your connections can run every step of this plan: connect one "
                        "they work on in Settings, Model providers, or ask the Task Planner for "
                        "another plan.")
    if v.get("speaking"):
        blockers.append("The Task Planner is still answering: wait for it to finish.")
    if manifests and not any(c["startable"] for c in compute):
        blockers.append("It cannot run on this computer or on a saved machine: "
                        + (compute[0]["why"] if compute else "no step can run here") + ".")
    # The project the conversation was started on, while it is there; else the one chosen now.
    started_on = v.get("project") if isinstance(v.get("project"), dict) else None
    from pathlib import Path

    project = (started_on if started_on and started_on.get("path")
               and Path(started_on["path"]).is_dir()
               else host_runs._project(state))
    code = any(s["code"] for s in steps)
    first = steps[0] if steps else {}
    works_on = []
    if first.get("documents"):
        works_on.append({"id": "documents", "name": "Documents you attach",
                         "text": "Copied into its working folder; your files are never changed.",
                         "available": True, "why": ""})
    if any(s["workspace"] != "none" for s in steps):
        works_on.append({"id": "project", "name": (f"Your project ({project['name']})" if project
                                                   else "Your project"),
                         "text": ("It works on a copy. A change it makes is put on a branch of "
                                  "your project only after Haskap's checks pass and you approve."
                                  if code else
                                  "It reads a copy; your project is never changed."),
                         "available": project is not None,
                         "why": "" if project else "Choose a project first (the project picker "
                                                   "at the top)."})
    if not code:
        works_on.append({"id": "nothing", "name": "Nothing else", "available": True, "why": "",
                         "text": "Only the task: each step works in a folder of its own."})
    version = int(task.get("version") or 0)
    workflows = [{"id": "plan", "name": "The plan's steps in order", "version": version,
                  "current": True,
                  "text": "Each step in order, then Haskap's checks, then your decision."}]
    for d in designs_of(cid):
        if d["speaking"]:
            continue
        workflows.append({"id": d["id"], "name": f"Designer: {d['name']}",
                          "version": d["version"], "current": d["task_version"] == version,
                          "text": (f"The Designer's workflow, version {d['version']}."
                                   if d["task_version"] == version else
                                   "Made from an earlier version of the plan: ask the "
                                   "Designer again to use it.")})
    try:
        from harness.runtime import approval_settings

        approval = approval_settings.MODES[approval_settings.current()["mode"]][0]
    except Exception:  # noqa: BLE001 - the host applies the mode itself; this is only words
        approval = ""
    mine = v.get("connection") or ""
    return 200, {"conversation": cid, "task_version": version, "title": task.get("title") or "",
                 "goal": task.get("goal") or "", "steps": steps, "needs_model": needs_model,
                 "connections": connections, "second_connection": bool(twos and needs_model),
                 "second_connections": seconds,
                 "second_steps": [m2.name for m2, _o in twos], "compute": compute,
                 "model": mine if mine in working else (working[0] if working else ""),
                 "works_on": works_on, "workflows": workflows, "project": project,
                 "max_usd": host_runs.DEFAULT_USD, "max_usd_limit": host_runs.MAX_USD,
                 "approval": approval, "blockers": blockers, "runs": v.get("runs") or [],
                 "memory": memory_of_plan(v)}


# Returns: What the start form says of project memory for planner conversation view ``v``:
#   {"available" (the conversation uses it), "facts" (how many facts its steps name that are
#   still current), "stale" (how many they name that are out of date or gone now)}.
def memory_of_plan(v: dict) -> dict:
    project = (v.get("project") or {}).get("path") if isinstance(v.get("project"), dict) else ""
    named = [r for s in v.get("plan") or [] for r in s.get("memory") or []]
    if not project or v.get("memory") is False or not named:
        return {"available": False, "facts": 0, "stale": 0}
    from harness import memory

    have = {f.ref for f in memory.by_refs(project, named)}
    return {"available": True, "facts": len(set(named) & have),
            "stale": len(set(named) - have)}


# Returns: {step number: the text added to its task} of the project memory facts the steps of
#   planner conversation view ``v`` name, as they are now ({} when it does not use memory).
def memory_texts(v: dict) -> dict:
    project = (v.get("project") or {}).get("path") if isinstance(v.get("project"), dict) else ""
    if not project or v.get("memory") is False:
        return {}
    from harness import memory

    return {s["n"]: memory.step_text(memory.by_refs(project, s.get("memory")))
            for s in v.get("plan") or [] if s.get("memory")}


# Returns: Where a plan of entries ``manifests`` can run: [{"id", "kind" (this_pc |
#   saved_machine | gpu_host), "name", "startable", "why", "note"}] in the order of an entry's
#   compute picker (harness.ui.entries_routes.compute_of): a place is startable when every
#   step's entry can start there now, else "why" names the first step that cannot.
def compute_of_plan(manifests) -> list[dict]:
    from harness.ui import entries_routes

    per = [(m, {c["id"]: c for c in entries_routes.compute_of(m)}) for m in manifests]
    if not per:
        return [{"id": "local", "kind": "this_pc", "name": "This PC", "startable": True,
                 "why": "", "note": ""}]
    out = []
    for c in entries_routes.compute_of(per[0][0]):
        startable, why = c["kind"] in ("this_pc", "saved_machine"), ""
        for m, places in per:
            mine = places.get(c["id"])
            if mine is None or not mine.get("available"):
                startable = False
                why = why or (f"{m.name}: " + ((mine or {}).get("why")
                                               or "it cannot run there"))
        out.append({"id": c["id"], "kind": c["kind"], "name": c["name"],
                    "startable": startable and c["kind"] in ("this_pc", "saved_machine"),
                    "why": why or c.get("why") or "", "note": c.get("note", "")})
    return out


# Starts the plan of planner conversation cid on the LangGraph host (POST .../start).
# Inputs: body {"task_version" (the plan version the person read: another is refused, so a
#   plan revised meanwhile never starts unseen), "workflow" ("plan", or a Designer
#   conversation made from this version), "model" ("route/model"; none when no step calls a
#   model), "works_on", "documents" (attachment ids), "max_usd", "request_id" (the same
#   request again starts nothing new)}.
# Returns: (202, {"run_id"}), or (400 | 404 | 409 | 422 | 500, {"error"}): nothing started then.
# Side effects: Writes the workflow and copies the documents into the window's folder for the
#   run (host_runs), starts `harness host run`, and records the run on the conversation.
def start(state, cid: str, body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import planner

    if not isinstance(body, dict):
        return 400, {"error": "The request could not be read."}
    request_id = str(body.get("request_id") or "")[:128]
    if host_runs.repeated(request_id):
        return 202, {"run_id": host_runs.repeated(request_id), "repeated": True}
    status, form = plan_form(state, cid)
    if status != 200:
        return status, form
    if body.get("task_version") != form["task_version"]:
        return 409, {"error": "The plan changed since you read it. Read the new plan, then "
                              "start again.", "kind": "stale"}
    if form["blockers"]:
        return 409, {"error": form["blockers"][0]}
    model, pick = host_runs.NO_MODEL, None
    if form["needs_model"]:
        model = str(body.get("model") or "")
        pick = next((c for c in form["connections"] if c["ref"] == model), None)
        if pick is None:
            return 400, {"error": "Choose one of your connections."}
        if not pick["works"]:
            return 400, {"error": f"This plan does not work on {pick['route_name']}: "
                                  f"{pick['why']}"}
    second = str(body.get("second_model") or "")
    if second:
        two = next((c for c in form["connections"] if c["ref"] == second), None)
        if not form.get("second_connection"):
            return 400, {"error": "No step of this plan takes a second connection."}
        if two is None or second not in form["second_connections"]:
            return 400, {"error": "Choose one of your connections that "
                                  + ", ".join(form["second_steps"])
                                  + " works on as the second."}
        if pick is not None and two["route"] == pick["route"]:
            return 400, {"error": "Choose a second connection other than the first."}
    compute = str(body.get("compute") or "local")
    where = next((c for c in form["compute"] if c["id"] == compute), None)
    if where is None or not where["startable"]:
        return 400, {"error": (where or {}).get("why") or "Choose where it runs."}
    works = str(body.get("works_on") or "")
    option = next((o for o in form["works_on"] if o["id"] == works), None)
    if option is None or not option["available"]:
        return 400, {"error": (option or {}).get("why") or "Choose what it works on."}
    docs = body.get("documents") or []
    if not isinstance(docs, list) or not all(isinstance(d, str) for d in docs):
        return 400, {"error": "The documents could not be read."}
    if docs and works != "documents":
        return 400, {"error": "Documents are only given when it works on documents you attach."}
    if works == "documents" and not docs:
        return 400, {"error": "Attach at least one document."}
    if len(docs) > host_runs.MAX_DOCUMENTS:
        return 400, {"error": f"Attach at most {host_runs.MAX_DOCUMENTS} documents."}
    usd, why = host_runs._usd(body.get("max_usd"))
    if usd is None:
        return 400, {"error": why}
    which = str(body.get("workflow") or "plan")
    chosen = next((w for w in form["workflows"] if w["id"] == which), None)
    if chosen is None:
        return 400, {"error": "Choose the plan's steps, or a workflow the Designer made from it."}
    if not chosen["current"]:
        return 409, {"error": chosen["text"], "kind": "stale"}
    from harness.haskap_agents import catalog_view
    from harness.host import workflow as hw

    v = planner.get(cid)
    run_id = host_runs.new_run_id()
    ui = host_runs._ui_dir(state, run_id)
    # "Don't use memory for this run": no step is given a fact, and nothing is kept from it.
    use_memory = body.get("memory") is not False and form["memory"]["available"]
    mem = memory_texts(v) if use_memory else {}
    record = {"memory": use_memory, "run_id": run_id, "entry": form["steps"][0]["entry"],
              "works_on": works,
              "model": model if form["needs_model"] else "", "second_model": second,
              "compute": compute, "max_usd": usd, "request_id": request_id,
              "plan": {"conversation": cid, "task_version": form["task_version"],
                       "workflow": which}}
    repo = ""
    try:
        host_runs._write(ui / "started.json", {**record, "at": time.time(), "prepared": False})
        if works == "documents":
            host_runs.copy_documents(state, docs, ui / "documents")
            repo = str(ui / "documents")
        elif works == "project":
            repo = form["project"]["path"]
        if which == "plan":
            wf = workflow_of_plan(v["task"], v["plan"], shared=bool(repo), memory=mem,
                                  code=bool(repo) and any(s["code"] for s in form["steps"]))
        else:
            wf = next(d["workflow"] for d in designs_of(cid) if d["id"] == which)
        parsed = hw.parse(wf)
        problems = catalog_view.workflow_problems(parsed)
        if problems:
            return 422, {"error": "The workflow cannot run: " + "; ".join(problems)}
        host_runs._write(ui / "workflow.json", wf)
    except hw.HostWorkflowError as exc:
        return 422, {"error": "The workflow cannot run: " + "; ".join(exc.problems)}
    except ValueError as exc:
        return 422, {"error": str(exc)}
    except OSError as exc:
        return 500, {"error": f"The run could not be prepared: {type(exc).__name__}."}
    goal = (form["title"] or form["goal"]).splitlines()[0][:200]
    code, out = host_runs.launch(state, run_id, record, model=model, usd=usd, goal=goal,
                                 repo=repo, second=second,
                                 machine=compute if where["kind"] == "saved_machine" else "")
    if code == 202:
        planner.record_run(cid, {"run_id": run_id, "at": time.time(),
                                 "task_version": form["task_version"],
                                 "workflow": chosen["name"],
                                 "connection": record["model"], "second_connection": second,
                                 "where": where["name"], "max_usd": usd,
                                 "works_on": works, "memory": use_memory})
    return code, out


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    m = _PLAN.match(path)
    if not m or m.group(2) != "plan":
        return False
    handler._json(*plan_form(handler.state, m.group(1)))
    return True


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    m = _PLAN.match(path)
    if not m or m.group(2) != "start":
        return False
    handler._json(*start(handler.state, m.group(1), body))
    return True
