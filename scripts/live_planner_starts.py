#!/usr/bin/env python3
# scripts/live_planner_starts.py
# Purpose: Checks live, once, what a Task Planner conversation can start from (harness.
#   haskap_agents.planner.create): "files" sends a first message with an attached text file and
#   a workflow of the person's as the plan's starting point; "earlier" continues a conversation
#   of the earlier Task Planner from its transcript. Each runs one planner turn on a connected
#   plan, asked to propose at once, and prints the turn's record (status, requests, usage), the
#   tools it was offered and what it proposed.
# Used by: maintainers checking the planner's starting points on their own plan.
#
#   .venv/bin/python scripts/live_planner_starts.py files claude-code/claude-haiku-5-5
#   .venv/bin/python scripts/live_planner_starts.py earlier chatgpt/gpt-6-luna
#
# The conversation and the attachment are kept in a temporary folder (printed).

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
WHICH = sys.argv[1] if len(sys.argv) > 1 else "files"
REF = sys.argv[2] if len(sys.argv) > 2 else ""
TMP = Path(tempfile.mkdtemp(prefix="haskap-live-newplanner-"))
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
        print("images sent:", len(k.get("images") or []), "prompt chars:", len(k["text"]), flush=True)
        r = turn(**k)
        TURNS.append(r)
        print("turn:", json.dumps({x: r.get(x) for x in ("status", "requests", "usage", "failure")},
                                  default=str)[:800], flush=True)
        return r

    s.turn = t
    return s, opened


broker.session = recording
from harness.haskap_agents import planner

ASK = (" Do not ask questions; decide yourself and propose the task now with propose_task, "
       "in one turn.")
if WHICH == "files":
    from harness.config import load_config
    from harness.decide import attachments
    from harness.ui import agents_routes

    cfg = load_config(ROOT / "config/pipeline.yaml")
    tickets = TMP / "tickets"
    tickets.mkdir()
    limits = cfg.attachments.limits()
    rec = attachments.create(tickets, "notes.md",
                             b"# Notes\nThe project keeps API tokens in config/settings.py.\n",
                             limits)
    rec = attachments.extract(tickets, rec["id"], limits)
    print("attachment:", rec.get("state"), rec.get("kind"), flush=True)

    class State:
        tickets_root = tickets

        def _sendable(self, ids, ack):
            return attachments.check_sendable(tickets, ids, ack, limits, reader="planner"), None

    files, _wf, _c, err = agents_routes.start_from(State(), {"attachments": [rec["id"]]})
    assert err is None, err
    wf = {"id": "wf-live", "name": "Secrets check", "description": "a scan, then a review",
          "line": "Scan → Review", "steps": ["Scan: look for leaked secrets", "Review (review)"]}
    conv = planner.create("Check the attached notes' project for leaked secrets." + ASK,
                          REF or "claude-code/claude-haiku-5-5", files=files, workflow=wf)
else:
    prior = {"session": "sess-live", "title": "Secrets in the repo",
             "transcript": "[The person's request] look for leaked secrets in my repo\n\n"
                           "[Earlier Task Planner] Should the scan cover the git history too?"}
    conv = planner.create("Yes, the history too." + ASK, REF or "chatgpt/gpt-6-luna",
                          continues=prior)
try:
    v = planner.first_turn(conv)
except conversation.TurnStopped as exc:
    print("stopped:", exc)
    v = planner.get(conv.id)
planner.close(conv.id)
print("task:", json.dumps(v.get("task"), indent=1)[:1500])
print("plan:", [(s["entry"], s.get("entry_point")) for s in v.get("plan") or []])
print("last message:", (v["messages"][-1]["text"] or "")[:600])
print("requests:", sum(int(r.get("requests") or 0) for r in TURNS), "turns:", len(TURNS))
