# tests/ui/test_before_merge.py
# Purpose: Checks the saved workflow a repository's changes go through before they are merged
#   (harness.record.before_merge, harness.ui.before_merge) against real host runs and the local GitHub
#   stand-in, as tests/ui/test_run_finish.py does: it starts once a pull request is green, on the pull
#   request's head, told that the project's files stay the source and which of them changed; Merge and
#   "merge it when it's green" wait for it; what it makes goes to the same pull request, which is then
#   merged; a round with nothing to change lets the merge go ahead; one that fails or is turned down
#   holds it, with Run it again and Skip it this time; a fix of what it pushed is a round of the
#   work's own workflow, and it runs again on that; Rust it keeps beside a Python project, whose own
#   tests Haskap runs too (with the pinned Rust, else skipped), made on the first round and brought up
#   to date on a later one, or turned down; the person's own pull requests; the choice, its
#   routes; and what starting needs (a dual-use entry's confirmation).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy
import json
import os
import sys
import time

import pytest

from harness.host import cli as host_cli
from harness.host import graph, publish
from harness.record import before_merge as store
from harness.record import jsonl, saved_workflows
from harness.record.audit import AuditLog
from harness.runtime import host_git, ui_target
from harness.ui import before_merge, host_runs, notifications_routes, run_finish
from tests.host.host_world import act
from tests.host.test_host_checks import SETTINGS
from tests.support.github_world import FULL
from tests.support.rust_world import needs_rust
from tests.ui.test_run_finish import CID, _git, _open, _view, _waiting, needs_sandbox

GREEN = [{"name": "ci", "status": "completed", "conclusion": "success"}]
STEP = {"n": 1, "entry": "claude-code", "entry_point": "change",
        "does": "translates what changed to Rust", "uses": []}
RUST = {"rust/app.rs": "pub fn greet() -> &'static str {\n    \"hello, world\"\n}\n",
        "tests/test_rust.py": "from pathlib import Path\n\n\ndef test_rust():\n"
                              "    assert 'hello, world' in Path('rust/app.rs').read_text()\n"}


# A saved workflow of one step, chosen for the stand-in repository; what starting it needs is there.
@pytest.fixture
def chosen(monkeypatch):
    from harness.haskap_agents import catalog_view, workflow_recipes

    monkeypatch.setattr(before_merge, "ROUND_POLL", 0)
    monkeypatch.setattr(before_merge, "ENDING_FOR", 0)     # (test_one_only_starting_... tries again)
    # (The world's catalog is a stand-in with no real manifests to check a workflow against.)
    monkeypatch.setattr(catalog_view, "workflow_problems", lambda wf: [])
    monkeypatch.setattr(before_merge, "_can_start", lambda *a, **k: {
        "steps": [copy.deepcopy(STEP)], "model": "a/b", "second_model": "", "compute": "local",
        "why": "", "confirm": []})
    rec = saved_workflows.save(
        workflow_recipes.workflow_of_steps("Rust and audit", "Translates it.", [STEP]),
        name="Rust and audit", description="Translates it.",
        steps=workflow_recipes.plan_steps([STEP]),
        inputs=[{"name": "Crate", "hint": "Its folder", "default": "rust"}])
    store.choose(FULL, rec["id"], {}, path="")
    return rec


# Runs the round argv starts (``harness host run``) as that process would, its writing step doing
# ``script``. Returns its world, waiting for the person's decision.
def _drive(w, g, argv, script):
    rid = argv[argv.index("--run-id") + 1]
    follow = json.loads(argv[argv.index("--follow-up") + 1])
    r = copy.copy(w)
    r.run_id, r.run_dir, r.audit = rid, w.root / rid, AuditLog(w.root, rid)
    r.workspace = r.run_dir / "host" / "workspace"
    r.workspace.parent.mkdir(parents=True)
    host_cli.working_copy(w.repo, r.workspace)
    start = argv[argv.index("--start-ref") + 1]
    assert host_git.run(r.workspace, "checkout", "-q", "--detach", start).returncode == 0
    r.base = host_git.out(r.workspace, "rev-parse", "HEAD").strip()
    r.wf = json.loads((host_runs._ui_dir(g["state"], rid) / "workflow.json").read_text("utf-8"))
    r.settings = {**{k: v for k, v in SETTINGS.items() if k not in ("fail_to_pass", "protected")},
                  "may_change_nothing": bool(follow.get("may_change_nothing")),
                  "protected": tuple(a.split("=", 1)[1] for a in argv if a.startswith("--protected="))}
    w.script = {"claude-code": lambda _n: script}
    graph.write_json(r.run_dir / "host" / "run.json",
                     {"repo": str(w.repo), "follow_up": follow, "goal": "x"})
    r.status = r.host(r.wf, **r.settings).start()
    g["state"].worlds[rid] = r
    return r


# The first run's pull request, green, and the watch after it was read.
def _green(w, g):
    _open(w, g)
    head = publish.journal(w.run_dir)[-1]["head_sha"]
    g["fake"].check_runs[head] = GREEN
    return head, run_finish.poll(g["state"], w.run_id, now=time.time())


