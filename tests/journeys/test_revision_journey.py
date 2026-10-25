# tests/journeys/test_revision_journey.py
# Purpose: Checks the revision loop after Request changes on real runs: the feedback reaches the
#   Task Planner and the builder, the revision builds on the reviewed candidate's exact commit,
#   the earlier candidate is kept, the lineage and its request accounting, fresh reviews and a
#   fresh approval, duplicate submissions, a UI restart and failures during a revision.
# Used by: pytest (scripts/run_tests.py collects it).
# The world is tests/support/standin.py's (the real UI server, the real sandboxed `harness
# spec-turn` and `harness run`/`harness resume --revision` it starts, the target's own suite;
# only the models are scripted, by role and by the person's feedback). One task is planned and
# run once for the module; its candidate then receives Request changes through the run page's
# route (POST /api/run/<id>/git/request-changes): revision 2 (a code change with several
# constraints) and, on revision 2, revision 3 (more tests only).

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
XDG = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")
FEEDBACK = ("Before this can go in:\n"
            "1. Refuse a per_page below 1 with ValueError.\n"
            "2. Keep the function name total_pages.\n"
            "3. Add no new dependency.")
MORE_TESTS = "Only add a test for an empty list; do not change src/paginate.py."


# Returns: the audit rows of run_dir.
def _rows(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Returns: the rows of run_dir whose event is name.
def _of(run_dir: Path, name: str) -> list[dict]:
    return [e for e in _rows(run_dir) if e.get("event") == name]


# Runs git in repo and returns its stripped output.
def _git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


# Waits until pred() is true, or fails after timeout seconds naming what.
def _wait(pred, what: str, timeout: float = 600.0):
    end = time.monotonic() + timeout
    while True:
        got = pred()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.5)


# Returns: the judged candidate of run_dir ({candidate_id, commit, tree, branch, base_sha}).
def _candidate(run_dir: Path) -> dict:
    from harness.record import taken_up_candidate

    return taken_up_candidate.judged(_rows(run_dir))


# Sends Request changes for run_id's candidate through the run page's route.
# Returns: (status, answer).
def _request_changes(ui, run_id: str, feedback: str, rid: str):
    from tests.support.github_world import post

    c = _candidate(ui["state"].runs_root / run_id)
    return post(ui, f"/api/run/{run_id}/git/request-changes", {
        "candidate_id": c["candidate_id"], "candidate_commit": c["commit"],
        "candidate_tree": c["tree"], "feedback": feedback, "request_id": rid})


# Returns: the revision view of run_id once it is no longer under way.
def _settled(ui, run_id: str, timeout: float = 900.0) -> dict:
    return _wait(lambda: (v := ui["state"].revision_view(run_id)) and v.get("phase") in (
        "ready", "failed", "stopped", "needs_budget") and v, f"revision of {run_id}", timeout)


