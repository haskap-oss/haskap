# dev/tools/ui_preview_run.py
# Purpose: Provide fictional run and review records for the offline UI preview.
# Used by: dev/tools/ui_preview.py and preview tests.
"""Synthetic, read-only records for the real Run/Review frontend.

These dictionaries are invented UI fixtures, never backend execution evidence.
They use no application imports, filesystem records, credentials or providers.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

RUN_ID = "preview"
REVIEW_ROUTE = "#run/preview/review"


def review_live() -> dict:
    """A completed historical example: no approval subject or executable check."""
    candidate = {
        "key": "1:builder-a", "candidate_id": "candidate-a", "builder_id": "builder-a",
        "round": 1, "state": "accepted", "branch": "preview/read-only-example",
        "commit": "a1b2c3d4e5f6012345678901234567890abcdef12",
        "gate": {"passed": True, "findings": [{"check": "tests", "passed": True, "detail": "Synthetic test suite passed."}], "kinds": {"failed": [], "incomplete": []}},
        "files": ["src/components/Search.tsx", "src/styles/search.css"], "lines_changed": 42,
        "expected_reviews": 2, "reasons": [], "missing": [],
        "builder_said": {"what_changed": "Added a clear empty state to search and kept the keyboard focus visible. The layout adapts to narrow windows.",
                         "test_added": "Search empty-state and keyboard navigation checks.", "observations": []},
        "tests": {"passed": True, "output": "Fictional preview output: 18 passed, 0 failed.",
                  "provenance": {"state": "passed", "command": "npm test -- search", "exit_code": 0,
                                 "counts": {"passed": 18, "failed": 0}, "candidate_id": "candidate-a"}},
        "reviews": [
            {"role": "architecture_reviewer", "round": 1, "verdict": "approve", "model": "preview/reviewer-a",
             "findings": [], "reasoning": "The empty state follows the existing component structure. Focus remains visible and the input stays usable at narrow widths. Fictional review for UI demonstration."},
            {"role": "security_reviewer", "round": 1, "verdict": "approve", "model": "preview/reviewer-b",
             "findings": [], "reasoning": "The change renders text safely and introduces no network calls or additional permissions. Fictional review for UI demonstration."},
        ],
    }
    criteria = [
        {"id": "C1", "text": "Explain when a search has no matching results.", "status": "covered",
         "evidence_state": "verified_by_check", "evidence": ["Synthetic check: the empty-state message is rendered."], "notes": [], "check_available": False},
        {"id": "C2", "text": "Keep keyboard focus visible on the search controls.", "status": "covered",
         "evidence_state": "verified_by_check", "evidence": ["Synthetic check: the focus style remains visible."], "notes": [], "check_available": False},
        {"id": "C3", "text": "Fit the interface into a narrow window without horizontal scrolling.", "status": "covered",
         "evidence_state": "verified_by_check", "evidence": ["Synthetic check: the narrow layout fits the viewport."], "notes": [], "check_available": False},
    ]
    return {
        "preview": True, "run_id": RUN_ID, "label": "Search empty state · fictional example",
        "objective": "Make search clearer when there are no results", "workflow_version": 4,
        "state": "finished", "running": False, "liveness": "ended", "focus": candidate["key"],
        "phase": {"phase": "record", "label": "Fictional preview", "next": "Read-only example. No changes can be approved or published."},
        "outcome": {"status": "awaiting_approval", "detail": "Synthetic historical example for UI preview only.", "candidate_id": "candidate-a"},
        "publication": {"state": "none"},
        "integrity": {"state": "valid", "reasons": [], "warnings": []},
        "eligibility": {"state": "preview_only", "reasons": ["Synthetic preview: no repository or executable candidate exists."]},
        "context": {"repo": "example/search-app", "repo_name": "search-app", "branch": "main",
                    "builders": {"builder-a": {"name": "Builder A", "model": "preview/builder"}}, "workflow": {"recorded": False, "parameters": {"builders": 1}}},
        "naming": {"title": "Search empty state · fictional example", "display_label": "Run 1", "conversation_id": ""},
        "spend": {"total_usd": 0, "requests": 0}, "billing": {}, "progress": {"working": [], "phase": "finished", "round": 1},
        "candidates": [candidate], "timeline": [], "delegation": [], "baselines": [],
        "completeness": {"total": 3, "covered": 3, "criteria": criteria, "blocking": [], "unnamed_failures": []},
        "evidence": {"acceptance": {"summary": "3 of 3 criteria verified in this synthetic example", "failed": 0, "needs": [], "total": 3}, "criteria": [{"id": x["id"], "state": "verified_by_check", "check_available": False,
                                    "evidence": [{"source": "synthetic fixture", "kind": "check", "detail": x["evidence"][0], "result": "passed"}]} for x in criteria]},
    }


def review_runs() -> dict:
    live = review_live()
    return {"runs": [{key: deepcopy(live[key]) for key in (
        "run_id", "label", "objective", "state", "phase", "outcome", "publication", "running", "naming")}]}


def review_fixture(path: str) -> tuple[int, dict] | None:
    """Only GET dispatch should call this; the preview's POST403 guard wins."""
    if path == "/api/meta":
        return 200, {"version": "0.2.0-alpha.1", "preview": True,
                     "demo": "UI preview · fictional data · no models, email or repository changes",
                     "repo_chosen": True, "repo_path": "/projects/search-app", "repo_github": "example/search-app",
                     "repo_name": "search-app", "host_name": "Your computer", "modes": [],
                     "role_names": {"builder": "Builder", "architecture_reviewer": "Design reviewer", "security_reviewer": "Security reviewer"}}
    if path == "/api/runs":
        return 200, review_runs()
    if path == "/api/run/preview/live":
        return 200, review_live()
    if path == "/api/run/preview/diff":
        return 200, {"preview": True, "files": [], "diff": "", "truncated": False,
                     "note": "Synthetic example: no repository files exist."}
    if path == "/api/run/preview/graph":
        return 200, {"preview": True, "run_id": RUN_ID, "nodes": [], "edges": [], "summary": "Synthetic preview"}
    return None


def working_live() -> dict:
    """A frozen, synthetic running record for the real active-agent view."""
    live = review_live()
    started = (datetime.now(timezone.utc) - timedelta(seconds=42)).isoformat()
    live.update({"label": "Search improvements · fictional working example", "state": "running",
                 "running": True, "liveness": "alive", "started": started, "elapsed_s": 42,
                 "phase": {"phase": "working", "label": "Building", "next": "Builder A is implementing the search improvements. Fictional preview only."},
                 "outcome": {}, "focus": "", "candidates": [], "completeness": {}, "evidence": {},
                 "progress": {"phase": "build", "round": 1, "working": [
                     {"kind": "agent", "role": "builder", "builder_id": "builder-a", "calls": 2, "since": started}]}})
    live["naming"]["title"] = live["label"]
    return live


def working_fixture(path: str) -> tuple[int, dict] | None:
    if path == "/api/run/preview/live":
        return 200, working_live()
    if path == "/api/runs":
        live = working_live()
        return 200, {"runs": [{key: deepcopy(live[key]) for key in (
            "run_id", "label", "objective", "state", "phase", "outcome", "publication", "running", "naming")}]}
    return review_fixture(path)
