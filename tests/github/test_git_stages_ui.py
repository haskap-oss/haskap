# tests/github/test_git_stages_ui.py
# Purpose: Checks the Git stage routes of the real UI server: the plan, branch validation, the
#   previewed sentence, authorizing and carrying out an operation through `harness publish
#   --authorization`, declining, resuming, the status, and that the run page never says merged
#   before GitHub merged.
# Used by: pytest (scripts/run_tests.py collects it).
# The UI is served over the published-run world (tests/support/github_world.py, signed in as the
#   owner); the publish child the Approve tab starts is run in process against the UI's stand-in
#   GitHub (git_cmd), so every push and pull request is real git in the bare repository.

from __future__ import annotations

from tests.support.github_world import FULL, TOKEN, get, git, git_cmd, post

RUN = "run-1"


# Returns: an authorization body for operation op built from the plan p, overridden by kw.
def _body(p, op, **kw):
    body = {"operation": op, "confirm": True, "repo": p["repo"]["full_name"],
            "base": p["repo"]["default_branch"], "head_branch": p["suggested_branch"],
            "branch_mode": "new", "candidate_commit": p["candidate"]["commit"],
            "candidate_tree": p["candidate"]["tree"], "commit_message": "fix: total()",
            "pr_title": "fix: total()", "pr_body": "Summary", "draft": True}
    body.update(kw)
    return body


# Connects GitHub with the stand-in's token and returns the run's Git plan.
def _plan(ui):
    post(ui, "/api/github/connect", {"token": TOKEN})
    return get(ui, f"/api/run/{RUN}/git")


# Checks that the plan names the real default branch, the candidate, a valid suggested branch and
#   only the operations that apply (merge only once a pull request exists).
def test_the_plan_offers_the_operations_that_apply(ui):
    p = _plan(ui)
    assert p["available"] and p["repo"]["full_name"] == FULL
    assert p["repo"]["default_branch"] == "main" and p["base"]["fresh"] is True
    assert p["candidate"]["commit"] == ui["world"]["tip"]
    assert p["suggested_branch"] == "haskap/total-one-1"
    acts = {a["id"]: a for a in p["actions"]}
    assert acts["prepare_commit"]["enabled"] and acts["draft_pr"]["enabled"]
    assert acts["merge_pr"]["enabled"] is False and "no pull request" in acts["merge_pr"]["why_not"]
    assert acts["direct_commit"]["advanced"] is True
    _, v = post(ui, f"/api/run/{RUN}/git/validate-branch", {"name": "bad name", "mode": "new"})
    assert v["ok"] is False and "valid branch name" in v["error"]
    _, v = post(ui, f"/api/run/{RUN}/git/validate-branch", {"name": "main", "mode": "new"})
    assert v["ok"] is False and v["exists"] is True and v["suggested"]


# Checks that the preview gives the exact sentence and final commit and records nothing, and that
#   authorizing then carries out exactly that: one draft pull request whose head is the previewed
#   commit; a repeated request starts nothing.
def test_preview_then_authorize_opens_the_previewed_commit_as_a_draft_pr(ui):
    p = _plan(ui)
    body = _body(p, "open_pr")
    _, pv = post(ui, f"/api/run/{RUN}/git/preview", body)
    assert pv["ok"] and "open a draft pull request" in pv["sentence"]
    assert get(ui, f"/api/run/{RUN}/git/status?live=0")["authorizations"] == []
    answer, code = git_cmd(ui, RUN, {**body, "commit_time": pv["commit_time"]})
    assert code == 0 and answer["final_commit"] == pv["final_commit"]
    bare = ui["world"]["bare"]
    assert git(bare, "rev-parse", p["suggested_branch"]) == pv["final_commit"]
    [pr] = ui["fake"].pulls
    assert pr["draft"] and pr["head"]["sha"] == pv["final_commit"]
    st = get(ui, f"/api/run/{RUN}/git/status?live=0")
    assert st["git_state"] == "draft_pr_opened" and st["activity"] == "idle"
    lv = get(ui, f"/api/run/{RUN}/live")
    assert lv["publication"]["state"] == "published"
    assert lv["publication"]["git_state"] == "draft_pr_opened"
    again, code = git_cmd(ui, RUN, {**body, "commit_time": pv["commit_time"]})
    assert code is None and again["already_done"] and len(ui["fake"].pulls) == 1


