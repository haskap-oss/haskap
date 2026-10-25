# tests/support/research_report_journey.py
# Purpose: A live-rehearsal investigation pattern, replayed as a real run on local stand-ins.
# Used by: tests/journeys/test_research_report_journey.py; also runnable as
#   `python -m tests.support.research_report_journey (placeholder|repaired) ROOT [--shots DIR] [--hold]`.
# A live rehearsal ran the [prepare] investigation with research on Claude Haiku through Claude
# Code: research was offered no tool, answered with no approaches and a note calling itself a
# placeholder, and the run ended report_ready with an empty report. Here the same stack, as a
# person starts it (JourneyWorld: the real UI, a team set up from saved agent profiles, Start, the
# real sandboxed `harness run`, the pinned Claude Code signed in to a stand-in Claude account):
# research's answers are scripted, by what each of its requests carries, from the synthetic
# notes-cli fixture.
# `placeholder`: research answers the rehearsal's placeholder each time; `repaired`: once Haskap's
# check is in its session, it reads notes/cli.py with the file viewer and answers with approaches.

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

from tests.support.journey_world import JourneyWorld, Scripted, Seen, Step
from tests.support.loop_journeys import FIX, seed, task, team, tree

CLAUDE_HAIKU = {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}
CHECKED = "HASKAP CHECKED YOUR ANSWER"
PLACEHOLDER = ("Not yet investigated; placeholder call before reading the repository. This "
               "call is superseded by a later call with the real findings.")
TICKET = """# T-LTR: notes/cli.py is a skeleton.

<!-- haskap-ticket v2 -->

## Problem

notes/cli.py is a skeleton for a note-taking command line. Read the repository and propose how `notes search <word>` should be implemented. Report only: change nothing.

## Expected files

- notes/cli.py

## Definition of done

A short research report: approaches for case-insensitive search over the JSON Lines store, each with its trade-offs and the repository files it relies on.

## Acceptance criteria

- AC1: The report names at least two approaches for `notes search <word>` and the files each relies on.

## Constraints

- C1: No third-party dependencies: pyproject.toml's dependencies stay empty.
- C2: Storage stays JSON Lines: one JSON object per line in $NOTES_FILE.

## Notes

(none)
"""
FOUND = [{"id": "A1", "overview": "A `search` subcommand in notes/cli.py that reads store() line "
                                  "by line, parses each JSON object and prints the notes whose "
                                  "text contains the word, compared with str.casefold().",
          "tradeoffs": "No new file and no dependency; a full read of the store per search.",
          "risks": "A malformed line must be skipped, not end the search.", "sources": []},
         {"id": "A2", "overview": "A small index file beside $NOTES_FILE, mapping casefolded "
                                  "words to note numbers, kept by `notes add` in notes/cli.py.",
          "tradeoffs": "Fast lookups; a second file to keep in step with the store.",
          "risks": "The index goes stale if the store is edited by hand.", "sources": []}]


# Returns research's answer function on the Claude subscription, by what the request carries;
# every other request goes on to the default script.
# Inputs: repairs makes research follow Haskap's check (read the file, then give approaches).
def researcher(repairs: bool):
    from tests.support.claude_standin import answer_schema, minimal

    # The placeholder answer, or after Haskap's check (with `repairs`) a file read and then FOUND;
    # None for any request that is not research's on claude-code.
    def answer(s: Seen):
        if s.route != "claude-code" or s.role is None or s.role.value != "rnd_compare":
            return None
        schema = answer_schema(s.body)
        if CHECKED not in s.text or not repairs:
            return Step(raw={"structured": minimal(schema, value={
                "approaches": [], "note": PLACEHOLDER, "ticket_invalid": False,
                "invalid_reason": ""})})
        full = json.dumps(s.body)
        if full.rfind('"tool_result"') < full.find(CHECKED):
            # No tool result since Haskap's check (its structured answer before
            # it is one): read the file first.
            return Step(raw={"tool": "mcp__haskap__file_editor",
                             "input": {"command": "view", "path": "notes/cli.py"}})
        return Step(raw={"structured": minimal(schema, value={"approaches": FOUND})})
    return answer


# Runs the investigation from the page to its end: Claude signed in, notes-cli seeded, research on
# Claude Haiku.
# Returns: {"world", "run_id", "run_dir"}.
def rehearsal(root: Path, *, repairs: bool) -> dict:
    script = Scripted()
    script.custom.append(researcher(repairs))
    w = JourneyWorld(root, plans=True, script=script)
    try:
        w.sign_in_claude()
        seed(w, tree(FIX / "notes-cli" / "repo"))
        sid = task(w, TICKET, "How should notes search work?")

        # Puts research's chain on Claude Haiku through Claude Code.
        def edit(p):
            p["agents"]["research"]["chain"] = [dict(CLAUDE_HAIKU)]
            p["agents"]["research"]["edited"] = True

        d = team(w, sid, ["prepare"], edit=edit)
        run_id = w.start(d)
        run_dir = w.wait_end(run_id, timeout=600)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir}
    except BaseException:
        w.close()
        raise


# Screenshots the run's page as a signed-in person sees it, and its activity, on a desktop and a
# phone. Labelled -standin.
# Returns: the screenshot paths.
def shots(w: JourneyWorld, run_id: str, name: str, out: Path) -> list[Path]:
    from tests.support.browser import Page
    from tests.support.signin import open_signed_in

    out.mkdir(parents=True, exist_ok=True)
    made = []
    for size, (wd, ht) in {"desktop": (1440, 960), "phone": (390, 844)}.items():
        page = Page(Path(tempfile.mkdtemp(prefix="research-shots-")), width=wd, height=ht)
        try:
            open_signed_in(page, w.base, f"/#run/{run_id}", session=w.ui["session"])
            page.js("await new Promise(r => setTimeout(r, 3000)); return 1")
            made.append(out / f"{name}-run-{size}-standin.png")
            page.shot(made[-1])
            page.js(f"location.hash = '#run/{run_id}/activity'; "
                    "await new Promise(r => setTimeout(r, 2500)); return 1")
            made.append(out / f"{name}-activity-{size}-standin.png")
            page.shot(made[-1])
        finally:
            page.close()
    return made


# Runs the journey (placeholder or repaired) under ROOT, prints the run, takes screenshots with
# --shots and holds with --hold.
# Returns: 0.
def main(argv: list[str]) -> int:
    name, root = argv[0], Path(argv[1])
    out = rehearsal(root, repairs=name == "repaired")
    w = out["world"]
    print(f"run id: {out['run_id']}\nrun dir: {out['run_dir']}\nui: {w.base}", flush=True)
    try:
        if "--shots" in argv:
            for p in shots(w, out["run_id"], f"research-{name}",
                           Path(argv[argv.index("--shots") + 1])):
                print(f"shot: {p}", flush=True)
        if "--hold" in argv:
            print(f"session: {json.dumps(w.ui.get('session'))}", flush=True)
            while True:
                time.sleep(3600)
    finally:
        w.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
