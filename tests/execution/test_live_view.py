# tests/execution/test_live_view.py
# Purpose: Checks the run reader's live view (reader.live_view and its serving endpoints): lanes,
#   fan-out and fan-in, sealing, isolation, spend, statuses and what a lane may show.
# Used by: pytest (scripts/run_tests.py collects it).
# The page this feeds is a live view, not a replay tool: it reads the artifacts a run writes
# as it writes them and never sends the run anything. Pinned here are the properties a viewer
# would be misled by if they broke:
# - the topology is fan-out and fan-in, never a conversation: builders in parallel and blind,
#   each candidate fanning out to its own reviewer pair, the pairs converging on one
#   synthesiser and then the gate;
# - a verdict is not shown before the collector has sealed the pair, because a reviewer who
#   has finished is not a reviewer whose verdict may be read;
# - what each agent could see and what was withheld is stated, not implied;
# - reading is reading: building the view writes nothing into the run.

from __future__ import annotations

import json
from pathlib import Path

from harness.record import events
from harness.ui import reader
from tests.support import audit_fixture as F

COPY = "/home/someone/haskap-copies/target-9f2c1a"


# A span row from the audit fixture with the given fields.
def _span(**kw) -> dict:
    return F.span_row(**kw)


# Writes `rows` as the run's spans.jsonl, replacing any earlier one.
def _spans(run: Path, *rows: dict) -> None:
    (run / "spans.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


# The WorkingCopy event for COPY.
def _working_copy() -> events.WorkingCopy:
    return events.WorkingCopy(path=COPY, origin="/home/someone/target",
                              base_sha="a" * 40, reused=False)


# Writes a run with one round of two builders (anthropic and openai families) and their two
# candidates, followed by the `extra` events.
# Returns: `run`.
def _round(run: Path, *extra) -> Path:
    F.write(run, F.run_start(), _working_copy(), F.round_start(1),
            F.build(candidate_id="candidate-a", builder_id="builder-x", family="anthropic"),
            F.build(candidate_id="candidate-b", builder_id="builder-y", family="openai"),
            *extra)
    return run


# The first stage of kind `kind` in a live view.
def _stage(lv: dict, kind: str) -> dict:
    return next(s for s in lv["stages"] if s["kind"] == kind)


# ------------------------------------------------------------------ topology

# Two builders fan out, each candidate gets its own security and architecture reviewer,
# and the round converges on one synthesiser and one gate with its checks.
def test_the_round_fans_out_to_builders_then_to_reviewer_pairs_then_converges(tmp_path):
    run = _round(tmp_path / "run-a",
                 F.verdict(candidate_id="candidate-a", role="security_reviewer"),
                 F.verdict(candidate_id="candidate-a", role="architecture_reviewer"),
                 F.verdict(candidate_id="candidate-b", role="security_reviewer"),
                 F.verdict(candidate_id="candidate-b", role="architecture_reviewer"),
                 events.Synthesis(ticket_id="T-1", round=1, action="select",
                                  branches=["b1"], rationale="r"),
                 events.Gate(ticket_id="T-1", round=1, branch="b1", passed=True,
                             failures=[], findings=[{"check": "tests", "passed": True,
                                                     "detail": "green"}]),
                 F.outcome("ready_for_pr"), F.run_end())
    lv = reader.live_view(run)
    rnd = _stage(lv, "round")
    assert {b["candidate_id"] for b in rnd["builders"]} == {"candidate-a", "candidate-b"}
    assert [c["candidate_id"] for c in rnd["candidates"]] == ["candidate-a", "candidate-b"]
    for c in rnd["candidates"]:
        roles = [r["role"] for r in c["reviewers"]]
        assert roles == ["security_reviewer", "architecture_reviewer"], (
            "every candidate fans out to its own pair, and only its own")
    # Fan-in: one synthesiser and one gate for the whole round, not one each.
    assert rnd["synthesis"]["role"] == "synthesizer"
    assert rnd["gate"]["status"] == "done"
    assert rnd["gate"]["checks"] == [{"check": "tests", "passed": True, "detail": "green",
                                      "state": "passed"}]


# A reviewer that has finished shows no verdict until the pair is sealed: the collector
# refuses a partial read, and a lane showing one verdict while the other reviewer still
# works would let the display itself break the isolation.
def test_a_reviewer_who_has_finished_shows_no_verdict_until_the_pair_is_sealed(tmp_path):
    run = _round(tmp_path / "run-b")
    rv = {"stage": "review", "builder_id": None, "candidate_id": "candidate-a", "round": 1}
    F.write(run, F.role_started(role="security_reviewer", **rv),
            F.role_ended(role="security_reviewer", **rv),
            F.role_started(role="architecture_reviewer", **rv))
    _spans(run,
           _span(span_id="1" * 16, conversation_id="c1", role="security_reviewer",
                 stage="review", round=1, candidate_id="candidate-a",
                 model="anthropic/claude-opus-5", provider="anthropic", cost_usd=0.5),
           _span(span_id="2" * 16, conversation_id="c2", role="architecture_reviewer",
                 stage="review", round=1, candidate_id="candidate-a", tool_name="terminal",
                 tool_input={"command": "pytest -q"}))
    (run / "proxy.jsonl").write_text(json.dumps(
        F.proxy_row(grant_id="g1", role="security_reviewer", run_id=run.name)) + "\n")
    cand = next(c for c in _stage(reader.live_view(run), "round")["candidates"]
                if c["candidate_id"] == "candidate-a")
    assert cand["sealed"] is False
    sec = next(r for r in cand["reviewers"] if r["role"] == "security_reviewer")
    arch = next(r for r in cand["reviewers"] if r["role"] == "architecture_reviewer")
    assert sec["status"] == "returned" and "verdict" not in sec
    assert arch["status"] == "running" and "verdict" not in arch


# Every block cast is drawn as a blocked lane, since both blocks count under the decision
# policy; what differs, and is shown, is what the evidence re-run found.
def test_every_cast_block_is_drawn_as_a_block_with_its_evidence_outcome(tmp_path):
    run = _round(tmp_path / "run-c",
                 F.verdict(candidate_id="candidate-a", role="security_reviewer",
                           verdict="block"),
                 F.rerun(candidate_id="candidate-a", role="security_reviewer",
                         outcome="witness_passed", detail="passed in a clean snapshot"),
                 F.verdict(candidate_id="candidate-a", role="architecture_reviewer",
                           verdict="block"),
                 F.rerun(candidate_id="candidate-a", role="architecture_reviewer",
                         outcome="reproduced"),
                 F.outcome("escalated_gate"), F.run_end())
    cand = next(c for c in _stage(reader.live_view(run), "round")["candidates"]
                if c["candidate_id"] == "candidate-a")
    sec = next(r for r in cand["reviewers"] if r["role"] == "security_reviewer")
    arch = next(r for r in cand["reviewers"] if r["role"] == "architecture_reviewer")
    assert sec["verdict"] == "block" and sec["evidence_outcome"] == "witness_passed"
    assert sec["status"] == "blocked", "a cast block is a blocked lane whatever its evidence"
    assert "clean snapshot" in sec["rerun_detail"]
    assert arch["evidence_outcome"] == "reproduced" and arch["status"] == "blocked"


# The view states, for reviewers and for builders, what each could see and what was
# withheld; reviewers' withheld list mentions a reviewer, builders' a builder, both keys.
def test_the_isolation_is_stated_for_both_fan_outs(tmp_path):
    lv = reader.live_view(_round(tmp_path / "run-d"))
    assert set(lv["sees"]) == {"reviewer", "builder"} == set(lv["withheld"])
    reviewer = " ".join(lv["withheld"]["reviewer"]).lower()
    builder = " ".join(lv["withheld"]["builder"]).lower()
    assert "reviewer" in reviewer, "the other reviewer is the withholding that matters"
    assert "builder" in builder
    for kind in ("reviewer", "builder"):
        assert "keys" in " ".join(lv["withheld"][kind]).lower()
        assert lv["sees"][kind], "a fan-out with nothing shown is not described"


# ------------------------------------------------------------------ reading

# Building the view twice changes no file in the run directory: the display is never an
# input to the run.
def test_building_the_view_writes_nothing_into_the_run(tmp_path):
    run = _round(tmp_path / "run-e", F.outcome("ready_for_pr"), F.run_end())
    _spans(run, _span(span_id="3" * 16, conversation_id="c3", role="builder",
                      stage="build", round=1, builder_id="builder-x",
                      tool_name="file_editor",
                      tool_input={"command": "view", "path": COPY + "/src/a.py"}))
    before = {p.name: (p.stat().st_mtime_ns, p.stat().st_size)
              for p in sorted(run.iterdir()) if p.is_file()}
    reader.live_view(run)
    reader.live_view(run)
    after = {p.name: (p.stat().st_mtime_ns, p.stat().st_size)
             for p in sorted(run.iterdir()) if p.is_file()}
    assert after == before


# A file tool call is summarised by its path relative to the working copy, since every
# path shares the copy's prefix and the lane is one column wide.
def test_a_tool_call_is_shown_by_what_it_touched_not_by_where_the_copy_lives(tmp_path):
    run = _round(tmp_path / "run-f", F.role_started(), F.role_ended(),
                 F.outcome("ready_for_pr"), F.run_end())
    _spans(run, _span(span_id="4" * 16, conversation_id="c4", role="builder",
                      stage="build", round=1, builder_id="builder-x",
                      tool_name="file_editor",
                      tool_input={"command": "view",
                                  "path": COPY + "/harness/ui/reader.py"}))
    lane = next(b for b in _stage(reader.live_view(run), "round")["builders"]
                if b["builder_id"] == "builder-x")
    assert lane["tools"][0]["summary"] == "view harness/ui/reader.py"


# Shortening a shell command removes only the known copy roots; an absolute path outside
# them stays whole, because a shortened path in a command is a different command.
def test_a_shell_command_loses_the_copy_prefix_and_nothing_else():
    short = reader._shorten_in_command(
        f"cd {COPY}/.haskap-worktrees/w-1 && grep -n automated_checks harness/pipeline.py",
        [COPY])
    # The worktree is named rather than spelled (see the test below), and
    # everything after it is the command, untouched.
    assert short == "cd <worktree> && grep -n automated_checks harness/pipeline.py"
    assert reader._shorten_in_command("cat /etc/passwd", [COPY]) == "cat /etc/passwd"
    assert reader._shorten_in_command(
        "cat /home/someone/elsewhere/deep/nested/file", [COPY]) == (
        "cat /home/someone/elsewhere/deep/nested/file"), (
        "a path outside the copy must not be elided inside a command")


# A builder's own worktree path in a command is shown as <worktree>, since it repeats on
# every row and the lane header already names the builder; a sibling directory is not one.
def test_a_builders_own_worktree_is_named_not_spelled_out():
    from harness.runtime.repo_copy import WORKTREE_DIR

    wt = f"{COPY}/{WORKTREE_DIR}/harness_run-abc-r1_84baaa2d24"
    short = reader._shorten_in_command(f"cd {wt} && python3 -m pytest tests/", [COPY])
    assert short == "cd <worktree> && python3 -m pytest tests/"
    assert reader._shorten_in_command(f"cat {wt}/harness/pipeline.py", [COPY]) == (
        "cat <worktree>/harness/pipeline.py")
    # A directory that merely sits beside the worktrees is not one.
    assert "<worktree>" not in reader._shorten_in_command(f"cat {COPY}/harness/x.py", [COPY])


# A long path outside the working copy keeps its tail and is marked elided with a leading
# ellipsis; /etc/hosts and a relative path stay as given, the copy itself reads ".", and a
# sibling directory sharing the copy's prefix is not treated as inside it.
def test_a_path_outside_the_working_copy_keeps_its_tail_and_says_it_is_elided():
    out = reader._shorten_path("/home/someone/haskap-worktrees/run-x/builder-y/src/a.py",
                               [COPY])
    assert out.endswith("builder-y/src/a.py")
    assert out.startswith("…/")
    assert reader._shorten_path("/etc/hosts", [COPY]) == "/etc/hosts"
    assert reader._shorten_path("src/a.py", [COPY]) == "src/a.py"
    assert reader._shorten_path(COPY, [COPY]) == "."
    assert reader._shorten_path("/home/someone/haskap-copies/target-9f2c1aXX/a.py",
                                [COPY]).endswith("target-9f2c1aXX/a.py"), (
        "a sibling directory whose name merely starts with the root is not inside it")


# File contents a tool returned are never in the view: the lane shows what was run, and
# tool output is where a snapshot, a secret or an injection attempt would ride in.
def test_the_file_contents_a_tool_returned_are_never_in_the_lane(tmp_path):
    run = _round(tmp_path / "run-g", F.outcome("ready_for_pr"), F.run_end())
    _spans(run, _span(span_id="5" * 16, conversation_id="c5", role="builder",
                      stage="build", round=1, builder_id="builder-x",
                      tool_name="file_editor",
                      tool_input={"command": "view", "path": COPY + "/s.py"},
                      tool_output="SECRET=sk-live-do-not-show"))
    blob = json.dumps(reader.live_view(run))
    assert "sk-live-do-not-show" not in blob


# Span costs are summed per role.
def test_spend_accrues_per_role(tmp_path):
    rv = {"stage": "review", "builder_id": None, "candidate_id": "candidate-a", "round": 1}
    run = _round(tmp_path / "run-h", F.role_started(), F.role_ended(),
                 F.role_started(role="security_reviewer", **rv),
                 F.role_ended(role="security_reviewer", **rv),
                 F.outcome("ready_for_pr"), F.run_end())
    _spans(run,
           _span(span_id="6" * 16, conversation_id="c6", role="builder", stage="build",
                 round=1, builder_id="builder-x", model="m", provider="anthropic",
                 cost_usd=1.25),
           _span(span_id="7" * 16, conversation_id="c7", role="security_reviewer",
                 stage="review", round=1, candidate_id="candidate-a", model="m",
                 provider="openai", cost_usd=0.75))
    lv = reader.live_view(run)
    assert lv["spend_by_role"]["builder"] == 1.25
    assert lv["spend_by_role"]["security_reviewer"] == 0.75


# A live run whose planner is still working says its cost is partial and counts the model
# calls the proxy logged: cost lands when a role's span closes, so $0.00 means not yet counted.
def test_a_live_run_says_its_cost_is_partial_and_how_much_is_outstanding(tmp_path):
    run = _round(tmp_path / "run-k", F.role_started(stage="plan", role="planner",
                                                     builder_id=None, round=None))
    _spans(run, _span(span_id="9" * 16, conversation_id="c9", role="planner",
                      stage="plan", tool_name="file_editor",
                      tool_input={"command": "view", "path": COPY + "/a.py"}))
    (run / "proxy.jsonl").write_text("".join(
        json.dumps(F.proxy_row(grant_id="g1", role="planner", run_id=run.name)) + "\n"
        for _ in range(7)))
    lv = reader.live_view(run)
    assert lv["running"] is True
    assert lv["cost_usd"] == 0.0
    assert lv["cost_is_partial"] is True
    assert lv["model_calls"] == 7


# A finished run does not call its cost partial.
def test_a_finished_run_does_not_call_its_cost_partial(tmp_path):
    run = _round(tmp_path / "run-l", F.outcome("ready_for_pr"), F.run_end())
    _spans(run, _span(span_id="a" * 16, conversation_id="ca", role="builder",
                      stage="build", round=1, builder_id="builder-x", model="m",
                      provider="anthropic", cost_usd=2.0))
    lv = reader.live_view(run)
    assert lv["cost_is_partial"] is False


# A proxy call refused with a 4xx bought nothing and is not counted as a model call.
def test_a_refused_proxy_call_is_not_counted_as_work(tmp_path):
    run = _round(tmp_path / "run-m")
    _spans(run, _span(span_id="b" * 16, conversation_id="cb", role="planner",
                      stage="plan", tool_name="terminal",
                      tool_input={"command": "ls"}))
    (run / "proxy.jsonl").write_text("".join(json.dumps(r) + "\n" for r in (
        F.proxy_row(grant_id="g1", role="planner", run_id=run.name),
        F.proxy_row(grant_id="g1", role="planner", run_id=run.name, status=403,
                    reason="no grant"))))
    assert reader.live_view(run)["model_calls"] == 1


# A builder whose agent finished but whose build event is not yet recorded is assessing
# (diff, suite and efficacy revert still running); the build event makes it done, with
# its diff on the lane.
def test_a_builder_whose_agent_finished_is_not_done_until_its_diff_is_recorded(tmp_path):
    run = tmp_path / "run-n"
    F.write(run, F.run_start(), _working_copy(), F.round_start(1),
            F.role_started(), F.role_ended())
    _spans(run, _span(span_id="c" * 16, conversation_id="cc", role="builder",
                      stage="build", round=1, builder_id="builder-x", model="m",
                      provider="anthropic", cost_usd=4.5))
    (run / "proxy.jsonl").write_text(json.dumps(
        F.proxy_row(grant_id="g1", role="builder", run_id=run.name)) + "\n")
    lane = _stage(reader.live_view(run), "round")["builders"][0]
    assert lane["status"] == "assessing"
    assert "efficacy" in lane["detail"]
    assert "landed" not in lane

    # The build event arrives: now it is done, and the diff is on the lane.
    F.write(run, F.build(candidate_id="candidate-a", builder_id="builder-x"))
    lane = next(b for b in _stage(reader.live_view(run), "round")["builders"]
                if b["builder_id"] == "builder-x")
    assert lane["status"] == "done"
    assert lane["landed"]["files"] == ["a.py"]


# A planner the SDK's stuck detector stopped reads stuck, and one whose provider call
# errored reads errored with the error: neither is a reviewer's block.
def test_a_stuck_agent_is_not_reported_as_a_blocked_candidate(tmp_path):
    run = tmp_path / "run-r"
    pl = {"stage": "plan", "role": "planner", "builder_id": None, "round": None}
    F.write(run, F.run_start(), _working_copy(),
            F.role_started(**pl), F.role_ended(outcome="stuck", **pl))
    _spans(run, _span(span_id="e" * 16, conversation_id="ce", role="planner",
                      stage="plan", model="m", provider="anthropic", outcome="stuck"))
    lane = next(s["lanes"][0] for s in reader.live_view(run)["stages"]
                if s.get("id") == "planner")
    assert lane["status"] == "stuck"

    run2 = tmp_path / "run-s2"
    F.write(run2, F.run_start(), _working_copy(),
            F.role_started(**pl), F.role_ended(outcome="error", **pl))
    _spans(run2, _span(span_id="f" * 16, conversation_id="cf", role="planner",
                       stage="plan", model="m", provider="anthropic",
                       outcome="error", error="provider 503"))
    lane2 = next(s["lanes"][0] for s in reader.live_view(run2)["stages"]
                 if s.get("id") == "planner")
    assert lane2["status"] == "errored"
    assert "503" in lane2["error"]


# A call replayed by `harness resume` reads done, with "replayed" in its detail to explain
# why it cost nothing, rather than as a failure.
def test_a_replayed_call_is_a_success_not_a_failure(tmp_path):
    run = tmp_path / "run-o"
    cp = {"stage": "compare", "role": "rnd_compare", "builder_id": None, "round": None}
    F.write(run, F.run_start(), _working_copy(),
            F.role_started(**cp), F.role_ended(outcome="replayed", **cp),
            events.Approaches(ticket_id="T-1", approaches=[
                {"id": "A1", "summary": "s", "tradeoffs": "t", "risks": "r"}],
                offered=["A1"]),
            F.outcome("ready_for_pr"), F.run_end())
    _spans(run, _span(span_id="d" * 16, conversation_id="cd", role="rnd_compare",
                      stage="compare", model="m", provider="openai",
                      cost_usd=0.0, outcome="replayed"))
    lane = next(s["lanes"][0] for s in reader.live_view(run)["stages"]
                if s.get("id") == "rnd_compare")
    assert lane["status"] == "done"
    assert "replayed" in lane["detail"], "the viewer is not told why it cost nothing"


# The reader refuses a run whose approaches event lacks `offered` (UnreadableRun naming it)
# instead of guessing which approaches went to builders.
def test_a_log_without_the_offered_field_is_refused_not_guessed_at(tmp_path):
    import pytest

    run = tmp_path / "run-u"
    F.write(run, F.run_start(), _working_copy(), F.outcome("ready_for_pr"), F.run_end())
    lines = (run / "audit.jsonl").read_text().splitlines()
    bare = {"ts": "2026-01-01T00:00:00Z", "run_id": run.name, "event": "approaches",
            "ticket_id": "T-1",
            "approaches": [{"id": "A1", "summary": "s", "tradeoffs": "t", "risks": "r"}]}
    lines.insert(2, json.dumps(bare))
    (run / "audit.jsonl").write_text("\n".join(lines) + "\n")
    with pytest.raises(reader.UnreadableRun, match="offered"):
        reader.live_view(run)


# On an interrupted run, a stage it never reached reads not_reached with the reason, not
# pending.
def test_a_stage_the_run_never_reached_does_not_say_it_is_waiting(tmp_path):
    run = tmp_path / "run-p"
    F.write(run, F.run_start(), _working_copy(),
            F.outcome("interrupted"), F.run_end())
    lane = next(s["lanes"][0] for s in reader.live_view(run)["stages"]
                if s.get("id") == "rnd_compare")
    assert lane["status"] == "not_reached"
    assert "interrupted" in lane["detail"]


# On a live run, a stage still to come reads pending.
def test_a_stage_still_to_come_on_a_live_run_is_still_waiting(tmp_path):
    run = tmp_path / "run-q"
    F.write(run, F.run_start(), _working_copy())
    (run / "proxy.jsonl").write_text(json.dumps(
        F.proxy_row(grant_id="g1", role="planner", run_id=run.name)) + "\n")
    lane = next(s["lanes"][0] for s in reader.live_view(run)["stages"]
                if s.get("id") == "rnd_compare")
    assert lane["status"] == "pending"


# A role that started but never ended before the run finished reads cut, and the run is
# not running.
def test_a_role_that_never_reported_before_the_run_ended_is_cut_not_running(tmp_path):
    run = _round(tmp_path / "run-i", F.role_started(builder_id="builder-z"),
                 F.outcome("interrupted"), F.run_end())
    _spans(run, _span(span_id="8" * 16, conversation_id="c8", role="builder",
                      stage="build", round=1, builder_id="builder-z",
                      tool_name="terminal", tool_input={"command": "pytest"}))
    lv = reader.live_view(run)
    assert lv["running"] is False
    lanes = [b for b in _stage(lv, "round")["builders"] if b["builder_id"] == "builder-z"]
    assert lanes and lanes[0]["status"] == "cut"


# ------------------------------------------------------------ the vocabulary

# Every LaneStatus member has a label and a known tone, and lane_status_table covers them
# all, so the page never renders a raw status name.
def test_every_lane_status_has_a_label_and_a_tone():
    assert set(reader.LANE_STATUS_LABELS) == set(reader.LaneStatus)
    for status, (label, tone) in reader.LANE_STATUS_LABELS.items():
        assert label, f"{status} has no label"
        assert tone in ("", "ok", "err", "warn", "run"), f"{status}: tone {tone!r}"
    table = reader.lane_status_table()
    assert set(table) == {s.value for s in reader.LaneStatus}


# Every status live_view puts on a lane is a LaneStatus member, not a bare string; only the
# gate's own words (on a line naming "gate") are exempt. Checked in reader.py's source.
def test_the_reader_assigns_no_lane_status_it_did_not_declare():
    import ast

    src = (Path(__file__).resolve().parents[2] / "harness/ui/reader.py").read_text()
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "live_view")
    offenders = []
    for node in ast.walk(fn):
        targets = []
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if (isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                        and t.slice.value == "status"):
                    targets.append(node.value)
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "status":
                    targets.append(kw.value)
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values, strict=False):
                if isinstance(k, ast.Constant) and k.value == "status":
                    targets.append(v)
        lines = src.splitlines()
        for value in targets:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                # The gate is deterministic, not a lane, and keeps its own
                # four words; it is named on the line that assigns them.
                if '"gate"' in lines[value.lineno - 1]:
                    continue
                offenders.append(f"line {value.lineno}: {value.value!r}")
    assert not offenders, "bare status strings in live_view: " + "; ".join(offenders)


