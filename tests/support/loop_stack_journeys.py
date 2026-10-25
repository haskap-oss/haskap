# tests/support/loop_stack_journeys.py
# Purpose: Loop stacks as real runs on local stand-ins: a loop stacked with Browser validation, checked in a real Chrome.
# Used by: tests/journeys/test_loop_stacks.py, tests/support/approval_path.py,
#   tests/support/loop_compose_journeys.py; also runnable as
#   `python -m tests.support.loop_stack_journeys NAME ROOT [--shots DIR]` (NAME: diagnose-browser).
# The world is tests/support/loop_journeys.py's (JourneyWorld: the real UI server, a team set up on
# the UI's setup path, the real sandboxed `harness run`, the API stand-ins); only the providers'
# answers are scripted. Here the repository is a small web application (synthetic, inline below: a
# counter page served by the standard library) whose Add one link adds two, and the stack is
# [diagnose-repair, browser-validation, independent-review]. Haskap launches the application from
# the project's own declaration (its Procfile) for every candidate the loop judges, and the browser
# worker's assertions are executed in Chrome against it.

from __future__ import annotations

import sys
from pathlib import Path

from tests.support import loop_journeys as lj
from tests.support.journey_world import JourneyWorld, Scripted, Seen, say

# The application (synthetic). The page's Add one link moves the count by
# STEP, which is 2; next_count, which the page does not use, adds two as well.
COUNTER = {
    "README.md": "# counter\n\nA counter page: `python serve.py` serves it on `$PORT`.\n",
    "Procfile": "web: python serve.py\n",
    "counter.py": '''"""How the counter moves."""


def next_count(n: int) -> int:
    """The count after one press of Add one."""
    return n + 2
''',
    "serve.py": '''"""Serves the counter page on $PORT (standard library only)."""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

STEP = 2


def page(n: int) -> str:
    return ("<!doctype html><html><head><title>Counter</title></head><body>"
            "<h1>Counter</h1>"
            f'<p>Count: <span id="count">{n}</span></p>'
            f'<a id="inc" href="/?n={n + STEP}">Add one</a></body></html>')


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        n = int((q.get("n") or ["0"])[0])
        body = page(n).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT", "8000"))), Handler).serve_forever()
''',
    "tests/test_counter.py": '''from counter import next_count
from serve import page


def test_the_page_shows_the_count():
    assert '<span id="count">5</span>' in page(5)


def test_next_count_moves_forward():
    assert next_count(3) > 3
''',
}
COUNTER_TICKET = """# T-CTR: Add one adds two on the counter page.

<!-- haskap-ticket v2 -->

## Problem

On the counter page (`python serve.py`), pressing Add one once shows 2; it should show 1. Every press moves the count by two.

## Expected files

- counter.py
- serve.py

## Definition of done

1. Pressing Add one once on the counter page shows 1.
2. The page's existing behaviour stays as it is.

## Acceptance criteria

- AC1: Pressing Add one once on the counter page shows 1.

## Notes

(none)
"""
# The builder's files. The first repair fixes next_count only (the page still
# adds two: its unit checks pass, the browser's assertion fails); the second
# makes the page use it.
REPRO = {"tests/test_count_repro.py": '''from counter import next_count


def test_ac1_one_press_adds_one():
    assert next_count(0) == 1
'''}
FIXED_COUNTER = '''"""How the counter moves."""


def next_count(n: int) -> int:
    """The count after one press of Add one."""
    return n + 1
'''
FIRST_REPAIR = {"counter.py": FIXED_COUNTER, "tests/test_count_regression.py": '''from counter import next_count


def test_ac1_next_count_adds_one():
    assert next_count(4) == 5
'''}
SECOND_REPAIR = {
    "counter.py": FIXED_COUNTER,
    "serve.py": COUNTER["serve.py"].replace("from urllib.parse import parse_qs, urlparse\n\nSTEP = 2\n",
                                            "from urllib.parse import parse_qs, urlparse\n\n"
                                            "from counter import next_count\n")
                                   .replace("{n + STEP}", "{next_count(n)}"),
    "tests/test_count_regression.py": '''from counter import next_count
from serve import page


def test_ac1_next_count_adds_one():
    assert next_count(4) == 5


def test_ac1_the_page_link_adds_one():
    assert 'href="/?n=1"' in page(0)
'''}
# What the browser worker does on every candidate it is given: open the page,
# check the count, press Add one, check the count again, keep a screenshot.
BROWSER_STEPS = [{"op": "goto", "path": "/"},
                 {"op": "assert_text", "selector": "#count", "text": "0"},
                 {"op": "click", "selector": "#inc"},
                 {"op": "assert_text", "selector": "#count", "text": "1"},
                 {"op": "screenshot", "name": "after-one-press"}]