# Checks that a refused request answers with its kind and starts nothing, that declining is
#   recorded, and that a failed operation resumes through the resume route.
def test_refusals_declines_and_resume_go_through_the_routes(ui):
    p = _plan(ui)
    answer, code = git_cmd(ui, RUN, _body(p, "open_pr", candidate_commit="0" * 40))
    assert code is None and answer["started"] is False and answer["kind"] == "candidate_changed"
    _, d = post(ui, f"/api/run/{RUN}/git/decline", {"operation": "open_pr"})
    assert {k: d[k] for k in ("declined", "operation")} == {"declined": True,
                                                             "operation": "open_pr"}
    assert d["approval"]["state"] == "awaiting_approval"
    ui["fake"].fail_next("POST", f"/repos/{FULL}/pulls", status=502,
                         body={"message": "Bad Gateway"})
    answer, code = git_cmd(ui, RUN, _body(p, "open_pr"))
    assert code == 3
    st = get(ui, f"/api/run/{RUN}/git/status?live=0")
    assert st["activity"] == "failed" and st["failure"]["kind"] == "pr_create_failed"
    assert get(ui, f"/api/run/{RUN}/live")["publication"]["state"] == "failed"
    _again, code = git_cmd(ui, RUN, {"auth_id": answer["auth_id"]}, action="resume")
    assert code == 0 and len(ui["fake"].pulls) == 1
    assert get(ui, f"/api/run/{RUN}/git/status?live=0")["git_state"] == "draft_pr_opened"


# Checks the merge path through the routes: the live status reads the pull request from GitHub,
#   merge is its own authorization, and merged is said only after GitHub merged it.
def test_merge_is_authorized_separately_and_merged_only_when_github_says(ui):
    p = _plan(ui)
    answer, code = git_cmd(ui, RUN, _body(p, "open_pr", draft=False))
    assert code == 0
    final = answer["final_commit"]
    ui["fake"].check_runs[final] = [{"name": "ci", "status": "completed",
                                     "conclusion": "success"}]
    st = get(ui, f"/api/run/{RUN}/git/status")
    assert st["live"] and st["git_state"] == "ready_to_merge" and st["pr"]["head_sha"] == final
    assert get(ui, f"/api/run/{RUN}/live")["publication"]["git_state"] != "merged"
    merge = {"operation": "merge_pr", "confirm": True, "repo": FULL, "pr_number": 1,
             "final_commit": final, "merge_method": "squash"}
    answer, code = git_cmd(ui, RUN, merge)
    assert code == 0 and ui["fake"].merges[0]["head"] == final
    assert get(ui, f"/api/run/{RUN}/git/status?live=0")["git_state"] == "merged"
    assert get(ui, f"/api/run/{RUN}/live")["publication"]["git_state"] == "merged"


# Checks that the preview and authorize routes refuse a candidate whose criterion a targeted check
#   refuted, naming it, with nothing recorded or started, even with it accepted as incomplete.
def test_the_routes_refuse_a_failed_criterion(ui):
    import json

    from harness.decide import criterion_checks as cc
    from tests.support.completeness_world import make_incomplete

    w = ui["world"]
    make_incomplete(w["run_dir"])
    (w["run_dir"] / cc.RECORD).write_text(json.dumps({
        "criterion": "AC4", "branch": w["wt"].branch, "round": 1, "candidate_id": "candidate-a",
        "commit": w["tip"], "result": "failed",
        "evidence": {"kind": "objective", "result": "failed", "detail": "no test"}}) + "\n")
    p = _plan(ui)
    body = _body(p, "open_pr", accept_incomplete="AC4")
    _, pv = post(ui, f"/api/run/{RUN}/git/preview", body)
    assert pv["ok"] is False and pv["problems"][0]["kind"] == "criterion_failed"
    answer, code = git_cmd(ui, RUN, body)
    assert code is None and answer["kind"] == "criterion_failed" and "AC4" in answer["error"]
    assert get(ui, f"/api/run/{RUN}/git/status?live=0")["authorizations"] == []
    assert ui["fake"].pulls == []