@needs_sandbox
def test_it_runs_once_the_pull_request_is_green_and_the_merge_waits(tmp_path, monkeypatch, chosen):
    from harness.haskap_agents import ledger

    w, g = _waiting(tmp_path, monkeypatch, conversation=CID)
    ledger.update(CID, {"kind": "standing", "text": "Merge it when it's green", "by": "person"})
    _open(w, g)
    head = publish.journal(w.run_dir)[-1]["head_sha"]
    g["fake"].check_runs[head] = [{"name": "ci", "status": "in_progress"}]
    seen = len(g["seen"])
    run_finish.poll(g["state"], w.run_id, now=time.time())
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "open" and f["before"] == {
        "name": "Rust and audit", "state": "next", "run_id": "", "waiting": False, "why": "",
        "confirm": []}, f
    assert len(g["seen"]) == seen, "nothing starts before the checks passed"
    g["fake"].check_runs[head] = GREEN
    watch = run_finish.poll(g["state"], w.run_id, now=time.time())
    assert watch["phase"] == "ready" and watch["before"]["state"] == "running", watch
    # Neither the standing request nor Merge merges it now, nor the run page's own Merge.
    assert not g["fake"].merges
    code, out = run_finish.merge(g["state"], w.run_id, {"method": "squash"})
    assert code == 409 and "Rust and audit" in out["error"], out
    code, out = host_runs.publish_step(g["state"], w.run_id, {"action": "merge"})
    assert code == 409 and out["kind"] == "before_merge", out
    assert run_finish.listing_pr(w.run_dir)["phase"] == "before"
    assert "Rust and audit has to finish" in ledger.of(CID)["pull_request"]["state"]
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "before" and f["before"]["state"] == "running", f
    # Read again, it starts no second round.
    seen = len(g["seen"])
    run_finish.poll(g["state"], w.run_id, now=time.time())
    assert len(g["seen"]) == seen
    # Its round starts from the pull request's head, on the first run's model, and is told what
    # changed and that the project's files stay the source.
    argv = g["seen"][-1]
    follow = json.loads(argv[argv.index("--follow-up") + 1])
    assert follow["head_sha"] == head and follow["may_change_nothing"] is True
    assert argv[argv.index("--model") + 1] == "a/b"
    r = _drive(w, g, argv, act(workspace=RUST))
    assert r.status["status"] == "waiting", r.status
    task = r.wf["nodes"][0]["task"]
    assert "stay so" in task and "\n- app.py" in task and "Crate: rust" in task, task
    assert "tests/ folder" in task and "Cargo.lock" in task and "known vulnerability" in task, "it is told what the checks refuse"
    f = _view(g, r.run_id)["finish"]
    assert f["stage"] == "done" and f["open_pr"] is True, f
    assert f["fixes"] == {"number": 1, "kind": "before", "name": "Rust and audit", "who": "",
                          "n": 0}, f
    run_finish.poll(g["state"], w.run_id, now=time.time())
    assert _view(g, w.run_id)["finish"]["before"]["waiting"] is True
    # Approved: it goes to the same pull request; the first run hands over; green again, the
    # standing request merges it, the workflow having finished on exactly that head.
    assert run_finish.approve(g["state"], r.run_id)[0] == 202
    run_finish.advance(g["state"], r.run_id)
    assert len(g["fake"].pulls) == 1
    new = _git(g["bare"], "rev-parse", "refs/heads/haskap/host-test")
    assert _git(g["bare"], "rev-parse", f"{new}^") == head
    assert "greet()" in _git(g["bare"], "show", f"{new}:app.py"), "Python stays the source"
    run_finish.poll(g["state"], w.run_id, now=time.time())
    assert _view(g, w.run_id)["finish"]["stage"] == "fixing"
    g["fake"].check_runs[new] = GREEN
    seen = len(g["seen"])
    watch = run_finish.poll(g["state"], r.run_id, now=time.time())
    assert watch["phase"] == "merged" and watch["merged_by"] == "standing", watch
    assert len(g["seen"]) == seen and g["fake"].merges[0]["head"] == new


# What the run that made the pull request may not change stays so for the workflow that then changes the
# same pull request: a round that does is refused, with the file named.
@needs_sandbox
def test_what_the_work_may_not_change_its_round_may_not_either(tmp_path, monkeypatch, chosen):
    from harness.host import needs_you

    w, g = _waiting(tmp_path, monkeypatch)
    ui = host_runs._ui_dir(g["state"], w.run_id) / "started.json"
    graph.write_json(ui, {**json.loads(ui.read_text("utf-8")), "protected": ["rust/**"]})
    _green(w, g)
    r = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    assert r.status["status"] != "waiting", "what it made is offered for approval"
    assert "rust/app.rs" in " ".join(needs_you.reasons(r.run_dir)), needs_you.reasons(r.run_dir)
    assert _view(g, r.run_id)["protected"] == [{"from": "pull_request", "entries": ["rust/**"], "number": 1}]


# Returns: The files the last run started may not change.
def _kept_from(g) -> list[str]:
    return [a.split("=", 1)[1] for a in g["seen"][-1] if a.startswith("--protected=")]


# A list set for the workflow holds with the one of the run that made the pull request; on one the person pushed it
# holds alone, and without one their last list for the project does.
@needs_sandbox
def test_its_own_list_holds_with_the_runs(tmp_path, monkeypatch, chosen):
    w, g = _waiting(tmp_path, monkeypatch)
    ui_target.keep_protected(str(w.repo), ["docs/**"])
    store.choose(FULL, chosen["id"], {}, path=str(w.repo), protected=["*.lock"])
    ui = host_runs._ui_dir(g["state"], w.run_id) / "started.json"
    graph.write_json(ui, {**json.loads(ui.read_text("utf-8")), "protected": ["rust/**", "*.lock"]})
    _green(w, g)
    assert _kept_from(g) == ["rust/**", "*.lock"]


@needs_sandbox
@pytest.mark.parametrize("own,want", [(None, ["docs/**"]), (["*.lock"], ["*.lock"]), ([], [])])
def test_on_a_pull_request_the_person_pushed_their_list_holds(tmp_path, monkeypatch, chosen, own, want):
    w, g, _head = _pushed(tmp_path, monkeypatch, chosen)
    ui_target.keep_protected(str(w.repo), ["docs/**"])
    store.choose(FULL, chosen["id"], {}, path=str(w.repo), protected=own)
    for _ in range(3):
        before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 1 and _kept_from(g) == want


# The page's save and its box: what is kept, what it begins with, which entries match no file.
def test_its_list_is_kept_with_the_choice(tmp_path, monkeypatch, chosen):
    monkeypatch.setattr(before_merge, "repositories", lambda state: [{"repo": FULL, "path": str(tmp_path)}])
    ui_target.keep_protected(str(tmp_path), ["docs/**"])
    body = {"repo": FULL, "workflow": chosen["id"], "inputs": {}, "pushes": True}
    assert before_merge.listing(None)["repos"][0]["protected"] == ["docs/**"]
    assert before_merge.save(None, {**body, "protected": ["rust/**"]})[0] == 200
    assert before_merge.save(None, body)[0] == 200
    assert before_merge.listing(None)["chosen"][0]["protected"] == ["rust/**"], "one that says nothing of it keeps it"
    assert before_merge.save(None, {**body, "protected": [1]})[0] == 400
    for more in ({}, {"press": "look"}):
        code, out = before_merge.save(None, {**body, **more, "protected": ["x" * 5000]})
        assert code == 400 and "longer than the name of a file can be" in out["error"], out
    assert before_merge.save(None, {**body, "protected": []})[0] == 200 and store.of(FULL)["protected"] == []
    assert before_merge.save(None, {"repo": FULL, "press": "look", "protected": ["x/**"]})[0] == 200
    assert before_merge.save(None, {"repo": "a/b", "press": "look", "protected": ["x/**"]})[0] == 400


# Leftovers of running the project (a __pycache__ it does not ignore) are not a change either.
@needs_sandbox
@pytest.mark.parametrize("left", [{}, {"__pycache__/app.cpython-312.pyc": "compiled"}],
                         ids=["nothing", "pycache"])
