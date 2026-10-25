# tests/execution/test_newer_base_requirements_run.py
# Purpose: Checks, end to end in the browser, that starting a paused run again from the
#   newer commit shows the task's requirement changes and asks for their approval again,
#   whether the task file is unchanged or edited.
# Used by: pytest (scripts/run_tests.py collects it).
# A real sandboxed run on the scripted models (tests/support/workcopy_world.py) declares two
# requirement changes, approved on its command line and bound to the task file's sha256, and
# pauses at its spending threshold; the original repository then moves on. Unchanged task
# file: the plan says so with the earlier changes ticked, and the new run records that
# approval bound to the same sha; a start sending no ticked ids passes none on. Edited task
# file: the plan names each change and ticks none, stale or undeclared starts are refused and
# start nothing, and the new run records exactly the ticked id bound to the new sha with
# nothing replayed. The run started again from stays unchanged file for file.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine
from tests.execution.test_newer_base_requirements import FLOOR, LEGACY, NEW, V1
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.storage.test_moved_working_copy_run import (  # noqa: F401 - fixture
    post,
    run_page,
    ui,
)
from tests.storage.test_origin_moved_during_pause import (
    FITS,
    advance_origin,
    jsonl,
    shot,
    wait_for_outcome,
)

pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6"),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

V2 = [(FLOOR, "floors", "rounds up, and never below one page"),
      (NEW, "no pages for no items", "one page for no items")]


