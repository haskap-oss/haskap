# tests/ui/test_protected_activity_page.py
# Purpose: Checks that Activity shows each attempt to change a protected input as one
#   plain line, in Chrome at desktop width.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The path guard's refusal and the read-only filesystem's are each said where they
# happened, naming the agent and the repository path, with no span or conversation id.
# The run's records are written by the harness's own audit writer, with a guard row and
# a tool span in the shapes the run writes them (harness/runtime/pathguard.py,
# harness/runtime/protected_fs.py); no provider is contacted. HASKAP_TEST_SHOTS names a
# directory for a screenshot (labelled simulated).

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tests.execution.test_request_bound import Run
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
SHOTS = shots_folder("protected-activity-page")


# Writes a builder's run with two protected files: a path-guard denial in hooks.jsonl
# one second after the builder started and a read-only filesystem error in a terminal
# span four seconds later.
# Returns: the Run.
def _run(root: Path) -> Run:
    from harness.record import events

    run = Run(root, "run-protected-activity")
    a = run.audit
    a.record(events.Plan(tickets=[{"id": "T-1", "problem": "Generate defect samples.",
                                   "expected_files": [], "new_files": ["defectgen/app.py"],
                                   "protected_files": ["data/a.zip", "data/sub/b.zip"],
                                   "definition_of_done": "Each generated file carries its defect."}],
                         ticket_path="t.md"))
    a.record(events.TicketValidated(ticket_id="T-1"))
    a.record(events.RoleStarted(stage="build", role="builder", ticket_id="T-1"))
    # When the builder worked: after its start, as the run writes them.
    start = next(e["ts"] for e in run.events() if e["event"] == "role_started")
    at = datetime.fromisoformat(start)
    first, second = ((at + timedelta(seconds=s)).isoformat() for s in (1, 5))
    with open(run.dir / "hooks.jsonl", "a") as fh:
        fh.write(json.dumps({"ts": first, "run_id": run.run_id, "role": "builder",
                             "conversation_id": "conv-5ab1", "tool_name": "terminal",
                             "working_dir": "/work/copy", "attempted": "rm data/a.zip",
                             "decision": "deny", "reason": "protected input: data/a.zip"}) + "\n")
    with open(run.dir / "spans.jsonl", "a") as fh:
        fh.write(json.dumps({"ts": second, "span_id": "sp-77c0", "role": "builder",
                             "conversation_id": "conv-5ab1", "tool_name": "terminal",
                             "tool_input": {"command": "python3 gen.py"},
                             "tool_output": "Traceback (most recent call last):\nOSError: [Errno 30] "
                                            "Read-only file system: 'data/sub/b.zip'"}) + "\n")
    time.sleep(0.01)
    a.record(events.RoleEnded(stage="build", role="builder", outcome="ok", detail="", ticket_id="T-1"))
    return run


# The run page lists the guard refusal and the read-only failure as two
# protected-attempt lines naming the builder and the file, with no span id, conversation
# id or raw error, and no sideways scroll.
@pytest.mark.parametrize("size", ["desktop"])
def test_activity_says_each_protected_refusal_plainly(ui, tmp_path, size):
    from tests.support.browser import Page

    run = _run(Path(ui["state"].runs_root))
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    try:
        signin.open_signed_in(page, ui, f"/#run/{run.run_id}")
        got = page.js("""await until(() => document.querySelectorAll('[data-part=protected-attempt]').length >= 2, 30000);
            const rows = [...document.querySelectorAll('[data-part=protected-attempt]')];
            rows[0].scrollIntoView({block: 'center'});
            return {rows: rows.map(r => ({by: r.dataset.by, text: r.innerText})),
                    timeline: document.querySelector('[data-part=timeline]').innerText,
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            time.sleep(0.4)
            page.shot(SHOTS / f"protected-refusal-activity-{size}-simulated.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert [r["by"] for r in got["rows"]] == ["guard", "filesystem"], got
    assert "Builder tried to change protected file data/a.zip; the change was refused." in got["rows"][0]["text"]
    assert "Builder tried to change protected file data/sub/b.zip; it is read-only." in got["rows"][1]["text"]
    for ident in ("sp-77c0", "conv-5ab1", "protected input:", "Errno"):
        assert ident not in got["timeline"], ident
    assert got["wide"] <= got["win"] + 1