def test_with_nothing_to_change_the_merge_goes_ahead(tmp_path, monkeypatch, chosen, left):
    w, g = _waiting(tmp_path, monkeypatch)
    _head, watch = _green(w, g)
    r = _drive(w, g, g["seen"][-1], act(workspace=left) if left else act())
    assert r.status["status"] == "waiting", r.status
    assert run_finish.approve(g["state"], r.run_id)[0] == 202
    # The watch sees the round end without waiting for its next read.
    assert before_merge.moved_on(g["state"], w.run_id, watch, time.time())
    run_finish.advance(g["state"], w.run_id)
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "ready" and f["before"]["state"] == "passed", f
    # The round, the conversation's latest, shows that pull request's card and presses for it.
    f = _view(g, r.run_id)["finish"]
    assert f["stage"] == "ready" and f["run"] == w.run_id, f
    assert run_finish.merge(g["state"], w.run_id, {"method": "squash"})[0] == 200


@needs_sandbox
def test_turned_down_it_holds_the_merge_until_run_again_or_skipped(tmp_path, monkeypatch, chosen):
    w, g = _waiting(tmp_path, monkeypatch)
    _green(w, g)
    r = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    assert host_runs.decide(g["state"], r.run_id, {"decision": "reject"})[0] == 202
    run_finish.poll(g["state"], w.run_id, now=time.time())
    f = _view(g, r.run_id)["finish"]
    assert f["stage"] == "before" and f["run"] == w.run_id, f
    assert f["before"]["state"] == "failed" and "rejected" in f["before"]["why"], f
    assert run_finish.merge(g["state"], w.run_id, {"method": "squash"})[0] == 409
    # Run it again, pressed on the round's card, starts another; pressed twice, still one.
    code, out = run_finish.act(g["state"], r.run_id, {"action": "before_run"})
    assert code == 202 and out["run_id"] != r.run_id, out
    assert run_finish.act(g["state"], w.run_id, {"action": "before_run"})[0] == 409
    again = _drive(w, g, g["seen"][-1], act("failed", note="cargo is missing"))
    assert again.status["status"] == "ended"
    run_finish.poll(g["state"], w.run_id, now=time.time())
    f = _view(g, w.run_id)["finish"]
    assert f["before"]["state"] == "failed" and "cargo is missing" in f["before"]["why"], f
    # Try again on the failed round's own card is that round again, for the same pull request.
    v = _view(g, again.run_id)
    assert v["failure"] and v["before"]["of"] == w.run_id
    code, out = run_finish.act(g["state"], again.run_id, {"action": "rerun"})
    assert code == 202, out
    argv = g["seen"][-1]
    assert json.loads(argv[argv.index("--follow-up") + 1])["number"] == 1
    assert publish.watched(w.run_dir)["before"]["run_id"] == out["run_id"]
    # Skip it this time: Merge is offered, for this head only.
    assert run_finish.act(g["state"], out["run_id"], {"action": "before_skip"})[0] == 200
    assert _view(g, w.run_id)["finish"]["stage"] == "ready"
    assert run_finish.merge(g["state"], w.run_id, {"method": "squash"})[0] == 200


@needs_sandbox
def test_a_fix_of_what_it_pushed_is_a_round_of_the_work_and_it_runs_again(tmp_path, monkeypatch,
                                                                         chosen):
    w, g = _waiting(tmp_path, monkeypatch)
    _green(w, g)
    r = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    run_finish.approve(g["state"], r.run_id)
    run_finish.advance(g["state"], r.run_id)
    run_finish.poll(g["state"], w.run_id, now=time.time())
    new = _git(g["bare"], "rev-parse", "refs/heads/haskap/host-test")
    g["fake"].check_runs[new] = [{"name": "ci / lint", "status": "completed",
                                  "conclusion": "failure"}]
    assert run_finish.poll(g["state"], r.run_id, now=time.time())["phase"] == "failed"
    code, out = run_finish.fix(g["state"], r.run_id)
    assert code == 202, out
    # The fix is the first run's own workflow, from what the round pushed.
    ui = host_runs._ui_dir(g["state"], out["run_id"])
    assert next(n["id"] for n in json.loads((ui / "workflow.json").read_text("utf-8"))["nodes"]) \
        == "code"
    started = json.loads((ui / "started.json").read_text("utf-8"))
    assert "before" not in started and started["follow_up"]["run_id"] == r.run_id
    fix = _drive(w, g, g["seen"][-1], act(workspace={
        "app.py": "def greet():\n    \"\"\"Hi.\"\"\"\n    return 'hello, world'\n",
        "tests/test_doc.py": "from app import greet\n\n\ndef test_doc():\n"
                             "    assert greet.__doc__ == 'Hi.'\n"}))
    assert fix.status["status"] == "waiting", fix.status
    run_finish.approve(g["state"], fix.run_id)
    run_finish.advance(g["state"], fix.run_id)
    last = _git(g["bare"], "rev-parse", "refs/heads/haskap/host-test")
    g["fake"].check_runs[last] = GREEN
    watch = run_finish.poll(g["state"], fix.run_id, now=time.time())
    assert watch["before"]["state"] == "running" and watch["before"]["head"] == last, watch
    # Told only what changed since it last ran.
    wf = json.loads((host_runs._ui_dir(g["state"], watch["before"]["run_id"])
                     / "workflow.json").read_text("utf-8"))
    task = wf["nodes"][0]["task"]
    assert "already ran" in task and "\n- app.py" in task and "app.rs" not in task, task


@needs_sandbox
def test_a_round_whose_pull_request_moved_on_is_ended(tmp_path, monkeypatch, chosen):
    w, g = _waiting(tmp_path, monkeypatch)
    _green(w, g)
    r = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    # Someone pushes to the pull request while its round waits for the person.
    _git(w.repo, "commit", "-q", "--allow-empty", "-m", "by hand")
    _git(w.repo, "push", "-q", "-f", "origin", "HEAD:haskap/host-test")
    run_finish.poll(g["state"], w.run_id, now=time.time())
    assert publish.watched(w.run_dir)["before"]["state"] == "next"
    f = _view(g, r.run_id)["finish"]
    assert f["stage"] == "outdated" and f["before"]["name"] == "Rust and audit", f
    assert not (_view(g, r.run_id)["can"] or {}).get("decide")


# Commits ``files`` on the person's branch ``mine`` with git and pushes it, as they do from another
# clone of theirs (a branch their project's folder does not have). Returns: its newest commit.
def _push(w, files, *, message="Greet the world", start="main") -> str:
    there = w.repo.parent / "other-clone"
    if not there.exists():
        _git(w.repo, "clone", "-q", _git(w.repo, "remote", "get-url", "origin"), str(there))
        _git(there, "checkout", "-q", "-b", "mine", f"origin/{start}")
    else:
        _git(there, "pull", "-q", "--ff-only", "origin", "mine")
    for name, text in files.items():
        (there / name).parent.mkdir(parents=True, exist_ok=True)
        (there / name).write_text(text, encoding="utf-8")
    _git(there, "add", "-A")
    _git(there, "-c", "user.name=me", "-c", "user.email=me@example.invalid", "commit", "-qm", message)
    _git(there, "push", "-q", "origin", "mine")
    return _git(there, "rev-parse", "HEAD")


