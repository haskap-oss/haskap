# tests/journeys/test_end_to_end.py
# Purpose: Runs the whole path from a sandboxed run to a draft PR on the GitHub
#   stand-in, with only the model scripted.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Everything except the model is what a real run does: `harness run`
# re-executed inside bubblewrap, builders working through the real confined
# terminal, the target's suite and the efficacy revert-and-rerun, blind
# reviewers, the gate, records written by the orchestrator, the approval screen
# reading them, and `harness publish` pushing through a clean room to a bare
# repository that stands in for GitHub, with the API answered from its real
# refs. Candidate identity is read from what each check saw: each reviewer's own
# `cat src/paginate.py` printed the reviewed commit's file, every review's
# snapshot record names that commit and its tree, the approval record names the
# commit, its tree and its reviews, GitHub receives that commit's file, and
# harness.record.truthful backs every claim of the run page and graph before and
# after publishing. Not covered: real GitHub (its API, permissions and rulesets)
# and real models.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.github_world import FULL, TOKEN, FakeGitHub, git
from tests.support.standin import (
    PROXIED,
    SCRIPTED,
    seed_github,
    spending_approval,
    write_config,
)

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# The scripted model and the GitHub stand-in live in tests/support/standin.py, shared
# with the UI journeys and `make demo`.
_SCRIPTED, _config, _github = SCRIPTED, write_config, seed_github


# Writes a T-1 ticket file for the total_pages defect under tmp/tickets.
# Returns: The ticket path.
def _ticket(tmp: Path) -> Path:
    tickets = tmp / "tickets"
    tickets.mkdir()
    path = tickets / "0001-T-1.md"
    path.write_text(
        "# T-1: total_pages drops the final partial page.\n\n"
        "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
        "## Problem\n\nsrc/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 "
        "where it must return 2. Use ceiling division and add a regression test.\n\n"
        "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
        "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
        "## Notes\n\n(none)\n")
    return path