# The browser acceptance agent (its finish asks for `checks` and `observations`): BROWSER_STEPS
# through the browser tool the request offers, then its answer naming the assertions it made.
# State: the number of sessions it started and the browser tool names it was offered.
class BrowserWorker:
    # No sessions yet.
    def __init__(self):
        self.sessions = 0
        self.tool_names: set[str] = set()

    # The next browser step, then the finish; None for any request that is not the browser worker's.
    # Errors: AssertionError when the request offers no browser tool.
    def __call__(self, s: Seen):
        props = lj.finish_props(s)
        if not {"checks", "observations"} <= props:
            return None
        tool = next((t for t in sorted(s.tools) if "browser" in t.lower()), "")
        if not tool:
            raise AssertionError("the browser tool did not reach the browser worker's request")
        self.tool_names.add(tool)
        if s.results == 0:
            self.sessions += 1
        if s.results < len(BROWSER_STEPS):
            return say(tool, **BROWSER_STEPS[s.results])
        return say("finish", message="done", checks=[
            {"criterion": "AC1: Pressing Add one once on the counter page shows 1.",
             "assertions": ["A1", "A2"], "outcome": "checked",
             "note": "opened the page, pressed Add one once and read the count"}],
            observations=[])


# [diagnose-repair, browser-validation, independent-review] on the counter page: the reproduction
# fails on the original; the first repair passes its regression check and the original tests but
# the page still adds two, which the browser's assertion finds at the verdict; the second repair
# makes the page use the fixed function and passes in the browser; reviews and the gate, the run
# then waiting for the person's approval.
# Returns: the world, run id and directory, the browser worker and the definition.
def diagnose_browser(root: Path) -> dict:
    hyp = {"id": "H1", "statement": "next_count adds two", "evidence": "counter.py returns n + 2",
           "status": "open", "test_by": "next_count(0)"}
    seen: dict = {}

    # The reproduction test, then the first repair and the second.
    def build(s: Seen) -> list[str]:
        if "loop step: reproduce" in s.text:
            return [lj.write_files(REPRO)]
        n = lj._first_requests(seen, "repair", s)
        return [lj.write_files(FIRST_REPAIR if n == 1 else SECOND_REPAIR)]

    # The repair report, naming the cause of the first or the second repair.
    def repaired(s: Seen) -> dict:
        second = seen.get("repair", 1) > 1
        return {"cause": "the page moves the count by STEP = 2" if second else "next_count adds two",
                "change": "the page uses next_count" if second else "next_count adds one",
                "regression_tests": (["tests/test_count_regression.py::test_ac1_the_page_link_adds_one"]
                                     if second else
                                     ["tests/test_count_regression.py::test_ac1_next_count_adds_one"]),
                "hypotheses": [{**hyp, "status": "confirmed"}]}

    answers = {
        "DiagnosisOut": lambda s: {"symptom": "one press of Add one shows 2", "expected": "1",
                                   "relevant_files": ["counter.py", "serve.py"],
                                   "records": ["the task's report"], "hypotheses": [hyp]},
        "ReproductionOut": lambda s: {"tests": ["tests/test_count_repro.py::test_ac1_one_press_adds_one"],
                                      "symptom": "next_count(0) is 2", "expected": "1",
                                      "hypotheses": [hyp]},
        "RepairOut": repaired,
    }
    worker = BrowserWorker()
    script = Scripted()
    script.custom.append(worker)
    script.custom.append(lj.LoopScript(build=build, answers=answers))
    w = JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        lj.seed(w, COUNTER)
        sid = lj.task(w, COUNTER_TICKET, "Add one should add one")
        d = lj.team(w, sid, ["diagnose-repair", "browser-validation", "independent-review"],
                    edit=lj.reviewers_elsewhere)
        run_id, run_dir = lj.run(w, d)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "browser": worker,
                "definition": d}
    except BaseException:
        w.close()
        raise


JOURNEYS = {"diagnose-browser": diagnose_browser}


# Screenshots the run's Graph, Activity, Files and Approve tabs as a signed-in person sees them, on a
# desktop and a phone (labelled -standin).
# Returns: the screenshot paths.
def shots(w: JourneyWorld, run_id: str, name: str, out: Path) -> list[Path]:
    import tempfile

    from tests.support.browser import Page
    from tests.support.signin import open_signed_in

    out.mkdir(parents=True, exist_ok=True)
    made = []
    for size, (wd, ht) in {"desktop": (1440, 960), "phone": (390, 844)}.items():
        page = Page(Path(tempfile.mkdtemp(prefix="loop-stack-shots-")), width=wd, height=ht)
        try:
            open_signed_in(page, w.base, f"/#run/{run_id}/graph", session=w.ui["session"])
            page.js("await until(() => document.querySelector('#panel-graph .g-node'), 30000);"
                    " await new Promise(r => setTimeout(r, 1500)); return 1")
            made.append(out / f"{name}-graph-{size}-standin.png")
            page.shot(made[-1])
            for tab in ("activity", "files", "approve"):
                page.js(f"location.hash = '#run/{run_id}/{tab}'; "
                        "await new Promise(r => setTimeout(r, 2500)); return 1")
                made.append(out / f"{name}-{tab}-{size}-standin.png")
                page.shot(made[-1])
        finally:
            page.close()
    return made


# Runs journey NAME under ROOT, prints the run and takes screenshots with --shots.
# Returns: 0.
def main(argv: list[str]) -> int:
    name, root = argv[0], Path(argv[1])
    out = JOURNEYS[name](root)
    w = out["world"]
    print(f"run id: {out['run_id']}\nrun dir: {out['run_dir']}\nui: {w.base}", flush=True)
    try:
        if "--shots" in argv:
            where = Path(argv[argv.index("--shots") + 1])
            for p in shots(w, out["run_id"], name, where):
                print(f"shot: {p}", flush=True)
    finally:
        w.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