# The person's own pull request, green: a branch pushed with git, opened on GitHub itself. Returns:
# the world, the stand-in's parts, its newest commit.
def _pushed(tmp_path, monkeypatch, chosen):
    w, g = _waiting(tmp_path, monkeypatch)
    store.choose(FULL, chosen["id"], {}, path=str(w.repo))
    head = _push(w, {"app.py": "def greet():\n    return 'hello, world'\n"})
    g["client"].create_pull(FULL, head="mine", base="main", title="Greet the world", body="", draft=False)
    g["fake"].pulls[0]["user"] = {"login": "octo"}
    g["fake"].check_runs[head] = GREEN
    return w, g, head


# How many rounds were started so far; what this window keeps of the pull request the person pushed.
def _rounds(g) -> int:
    return sum("--follow-up" in a for a in g["seen"])


def _kept(g) -> dict:
    return next((p for p in before_merge.listing(g["state"])["pushed"]), {})


# A run whose folder may not be opened may have made the commit that a pull request has: nothing is started until that is known.
@needs_sandbox
@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="a folder is closed to its owner with Unix's rights")
@pytest.mark.parametrize("closed", ["", "host"])
def test_while_a_run_cannot_be_opened_no_round_is_paid_for_on_what_may_be_its_work(tmp_path, monkeypatch, chosen, closed):
    w, g, head = _pushed(tmp_path, monkeypatch, chosen)
    journal = w.run_dir / "host" / publish.PUBLISH / publish.JOURNAL
    journal.parent.mkdir(exist_ok=True)
    jsonl.append_text(journal, json.dumps({"event": "pr_opened", "repo": FULL, "number": 1, "head_sha": head}))
    folder = w.run_dir / closed
    rights = folder.stat().st_mode
    folder.chmod(0)
    try:
        for _ in range(2):
            with pytest.raises(PermissionError):
                before_merge.look_at_pushes(g["state"])
        assert not _rounds(g) and not _kept(g)
    finally:
        folder.chmod(rights)
    for _ in range(3):
        before_merge.look_at_pushes(g["state"])
    assert not _rounds(g), "it is Haskap's own commit"


@needs_sandbox
def test_it_also_runs_on_a_pull_request_the_person_pushed(tmp_path, monkeypatch, chosen):
    w, g, head = _pushed(tmp_path, monkeypatch, chosen)
    # Work of theirs not committed yet, on a branch of their own, is not in the way.
    _git(w.repo, "checkout", "-q", "-b", "elsewhere")
    (w.repo / "app.py").write_text("half done", encoding="utf-8")
    g["fake"].pulls[0]["user"] = {"login": "someone"}
    before_merge.look_at_pushes(g["state"])
    assert not _rounds(g) and not _kept(g), "one by another account is left alone"
    g["fake"].pulls[0]["user"] = {"login": "octo"}
    g["fake"].pulls[0]["draft"] = True
    before_merge.look_at_pushes(g["state"])
    assert not _rounds(g), "a draft is left alone"
    g["fake"].pulls[0]["draft"] = False
    g["fake"].check_runs[head] = [{"name": "ci", "status": "in_progress"}]
    before_merge.look_at_pushes(g["state"])
    assert not _rounds(g) and _kept(g)["state"] == "next", "nothing starts before the checks passed"
    g["fake"].check_runs[head] = GREEN
    before_merge.look_at_pushes(g["state"])
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 1, "once for each head"
    r = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    assert "\n- app.py" in r.wf["nodes"][0]["task"]
    before_merge.look_at_pushes(g["state"])
    assert _kept(g)["waiting"] is True and _kept(g)["run_id"] == r.run_id, _kept(g)
    # Haskap offers no Merge of its own before what it made is on the pull request.
    assert run_finish.merge(g["state"], r.run_id, {"method": "squash"})[0] == 404
    assert run_finish.approve(g["state"], r.run_id)[0] == 202
    run_finish.advance(g["state"], r.run_id)
    f = _view(g, r.run_id)["finish"]
    assert f["stage"] == "open" and f["pr"]["number"] == 1, f
    assert len(g["fake"].pulls) == 1
    new = _git(g["bare"], "rev-parse", "refs/heads/mine")
    assert _git(g["bare"], "rev-parse", f"{new}^") == head
    # Its own push is watched by its run: it does not run on that again. Merge waits for the checks
    # on what it pushed, and is then offered.
    g["fake"].check_runs[new] = [{"name": "ci", "status": "in_progress"}]
    before_merge.look_at_pushes(g["state"])
    run_finish.poll(g["state"], r.run_id, now=time.time())
    assert run_finish.merge(g["state"], r.run_id, {"method": "squash"})[0] == 409
    g["fake"].check_runs[new] = GREEN
    before_merge.look_at_pushes(g["state"])
    assert run_finish.poll(g["state"], r.run_id, now=time.time())["before"]["state"] == "passed"
    assert _view(g, r.run_id)["finish"]["stage"] == "ready" and _rounds(g) == 1
    assert run_finish.merge(g["state"], r.run_id, {"method": "squash"})[0] == 200
    assert g["fake"].merges[0]["head"] == new
    before_merge.look_at_pushes(g["state"])
    assert not _kept(g), "a merged one is not kept"
    assert _git(w.repo, "branch", "--show-current") == "elsewhere"
    assert (w.repo / "app.py").read_text(encoding="utf-8") == "half done"


# GitHub shows a pull request opened a moment ago as ready before it lists its checks.
@needs_sandbox
def test_one_just_opened_waits_for_its_checks_to_be_listed(tmp_path, monkeypatch, chosen):
    _w, g, head = _pushed(tmp_path, monkeypatch, chosen)
    del g["fake"].check_runs[head]
    before_merge.look_at_pushes(g["state"])
    assert not _rounds(g), "its checks may not be listed yet"
    g["fake"].check_runs[head] = [{"name": "ci", "status": "queued"}]
    before_merge.look_at_pushes(g["state"])
    assert not _rounds(g)
    # A repository with no checks at all: it runs once they had the time to appear.
    del g["fake"].check_runs[head]
    monkeypatch.setattr(run_finish, "CHECKS_APPEAR", 0)
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 1


