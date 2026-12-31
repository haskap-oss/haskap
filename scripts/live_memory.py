#!/usr/bin/env python3
# scripts/live_memory.py
# Purpose: Checks project memory with Haskap for real, once, on a connected plan: in a
#   first conversation the person asks it to remember something about a scratch project (it
#   must keep it with its remember tool, in the person's own words); in a second conversation on
#   the same project it is given that fact and must name it in a step of its plan, whose task
#   then carries the fact's text. Prints each turn, the fact, the plan and each conversation's
#   model requests, and exits 0 only when both held.
# Used by: maintainers checking harness.memory with harness.haskap_agents live on their plans.
#
#   .venv/bin/python scripts/live_memory.py claude-code/claude-haiku-5-5
#
# Nothing is sent unless the connection is connected in Settings; the usage is a few small turns
# on the plan. The project, the memory store and the conversations are kept in a temporary
# folder, removed at the end; Settings, Memory is read, never written.

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FIRST = ("Remember that the tests of this project run with `make check`, never with pytest "
         "directly. Nothing else for now: just keep that, and do not propose a plan yet.")
SECOND = ("Run the tests of my small Python project and check it for leaked secrets. Keep the "
          "plan to at most two steps.")


def _turns(view, planner, root) -> dict:
    for _ in range(3):
        print(f"\n[planner] {view['messages'][-1]['text'][:600]}")
        if view["state"] != "asking":
            break
        view = planner.answer(view["id"], 0, root=root)
    return view


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print("usage: live_memory.py <route/model>")
        return 2
    from harness import memory
    from harness.haskap_agents import planner
    from harness.memory.store import SqliteStore
    from harness.ui import plan_runs

    ref = argv[0]
    tmp = Path(tempfile.mkdtemp(prefix="haskap-memory-live-"))
    try:
        project = tmp / "project"
        project.mkdir()
        (project / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        (project / "Makefile").write_text("check:\n\tpython -m pytest -q\n", encoding="utf-8")
        db = SqliteStore(tmp / "memory.sqlite3")
        memory.store = lambda path=None: db          # this check's own store
        agents = tmp / "agents"
        proj = {"path": str(project.resolve()), "name": "project"}
        if not memory.settings.is_on(proj["path"]):
            print("Remember between runs is off in Settings, Memory: turn it on to check.")
            return 1
        a = planner.create(FIRST, ref, root=agents, project=proj)
        va = _turns(planner.first_turn(a), planner, agents)
        kept = [f for f in db.facts(proj["path"]) if f.kind == "remembered"]
        print("\nkept:", json.dumps([{"ref": f.ref, "text": f.text, "source": f.source}
                                     for f in kept], indent=1))
        b = planner.create(SECOND, ref, root=agents, project=proj)
        vb = _turns(planner.first_turn(b), planner, agents)
        if vb["state"] == "asking" or not vb.get("task"):
            vb = planner.say(vb["id"], "Decide the rest yourself and propose the task.",
                             root=agents)
            print(f"\n[planner] {vb['messages'][-1]['text'][:600]}")
        plan = vb.get("plan") or []
        print("\nplan:", json.dumps([{k: s.get(k) for k in ("n", "entry", "entry_point", "does",
                                                            "memory")} for s in plan], indent=1))
        texts = plan_runs.memory_texts(vb)
        wf = plan_runs.workflow_of_plan(vb["task"], plan, shared=True, code=False,
                                        memory=texts) if vb.get("task") and plan else {}
        used = [n for n in wf.get("nodes") or [] if "make check" in str(n.get("task") or "")]
        reqs = [int((v.get("usage") or {}).get("requests") or 0) for v in (va, vb)]
        print(f"\nmodel requests: first conversation {reqs[0]}, second {reqs[1]}, "
              f"total {sum(reqs)}")
        ok = bool(kept) and "make check" in kept[0].text and bool(used)
        print("\nresult:", "the remembered fact was kept and used in the plan" if ok else
              ("nothing was kept" if not kept else "the plan did not use the fact"))
        return 0 if ok else 1
    finally:
        for cid in ("a", "b"):
            conv = locals().get(cid)
            if conv is not None:
                planner.close(conv.id, root=tmp / "agents")
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        raise SystemExit(main(sys.argv[1:]))
