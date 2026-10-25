# tests/storage/test_origin_moved_during_pause.py
# Purpose: Checks end to end a paused run whose original repository moved on: resuming
#   continues on the recorded base with the exact working state and nothing redone, and
#   starting again from the newer commit is an explicit, previewed and approved action that
#   rebuilds on it.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/execution/test_newer_base_requirements_run.py,
#   tests/execution/test_newer_base_ticket_link.py,
#   tests/security/test_record_isolation_runs.py and tests/spending/test_checkpoint_names.py
#   import its helpers.
# A real sandboxed run on the scripted models (tests/support/workcopy_world.py) starts from
#   commit A; its builders edit a tracked file, add one, delete one and leave a backup the
#   harness sets aside; it pauses at its spending threshold with the builders' commands
#   done. Then commit B is pushed to the stand-in GitHub and the managed clone is brought up
#   to date, as the UI does before a run. Resume continues on A with its spending approval
#   applied to the same candidates, and the run page says the original moved to B (desktop
#   and phone, no horizontal overflow). Starting again from B, by keyboard, shows what it
#   will redo (the change re-applied where clean, the conflicting file named) and the
#   allowance to approve; the server refuses any other commit or amount; the new run
#   rebuilds on B and replays nothing. Every model request of the CLI runs is logged by the
#   stand-in. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from harness.runtime import confine, workcopy_state
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.storage.test_moved_working_copy_run import (  # noqa: F401 - fixture
    post,
    run_page,
    state_of,
    ui,
)
from tests.support import workcopy_world as ww
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6"),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("origin-moved-during-pause")
# Long, with a long unbroken path in it: the panel must wrap it on a phone.
SUBJECT = ("upstream: total_pages never returns zero pages, see "
           "src/widgets/pagination/rounding/very/long/directory/structure/paginate_helpers.py "
           "and the discussion in the tracker")
B_PAGINATE = "def total_pages(items, per_page):\n    return max(1, len(items) // per_page)\n"


# Returns: the stripped stdout of git -C cwd with args (not checked).
def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=False).stdout.strip()


# Returns: the records of a JSON Lines file, or [] when it does not exist.
def jsonl(path: Path) -> list[dict]:
    try:
        return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    except FileNotFoundError:
        return []


# Returns: the builder role's hook records of the run.
def builder_hooks(run_dir: Path) -> list[dict]:
    return [h for h in jsonl(run_dir / "hooks.jsonl") if h.get("role") == "builder"]


# Pushes commit B to the stand-in GitHub's main (it conflicts with the builders' change to
#   src/paginate.py and adds NEWS.md) and brings the managed clone, the run's original, up
#   to date.
# Returns: the clone's new HEAD (B).
def advance_origin(w, tmp_path) -> str:
    from harness.github.clones import ensure_clone
    from tests.support.github_world import FULL

    seed = tmp_path / "seed"
    (seed / "src" / "paginate.py").write_text(B_PAGINATE)
    (seed / "NEWS.md").write_text("Pages are never fewer than one.\n")
    git(seed, "add", "-A")
    subprocess.run(["git", "-C", str(seed), "commit", "-qm", SUBJECT], check=True)
    subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "main"], check=True)
    ensure_clone(FULL, "main", token=None, root=w.clone.parent.parent,
                 git_base=f"file://{tmp_path / 'gh'}")
    return git(w.clone, "rev-parse", "HEAD")


# Scrolls target into view and saves a screenshot when a shots folder is set.
def shot(page, name: str, target: str = "#origin-moved") -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.querySelector('{target}')?.scrollIntoView({{block: 'start'}});"
            " await new Promise(r => setTimeout(r, 400)); return 1")
    page.shot(SHOTS / name)


FITS = ("const fits = () => { const w = document.getElementById('origin-moved');"
        " return !!w && document.documentElement.scrollWidth <= innerWidth + 1"
        " && w.scrollWidth <= w.clientWidth + 1 && w.getBoundingClientRect().right <= innerWidth + 1"
        " && [...w.querySelectorAll('button, input')].every(b => b.getBoundingClientRect().right"
        " <= innerWidth + 1); };"
        " try { await until(fits, 10000); return true; } catch (e) { return false; }")