@needs_sandbox
def test_what_the_person_pushes_meanwhile_ends_the_round_and_it_runs_again(tmp_path, monkeypatch,
                                                                         chosen):
    w, g, _head = _pushed(tmp_path, monkeypatch, chosen)
    before_merge.look_at_pushes(g["state"])
    r = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    second = _push(w, {"more.py": "A = 1\n"}, message="More")
    # Approved before Haskap looked: nothing of theirs is overwritten.
    assert run_finish.approve(g["state"], r.run_id)[0] == 202
    run_finish.advance(g["state"], r.run_id)
    assert _view(g, r.run_id)["finish"]["stage"] == "not_opened"
    assert _git(g["bare"], "rev-parse", "refs/heads/mine") == second
    before_merge.look_at_pushes(g["state"])
    assert _view(g, r.run_id)["finish"]["stage"] == "outdated" and _rounds(g) == 1
    g["fake"].check_runs[second] = GREEN
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 2
    r2 = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    assert "\n- more.py" in r2.wf["nodes"][0]["task"] and "\n- app.py" in r2.wf["nodes"][0]["task"]
    run_finish.approve(g["state"], r2.run_id)
    run_finish.advance(g["state"], r2.run_id)
    made = _git(g["bare"], "rev-parse", "refs/heads/mine")
    g["fake"].check_runs[made] = GREEN
    before_merge.look_at_pushes(g["state"])
    # They push once more, on top of what it made: it runs again, told only what changed since.
    third = _push(w, {"last.py": "B = 2\n"}, message="Last")
    assert _git(g["bare"], "rev-parse", f"{third}^") == made
    g["fake"].check_runs[third] = GREEN
    run_finish.poll(g["state"], r2.run_id, now=time.time())
    assert run_finish.merge(g["state"], r2.run_id, {"method": "squash"})[0] == 409
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 3
    r3 = _drive(w, g, g["seen"][-1], act(workspace={
        "rust/last.rs": "pub const B: i32 = 2;\n", "tests/test_last.py":
            "from last import B\n\n\ndef test_last():\n    assert B == 2\n"}))
    task = r3.wf["nodes"][0]["task"]
    assert "already ran" in task and "\n- last.py" in task and "app.py" not in task, task
    run_finish.approve(g["state"], r3.run_id)
    run_finish.advance(g["state"], r3.run_id)
    # The earlier round's card hands over to the one that pushed last, which offers Merge.
    before_merge.look_at_pushes(g["state"])
    run_finish.poll(g["state"], r2.run_id, now=time.time())
    f = _view(g, r2.run_id)["finish"]
    assert f["stage"] == "fixing" and f["fix_run"] == r3.run_id and f["before"]["state"] == "handed", f
    g["fake"].check_runs[_git(g["bare"], "rev-parse", "refs/heads/mine")] = GREEN
    assert run_finish.poll(g["state"], r3.run_id, now=time.time())["phase"] == "ready"
    # With nothing to change in what they push last, nothing is pushed and that card hands over too.
    fourth = _push(w, {"README.md": "# Greet\n"}, message="Say what it is")
    g["fake"].check_runs[fourth] = GREEN
    before_merge.look_at_pushes(g["state"])
    r4 = _drive(w, g, g["seen"][-1], act())
    assert run_finish.approve(g["state"], r4.run_id)[0] == 202
    before_merge.look_at_pushes(g["state"])
    assert _kept(g)["state"] == "passed" and _git(g["bare"], "rev-parse", "refs/heads/mine") == fourth
    assert _view(g, r4.run_id)["finish"]["stage"] == "before_passed"
    run_finish.poll(g["state"], r3.run_id, now=time.time())
    assert _view(g, r3.run_id)["finish"]["fix_run"] == r4.run_id
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 4


# The Rust a workflow keeps beside the project: the first round makes it, a later one brings it up to
# date for what the person pushed; each passes because Haskap ran the crate's own tests and one fails
# without the change. One whose tests do not catch it, or fail, is turned down with why.
@needs_rust()
def test_rust_kept_beside_the_project_is_tested_and_brought_up_to_date(tmp_path, monkeypatch, chosen):
    from harness.runtime import rust_tests

    home = rust_tests.toolchain()
    w, g, _head = _pushed(tmp_path, monkeypatch, chosen)
    monkeypatch.setattr(rust_tests, "toolchain", lambda: home)     # (the world's catalog has no Rust Anything)
    before_merge.look_at_pushes(g["state"])

    # The crate whose greet says ``said``, with tests that expect ``tested``.
    def crate(said, tested):
        return {"rust/src/lib.rs": f'pub fn greet() -> &\'static str {{\n    "{said}"\n}}\n',
                "rust/tests/greet.rs": f'#[test]\nfn greets() {{\n    assert!({tested});\n}}\n'}

    # Runs a round that makes ``files``. Returns: it, and its checks.json.
    def round_(files):
        r = _drive(w, g, g["seen"][-1], act(workspace=files))
        cand = json.loads((r.run_dir / "host" / "candidate.json").read_text("utf-8"))
        with open(f"{cand['folder']}/checks.json", encoding="utf-8") as f:
            return r, json.load(f)

    r, rec = round_({**crate("hello, world", 'greet::greet() == "hello, world"'), "rust/Cargo.toml":
                     '[package]\nname = "greet"\nversion = "0.1.0"\nedition = "2021"\n\n[workspace]\n',
                     "rust/.gitignore": "target\nCargo.lock\n"})
    assert r.status["status"] == "waiting", r.status
    assert [(s["language"], s["passed"], s["counts"]["passed"]) for s in rec["suites"]] == [
        ("", True, 1), ("Rust", True, 1)] and rec["efficacy"]["outcome"] == "new_code"
    f = _view(g, r.run_id)["finish"]
    assert "The project's tests, the Rust tests and" in f["checks"] and "passed." in f["checks"], f["checks"]
    assert "cargo test" in r.wf["nodes"][0]["task"], "the step is told what Haskap runs"
    run_finish.approve(g["state"], r.run_id)
    run_finish.advance(g["state"], r.run_id)
    g["fake"].check_runs[_git(g["bare"], "rev-parse", "refs/heads/mine")] = GREEN
    before_merge.look_at_pushes(g["state"])
    # They change what greet says; the workflow runs again and brings the Rust up to date.
    head = _push(w, {"app.py": "def greet():\n    return 'hello, world'.upper().lower()  # !\n"}, message="Louder")
    g["fake"].check_runs[head] = GREEN
    before_merge.look_at_pushes(g["state"])
    # First with a test that passes without the change too: turned down, as for Python.
    r2, rec = round_(crate("hello, world!", 'greet::greet().starts_with("hello")'))
    assert r2.status["status"] == "ended" and rec["efficacy"]["outcome"] == "unverified", (r2.status, rec["efficacy"])
    before_merge.look_at_pushes(g["state"])
    # Then with Rust that fails its test: the reason names the suite and the test.
    assert run_finish.act(g["state"], r2.run_id, {"action": "rerun"})[0] == 202
    r3, rec = round_(crate("hello", 'greet::greet() == "hello, world!"'))
    assert r3.status["status"] == "ended"
    f = _view(g, r3.run_id)
    assert "the Rust tests: 1 of 1 tests fail after the change (greets)" in json.dumps(f), f
    before_merge.look_at_pushes(g["state"])
    # Then right.
    assert run_finish.act(g["state"], r3.run_id, {"action": "rerun"})[0] == 202
    r4, rec = round_(crate("hello, world!", 'greet::greet() == "hello, world!"'))
    assert r4.status["status"] == "waiting" and rec["efficacy"]["outcome"] == "verified", (r4.status, rec["efficacy"])
    assert "rust/tests/greet.rs::greets" in json.dumps(rec), rec["efficacy"]