# Module fixture: the stand-in UI, one task planned and run to a candidate awaiting approval,
# then revision 2 requested with FEEDBACK (and the same request sent again, and a second
# request at once) and revision 3 with MORE_TESTS on revision 2. Yields the UI dict with
# "parent", "child", "grandchild", "first" (the first answer), "again", "second", "busy",
# "parent_audit_sha" (before the request) and "budget_before".
@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from harness.github import client as gh_client
    from harness.record import revision as rev
    from harness.ui import reader
    from tests.support import standin

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    data = tmp_path_factory.mktemp("revision")
    switches = standin.switches_dir("revision", data.name)
    with pytest.MonkeyPatch.context() as mp:
        import os

        for name in (*XDG, "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER",
                     "HASKAP_JOURNEY_BARE", "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_BLOCK",
                     "HASKAP_JOURNEY_REVISION_HOLD", "HASKAP_JOURNEY_REVISION_PLAN_HOLD"):
            mp.setenv(name, os.environ.get(name, ""))
        mp.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
        ui = standin.start_ui(data, switches)
        ui["switches"] = switches
        ui["env"] = {k: os.environ[k] for k in XDG}
        try:
            from harness.github import auth

            state = ui["state"]
            auth.save_token(standin.TOKEN)
            assert state.github_select(standin.FULL)["ok"]
            conv = demo_walkthrough._conversation(state, "Count a partial last page in "
                                                         "total_pages", "rev")
            parent = demo_walkthrough._run(state, conv, "rev", builders=1)
            # Until its process exits, the run holds the working copy.
            state.started[parent].process.wait(timeout=300)
            pdir = state.runs_root / parent
            ui["parent_audit_sha"] = hashlib.sha256((pdir / "audit.jsonl").read_bytes()).hexdigest()
            ui["budget_before"] = rev.budget(pdir, None)
            # The person's request, then the same request again and another one at once.
            (switches / "revision-plan-hold").write_text("on")
            ui["first"] = _request_changes(ui, parent, FEEDBACK, "rq-1")
            ui["again"] = _request_changes(ui, parent, FEEDBACK, "rq-1")
            ui["second"] = _request_changes(ui, parent, "Something else.", "rq-2")
            c = _candidate(pdir)
            ui["busy"] = state.start_revision(parent, {
                "request_id": "rq-3", "feedback": "x", "candidate_id": c["candidate_id"],
                "candidate_commit": c["commit"], "candidate_tree": c["tree"]})
            ui["planning_view"] = state.revision_view(parent)
            (switches / "revision-plan-hold").unlink()
            ui["view2"] = _settled(ui, parent)
            ui["parent"], ui["child"] = parent, ui["view2"]["child_run_id"]
            cdir = state.runs_root / ui["child"]
            _wait(lambda: not reader.live_view(cdir)["running"], "the revision run's end")
            ui["more"] = _request_changes(ui, ui["child"], MORE_TESTS, "rq-4")
            ui["view3"] = _settled(ui, ui["child"])
            ui["grandchild"] = ui["view3"]["child_run_id"]
            yield ui
        finally:
            standin.stop_runs(ui)
            ui["httpd"].shutdown()
            ui["httpd"].server_close()
            shutil.rmtree(switches, ignore_errors=True)


# Provides the world with this test's XDG variables pointed at its directories (the suite gives
# every test its own; the world's publication records and sign-ins are in the world's).
@pytest.fixture
def w(world, monkeypatch):
    for k, v in world["env"].items():
        monkeypatch.setenv(k, v)
    return world


# 8: the same request sent twice starts one revision, and a second request while one is under
#   way starts nothing (refused by the route, and by start_revision itself).
def test_duplicate_submissions_start_at_most_one_revision(w):
    from harness.record import revision as rev

    status, first = w["first"]
    assert status == 200 and first["ok"] and first["revision_start"]["started"], first
    assert first["revision_start"]["phase"] == "planning"
    _, again = w["again"]
    assert again["repeated"] and not again["revision_start"]["started"]
    _, second = w["second"]
    assert second["ok"] is False and second["kind"] == "already_requested", second
    assert w["busy"]["started"] is False and w["busy"]["kind"] == "busy", w["busy"]
    pdir = w["state"].runs_root / w["parent"]
    reqs = rev.requests(rev.read(pdir))
    assert [r["request_id"] for r in reqs] == ["rq-1"]
    assert len([e for e in rev.read(pdir) if e.get("event") == "revision_started"]) == 1
    assert w["planning_view"]["phase"] == "planning"
    assert "Haskap is revising the candidate" in w["planning_view"]["words"]


# 9: feedback with several constraints reaches the Task Planner verbatim (its conversation,
#   under the request id), its plan names each, and the builder is given the feedback verbatim.
def test_feedback_with_several_constraints_reaches_planner_and_builder(w):
    from harness.decide import spec_session

    state = w["state"]
    v = w["view2"]
    s = spec_session.load(state.tickets_root, v["session_id"])
    human = [t for t in s.turns if t.who == "human" and t.id == "rq-1"]
    assert len(human) == 1 and human[0].text == FEEDBACK
    assert any(t.who == "system" and t.text.startswith(spec_session.CHANGES_REQUESTED)
               for t in s.turns)
    plan = v["plan"]
    for line in FEEDBACK.splitlines()[1:]:
        assert line in plan["must_change"], plan
    cdir = state.runs_root / w["child"]
    [started] = _of(cdir, "revision_started")
    assert started["feedback"] == FEEDBACK and started["request_id"] == "rq-1"
    spans = [json.loads(x) for x in (cdir / "spans.jsonl").read_text().splitlines() if x.strip()]
    prompts = [sp.get("prompt") or "" for sp in spans if sp.get("role") == "builder"
               and not sp.get("tool_name")]
    assert prompts and all(FEEDBACK in p for p in prompts)
    assert "REQUESTED CHANGES (REVISION 2)" in prompts[0]