# The page reads step_states and statuses from /api/meta, labels steps through stepLabel
# and stepTone, and holds no hand-copied step-state labels.
def test_the_page_holds_no_copy_of_the_vocabulary():
    from harness.ui import story

    page = (Path(__file__).resolve().parents[2] / "harness/ui/index.html").read_text()
    assert "meta.step_states" in page and "meta.statuses" in page
    assert "stepLabel(" in page and "stepTone(" in page
    # Words only a step state uses ("Running" is also a run's phase, elsewhere).
    for state in ("not_started", "not_applicable", "done"):
        assert f"'{story.STATE_TABLE[state]['label']}'" not in page, state


# Starts the UI server on an ephemeral port over a runs root holding one finished run,
# run-j, serving from a daemon thread.
# Returns: (server, base URL). The caller shuts it down.
def _served(tmp_path):
    import threading

    from harness.config import load_config
    from harness.ui import server

    root = Path(__file__).resolve().parents[2]
    runs = tmp_path / "runs"
    _round(runs / "run-j", F.outcome("ready_for_pr"), F.run_end())
    config = load_config(root / "config/pipeline.yaml").model_copy(
        update={"runs_root": runs})
    srv = server.serve(config=config, config_path=root / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://{srv.server_address[0]}:{srv.server_address[1]}"


# A GET request for `path` carrying the session header of
# tests.support.signin.owner_session.
def _signed(base, path):
    import urllib.request

    from tests.support import signin

    return urllib.request.Request(base + path, headers=signin.headers(signin.owner_session(base)))


# /api/run/<id>/live serves the lanes, and every lane status it reports is one of the known
# vocabulary (reader.LaneStatus).
def test_the_live_endpoint_serves_the_lanes(tmp_path):
    import urllib.request

    srv, base = _served(tmp_path)
    try:
        with urllib.request.urlopen(_signed(base, "/api/run/run-j/live"), timeout=10) as r:
            lv = json.loads(r.read())
        assert lv["run_id"] == "run-j"
        assert _stage(lv, "round")["builders"]
        assert lv["withheld"]["reviewer"]
        # Each lane's status is one the page knows how to label (reader.LaneStatus).
        known = {s.value for s in reader.LaneStatus}
        for b in _stage(lv, "round")["builders"]:
            assert b["status"] in known, b["status"]
    finally:
        srv.shutdown(); srv.server_close()


# A run id cannot name a directory outside the configured roots: raw requests (a browser
# would normalise `..` away) for live and graph with a relative path outside get 404. The
# loopback binding is not the boundary; the roots are.
def test_a_run_id_cannot_name_a_directory_outside_the_configured_roots(tmp_path):
    import http.client
    import os

    outside = tmp_path / "elsewhere"
    _round(outside, F.outcome("ready_for_pr"), F.run_end())
    srv, _ = _served(tmp_path)
    try:
        rel = os.path.relpath(outside, tmp_path / "runs")
        assert rel.startswith(".."), "the fixture is not actually outside the root"
        host, port = srv.server_address[0], srv.server_address[1]
        from tests.support import signin

        sid = signin.owner_session(f"http://{host}:{port}")
        for tail in ("live", "graph"):
            conn = http.client.HTTPConnection(host, port, timeout=10)
            conn.putrequest("GET", f"/api/run/{rel}/{tail}", skip_host=False,
                            skip_accept_encoding=True)
            conn.putheader(signin.HEADER, sid)
            conn.endheaders()
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            assert resp.status == 404, (
                f"/{tail} served a directory outside the roots: {body[:200]!r}")
    finally:
        srv.shutdown(); srv.server_close()


# ---------------------------------------------- what the role actually produced

# A planner lane carries the role's parsed answer (its tickets) and its prompt, read from
# the span.
def test_a_lane_carries_what_the_role_answered(tmp_path):
    run = tmp_path / "run-out"
    pl = {"stage": "plan", "role": "planner", "builder_id": None, "round": None}
    F.write(run, F.run_start(), _working_copy(),
            F.role_started(**pl), F.role_ended(**pl),
            F.outcome("ready_for_pr"), F.run_end())
    ticket = {"id": "T-1", "problem": "the loop drops the final page",
              "expected_files": ["src/p.py"], "definition_of_done": "it does not"}
    _spans(run, _span(span_id="1" * 16, conversation_id="c1", role="planner", stage="plan",
                      model="anthropic/claude-fable-5-1", provider="anthropic", cost_usd=4.08,
                      prompt="Scope this objective into tickets.",
                      response=json.dumps({"tickets": [ticket]})))
    lane = next(s["lanes"][0] for s in reader.live_view(run)["stages"]
                if s.get("id") == "planner")
    assert lane["output"]["kind"] == "tickets"
    assert lane["output"]["tickets"][0]["problem"] == ticket["problem"]
    assert "Scope this objective" in lane["prompt"]


# role_output shapes each role's answer by kind (approaches, decision, verdict, fields,
# text) instead of showing raw JSON, and gives None for no answer.
def test_each_role_answer_is_shaped_as_the_thing_it_is():
    out = reader.role_output("rnd_compare", json.dumps({"approaches": [
        {"id": "A1", "summary": "s", "tradeoffs": "t", "risks": "r"}]}))
    assert out["kind"] == "approaches" and out["approaches"][0]["id"] == "A1"
    out = reader.role_output("synthesizer", json.dumps(
        {"action": "select", "selected_branches": ["b"], "rationale": "because"}))
    assert out["kind"] == "decision" and out["rationale"] == "because"
    out = reader.role_output("security_reviewer", json.dumps(
        {"verdict": "block", "reasoning": "it leaks", "checked": ["a.py"]}))
    assert out["kind"] == "verdict" and out["verdict"] == "block"
    # Anything else reads as its fields rather than a wall of JSON.
    out = reader.role_output("builder", json.dumps({"summary": "did it", "n": 2}))
    assert out["kind"] == "fields" and ("summary", "did it") in out["fields"]
    # Not JSON at all, and nothing at all.
    assert reader.role_output("planner", "plain text")["kind"] == "text"
    assert reader.role_output("planner", None) is None


# A think step's summary carries the whole thought, not a clipped preview.
def test_a_reasoning_step_is_not_clipped_to_a_label(tmp_path):
    thought = "Because " + ("the parser reads only the added side. " * 20)
    summary = reader._tool_summary({"tool_name": "think",
                                    "tool_input": json.dumps({"thought": thought})})
    assert len(summary) > 600, "the thought is still being clipped to a preview"
    assert summary.startswith("think: Because")


# The role's own answer is shown, but a tool's output never is: that is where a snapshot,
# a secret or an injected instruction would ride in.
def test_tool_output_is_still_never_carried(tmp_path):
    run = tmp_path / "run-secret"
    F.write(run, F.run_start(), _working_copy(), F.role_started(), F.role_ended(),
            F.outcome("ready_for_pr"), F.run_end())
    _spans(run, _span(span_id="2" * 16, conversation_id="c2", role="builder", stage="build",
                      builder_id="builder-x", round=1, tool_name="file_editor",
                      tool_input={"command": "view", "path": COPY + "/s.py"},
                      tool_output="SECRET=sk-live-never-show"))
    assert "sk-live-never-show" not in json.dumps(reader.live_view(run))


# The activity feed carries both events and tool calls, in time order, so a watcher can
# tell something is happening.
def test_the_activity_feed_is_the_run_saying_it_is_alive(tmp_path):
    run = _round(tmp_path / "run-feed", F.role_started(), F.role_ended(),
                 F.outcome("ready_for_pr"), F.run_end())
    _spans(run, _span(span_id="3" * 16, conversation_id="c3", role="builder", stage="build",
                      builder_id="builder-x", round=1, tool_name="terminal",
                      tool_input={"command": "pytest -q"}))
    feed = reader.live_view(run)["activity"]
    kinds = {r["kind"] for r in feed}
    assert kinds == {"event", "tool"}, "the feed carries both, or it answers half the question"
    assert [r["ts"] for r in feed] == sorted(r["ts"] for r in feed), "not in order"
    assert any(r["what"] == "terminal" for r in feed)
    assert any(r["what"] == "started" for r in feed)


# Every terminal outcome status, and running, unknown and unreadable, has a readable label
# that is not a log key.
def test_every_outcome_status_has_a_name_a_person_would_read():
    table = reader.status_table()
    for status in reader.TERMINAL_STATUSES | {"running", "unknown", "unreadable"}:
        assert status in table, f"{status} has no entry"
        assert table[status]["label"], f"{status} has no label"
        assert "_" not in table[status]["label"], (
            f"{status} label is still a key: {table[status]['label']!r}")


# ------------------------------------------- what a live run is allowed to say

# A running role reports how long it has been quiet since its last span.
def test_a_working_role_says_how_long_it_has_been_quiet(tmp_path):
    import datetime as dt

    run = tmp_path / "run-quiet"
    pl = {"stage": "plan", "role": "planner", "builder_id": None, "round": None}
    F.write(run, F.run_start(), _working_copy(), F.role_started(**pl))
    old = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=4)).isoformat()
    _spans(run, _span(span_id="1" * 16, conversation_id="c1", role="planner",
                      stage="plan", tool_name="terminal",
                      tool_input={"command": "ls"}, ts=old))
    (run / "proxy.jsonl").write_text(json.dumps(
        F.proxy_row(grant_id="g1", role="planner", run_id=run.name)) + "\n")
    lane = next(s["lanes"][0] for s in reader.live_view(run)["stages"]
                if s.get("id") == "planner")
    assert lane["status"] == "running"
    assert 230 < lane["quiet_s"] < 260, lane["quiet_s"]