# A round under way ends with its pull request (closed, merged by hand, a check that failed after all)
# and with the choice.
@needs_sandbox
@pytest.mark.parametrize("ends", ["closed", "failed", "off", "pushes off", "another workflow"])
def test_a_round_nobody_needs_any_more_is_ended(tmp_path, monkeypatch, chosen, ends):
    from harness.runtime import notifications

    w, g, head = _pushed(tmp_path, monkeypatch, chosen)
    before_merge.look_at_pushes(g["state"])
    r = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    monkeypatch.setattr(notifications_routes, "_planner", dict)
    notifications_routes.scan(g["state"], force=True)
    if ends == "closed":
        g["fake"].pulls[0]["state"] = "closed"
    elif ends == "failed":
        g["fake"].check_runs[head] = [{"name": "ci", "status": "completed", "conclusion": "failure"}]
    elif ends == "off":
        store.clear(FULL)
    elif ends == "pushes off":
        store.choose(FULL, chosen["id"], {}, pushes=False)
    else:
        rec = saved_workflows.save(chosen["workflow"], name="Another", description="Audits it.",
                                   steps=chosen["steps"])
        store.choose(FULL, rec["id"], {})
    before_merge.look_at_pushes(g["state"])
    f = _view(g, r.run_id)["finish"]
    # Its card says it runs again only when it does, and no notice calls it a failure.
    assert f["stage"] == "outdated" and f["over"] is (ends != "failed"), f
    assert _rounds(g) == (2 if ends == "another workflow" else 1)
    notifications_routes.scan(g["state"], force=True)
    said = [(i["title"], i["done"]) for i in notifications.view()["items"] if i["run"] == r.run_id]
    assert said == [("Approval needed", True)], said
    assert _kept(g).get("state") == {"failed": "next", "another workflow": "running"}.get(ends)


@needs_sandbox
def test_one_that_failed_on_it_is_run_again_or_skipped(tmp_path, monkeypatch, chosen):
    w, g, _head = _pushed(tmp_path, monkeypatch, chosen)
    before_merge.look_at_pushes(g["state"])
    r = _drive(w, g, g["seen"][-1], act("failed", note="cargo is missing"))
    before_merge.look_at_pushes(g["state"])
    assert _kept(g)["state"] == "failed" and "cargo is missing" in _kept(g)["why"], _kept(g)
    assert _rounds(g) == 1, "a failed one is not started again by itself"
    # Try again on its own card is that round again, followed as the first was.
    code, out = run_finish.act(g["state"], r.run_id, {"action": "rerun"})
    assert code == 202 and _kept(g)["run_id"] == out["run_id"], out
    again = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    assert host_runs.decide(g["state"], again.run_id, {"decision": "reject"})[0] == 202
    before_merge.look_at_pushes(g["state"])
    assert _kept(g)["state"] == "failed" and "rejected" in _kept(g)["why"], _kept(g)
    # Run it again and Skip it this time where the Workflows tab lists it.
    press = {"repo": FULL, "number": 1}
    code, out = before_merge.save(g["state"], {**press, "press": "run"})
    assert code == 202 and _rounds(g) == 3, out
    assert before_merge.save(g["state"], {**press, "press": "run"})[0] == 409
    last = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    assert before_merge.save(g["state"], {**press, "press": "skip"})[0] == 200
    assert not (_view(g, last.run_id)["can"] or {}).get("decide")
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 3 and _kept(g)["state"] == "skipped", "not again on this commit"
    second = _push(w, {"more.py": "A = 1\n"})
    g["fake"].check_runs[second] = GREEN
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 4 and _kept(g)["state"] == "running", "the next commit is looked at again"
    assert before_merge.save(g["state"], {**press, "number": 9, "press": "skip"})[0] == 404


# One that cannot start has no run to say so: it is a notice, and the Workflows tab has its presses.
@needs_sandbox
def test_one_that_cannot_start_on_it_is_said_and_confirmed(tmp_path, monkeypatch, chosen):
    from harness.runtime import notifications

    can, why = before_merge._can_start, "Rust and audit is not installed."
    confirm = [{"entry": "claude-code", "name": "Claude Code", "text": "I may test this."}]
    monkeypatch.setattr(before_merge, "_can_start", lambda *a, **k: {**can(*a, **k), "why": why})
    _w, g, _head = _pushed(tmp_path, monkeypatch, chosen)
    monkeypatch.setattr(notifications_routes, "_planner", dict)
    said = lambda: [i for i in notifications.view()["items"] if "#1" in i["title"]]
    notifications_routes.scan(g["state"], force=True)
    before_merge.look_at_pushes(g["state"])
    before_merge.look_at_pushes(g["state"])
    assert _kept(g)["state"] == "blocked" and _kept(g)["why"] == why, _kept(g)
    notifications_routes.scan(g["state"], force=True)
    notifications_routes.scan(g["state"], force=True)
    (one,) = said()
    assert one["title"] == "“Rust and audit” could not start on #1" and one["words"] == why, one
    assert one["open"] == {"kind": "profiles", "id": "workflows"} and not one["done"]
    # What was missing is there now, and the entry asks for the person's yes: nothing starts without it.
    monkeypatch.setattr(before_merge, "_can_start", lambda *a, **k: {**can(*a, **k), "confirm": confirm})
    before_merge.look_at_pushes(g["state"])
    assert _kept(g)["confirm"] == confirm and not _rounds(g), _kept(g)
    notifications_routes.scan(g["state"], force=True)
    assert [(i["title"], i["done"]) for i in said()] == [
        ("“Rust and audit” needs your confirmation before it runs on #1", False),
        ("“Rust and audit” could not start on #1", True)], said()
    press = {"repo": FULL, "number": 1, "press": "run"}
    assert before_merge.save(g["state"], press)[0] == 409 and not _rounds(g)
    code, out = before_merge.save(g["state"], {**press, "confirmed": ["claude-code"]})
    assert code == 202 and _kept(g)["run_id"] == out["run_id"], out
    notifications_routes.scan(g["state"], force=True)
    assert all(i["done"] for i in said())