# 10 and 12: an incremental code change on the reviewed candidate: the revision's baseline is
#   the candidate's exact commit and tree (checked before the builder), the builder's worktree
#   starts with the candidate's files, and the revised commit descends from it with only the
#   requested change on top.
def test_the_revision_builds_on_the_reviewed_candidate(w):
    state = w["state"]
    pdir, cdir = state.runs_root / w["parent"], state.runs_root / w["child"]
    old = _candidate(pdir)
    [base] = _of(cdir, "revision_baseline")
    assert base["verified"] is True
    assert (base["commit"], base["tree"], base["base"]) == (old["commit"], old["tree"],
                                                            old["base_sha"])
    [build] = _of(cdir, "build")
    assert build["parent_ref"] == old["commit"] and build["base_ref"] == old["base_sha"]
    assert set(build["files"]) == {"src/paginate.py", "test_paginate.py"}
    spans = [json.loads(x) for x in (cdir / "spans.jsonl").read_text().splitlines() if x.strip()]
    said = [json.loads(sp["response"]) for sp in spans if sp.get("role") == "builder"
            and not sp.get("tool_name") and sp.get("response")]
    assert said and said[-1]["what_changed"].startswith("STARTED FROM THE REVIEWED CANDIDATE")
    new = _candidate(cdir)
    copy = Path(_of(cdir, "working_copy")[0]["path"])
    subprocess.run(["git", "-C", str(copy), "merge-base", "--is-ancestor", old["commit"],
                    new["commit"]], check=True)
    on_top = _git(copy, "diff", "--name-only", old["commit"], new["commit"]).split()
    assert sorted(on_top) == ["src/paginate.py", "test_paginate.py"]
    code = _git(copy, "show", f"{new['commit']}:src/paginate.py")
    assert "raise ValueError" in code and "-(-len(items) // per_page)" in code
    [skipped] = [e for e in _of(cdir, "stage_skipped") if e.get("stage") == "compare"]
    assert "revision 2" in skipped["condition"]


# 13: the earlier candidate is an immutable checkpoint: its branch still names its commit, its
#   record is byte for byte what it was, and its journals say what happened.
def test_the_previous_candidate_is_kept(w):
    state = w["state"]
    pdir = state.runs_root / w["parent"]
    old = _candidate(pdir)
    copy = Path(_of(pdir, "working_copy")[0]["path"])
    assert _git(copy, "rev-parse", old["branch"]) == old["commit"]
    assert hashlib.sha256((pdir / "audit.jsonl").read_bytes()).hexdigest() == \
        w["parent_audit_sha"]
    from harness.github.record import read_publication

    events = [r.get("event") for r in read_publication(w["parent"])]
    assert "changes_requested" in events and "authorized" not in events


# 14: the lineage: task -> candidate 1 -> feedback -> plan -> candidate 2 -> feedback ->
#   candidate 3, each revision a new run continuing the one revised, with revision numbers
#   apart from rounds.
def test_the_lineage_links_each_revision(w):
    from harness.record import lineage
    from harness.record import revision as rev

    state = w["state"]
    p, c, g = (state.runs_root / w[k] for k in ("parent", "child", "grandchild"))
    assert [d.name for d in lineage.dirs(g)] == [g.name, c.name, p.name]
    assert _of(c, "run_start")[0]["resumed_from"] == p.name
    assert _of(c, "run_start")[0]["root_run"] == _of(g, "run_start")[0]["root_run"] == p.name
    assert (rev.number_of(p), rev.number_of(c), rev.number_of(g)) == (1, 2, 3)
    assert [e["round"] for e in _of(c, "round_start")] == [1]
    v = state.revision_view(c.name)
    assert v["of"]["parent_run_id"] == p.name and v["of"]["revision"] == 2
    assert v["of"]["baseline"]["commit"] == _candidate(p)["commit"]
    assert v["child_run_id"] == g.name and v["revision"] == 3
    assert state.revision_view(p.name)["child_run_id"] == c.name
    assert rev.made_in_lineage(g) == 2