# A finished role reports no quiet time.
def test_a_finished_role_is_not_described_as_thinking(tmp_path):
    run = tmp_path / "run-quiet2"
    pl = {"stage": "plan", "role": "planner", "builder_id": None, "round": None}
    F.write(run, F.run_start(), _working_copy(), F.role_started(**pl),
            F.role_ended(**pl), F.outcome("ready_for_pr"), F.run_end())
    lane = next(s["lanes"][0] for s in reader.live_view(run)["stages"]
                if s.get("id") == "planner")
    assert lane["quiet_s"] == 0.0


# What an agent said between tool calls is carried on its lane as a message, and is not
# counted as a tool call.
def test_what_the_agent_said_between_tool_calls_is_carried(tmp_path):
    run = _round(tmp_path / "run-said", F.role_started(), F.role_ended(),
                 F.outcome("ready_for_pr"), F.run_end())
    _spans(run, _span(span_id="2" * 16, conversation_id="c2", role="builder",
                      stage="build", builder_id="builder-x", round=1,
                      tool_name="message",
                      tool_input="I will start by reading the manifest parser."),
           _span(span_id="3" * 16, conversation_id="c3", role="builder",
                 stage="build", builder_id="builder-x", round=1,
                 tool_name="terminal", tool_input={"command": "pytest -q"}))
    lane = next(b for b in _stage(reader.live_view(run), "round")["builders"]
                if b["builder_id"] == "builder-x")
    said = [t for t in lane["tools"] if t["tool"] == "message"]
    assert said and "manifest parser" in said[0]["summary"]
    # Prose is not a tool call, and counting it as one miscounts the work.
    assert lane["calls"] == 1, lane["calls"]


# tool_trace._message_text returns the agent's own words from a message event, and nothing
# for the harness's prompt or an empty message.
def test_the_recorder_captures_the_agents_words_and_not_the_harnesss(tmp_path):
    from harness.agents.tool_trace import _message_text

    # Stand-in content item with text.
    class _C:
        # Stores `text`.
        def __init__(self, text): self.text = text

    # Stand-in LLM message with content.
    class _M:
        # Stores `content`.
        def __init__(self, content): self.content = content

    # Stand-in message event with a source and an LLM message.
    class _E:
        # Stores the source and wraps `content` in an _M.
        def __init__(self, source, content):
            self.source, self.llm_message = source, _M(content)

    assert _message_text(_E("agent", [_C("reading the parser")])) == "reading the parser"
    assert _message_text(_E("user", [_C("Scope this objective")])) == ""
    assert _message_text(_E("agent", None)) == ""