# One that is skipped in the moment it starts can neither be stopped nor turned down yet: it is ended as
# soon as it can be, also by the server's next start, and its approval is never asked for.
@needs_sandbox
@pytest.mark.parametrize("restarted", [False, True], ids=["same server", "server started again"])
def test_one_only_starting_is_ended_as_soon_as_it_can_be(tmp_path, monkeypatch, chosen, restarted):
    from harness.runtime import notifications

    _w, g, _head = _pushed(tmp_path, monkeypatch, chosen)
    monkeypatch.setattr(notifications_routes, "_planner", dict)
    notifications_routes.scan(g["state"], force=True)
    before_merge.look_at_pushes(g["state"])
    rid = _kept(g)["run_id"]
    monkeypatch.setattr(host_runs, "_busy", lambda r: r == rid)      # its process is only starting
    if not restarted:
        monkeypatch.setattr(before_merge, "ENDING_FOR", 90)
    assert before_merge.save(g["state"], {"repo": FULL, "number": 1, "press": "skip"})[0] == 200
    r = _drive(_w, g, g["seen"][-1], act(workspace=RUST))
    assert r.status["status"] == "waiting", r.status
    notifications_routes.scan(g["state"], force=True)
    monkeypatch.setattr(host_runs, "_busy", lambda r: False)
    if restarted:
        before_merge._end_left_over(g["state"])
    until = time.time() + 30
    while _view(g, rid)["state"] == "waiting" and time.time() < until:
        time.sleep(0.2)
    assert _view(g, rid)["state"] == "ended", _view(g, rid)["state"]
    assert _view(g, rid)["finish"]["over"] is True and _kept(g)["state"] == "skipped"
    notifications_routes.scan(g["state"], force=True)
    assert not [i["title"] for i in notifications.view()["items"] if i["run"] == rid]


# A commit the person pushes on top of a pull request Haskap opened is theirs: the workflow runs on it,
# and the card of Haskap's run hands over to that round once it pushed.
@needs_sandbox
def test_what_the_person_pushes_to_haskaps_pull_request_is_looked_at(tmp_path, monkeypatch, chosen):
    w, g = _waiting(tmp_path, monkeypatch)
    store.choose(FULL, chosen["id"], {}, path=str(w.repo))
    _green(w, g)
    g["fake"].pulls[0]["user"] = {"login": "octo"}
    first = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    there = tmp_path / "other-clone"
    _git(w.repo, "clone", "-q", "-b", "haskap/host-test", f"{g['git_base']}/{FULL}.git", str(there))
    (there / "more.py").write_text("A = 1\n", encoding="utf-8")
    _git(there, "add", "-A")
    _git(there, "-c", "user.name=me", "-c", "user.email=me@example.invalid", "commit", "-qm", "More")
    _git(there, "push", "-q", "origin", "HEAD")
    mine = _git(there, "rev-parse", "HEAD")
    g["fake"].check_runs[mine] = GREEN
    run_finish.poll(g["state"], w.run_id, now=time.time())
    assert _view(g, first.run_id)["finish"]["stage"] == "outdated"
    assert run_finish.merge(g["state"], w.run_id, {"method": "squash"})[0] == 409
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 2 and _kept(g)["state"] == "running"
    r = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    run_finish.approve(g["state"], r.run_id)
    run_finish.advance(g["state"], r.run_id)
    assert _git(g["bare"], "rev-parse", "haskap/host-test^") == mine
    before_merge.look_at_pushes(g["state"])
    run_finish.poll(g["state"], w.run_id, now=time.time())
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "fixing" and f["fix_run"] == r.run_id, f
    assert _rounds(g) == 2 and len(g["fake"].pulls) == 1


# With no run of theirs behind the pull request, its round goes as their last run on that project did;
# else on the model they last talked to Haskap with, that project's conversations first.
@needs_sandbox
def test_its_round_runs_as_the_persons_last_run_there(tmp_path, monkeypatch, chosen):
    import os

    from harness.haskap_agents import conversation

    w, g, _head = _pushed(tmp_path, monkeypatch, chosen)
    ui = host_runs._ui_dir(g["state"], w.run_id) / "started.json"
    was = json.loads(ui.read_text(encoding="utf-8"))
    graph.write_json(ui, {**was, "model": "a/small", "max_usd": 3, "compute": "pc-2"})
    assert before_merge._as_before(g["state"], str(w.repo)) == {
        "model": "a/small", "second_model": None, "compute": "pc-2", "max_usd": 3}
    asked = []
    can = before_merge._can_start
    monkeypatch.setattr(before_merge, "_can_start", lambda *a, **k: asked.append(a[2:]) or can(*a, **k))
    before_merge.look_at_pushes(g["state"])
    assert asked == [("a/small", "", "pc-2")]
    started = json.loads((host_runs._ui_dir(g["state"], _kept(g)["run_id"]) / "started.json")
                         .read_text(encoding="utf-8"))
    assert started["max_usd"] == 3 and "conversation" not in started["plan"], started
    # No run of theirs there (a round of the workflow is not one): their conversations.
    graph.write_json(ui, {**was, "before": {"of": ""}})
    files = []
    for n, (ref, path) in enumerate([("b/here", str(w.repo)), ("c/other", "/elsewhere")]):
        files.append(tmp_path / f"planner-{n}.json")
        graph.write_json(files[-1], {"connection": ref, "project": {"path": path}})
        os.utime(files[-1], (n + 1, n + 1))
    monkeypatch.setattr(conversation, "record_files", lambda kind: files)
    assert before_merge._as_before(g["state"], str(w.repo)) == {"model": "b/here"}
    files.pop(0)
    assert before_merge._as_before(g["state"], str(w.repo)) == {"model": "c/other"}
    files.clear()
    assert before_merge._as_before(g["state"], str(w.repo)) == {}


# What went wrong with one repository, or after a round began, never starts a second one.
@needs_sandbox
def test_a_look_that_fails_on_the_way_starts_nothing_twice(tmp_path, monkeypatch, chosen):
    w, g, _head = _pushed(tmp_path, monkeypatch, chosen)
    store.choose("acme/zebra", chosen["id"], {}, path=str(w.repo))     # not on the stand-in: refused
    store.choose("acme/aardvark", chosen["id"], {}, path=str(w.repo))
    before_merge.look_at_pushes(g["state"])
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 1 and _kept(g)["state"] == "running"


# The repository as the project's remote spells it is GitHub's, whatever its case.
@needs_sandbox
def test_a_repository_spelled_another_way_is_the_same(tmp_path, monkeypatch, chosen):
    _w, g, _head = _pushed(tmp_path, monkeypatch, chosen)
    g["fake"].pulls[0]["head"]["repo"] = {"full_name": "Acme/Widgets"}
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 1


