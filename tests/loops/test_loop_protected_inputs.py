# tests/loops/test_loop_protected_inputs.py
# Purpose: Checks that a loop workflow registers the task's protected inputs, with the
#   evaluator's files and tests and the rubric, before its first agent starts, so the
#   sandbox mounts them read-only in every workspace and the path guard refuses them
#   (harness.loop.engine.run, harness.decide.protected).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-in agents (tests/support/loop_world.py): the one build records the run's
# protected list as its tools would read it. tests/security/test_protected_inputs_fs.py
# and test_protected_inputs_any_command.py show that the list read there is what the
# sandbox makes read-only.

from __future__ import annotations

import asyncio

from harness.decide import protected
from harness.models import EvaluatorSpec
from tests.support import loop_world as lw

LOOP = """
start: propose
states:
  propose: {action: build, agent: builder, next: [{else: done}]}
  done: {action: end, outcome: target_unmet}
success: [target_met]
"""
REPO = {"app.py": "VALUE = 1\n", "data/input.csv": "a,b\n1,2\n",
        "bench/evaluate.py": "print('{}')\n", "tests/test_app.py": "def test_ok():\n    pass\n",
        "rubric/rubric.yaml": ("artifact: document\ncriteria:\n  - {id: clear, description: "
                               "\"app.py says what VALUE is.\", check: judged, threshold: 7, "
                               "weight: 1}\n")}


# The task's protected files, the evaluator's files and tests and the rubric are the
# run's protected inputs when the first build starts, whatever was set before.
def test_a_loop_protects_the_tasks_inputs_before_its_first_agent(tmp_path):
    seen: list[tuple[str, ...]] = []

    # Records what the build's tools would protect, then changes app.py.
    def edit(wt, req):
        seen.append(protected.current())
        (wt / "app.py").write_text("VALUE = 2\n")

    repo = lw.make_repo(tmp_path, REPO)
    agents = lw.Standin(repo, builds={"propose": [{0: edit}]})
    task = lw.ticket(criteria=("VALUE is 2",), files=("app.py",),
                     protected=("data/input.csv", "bench/evaluate.py", "tests/test_app.py",
                                "rubric/rubric.yaml"),
                     evaluator=EvaluatorSpec(command="python3 bench/evaluate.py", metric="score",
                                             direction="max", files=("bench/evaluate.py",),
                                             tests=("tests/test_app.py",)),
                     rubric="rubric/rubric.yaml")
    protected.set_current(["left/from/before.txt"])
    try:
        asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                phase_=lw.phase(LOOP), ticket_=task))
    finally:
        protected.set_current([])
    assert seen, "the build never ran"
    assert set(seen[0]) == {"data/input.csv", "bench/evaluate.py", "tests/test_app.py",
                            "rubric/rubric.yaml"}, seen[0]
