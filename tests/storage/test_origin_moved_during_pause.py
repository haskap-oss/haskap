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

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.storage.test_moved_working_copy_run import (  # noqa: F401 - fixture
    post,
    run_page,
    state_of,
    ui,
)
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