# A pull request Haskap opened is its own run's, also while a round fixes review comments on it.
@needs_sandbox
def test_haskaps_own_pull_request_is_never_taken_for_the_persons(tmp_path, monkeypatch, chosen):
    w, g = _waiting(tmp_path, monkeypatch)
    store.choose(FULL, chosen["id"], {}, path=str(w.repo))
    _green(w, g)
    g["fake"].pulls[0]["user"] = {"login": "octo"}
    assert _rounds(g) == 1
    path = w.run_dir / "host" / publish.PUBLISH / publish.WATCH
    graph.write_json(path, {**publish.watched(w.run_dir), "phase": "fixing", "fix_run": "host-fix"})
    before_merge.look_at_pushes(g["state"])
    assert _rounds(g) == 1 and not _kept(g)


@needs_sandbox
def test_an_entry_the_person_confirms_waits_for_their_tick(tmp_path, monkeypatch, chosen):
    confirm = [{"entry": "claude-code", "name": "Claude Code", "text": "I may test this."}]
    can = before_merge._can_start
    monkeypatch.setattr(before_merge, "_can_start", lambda *a, **k: {**can(*a, **k), "confirm": confirm})
    w, g = _waiting(tmp_path, monkeypatch)
    seen = len(g["seen"])
    _head, watch = _green(w, g)
    assert watch["before"]["state"] == "blocked" and watch["before"]["confirm"] == confirm, watch
    assert run_finish.act(g["state"], w.run_id, {"action": "before_run"})[0] == 409
    assert not [a for a in g["seen"][seen:] if "--follow-up" in a]
    # Not started, it is a notice: nothing else would say the merge waits for them.
    pr = run_finish.listing_pr(w.run_dir)
    assert pr["phase"] == "blocked"
    row = {"state": "ended", "outcome": "completed", "reason": "", "goal": "", "purpose": "", "entry": "",
           "entry_name": "", "question": "", "browser": "", "pr": pr}
    _seen, [note], _done = notifications_routes._NOTICES.decide({}, None, None, {w.run_id: row}, None, None, None)
    assert (note["event"], note["title"]) == ("failed", "#1 waits: “Rust and audit” could not start")
    code, out = run_finish.act(g["state"], w.run_id, {"action": "before_run",
                                                      "confirmed": ["claude-code"]})
    assert code == 202, out
    started = json.loads((host_runs._ui_dir(g["state"], out["run_id"])
                          / "started.json").read_text("utf-8"))
    assert started["confirmed"] == {"claude-code": "I may test this."}


# The choice: one per repository, its inputs filled (a default for one not said), and none for a
# workflow that is not there or whose inputs are missing.
def test_the_choice_is_kept_per_repository():
    from harness.haskap_agents import workflow_recipes

    wf = workflow_recipes.workflow_of_steps("Audit", "Audits it.", [STEP])
    a = saved_workflows.save(wf, name="Audit", description="Audits it.", steps=[STEP],
                             inputs=[{"name": "Level", "hint": "How strict"}])
    with pytest.raises(store.BeforeMergeError, match="Level"):
        store.choose("Acme/Widgets", a["id"])
    with pytest.raises(store.BeforeMergeError, match="no such"):
        store.choose("Acme/Widgets", "ws-0000000000")
    with pytest.raises(store.BeforeMergeError, match="repository"):
        store.choose("widgets", a["id"], {"Level": "high"})
    store.choose("Acme/Widgets", a["id"], {"level": "high"}, path="/p")
    got = store.of("acme/widgets")
    assert got["inputs"] == {"Level": "high"} and got["pushes"] is True and got["path"] == "/p"
    store.choose("acme/widgets", a["id"], {"Level": "low"}, pushes=False)
    assert [(r["inputs"], r["pushes"], r["path"]) for r in store.every()] == [
        ({"Level": "low"}, False, "/p")]
    pr = {"repo": "acme/widgets", "head_sha": "a" * 40}
    assert before_merge.holds(pr, {}) == "Audit"
    # Deleted, it still holds the merge (it is restored, or another is chosen), named as it was.
    saved_workflows.trash(a["id"])
    assert before_merge.holds(pr, {}) == "Audit"
    assert before_merge._launch(None, got, {"number": 1}, path="", start_ref="")["state"] \
        == "blocked"
    assert store.clear("ACME/widgets") and not store.clear("acme/widgets")
    assert before_merge.holds(pr, {}) == ""


# What starting needs is read from the catalog and the connections: an entry not installed and no
# connection its steps work on are said by name; the run's model is kept when every step takes it.
def test_what_starting_it_needs(monkeypatch):
    from harness.entries import setup
    from harness.ui import plan_runs

    rec = {"steps": [{"entry": "gitleaks", "entry_point": "scan", "does": "scans it"},
                     {"entry": "superpowers", "does": "audits it"}], "workflow": {}}
    refs = [{"ref": r, "route": r.split("/")[0], "route_name": "x", "model": "m",
             "connection": "api_key", "connection_name": "x", "works": ok, "why": ""}
            for r, ok in (("one/m", True), ("two/m", True), ("bad/m", False))]
    monkeypatch.setattr(host_runs, "connections_for", lambda m: refs)
    monkeypatch.setattr(plan_runs, "compute_of_plan", lambda ms: [
        {"id": "local", "kind": "this_pc", "startable": True}])
    monkeypatch.setattr(setup, "_installed", lambda e: e.id != "gitleaks")
    got = before_merge._can_start(rec, "", "two/m", "", "local")
    assert "itleaks is not installed" in got["why"], got
    monkeypatch.setattr(setup, "_installed", lambda e: True)
    got = before_merge._can_start(rec, "", "two/m", "", "pc-2")
    assert not got["why"] and got["model"] == "two/m" and got["compute"] == "local", got
    assert before_merge._can_start(rec, "", "bad/m", "", "local")["model"] == "one/m"
    monkeypatch.setattr(host_runs, "connections_for", lambda m: refs[2:])
    assert "None of your connections" in before_merge._can_start(rec, "", "", "", "local")["why"]


# A workflow with a shape of its own (an imported one) keeps its checks but the one that some files
# changed: a round may find nothing to change.
def test_a_workflow_of_its_own_shape_may_change_nothing(monkeypatch):
    from harness.haskap_agents import planner, workflow_recipes

    wf = {"nodes": [{"id": "code", "type": "entry"},
                    {"id": "checks", "type": "check", "kinds": ["files", "tests"]}]}
    monkeypatch.setattr(workflow_recipes, "for_run", lambda *a: (copy.deepcopy(wf), "", []))
    monkeypatch.setattr(planner, "checked", lambda w: (w, "", []))
    got, why = before_merge._workflow_of({"name": "Audit", "shape": "own"}, "Audit it", [], [])
    assert not why and [n.get("kinds") for n in got["nodes"]] == [None, ["tests"]]
