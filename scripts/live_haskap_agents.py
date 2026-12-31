#!/usr/bin/env python3
# scripts/live_haskap_agents.py
# Purpose: Runs Haskap for real, once, on a connected plan: a tiny request,
#   answered with the recommended options whenever it asks (at most three times; that can
#   install a catalog entry in this HASKAP_HOME), until it proposes a task; then, with --guest <route/model>, invites the Critic on that connection
#   and @mentions it once. Prints each turn, the task, the plan and any verdict card, and
#   exits 0 only when a task with kill criteria and a plan of catalog entries was proposed
#   by the model named (not one Haskap moved to when it failed) and, with --guest, a verdict
#   card came back.
# Used by: maintainers checking harness.haskap_agents live on their own plans.
#
#   .venv/bin/python scripts/live_haskap_agents.py claude-code/claude-haiku-5-5
#   .venv/bin/python scripts/live_haskap_agents.py claude-code/claude-haiku-5-5 \
#       --guest chatgpt/gpt-6-luna
#
# Nothing is sent unless the connection is connected in Settings; the usage is a few small
# turns on the plan. The conversation is kept in a temporary folder, removed at the end.

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

REQUEST = ("Check my small Python project for leaked secrets before I publish it. Keep the "
           "plan to at most two steps.")


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__ or "usage: live_haskap_agents.py <route/model> [--guest <route/model>]")
        return 2
    from harness.haskap_agents import groupchat, planner

    ref = argv[0]
    guest = argv[argv.index("--guest") + 1] if "--guest" in argv else ""
    root = Path(tempfile.mkdtemp(prefix="haskap-agents-live-"))
    try:
        view = planner.start(REQUEST, ref, root=root)
        for _ in range(3):
            print(f"\n[planner] {view['messages'][-1]['text']}")
            if view["state"] != "asking":
                break
            survey = view["surveys"][-1]["questions"]
            for q in survey:
                print(f"  question {q['n']}: {q['question']}")
                for k, o in enumerate(q["options"]):
                    print(f"   {k}{' (recommended)' if k == 0 else ''}: {o['label']}")
            view = planner.answer_survey(view["id"], [{"choice": 0}] * len(survey), root=root)
        if view["state"] == "asking":
            view = planner.say(view["id"], "Decide the rest yourself and propose the task.",
                               root=root)
            print(f"\n[planner] {view['messages'][-1]['text']}")
        task = view.get("task")
        print("\ntask:", json.dumps(task, indent=1))
        print("plan:", json.dumps([{k: s[k] for k in ("n", "entry", "entry_point", "does",
                                                      "works_here")}
                                   for s in view.get("plan") or []], indent=1))
        print("host:", view["host"]["runtime"], view["host"]["connection"],
              "usage:", view["usage"])
        if view["host"]["connection"] != ref:
            print(f"{ref} did not answer: Haskap moved to {view['host']['connection']}")
        ok = bool(task and task["kill_criteria"] and view["plan"]
                  and view["host"]["connection"] == ref)
        if ok and guest:
            view = groupchat.invite(view["id"], "critic", connection=guest, root=root)
            print("\n[haskap]", view["messages"][-1]["text"])
            view = groupchat.mention(view["id"], "@Critic In two sentences: what could make "
                                     "this plan fail?", root=root)
            card = view["cards"][-1]
            print("[critic card]", json.dumps({k: card.get(k) for k in (
                "verdict", "summary", "points", "connection", "cross_family")}, indent=1))
            ok = card["verdict"] in ("agree", "concerns", "disagree")
        planner.close(view["id"], root=root)
        print("\nRESULT:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        sys.exit(main(sys.argv[1:]))
