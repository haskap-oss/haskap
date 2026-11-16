# tests/ui/test_host_run_start_safety.py
# Purpose: Checks the safety rules of a run the page starts, now that every run it starts is a
#   host run (`harness host run`, harness.ui.host_runs): a start never arrives approved; it always
#   has its spending limit, and a bad one starts nothing; a start with nothing valid to run spawns
#   nothing; the child is given exactly its own options; and a host run has no mode to choose.
#   These carry over the rules the loop run's start was held to (a saved team never carried an
#   approval, Start needed the allowance, a run with no team spawned nothing, every child carried
#   only the UI's config and target, an uncommitted mode was refused).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import argparse
from pathlib import Path

from harness.host import cli as host_cli
from harness.host import workflow as hw
from harness.ui import host_runs
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_entry_start import GPT, LEAKS, ready  # noqa: F401 - the fixture

BODY = {"works_on": "project", "compute": "local", "max_usd": "2"}


# Returns: `harness host run`'s argument parser (the one the started child reads its argv with).
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    host_cli.add_parser(parser.add_subparsers(dest="cmd"))
    return parser


# Returns: What the child reads from argv (the command line after `-m harness.cli`).
def _parsed(argv: list[str]) -> argparse.Namespace:
    return _parser().parse_args(argv[argv.index("harness.cli") + 1:])


# A start never arrives approved: whatever approval its request names, the child is given no
# decision and no approval of any kind, its workflow still has the person's step, and the run
# waits for that decision (made later by the person or their approval mode, after the checks:
# tests/ui/test_entry_start.py, tests/host/test_host_checks.py).
def test_a_start_never_arrives_approved(ui, ready):  # noqa: F811
    _state, started = ready
    body = {**BODY, "request_id": "approved-1", "decision": "approve", "approved": True,
            "human_approved": True, "approve": True, "approval_mode": "full_auto",
            "allowance_approved": True}
    status, out = call(ui, "POST", f"/api/catalog/{LEAKS}/start", body)
    assert status == 202, out
    argv = started[-1]
    assert not [a for a in argv if "approv" in a or "decision" in a], argv
    args = _parsed(argv)
    assert not {k for k in vars(args) if "approv" in k or "decision" in k}, vars(args)
    wf = hw.load(Path(argv[argv.index("run") + 1]))
    assert "person" in [n.type for n in wf.nodes]
    status, v = call(ui, "GET", f"/api/entry-runs/{out['run_id']}")
    assert status == 200 and v["state"] == "not_started"


# A start always has its spending limit: given none it has the default, never none; one that is
# not a positive amount within the most a run may be given starts nothing.
def test_a_start_always_has_its_spending_limit(ui, ready):  # noqa: F811
    _state, started = ready
    for bad in ("0", "-1", "abc", str(host_runs.MAX_USD + 1)):
        status, out = call(ui, "POST", f"/api/catalog/{LEAKS}/start",
                           {**BODY, "max_usd": bad, "request_id": f"bad-{bad}"})
        assert status in (400, 422) and "spending limit" in out["error"], (bad, out)
    assert started == []
    body = {k: v for k, v in BODY.items() if k != "max_usd"}
    status, out = call(ui, "POST", f"/api/catalog/{LEAKS}/start", {**body, "request_id": "dflt"})
    assert status == 202, out
    assert _parsed(started[-1]).max_usd == host_runs.DEFAULT_USD


# A start with nothing valid to run spawns nothing: no such entry, no such entry point, or a
# workflow the host would not accept (refused before any process starts).
def test_a_start_with_nothing_to_run_spawns_nothing(ui, ready, monkeypatch):  # noqa: F811
    _state, started = ready
    assert call(ui, "POST", "/api/catalog/no-such-entry/start", BODY)[0] == 404
    status, out = call(ui, "POST", f"/api/catalog/{LEAKS}/start",
                       {**BODY, "entry_point": "no-such-point"})
    assert status in (400, 404, 422), out
    monkeypatch.setattr(host_runs, "workflow_of", lambda *a, **k: {"format": hw.FORMAT})
    status, out = call(ui, "POST", f"/api/catalog/{LEAKS}/start", {**BODY, "request_id": "bad-wf"})
    assert status == 422, out
    assert started == []


# The child is given exactly its own options: the workflow, its model, its limit, its goal, its
# run id, the project it works on and the host runs folder; nothing else (no session, no
# decision, no mode, no other repository).
def test_the_child_gets_exactly_its_own_options(ui, ready):  # noqa: F811
    state, started = ready
    status, out = call(ui, "POST", f"/api/catalog/{GPT}/start",
                       {"task": "What changed?", "works_on": "project", "compute": "local",
                        "model": "anthropic/claude-haiku-4-5", "max_usd": "3",
                        "request_id": "exact"})
    assert status == 202, out
    argv = started[-1]
    flags = sorted(a.split("=", 1)[0] for a in argv if a.startswith("--"))
    assert flags == ["--goal", "--max-usd", "--model", "--repo", "--run-id", "--runs-root"]
    args = _parsed(argv)
    assert (args.model, args.max_usd, args.run_id) == ("anthropic/claude-haiku-4-5", 3.0,
                                                       out["run_id"])
    assert args.goal == "What changed?" and args.repo.endswith("project")
    assert args.runs_root == str(state.host_runs_root)


# A host run has no mode to choose (the loop run's config overlays are not its): its command
# takes none, and a start that names one is the same run.
def test_a_host_run_has_no_mode(ui, ready):  # noqa: F811
    _state, started = ready
    options = {o for a in _parser()._subparsers._group_actions[0].choices["host"]._subparsers
               ._group_actions[0].choices["run"]._actions for o in a.option_strings}
    assert "--mode" not in options and "--config" not in options
    status, out = call(ui, "POST", f"/api/catalog/{LEAKS}/start",
                       {**BODY, "mode": "trial", "request_id": "mode"})
    assert status == 202, out
    assert not [a for a in started[-1] if a.split("=", 1)[0] in ("--mode", "--config") or a == "trial"]