# 15: the revisions count against the lineage's request authorization: each revision run's
#   limit is what is left of the task's authorization after every run of the lineage, never a
#   new default budget, and the lineage's count adds up every run's ledger.
def test_request_accounting_across_revisions(w):
    from harness.subscription import request_budget, request_ledger

    state = w["state"]
    p, c, g = (state.runs_root / w[k] for k in ("parent", "child", "grandchild"))
    [first] = _of(p, "request_limit_set")
    [second] = _of(c, "request_limit_set")
    [third] = _of(g, "request_limit_set")
    used_p = request_ledger.lineage_used(p)["requests"]
    used_c = request_ledger.lineage_used(c)["requests"]
    assert second["lineage_used"] == used_p and second["kind"] == "rest"
    assert second["limit"] == first["limit"] - used_p
    assert third["lineage_used"] == used_c
    assert third["limit"] == first["limit"] - used_c
    task = request_budget.task_count(g)
    assert task["authorized"] == first["limit"]
    assert task["used"] == request_ledger.lineage_used(g)["requests"] > used_c > used_p


# 16: the revised candidate is reviewed again by independent reviewers on its own tree: no
#   verdict about the earlier candidate carries over.
def test_the_revised_candidate_is_reviewed_again(w):
    state = w["state"]
    pdir, cdir = state.runs_root / w["parent"], state.runs_root / w["child"]
    [build] = _of(cdir, "build")
    old = {e["diff_sha256"] for e in _of(pdir, "verdict")}
    verdicts = _of(cdir, "verdict")
    assert verdicts and {v["diff_sha256"] for v in verdicts} == {build["diff_sha256"]}
    assert not old & {build["diff_sha256"]}
    families = {build["family"], *(x.get("family") for x in build.get("contributors") or [])}
    assert not {v["family"] for v in verdicts} & families
    spans = [json.loads(x) for x in (cdir / "spans.jsonl").read_text().splitlines() if x.strip()]
    reviews = [sp for sp in spans if str(sp.get("role", "")).endswith("reviewer")
               and not sp.get("tool_name")]
    assert reviews and all(sp.get("outcome") != "replayed" for sp in reviews)
    new = _candidate(cdir)
    scrubs = [e for e in _of(cdir, "scrub_verified") if e.get("commit")]
    assert scrubs and {e["tree"] for e in scrubs} == {new["tree"]}


# 18: the revised candidate waits for a fresh approval of its own: nothing is authorized for
#   it, and the run it revises offers nothing to publish while its change request is open.
def test_the_revised_candidate_awaits_a_fresh_approval(w):
    from harness.github.record import read_publication
    from harness.ui import reader

    state = w["state"]
    cdir = state.runs_root / w["child"]
    assert _of(cdir, "ticket_outcome")[-1]["status"] == "awaiting_approval"
    # Its post-run integrity validation passes, as any candidate's must before approval.
    got = _wait(lambda: (i := reader.integrity_of(cdir))["state"] != "pending" and i,
                "the revision run's validation", 300)
    assert got["state"] == "passed", got
    assert [r for r in read_publication(w["child"]) if r.get("event") == "authorized"] == []
    assert w["view2"]["phase"] == "ready"
    assert w["view2"]["candidate_commit"] == _candidate(cdir)["commit"]
    from tests.support.github_world import get

    st = get(w, f"/api/run/{w['parent']}/git/status?live=0")
    assert st["approval"]["state"] == "changes_requested"
    assert st["approval"]["can"]["approve"] is False


# 11: feedback asking only for more tests: the plan keeps the code unchanged, and the revision's
#   change on top of the earlier candidate touches the tests alone.
def test_feedback_asking_only_more_tests_changes_only_tests(w):
    state = w["state"]
    cdir, gdir = state.runs_root / w["child"], state.runs_root / w["grandchild"]
    v = w["view3"]
    assert v["phase"] == "ready" and v["plan"]["must_stay_unchanged"] == ["src/paginate.py"]
    old, new = _candidate(cdir), _candidate(gdir)
    copy = Path(_of(gdir, "working_copy")[0]["path"])
    assert _git(copy, "diff", "--name-only", old["commit"], new["commit"]).split() == [
        "test_paginate.py"]
    [build] = _of(gdir, "build")
    assert build["parent_ref"] == old["commit"]
