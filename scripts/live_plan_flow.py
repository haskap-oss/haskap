#!/usr/bin/env python3
# scripts/live_plan_flow.py
# Purpose: Runs the conversation box's plan flow once for real, through the UI server's own
#   routes (harness.ui.agents_routes and harness.ui.plan_runs, called in process; no session is
#   issued): a tiny request to the Task Planner on a connected plan, answered with the
#   recommended option if it asks, its plan's start form, then Start run on the LangGraph host,
#   followed until it waits for the decision, which is rejected so it ends. Prints each planner
#   turn's record (where it ran, its usage), the plan's entries, the start form, the run's
#   events and the `harness host run` command; exits 0 when the run was started.
# Used by: maintainers checking the plan flow live on their own plan.
#
#   .venv/bin/python scripts/live_plan_flow.py claude-code/claude-haiku-5-5
#
# The conversation and the host run are kept in a temporary folder (printed); the request asks
# for one step of gitleaks, which calls no model, so the run's own usage is none.

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

REF = sys.argv[1] if len(sys.argv) > 1 else "claude-code/claude-haiku-5-5"
REQUEST = ("Scan a project folder for leaked secrets with the gitleaks entry from the catalog, "
           "as a single step. Do not ask questions; decide yourself and propose the task now.")
TMP = Path(tempfile.mkdtemp(prefix="haskap-live-plan-"))
print("tmp:", TMP, flush=True)

from harness.haskap_agents import conversation

_store = conversation.store
conversation.store = lambda root=None: _store(root if root is not None else TMP / "agents")

from harness.subscription import broker

TURNS = []
_real = broker.session


def recording(**kw):
    s, opened = _real(**kw)
    print("session opened:", {k: kw[k] for k in ("provider", "model")}, flush=True)
    turn = s.turn

    def t(**k):
        r = turn(**k)
        TURNS.append(r)
        keep = {x: r.get(x) for x in r if x not in ("text", "items")}
        print("turn done:", json.dumps(keep, default=str)[:1500], flush=True)
        return r

    s.turn = t
    return s, opened


broker.session = recording

from harness.config import load_config
from harness.ui import agents_routes, host_runs, server

config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={
    "runs_root": TMP / "runs", "archive_root": TMP / "archive", "copy_root": TMP / "copies"})
(TMP / "runs").mkdir()
srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                   tickets_root=TMP / "tickets", port=0)
state = srv.RequestHandlerClass.state
state.host_runs_root = TMP / "host-runs"


class H:
    def __init__(self):
        self.state = state
        self.out = None

    def _json(self, status, body):
        self.out = (status, body)


def post(path, body):
    h = H()
    assert agents_routes.post(h, path, body), path
    return h.out


def get(path):
    h = H()
    assert agents_routes.get(h, path, {}), path
    return h.out


def follow(cid, limit=900):
    end = time.time() + limit
    while time.time() < end:
        st, v = get(f"/api/agents/c/{cid}")
        if st == 200 and not v["speaking"]:
            return v
        time.sleep(2)
    raise SystemExit("the planner did not finish in time")


code = 1
cid = ""
try:
    st, r = post("/api/agents/planner", {"request": REQUEST, "connection": REF,
                                         "request_id": "live-plan-1"})
    print("start:", st, r, flush=True)
    cid = r["id"]
    v = follow(cid)
    for _ in range(2):
        if v["state"] != "asking":
            break
        print("asked:", v["questions"][-1]["question"], flush=True)
        print(post(f"/api/agents/c/{cid}/answer", {"choice": 0}), flush=True)
        time.sleep(1)
        v = follow(cid)
    if not v.get("task"):
        print(post(f"/api/agents/c/{cid}/say", {"text": "Propose the task now."}), flush=True)
        time.sleep(1)
        v = follow(cid)
    print("error:", v.get("error"), "| last:", v["messages"][-1]["text"][:400], flush=True)
    print("task:", json.dumps(v.get("task"))[:800], flush=True)
    print("plan:", [(s["entry"], s["entry_point"], s.get("works_here")) for s in v.get("plan") or []],
          flush=True)
    print("usage:", v.get("usage"), "host:", v.get("host", {}).get("model"), flush=True)
    st, f = get(f"/api/agents/c/{cid}/plan")
    print("form:", st, json.dumps({k: f.get(k) for k in ("steps", "needs_model", "model",
                                                         "works_on", "workflows", "blockers",
                                                         "approval", "max_usd")})[:2500],
          flush=True)
    if st != 200 or f["blockers"]:
        raise SystemExit("cannot start")
    works = next(o["id"] for o in f["works_on"] if o["available"])
    st, out = post(f"/api/agents/c/{cid}/start", {
        "task_version": f["task_version"], "workflow": "plan", "model": f["model"],
        "works_on": works, "max_usd": "0.5", "request_id": "live-plan-start-1"})
    print("run start:", st, out, flush=True)
    run_id = out.get("run_id")
    end = time.time() + 600
    page = {}
    while run_id and time.time() < end:
        _s, page = host_runs.view(state, run_id)
        if page.get("state") not in ("starting", "running") and not page.get("busy"):
            break
        time.sleep(3)
    print("run:", json.dumps({k: page.get(k) for k in ("state", "reason", "question", "model",
                                                       "max_usd", "spent_usd", "steps", "plan",
                                                       "approval_mode", "detail")})[:2500],
          flush=True)
    for e in page.get("events") or []:
        print("  event:", e["text"][:300], flush=True)
    if page.get("can", {}).get("decide"):
        print("reject:", host_runs.decide(state, run_id, {"decision": "reject", "note": ""}),
              flush=True)
        end = time.time() + 120
        while time.time() < end and host_runs._busy(run_id):
            time.sleep(2)
        _s, page = host_runs.view(state, run_id)
        print("after reject:", page.get("state"), page.get("detail"), flush=True)
    print("argv:", (host_runs._PROCS.get(run_id) or (None,))[0].args if run_id in host_runs._PROCS else "",
          flush=True)
    code = 0
finally:
    try:
        from harness.haskap_agents import planner

        if cid:
            planner.close(cid)
    except Exception as exc:  # noqa: BLE001
        print("close:", exc)
    for rid, (proc, _k) in list(host_runs._PROCS.items()):
        if proc.poll() is None:
            print("killing", rid, flush=True)
            proc.kill()
    srv.server_close()
    print("turns:", len(TURNS), flush=True)
    sys.stdout.flush()
    os._exit(code)
