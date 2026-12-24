# tests/ui/test_before_merge.py
# Purpose: Checks the saved workflow a repository's changes go through before they are merged
#   (harness.record.before_merge, harness.ui.before_merge) against real host runs and the local GitHub
#   stand-in, as tests/ui/test_run_finish.py does: it starts once a pull request is green, on the pull
#   request's head, told that the project's files stay the source and which of them changed; Merge and
#   "merge it when it's green" wait for it; what it makes goes to the same pull request, which is then
#   merged; a round with nothing to change lets the merge go ahead; one that fails or is turned down
#   holds it, with Run it again and Skip it this time; a fix of what it pushed is a round of the
#   work's own workflow, and it runs again on that; the person's own pull requests; the choice, its
#   routes; and what starting needs (a dual-use entry's confirmation).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy
import json
import time

import pytest

from harness.host import cli as host_cli
from harness.host import graph, publish
from harness.record import before_merge as store
from harness.record import saved_workflows
from harness.record.audit import AuditLog
from harness.runtime import host_git
from harness.ui import before_merge, host_runs, notifications_routes, run_finish
from tests.host.host_world import act
from tests.host.test_host_checks import SETTINGS
from tests.support.github_world import FULL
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
    # (The world's catalog is a stand-in with no real manifests to check a workflow against.)
    monkeypatch.setattr(catalog_view, "workflow_problems", lambda wf: [])
    monkeypatch.setattr(before_merge, "_can_start", lambda *a: {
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
                  "may_change_nothing": bool(follow.get("may_change_nothing"))}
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


@needs_sandbox
def test_with_nothing_to_change_the_merge_goes_ahead(tmp_path, monkeypatch, chosen):
    w, g = _waiting(tmp_path, monkeypatch)
    _head, watch = _green(w, g)
    r = _drive(w, g, g["seen"][-1], act())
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


@needs_sandbox
def test_it_also_runs_on_a_pull_request_the_person_pushed(tmp_path, monkeypatch, chosen):
    w, g = _waiting(tmp_path, monkeypatch)
    store.choose(FULL, chosen["id"], {}, path=str(w.repo))
    # The person's own branch and pull request, made with git and on GitHub.
    _git(w.repo, "checkout", "-q", "-b", "mine")
    (w.repo / "app.py").write_text("def greet():\n    return 'hello, world'\n", encoding="utf-8")
    _git(w.repo, "-c", "user.name=me", "-c", "user.email=me@example.invalid", "commit", "-qam",
         "Greet the world")
    _git(w.repo, "push", "-q", "origin", "mine")
    head = _git(w.repo, "rev-parse", "mine")
    _git(w.repo, "checkout", "-q", "main")
    pr = g["client"].create_pull(FULL, head="mine", base="main", title="Greet the world", body="",
                                 draft=False)
    seen = len(g["seen"])
    before_merge.look_at_pushes(g["state"])
    assert len(g["seen"]) == seen, "one by another account is left alone"
    g["fake"].pulls[0]["user"] = {"login": "octo"}
    g["fake"].check_runs[head] = [{"name": "ci", "status": "in_progress"}]
    before_merge.look_at_pushes(g["state"])
    assert len(g["seen"]) == seen, "nothing starts before the checks passed"
    g["fake"].check_runs[head] = GREEN
    before_merge.look_at_pushes(g["state"])
    before_merge.look_at_pushes(g["state"])
    assert len(g["seen"]) == seen + 1, "once for each head"
    r = _drive(w, g, g["seen"][-1], act(workspace=RUST))
    assert "\n- app.py" in r.wf["nodes"][0]["task"]
    assert run_finish.approve(g["state"], r.run_id)[0] == 202
    run_finish.advance(g["state"], r.run_id)
    f = _view(g, r.run_id)["finish"]
    assert f["stage"] == "open" and f["pr"]["number"] == pr["number"], f
    new = _git(g["bare"], "rev-parse", "refs/heads/mine")
    assert _git(g["bare"], "rev-parse", f"{new}^") == head
    # Its own push is watched by its run: it does not run on that again, and Merge is offered.
    g["fake"].check_runs[new] = GREEN
    before_merge.look_at_pushes(g["state"])
    assert run_finish.poll(g["state"], r.run_id, now=time.time())["before"]["state"] == "passed"
    assert _view(g, r.run_id)["finish"]["stage"] == "ready"
    assert _git(w.repo, "rev-parse", "mine") == head, "their own branch is not touched"


@needs_sandbox
def test_an_entry_the_person_confirms_waits_for_their_tick(tmp_path, monkeypatch, chosen):
    confirm = [{"entry": "claude-code", "name": "Claude Code", "text": "I may test this."}]
    can = before_merge._can_start
    monkeypatch.setattr(before_merge, "_can_start", lambda *a: {**can(*a), "confirm": confirm})
    w, g = _waiting(tmp_path, monkeypatch)
    seen = len(g["seen"])
    _head, watch = _green(w, g)
    assert watch["before"]["state"] == "blocked" and watch["before"]["confirm"] == confirm, watch
    assert run_finish.act(g["state"], w.run_id, {"action": "before_run"})[0] == 409
    assert not [a for a in g["seen"][seen:] if "--follow-up" in a]
    # Not started, it is a notice: nothing else would say the merge waits for them.
    pr = run_finish.listing_pr(w.run_dir)
    assert pr["phase"] == "blocked" and notifications_routes.PR_WORDS["blocked"] == "failed"
    assert notifications_routes._pr_title("blocked", pr["number"], "", pr["workflow"]) \
        == "#1 waits: “Rust and audit” could not start"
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