# Returns the sha256 hex digest of a file.
def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Returns {relative path: sha256} for every file under d.
def tree_digest(d: Path) -> dict[str, str]:
    return {str(p.relative_to(d)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(d.rglob("*")) if p.is_file()}


# Returns the run's requirement_changes audit events.
def requirement_events(run_dir: Path) -> list[dict]:
    return [e for e in jsonl(run_dir / "audit.jsonl") if e["event"] == "requirement_changes"]


# Opens the newer-base plan on the run page and waits for its start button.
def open_plan(page) -> None:
    page.js("await until(() => document.getElementById('nb-preview'), 30000);"
            " document.getElementById('nb-preview').click();"
            " await until(() => document.getElementById('nb-start'), 60000); return 1")


# Page script: [value, checked] for each requirement-change box in the plan.
BOXES = "return [...document.querySelectorAll('#nb-req input')].map(b => [b.value, b.checked])"


# Sets the requirement-change boxes to exactly tick (None leaves them as shown), approves
# the allowance and starts.
# Returns: the new run's id, read from the location hash.
def start_on_page(page, tick: list[str] | None = None) -> str:
    if tick is not None:
        page.js("for (const b of document.querySelectorAll('#nb-req input'))"
                f" if (b.checked !== {tick!r}.includes(b.value)) b.click(); return 1")
    page.click("#nb-approve")
    assert page.js("await until(() => !document.getElementById('nb-start').disabled, 5000); return 1")
    page.click("#nb-start")
    return page.js("const m = await until(() => /^#run\\/(run-[0-9a-f]{12})$/.exec(location.hash),"
                   " 60000); return m[1]")


# Starting again from the newer commit shows the requirement changes and asks for them
# again: with the task unchanged and then edited, on phone and desktop pages.
def test_starting_again_shows_requirement_changes_and_asks_for_them_again(ui, tmp_path,  # noqa: F811
                                                                         monkeypatch):
    w = ui["w"]
    w.ticket.write_text(w.ticket.read_text() + "\n## Requirement changes\n\n"
                        + "".join(f"- {i}: {o} -> {n}\n" for i, o, n in V1))
    sha1 = sha(w.ticket)
    first = w.harness("run", "--ticket", str(w.ticket), "--requirement-change", FLOOR,
                      "--requirement-change", LEGACY, "--ticket-sha256", sha1)
    out = first.stdout + first.stderr
    ids = [line.split()[2] for line in out.splitlines() if line.startswith("run id:")]
    assert ids, out[-3000:]
    paused = w.runs / ids[0]
    assert [e["status"] for e in jsonl(paused / "audit.jsonl")
            if e["event"] == "ticket_outcome"] == ["paused_budget"], out[-3000:]
    [rc] = requirement_events(paused)
    assert rc["ticket_sha256"] == sha1 and [c["test_id"] for c in rc["approved"]] == [FLOOR, LEGACY]
    b = advance_origin(w, tmp_path)
    before = tree_digest(paused)
    from harness.runtime import provider_keys

    provider_keys.save("anthropic", "sk-ant-test-not-a-key-0000")
    provider_keys.save("openai", "sk-test-not-a-key-00000000")
    api = f"/api/run/{paused.name}/newer-base"

    # ---- unchanged: said so, the earlier approval shown ticked, confirmed by the start
    plan = post(ui, api, {"action": "preview"})["plan"]
    req = plan["requirements"]
    assert (req["state"], req["ticket_sha256"], req["from_ticket_sha256"]) == ("unchanged", sha1, sha1)
    assert req["prefill"] == [FLOOR, LEGACY] and not (req["changed"] or req["added"] or req["removed"])
    for size in ("phone", "desktop"):
        page = run_page(ui, tmp_path, paused.name, size, f"unchanged-{size}")
        try:
            open_plan(page)
            assert page.js(BOXES) == [[FLOOR, True], [LEGACY, True]]
            shot(page, f"newer-base-requirements-unchanged-{size}.png", "#nb-req-head")
            assert page.js(FITS), f"the plan is wider than the {size} screen"
            if size == "desktop":
                unchanged_id = start_on_page(page)
            assert not page.errors, page.errors
        finally:
            page.close()
    new = w.runs / unchanged_id
    log = wait_for_outcome(new)
    [rc] = requirement_events(new)
    assert rc["ticket_sha256"] == sha1 and [c["test_id"] for c in rc["approved"]] == [FLOOR, LEGACY]
    [adopted] = [e for e in log if e["event"] == "newer_base_adopted"]
    assert (adopted["base_sha"], adopted["ticket_sha256"], adopted["from_ticket_sha256"]) == (
        b, sha1, sha1)
    assert adopted["requirements"]["state"] == "unchanged"
    assert adopted["requirements"]["approved"] == sorted([FLOOR, LEGACY])

    # Nothing passes on unless it is sent with the start: a start with no ids
    # ticked passes none to the run (a stand-in process; nothing runs).
    seen: list[list[str]] = []
    real_spawn = ui["state"].spawn

    # Stand-in for the server's spawn: records the command line and runs `true`.
    def capture(argv, **kw):
        seen.append(list(argv))
        return subprocess.Popen(["true"])

    ui["state"].spawn = capture
    try:
        r = post(ui, api, {"action": "start", "request_id": "none-ticked", "new_base": b,
                           "workflow_sha256": plan["workflow_sha256"], "approve_usd": 40.0,
                           "requirement_changes": [], "ticket_sha256": sha1})
        assert r["ok"], r
    finally:
        ui["state"].spawn = real_spawn
    [argv] = seen
    assert "--requirement-change" not in argv and "--ticket-sha256" not in argv
    assert argv[argv.index("--rebase-ticket-sha256") + 1] == sha1

    # ---- changed: one reworded, one added, one no longer declared
    w.ticket.write_text(w.ticket.read_text().split("## Requirement changes")[0]
                        + "## Requirement changes\n\n"
                        + "".join(f"- {i}: {o} -> {n}\n" for i, o, n in V2))
    sha2 = sha(w.ticket)
    runs_before = sorted(p.name for p in w.runs.iterdir())
    stale = post(ui, api, {"action": "start", "request_id": "stale", "new_base": b,
                           "workflow_sha256": plan["workflow_sha256"], "approve_usd": 40.0,
                           "requirement_changes": [FLOOR, LEGACY], "ticket_sha256": sha1})
    assert not stale["ok"] and stale["kind"] == "ticket_changed", stale
    assert stale["plan"]["requirements"]["ticket_sha256"] == sha2
    gone = post(ui, api, {"action": "start", "request_id": "gone", "new_base": b,
                          "workflow_sha256": plan["workflow_sha256"], "approve_usd": 40.0,
                          "requirement_changes": [LEGACY], "ticket_sha256": sha2})
    assert not gone["ok"] and LEGACY in gone["error"], gone
    assert sorted(p.name for p in w.runs.iterdir()) == runs_before        # nothing started
    req = post(ui, api, {"action": "preview"})["plan"]["requirements"]
    assert (req["state"], req["ticket_sha256"], req["from_ticket_sha256"]) == ("changed", sha2, sha1)
    assert [c["test_id"] for c in req["changed"]] == [FLOOR]
    assert [c["test_id"] for c in req["added"]] == [NEW]
    assert [c["test_id"] for c in req["removed"]] == [LEGACY]
    assert req["prefill"] == []

    page = run_page(ui, tmp_path, paused.name, "phone", "changed-phone")
    try:
        open_plan(page)
        assert page.js(BOXES) == [[FLOOR, False], [NEW, False]]
        text = page.js("return document.getElementById('nb-plan').innerText")
        assert LEGACY in page.js("return document.getElementById('nb-req-removed').innerText")
        assert "rounds up" in text and FLOOR in text and NEW in text, text
        shot(page, "newer-base-requirements-changed-phone.png", "#nb-req-head")
        assert page.js(FITS), "the plan is wider than the phone screen"
        # Edited again after the plan was shown: refused, and the plan as it is now.
        w.ticket.write_text(w.ticket.read_text().replace("one page for no items",
                                                         "exactly one page for no items"))
        sha3 = sha(w.ticket)
        page.js("document.querySelector('#nb-req input').click(); return 1")
        page.click("#nb-approve")
        page.click("#nb-start")
        page.js("await until(() => /changed since it was shown/.test("
                "document.getElementById('origin-moved').innerText), 30000); return 1")
        assert page.js(BOXES) == [[FLOOR, False], [NEW, False]]
        assert "exactly one page" in page.js("return document.getElementById('nb-plan').innerText")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert sorted(p.name for p in w.runs.iterdir()) == runs_before

    page = run_page(ui, tmp_path, paused.name, "desktop", "changed-desktop")
    try:
        open_plan(page)
        page.js("document.querySelector('#nb-req input').click(); return 1")      # FLOOR only
        shot(page, "newer-base-requirements-changed-desktop.png", "#nb-req-head")
        assert page.js(FITS), "the plan is wider than the desktop screen"
        changed_id = start_on_page(page, tick=[FLOOR])
        assert not page.errors, page.errors
    finally:
        page.close()
    new2 = w.runs / changed_id
    log = wait_for_outcome(new2)
    [rc] = requirement_events(new2)
    assert rc["ticket_sha256"] == sha3
    assert [(c["test_id"], c["new"]) for c in rc["approved"]] == [(FLOOR, V2[0][2])]
    assert sorted(c["test_id"] for c in rc["declared"]) == sorted([FLOOR, NEW])
    [adopted] = [e for e in log if e["event"] == "newer_base_adopted"]
    assert (adopted["ticket_sha256"], adopted["from_ticket_sha256"]) == (sha3, sha1)
    r = adopted["requirements"]
    assert (r["state"], r["changed"], r["added"], r["removed"], r["approved"],
            r["from_approved"]) == ("changed", [FLOOR], [NEW], [LEGACY], [FLOOR], [FLOOR, LEGACY])
    # The new run's reviews are its own: nothing replayed from the earlier runs.
    assert not [s for s in jsonl(new2 / "spans.jsonl") if s.get("outcome") == "replayed"]

    # ---- the run started again from: exactly as it was
    assert tree_digest(paused) == before