# A scripted, sandboxed `harness run` passes every post-run invariant, keeps an unknown
# exported secret out of the builders' shells, reaches approval on a candidate whose
# reviews saw its exact commit and tree, and the Approve tab's draft pull request
# authorization publishes that tree as a draft PR with the approved title and body, the
# approval record naming the final commit, the candidate commit, its tree and its reviews.
def test_a_sandboxed_run_reaches_approval_and_publishes_to_the_stand_in(tmp_path, monkeypatch):
    from harness import cli
    from harness.config import load_config
    from harness.github import client as gh_client
    from harness.github.clones import ensure_clone
    from harness.ui import reader, server

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    bare, git_base = _github(tmp_path)
    clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
    config_path = _config(tmp_path)
    ticket = _ticket(tmp_path)
    script = tmp_path / "scripted_run.py"
    # The scripted replies go out through the egress proxy (tests/support/standin.py,
    # PROXIED), so the run's evidence is complete and its post-run integrity
    # validation can pass, as it must before anything is published.
    head, tail = _SCRIPTED.format(root=str(ROOT)).split("from harness import cli\n")
    script.write_text(head + PROXIED + "from harness import cli\n" + tail)

    # 1. The run: sandboxed, confined, scripted model only.
    # A secret the harness does not know by name, as an operator's shell might
    # export: it must not reach an agent's shell (confine.untrusted_environment).
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           "ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
           "XDG_DATA_HOME": str(tmp_path / "data"),
           "CLAUDE_CODE_MESSAGING_TOKEN": "dummy-canary-e2e-5d1c"}
    run = subprocess.run(
        [sys.executable, str(script), "--config", str(config_path),
         "--tickets-root", str(tmp_path / "tickets"), "--repo", str(clone),
         "run", "--ticket", str(ticket), *spending_approval(config_path)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600, check=False)
    out = run.stdout + run.stderr
    run_id = next(line.split()[2] for line in out.splitlines() if line.startswith("run id:"))
    run_dir = tmp_path / "runs" / run_id
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    names = [e["event"] for e in audit]
    # Every post-run invariant holds: the model's replies went through the
    # proxy, which recorded each call with its grant and instructions.
    violations = [v["invariant"] for e in audit if e["event"] == "postrun_failed"
                  for v in e["violations"]]
    assert violations == [], violations
    assert run.returncode == 0, out[-4000:]
    [result] = [e for e in audit if e["event"] == "postrun_result"]
    assert result["state"] == "passed" and audit[-1]["event"] in ("postrun_result", "archived")
    [start] = [e for e in audit if e["event"] == "run_start"]
    assert start["tool_confinement"] >= 6, "the record says the tools were confined"
    # The run this build made carries every mark of a supported record (schema, in-run
    # behaviours, role instructions, a current definition): it is shown and can act.
    from harness.record import run_build

    assert run_build.unsupported_because(run_dir) == "" and reader.record_restriction(run_dir) is None
    # And that its sandbox showed the host's system places only (harness.runtime.host_view).
    assert start["host_view"] == "system places only", start.get("host_view")
    # And the network each kind of check had (harness.runtime.untrusted).
    from harness.runtime import untrusted

    assert start["network"] == untrusted.permissions() and start["network_hosts"], start
    # The run's own Python environment, made in its own folder before its
    # first agent (harness.runtime.run_python).
    [made] = [e for e in audit if e["event"] == "run_python" and not e["candidate_id"]]
    assert made["outcome"] == "created" and Path(made["place"]).name == run_id, made
    assert (Path(made["place"]) / "venv" / "pyvenv.cfg").is_file()
    assert names.index("run_python") < names.index("approaches")
    # And each candidate's own, made from it (harness.runtime.run_python.ensure_candidate).
    builds = [e for e in audit if e["event"] == "build"]
    own = {e["candidate_id"]: e for e in audit if e["event"] == "run_python" and e["candidate_id"]}
    assert builds and set(own) == {b["candidate_id"] for b in builds}, own
    for b in builds:
        mine = own[b["candidate_id"]]
        assert mine["outcome"] == "created" and mine["made_from"] == made["environment"], mine
        assert Path(mine["place"]) == Path(made["place"]) / "candidates" / b["candidate_id"]
        assert b["environment"]["env"] == f"{run_id}/{b['candidate_id']}", b["environment"]
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "awaiting_approval", (outcome, out[-3000:])
    assert "run_end" in names and names.index("run_end") > names.index("ticket_outcome")
    [gate] = [e for e in audit if e["event"] == "gate"][-1:]
    assert gate["failures"] == ["human_approval"], gate
    # What the builders' shells saw of the secret: nothing.
    spans = [json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()]
    probes = [str(sp.get("tool_output")) for sp in spans if "env-probe:" in str(sp.get("tool_output"))]
    assert probes and all("env-probe:absent" in p for p in probes), probes
    assert "dummy-canary-e2e-5d1c" not in (run_dir / "spans.jsonl").read_text()
    # The definition it executed, saved with it, and where the run stands in it.
    from harness.workflow import definition as wf

    assert start["workflow_sha256"] == wf.sha256(wf.load_saved(run_dir))
    steps = {s["id"]: s["state"] for s in reader.workflow_view(run_dir)["steps"]}
    assert steps["gate"] == "done" and steps["approve"] == "waiting", steps

    # What the run leaves behind, checked on the run itself rather than by
    # reading cmd_run's source:
    [wc] = [e for e in audit if e["event"] == "working_copy"]
    copy = Path(wc["path"])
    worktrees = copy / ".haskap-worktrees"
    assert not worktrees.exists() or not list(worktrees.iterdir()), \
        "worktrees, frozen candidates and their exports are removed at the end"
    from harness.runtime.repo_copy import LOCK_NAME

    assert not (copy / LOCK_NAME).exists(), "the copy's lock is released"
    head = git(copy, "rev-parse", "HEAD")
    assert head == wc["base_sha"], "a candidate awaiting approval is not adopted into the copy"
    archived = tmp_path / "archive" / run_id / "audit.jsonl"
    assert archived.read_text() == (run_dir / "audit.jsonl").read_text(), \
        "the archive is taken after the run's last write"
    stores = list((run_dir / "conversations").iterdir())
    assert len(stores) >= 4, "compare, builders and reviewers persist under the run"
    proxy = [json.loads(x) for x in (run_dir / "proxy.jsonl").read_text().splitlines()]
    assert proxy and {r["instructions"] for r in proxy} == {"present"}, "the proxy saw every call"
    assert "review_invalid" not in names, "the scripted reviews meet the review contract"
    verdicts = [e for e in audit if e["event"] == "verdict"]
    assert verdicts and all(v["exposure"]["commands_observed"] >= 1 for v in verdicts)
    # Candidate identity, from what each check actually saw (not from ids): the
    # gated branch's commit holds the change, never the base's file.
    tip = git(copy, "rev-parse", gate["branch"])
    tree = git(copy, "rev-parse", f"{tip}^{{tree}}")
    reviewed_file = git(copy, "show", f"{tip}:src/paginate.py")
    assert "-(-len(items) // per_page)" in reviewed_file
    assert reviewed_file != git(copy, "show", f"{wc['base_sha']}:src/paginate.py")
    # The reviews of the gated candidate: each snapshot record names its
    # commit and tree, and each reviewer's own read printed that commit's file.
    gated_builds = {e["candidate_id"]: e["branch"] for e in builds if e["round"] == gate["round"]}
    gated = next(c for c, b in gated_builds.items() if b == gate["branch"])
    scrubs = [e for e in audit if e["event"] == "scrub_verified" and e["round"] == gate["round"]
              and e["candidate_id"] == gated]
    assert scrubs and {(e["commit"], e["tree"]) for e in scrubs} == {(tip, tree)}
    # Candidates in one copy (the stand-in builders make the same change):
    # each one's reviews examined its own branch's commit, never another's.
    for cid, branch in gated_builds.items():
        mine = {e["commit"] for e in audit if e["event"] == "scrub_verified"
                and e["round"] == gate["round"] and e["candidate_id"] == cid}
        assert mine == {git(copy, "rev-parse", branch)}, (cid, mine)
    reads = [str(sp.get("tool_output") or "") for sp in spans
             if "cat src/paginate.py" in str(sp.get("tool_input") or "")]
    assert len(reads) >= len(scrubs), reads
    for r in reads[-len(scrubs):]:
        assert reviewed_file.strip() in r, r
    # Before approval: every claim of the run page and graph is backed by the records.
    from harness.record import truthful

    assert truthful.unbacked(run_dir, destination=FULL) == []

    # 2. The approval screen, reading the orchestrator's records.
    config = load_config(config_path)
    state = server.UIState(config, config_path, tmp_path / "tickets")
    state.github_api, state.github_git = "https://api.test", git_base
    assert not reader.is_record_only(run_dir)
    view = state.run_diff(run_dir)
    assert "error" not in view, view
    assert view["repo"] == FULL and view["matches_run"] is True
    assert view["tip"] == tip and view["tree"] == tree
    assert "-(-len(items) // per_page)" in view["patch"]

    # 3. Approve and publish: the Approve tab's authorization (a draft pull request on a new
    #    branch), its child's argv through the real CLI, to the stand-in (bare repository +
    #    API answered from its refs).
    fake = FakeGitHub(bare)
    monkeypatch.setattr(gh_client, "urllib_transport", fake)
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    argv = []

    # Stand-in for the publisher process the UI would start.
    class _P:
        pid = 1

        # Returns: 0, as for a finished process.
        def poll(self):
            return 0

    state.spawn = lambda a, **kw: argv.extend(a) or _P()
    body = {"operation": "open_pr", "confirm": True, "repo": view["repo"], "base": "main",
            "head_branch": f"haskap/{run_id}", "candidate_commit": view["tip"],
            "candidate_tree": view["tree"], "commit_message": "fix: count a partial last page",
            "pr_title": "fix: count a partial last page", "pr_body": "## Summary\n\nReviewed."}
    _, started = state.git_authorize(run_id, body)
    assert started["started"], started
    assert cli.main(argv[3:]) == 0
    final = started["final_commit"]
    assert git(bare, "rev-parse", f"refs/heads/haskap/{run_id}") == final
    assert git(bare, "rev-parse", f"{final}^{{tree}}") == tree, "the reviewed tree, exactly"
    # The approval record names the final commit, the candidate commit and tree, and the
    # reviews it rests on; GitHub received exactly that tree's file; and the page says it is
    # published only now, backed by the record.
    from harness.github.record import read_publication

    [approved] = [r for r in read_publication(run_id) if r["event"] == "approved"]
    assert (approved["tip"], approved["candidate_commit"], approved["tree"]) == (final, tip, tree)
    assert {(r["commit"], r["tree"]) for r in approved["evidence"]["reviews"]} == {(tip, tree)}
    assert approved["evidence"]["gate_round"] == gate["round"]
    assert git(bare, "show", f"haskap/{run_id}:src/paginate.py") == reviewed_file
    assert truthful.unbacked(run_dir, destination=FULL) == []
    [pr] = fake.pulls
    assert pr["draft"] is True and pr["head"]["sha"] == final
    assert pr["base"]["ref"] == "main"
    assert (pr["title"], pr["body"]) == (body["pr_title"], body["pr_body"]), "the approved texts"


# `harness run` with an objective and no ticket has the read-only planner agent write
# ticket T-1 through the real agent path, and the run reaches approval.
def test_a_run_from_an_objective_is_planned_by_the_planner_agent(tmp_path, monkeypatch):
    from harness.github.clones import ensure_clone

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    _bare, git_base = _github(tmp_path)
    clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
    config_path = _config(tmp_path)
    script = tmp_path / "scripted_run.py"
    script.write_text(_SCRIPTED.format(root=str(ROOT)))
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           "ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
           "XDG_DATA_HOME": str(tmp_path / "data")}
    run = subprocess.run(
        [sys.executable, str(script), "--config", str(config_path),
         "--tickets-root", str(tmp_path / "tickets"), "--repo", str(clone),
         "run", "pagination drops the last partial page", *spending_approval(config_path)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600, check=False)
    out = run.stdout + run.stderr
    run_id = next((line.split()[2] for line in out.splitlines() if line.startswith("run id:")), None)
    assert run_id, out[-3000:]
    run_dir = tmp_path / "runs" / run_id
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    spans = [json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()]
    [plan] = [e for e in audit if e["event"] == "plan"]
    assert [t["id"] for t in plan["tickets"]] == ["T-1"], plan
    assert any(s.get("role") == "planner" for s in spans), "the planner agent ran"
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["awaiting_approval"], out[-3000:]