# Opens the run page at size, waits for the origin-moved notice, takes a screenshot and
#   checks that it fits the screen without page errors.
# Returns: the notice's text.
def notice_on(server, tmp_path, run_id: str, size: str, name: str) -> str:
    page = run_page(server, tmp_path, run_id, size, name)
    try:
        page.js("await until(() => document.getElementById('origin-moved'), 30000); return 1")
        text = page.js("return document.getElementById('origin-moved').innerText")
        shot(page, f"{name}-{size}.png")
        assert page.js(FITS), f"the notice is wider than the {size} screen"
        assert not page.errors, page.errors
        return text
    finally:
        page.close()


# Waits until the run's audit log has an outcome (or failure) and run_end.
# Returns: the audit records.
# Errors: Raises AssertionError when timeout seconds pass first.
def wait_for_outcome(run_dir: Path, timeout: float = 900) -> list[dict]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        log = jsonl(run_dir / "audit.jsonl")
        if any(e["event"] in ("ticket_outcome", "run_failed") for e in log) \
                and any(e["event"] == "run_end" for e in log):
            return log
        time.sleep(1)
    raise AssertionError(f"{run_dir.name} did not finish: "
                         + json.dumps(jsonl(run_dir / "audit.jsonl")[-3:])[:2000])


# Checks the whole journey: the paused run's page names A and B; resume keeps base A for the
#   copy and every candidate, replays the same trees with no builder request, command or
#   hook, keeps the exact working state and applies the approval once; the newer-base
#   preview names the conflict and allowance and the server refuses a wrong commit or
#   amount; started by keyboard, the new run is on B, rebuilds with builders and commands,
#   replays nothing, carries the clean part of the change, and when paused and resumed
#   reuses its own work with reviews of its own candidates.
def test_a_run_paused_before_the_origin_moved_resumes_on_its_own_base(ui, tmp_path,  # noqa: F811
                                                                      monkeypatch):
    w = ui["w"]
    run_id, copy, first_err = ww.pause(w)
    paused = w.runs / run_id
    a = git(w.clone, "rev-parse", "HEAD")
    assert [e["base_sha"] for e in ww.audit(paused) if e["event"] == "working_copy"] == [a]
    before = state_of(copy, paused)
    for branch, files in before.items():
        if branch != "set_aside":
            assert files == ww.EXPECTED, (branch, files)        # edited, new, deleted
    paused_cands = {c["candidate_id"]: c for c in workcopy_state.recorded(paused)["candidates"]}
    # One backup of the deleted file, and one builder's command, per candidate.
    assert paused_cands and [t for _p, t in before["set_aside"]] == [ww.ORIG] * len(paused_cands)
    assert len(ww.builder_requests(first_err)) > 0
    assert len(ww.commands(paused)) == len(paused_cands)
    assert len(builder_hooks(paused)) > 0

    b = advance_origin(w, tmp_path)
    assert b != a and git(w.clone, "rev-parse", "HEAD~1") == a

    # The paused run's page says so before anything is decided.
    for size in ("phone", "desktop"):
        text = notice_on(ui, tmp_path, run_id, size, "origin-moved-paused")
        assert a[:12] in text and b[:12] in text, text

    # ---- resume the original run
    approval = ww.approve(w, run_id)
    r = ww.resume(w, run_id, "run-resumed", approval)
    resumed = w.runs / "run-resumed"
    log = ww.audit(resumed)
    final = [e for e in log if e["event"] == "ticket_outcome"][-1]
    assert final["status"] == "awaiting_approval", (final, (r.stdout + r.stderr)[-3000:])
    # Its base is A, as recorded, and the copy's HEAD and every candidate's parent.
    [wc] = [e for e in log if e["event"] == "working_copy"]
    assert (wc["base_sha"], wc["origin_head"]) == (a, b), wc
    assert Path(wc["path"]) == copy.resolve()
    assert git(copy, "rev-parse", "HEAD") == a
    new_cands = workcopy_state.recorded(resumed)["candidates"]
    assert new_cands and all(c["base"] == a for c in new_cands)
    # Returns: True when commit is an ancestor of branch in the copy.
    def descends(commit: str, branch: str) -> bool:
        return subprocess.run(["git", "-C", str(copy), "merge-base", "--is-ancestor", commit,
                               branch], check=False).returncode == 0

    for c in new_cands:
        assert descends(a, c["branch"]) and not descends(b, c["branch"]), c["branch"]
        # The same candidate the paused run committed: the same tree, on A.
        assert c["tree"] == paused_cands[c["candidate_id"]]["tree"], c
    assert all(e["base_ref"] == a for e in log if e["event"] == "build")
    # Nothing done again: no builder request, command or builder hook.
    assert ww.builder_requests(r.stderr) == [], "a builder was asked again"
    assert ww.commands(resumed) == [] and builder_hooks(resumed) == []
    replayed = [s for s in jsonl(resumed / "spans.jsonl") if s.get("outcome") == "replayed"]
    assert {s.get("candidate_id") for s in replayed if s.get("stage") == "build"} == set(paused_cands)
    # The working state exactly as paused: tracked edit, new file, deletion, set-aside.
    assert state_of(copy, paused) == before
    # Its spending approval was applied once, to this run, for these same candidates.
    [applied] = [e for e in log if e["event"] == "budget_authorisation_applied"]
    assert applied["origin_run_id"] == run_id and applied["approval_id"] == approval
    from harness.record import checkpoints

    assert [x["state"] for x in checkpoints.records(paused)][-1] == "applied"

    # The resumed run's page: ready for review, with the notice.
    for size in ("phone", "desktop"):
        text = notice_on(ui, tmp_path, "run-resumed", size, "origin-moved-resumed")
        assert a[:12] in text and b[:12] in text and "Nothing was rebuilt" in text, text

    # ---- start again from the newer commit: explicit, previewed, approved
    runs_before = sorted(p.name for p in w.runs.iterdir())
    preview = post(ui, "/api/run/run-resumed/newer-base", {"action": "preview"})
    assert preview["ok"], preview
    plan = preview["plan"]
    assert (plan["base"], plan["new_base"]) == (a, b) and plan["allowance_usd"] == 40.0
    carried = {c["builder_id"]: c for c in plan["candidates"]}
    assert len(carried) == len(paused_cands)
    for c in carried.values():
        assert c["conflicts"] == ["src/paginate.py"] and not c["clean"], c
        assert sorted(c["applied"]) == ["PAGES.md", "src/legacy_pages.py", "test_paginate.py"], c
    # Only what was shown, on the commit shown, with the allowance shown.
    wrong = post(ui, "/api/run/run-resumed/newer-base", {
        "action": "start", "request_id": "x-1", "new_base": a,
        "workflow_sha256": plan["workflow_sha256"], "approve_usd": 40.0})
    assert not wrong["ok"] and wrong["kind"] == "moved", wrong
    short = post(ui, "/api/run/run-resumed/newer-base", {
        "action": "start", "request_id": "x-2", "new_base": b,
        "workflow_sha256": plan["workflow_sha256"], "approve_usd": 1.0})
    assert not short["ok"], short
    assert sorted(p.name for p in w.runs.iterdir()) == runs_before        # nothing started

    page = run_page(ui, tmp_path, "run-resumed", "phone", "plan")
    try:
        page.js("await until(() => document.getElementById('nb-preview'), 30000); return 1")
        page.click("#nb-preview")
        page.js("await until(() => document.getElementById('nb-start'), 60000); return 1")
        shot(page, "origin-moved-plan-phone.png", "#nb-plan")
        assert page.js(FITS), "the plan is wider than the phone screen"
        assert page.js("return document.getElementById('nb-start').disabled"), \
            "start is offered before the allowance is approved"
        text = page.js("return document.getElementById('nb-plan').innerText")
        assert "src/paginate.py" in text and "$40.00" in text, text
    finally:
        page.close()

    # The page starts runs as it always does: the child reads the saved keys
    # (dummies), never an inherited variable.
    from harness.runtime import provider_keys

    provider_keys.save("anthropic", "sk-ant-test-not-a-key-0000")
    provider_keys.save("openai", "sk-test-not-a-key-00000000")
    page = run_page(ui, tmp_path, "run-resumed", "desktop", "start")
    try:
        # By keyboard: the action, the approval, the start.
        page.js("await until(() => document.getElementById('nb-preview'), 30000);"
                " document.getElementById('nb-preview').focus(); return 1")
        page.press("Enter")
        page.js("await until(() => document.getElementById('nb-approve'), 60000);"
                " document.getElementById('nb-approve').focus(); return 1")
        for kind in ("keyDown", "keyUp"):
            page.call("Input.dispatchKeyEvent", type=kind, key=" ", code="Space",
                      windowsVirtualKeyCode=32, **({"text": " "} if kind == "keyDown" else {}))
        assert page.js("await until(() => !document.getElementById('nb-start').disabled, 5000);"
                       " return document.getElementById('nb-approve').checked")
        shot(page, "origin-moved-plan-desktop.png", "#nb-plan")
        page.press("Tab")
        assert page.js("return document.activeElement.id") == "nb-start"
        page.press("Enter")
        new_id = page.js("const m = await until(() => /^#run\\/(run-[0-9a-f]{12})$/.exec(location.hash),"
                         " 60000); return m[1]")
        assert not page.errors, page.errors
    finally:
        page.close()

    # ---- the new run: on B, rebuilt, nothing reused
    new = w.runs / new_id
    log = wait_for_outcome(new)
    start = next(e for e in log if e["event"] == "run_start")
    assert start["resumed_from"] == ""
    [adopted] = [e for e in log if e["event"] == "newer_base_adopted"]
    assert (adopted["from_run_id"], adopted["from_base_sha"], adopted["base_sha"]) == (
        "run-resumed", a, b)
    assert adopted["approved_usd"] == 40.0
    assert {c["builder_id"]: c["conflicts"] for c in adopted["carried"]} == {
        k: ["src/paginate.py"] for k in carried}
    [wc] = [e for e in log if e["event"] == "working_copy"]
    assert wc["base_sha"] == b
    builds = [e for e in log if e["event"] == "build"]
    assert builds and all(e["base_ref"] == b for e in builds)
    # The rebuild: builders asked again, their commands run again ...
    assert ww.commands(new) and builder_hooks(new)
    # ... and nothing answered from an earlier run (no review reused).
    assert not [s for s in jsonl(new / "spans.jsonl") if s.get("outcome") == "replayed"]
    # The clean part of the earlier change was there when the builders began:
    # the regression test once carried and once added again, and the backup
    # of src/paginate.py taken from B's version (the conflicting file was not
    # re-applied).
    for c in workcopy_state.recorded(new)["candidates"]:
        assert c["base"] == b
        body = git(copy, "show", f"{c['branch']}:test_paginate.py")
        assert body.count("def test_a_partial_last_page_counts") == 2, body
        assert git(copy, "show", f"{c['branch']}:NEWS.md") == "Pages are never fewer than one."
    origs = [p.read_text() for p in copy.glob(f".haskap-worktrees/*{new_id}*.set-aside/**/*.orig")]
    assert origs and all(t == B_PAGINATE for t in origs), origs
    # The run it started again from is as it was.
    assert git(copy, "show", f"{new_cands[0]['branch']}:src/paginate.py") == \
        ww.EXPECTED["src/paginate.py"].rstrip("\n")

    # ---- the new run, paused at its own threshold, continued: on B, its
    # builders' work (carried change included) reused, and its reviews made
    # of its own candidates, none taken from the runs on A.
    rebuilt = {c["candidate_id"]: c for c in workcopy_state.recorded(new)["candidates"]}
    assert [e["status"] for e in log if e["event"] == "ticket_outcome"] == ["paused_budget"]
    r2 = ww.resume(w, new_id, "run-new-resumed", ww.approve(w, new_id))
    again = w.runs / "run-new-resumed"
    log2 = ww.audit(again)
    final = [e for e in log2 if e["event"] == "ticket_outcome"][-1]
    assert final["status"] == "awaiting_approval", (final, (r2.stdout + r2.stderr)[-3000:])
    [wc] = [e for e in log2 if e["event"] == "working_copy"]
    assert (wc["base_sha"], wc["origin_head"]) == (b, b)
    assert ww.builder_requests(r2.stderr) == [] and ww.commands(again) == []
    for c in workcopy_state.recorded(again)["candidates"]:
        assert (c["base"], c["tree"]) == (b, rebuilt[c["candidate_id"]]["tree"])
        assert c["tree"] != paused_cands[c["candidate_id"]]["tree"]
    spans = jsonl(again / "spans.jsonl")
    reviews = [s for s in spans if s.get("stage") == "review" and s.get("tool_name") is None]
    assert reviews and not [s for s in reviews if s.get("outcome") == "replayed"]
    assert {e["candidate_id"] for e in log2 if e["event"] == "verdict"} <= set(rebuilt)
