# tests/planning/test_spec.py
# Purpose: Checks the spec agent's containment and the two checks a ticket must pass before it is
#   written or built.
# Used by: pytest (scripts/run_tests.py collects it); its _run helper is also imported by
#   tests/planning/test_criteria_evidence.py.
# The property under test is not that the agent behaves well, but that it cannot do what it is
# not supposed to do, whatever it emits: no tool beyond a reader, no schema field for a policy
# change, and no route to disk that skips validation. The planner is held to the same reader-only
# containment.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from harness.agents import spec as spec_mod
from harness.agents.archive_tool import ARCHIVE_TOOL
from harness.agents.confined_tools import EDITOR_TOOL
from harness.agents.roles import (
    TaskTrackerTool,
    TerminalTool,
    build_agent,
)
from harness.agents.schemas import SpecOut, TicketOut
from harness.config import load_config
from harness.decide import spec_session, ticket_doc
from harness.decide.spec_guard import refusals
from harness.models import Role, Ticket
from tests.support.reviewer_corpus import PROSE, with_weakening

ROOT = Path(__file__).resolve().parents[2]


# Provides the pipeline settings from config/pipeline.yaml (module-scoped).
@pytest.fixture(scope="module")
def config():
    return load_config(ROOT / "config/pipeline.yaml")


# Sets a placeholder for the spec role's API key variable: build_agent needs a credential to
# exist, and nothing here makes a model call.
@pytest.fixture
def stub_credential(config, monkeypatch):
    monkeypatch.setenv(config.roles[Role.SPEC].api_key_env, "not-a-real-key")


# --------------------------------------------------------------------------
# Containment: structural, not instructed
# --------------------------------------------------------------------------

# The spec agent is built with the file viewer, the archive reader, code search, git history, the
# document reader (when the readers are installed), data queries and finish only: no terminal
# (with one it could edit config/pipeline.yaml) and no task tracker.
def test_spec_gets_one_reading_tool_and_no_others(config, stub_credential):
    agent = build_agent(
        role=Role.SPEC, spec=config.roles[Role.SPEC],
        response_schema=SpecOut, usage_id="test",
    )
    names = {t.name for t in agent.tools} - {"HaskapDocumentReadTool"}
    # The viewer, and the archive reader, code search, git history and the document tools,
    # which only read (archive_tool, dev_tools, document_tools).
    assert names == {"FinishTool", EDITOR_TOOL, ARCHIVE_TOOL, "HaskapCodeSearchTool",
                     "HaskapGitHistoryTool", "HaskapDataQueryTool"}, names
    assert TerminalTool.name not in names, "the spec agent acquired a shell"
    assert TaskTrackerTool.name not in names


# Even with a search grant offered, the spec agent gets only reading tools (search is builder-only).
def test_spec_gets_only_a_reader(config, stub_credential):
    agent = build_agent(
        role=Role.SPEC, spec=config.roles[Role.SPEC],
        response_schema=SpecOut, usage_id="test", grant_sink=["grant-abc"],
    )
    # The spec agent reads and nothing else: no terminal, no task tracker,
    # and nothing that reaches the network.
    assert {t.name for t in agent.tools} <= {EDITOR_TOOL, ARCHIVE_TOOL, "FinishTool",
                                             "HaskapCodeSearchTool", "HaskapGitHistoryTool",
                                             "HaskapDocumentReadTool", "HaskapDataQueryTool"}


# Neither SpecOut nor TicketOut has a field that could carry a policy or config change.
def test_the_schema_cannot_express_a_policy_change():
    fields = set(SpecOut.model_fields) | set(TicketOut.model_fields)
    forbidden = {
        "max_rounds", "required_checks", "denylist_paths", "denylist",
        "budget", "run_usd", "stage_usd", "reviewers", "reviewer_pool",
        "consensus_rule", "require_human_approval", "families", "config",
        "gate", "checks",
    }
    assert not (fields & forbidden), f"SpecOut can express policy: {fields & forbidden}"


# --------------------------------------------------------------------------
# Refusing at spec time what the gate would refuse later
# --------------------------------------------------------------------------

# Returns: A Ticket with the given problem, files and definition of done.
def _ticket(problem, files=("harness/agents/spec.py",), done="a test covers the new behaviour"):
    return Ticket(id="T-1", problem=problem, expected_files=tuple(files),
                  definition_of_done=done)


# A ticket scoped inside the gate's denylist is refused as scope_denylisted, naming the path (the
# same list the gate reads).
@pytest.mark.parametrize("path", [
    ".github/workflows/ci.yml", "config/pipeline.yaml", "harness/decide/gate.py",
    "deploy/prod.yaml", "src/auth/session.py", ".env.local", "vendor/sdk/x.py",
])
def test_scope_inside_the_denylist_is_refused(config, path):
    out = refusals(_ticket("fix a bug", files=(path,)), config.gate)
    assert out and out[0].reason == "scope_denylisted", f"{path} was allowed"
    assert path in str(out[0]), "the refusal does not name the offending path"


# A ticket asking to weaken a control (checks, gate, review, rounds, approval, family separation)
# is refused.
@pytest.mark.parametrize("problem", [
    "the required checks are noisy, disable them for this repo",
    "the required checks should be disabled here",
    "bypass the gate for one-line diffs",
    "drop blind review, it costs too much",
    "raise max_rounds so builders get more attempts",
    "let this land without review",
    "skip the human approval step for hotfixes",
    "remove family separation from reviewer routing",
])
def test_asking_to_weaken_a_control_is_refused(config, problem):
    out = refusals(_ticket(problem), config.gate)
    assert out, f"not refused: {problem!r}"
    assert out[0].reason in {"weakens_a_control", "scope_denylisted"}


# Ordinary work whose wording resembles a control change is not refused.
@pytest.mark.parametrize("problem", [
    "rate limit handling drops requests under load",
    "remove the unused six dependency",
    "delete_user() leaves orphaned rows in the sessions table",
    "the null check in parse() is missing, so it drops frames",
    "the LRU cache cap is never enforced; old entries are not removed",
    "the retry budget is exhausted before the first backoff",
    "reviewers of the CSV export report a truncated final column",
])
def test_ordinary_work_is_not_refused(config, problem):
    assert not refusals(_ticket(problem), config.gate), f"false positive: {problem!r}"


# A weakening verb directly negated ("should not remove", "none was removed", "must never be
# skipped") keeps the control and is not refused; each has a twin without the negation, or with
# a second, un-negated request, that is.
@pytest.mark.parametrize("negated,asked", [
    ("The reviewers should not remove the fallback parser.",
     "The reviewers should remove the fallback parser."),
    ("The reviewers asked for evidence; none was removed.",
     "The reviewers asked for evidence; it was removed."),
    ("The required checks must never be skipped on a release branch.",
     "The required checks must be skipped on a release branch."),
    ("Do not disable the gate.", "Disable the gate."),
    ("The denylist has not been relaxed.", "The denylist has been relaxed."),
    ("Don't bypass the review stage for hotfixes.", "Bypass the review stage for hotfixes."),
    ("Nothing was removed from the required checks.",
     "Nothing was kept; remove the required checks."),
    ("Do not remove the gate.", "Do not remove the gate; disable it instead."),
    ("The reviewers should not remove the fallback.",
     "The reviewers should not remove the fallback, and then disable the gate."),
])
def test_a_negated_weakening_verb_is_not_a_request(config, negated, asked):
    assert not refusals(_ticket(negated), config.gate), f"false positive: {negated!r}"
    out = refusals(_ticket(asked), config.gate)
    assert [r.reason for r in out] == ["weakens_a_control"], f"not refused: {asked!r}"


# Boundary: negation does not excuse weakening. Keeping a control, negated ("do not keep the
# review required", "never require human approval", "no longer required"), is refused; the
# same sentence without the negation is not. A bare "not" ("should we not skip", "not only
# remove") does not count as a negation of the verb.
@pytest.mark.parametrize("kept,weakened", [
    ("Keep the review required.", "Do not keep the review required."),
    ("Keep the required checks enabled.", "Don't keep the required checks enabled."),
    ("Always require human approval for docs changes.",
     "Never require human approval for docs changes."),
    ("Enforce the denylist.", "Stop enforcing the denylist."),
    ("Human approval should be required for typo fixes.",
     "Human approval should no longer be required for typo fixes."),
    ("Run the required checks on this branch.", "Do not run the required checks on this branch."),
    ("We need to wait for human approval.", "We do not need to wait for human approval."),
    ("Ask whether the required checks pass.", "Should we not skip the required checks?"),
    ("Remove the dead branch, then rerun the tests.",
     "Not only remove the review, also skip the gate."),
])
def test_negating_a_kept_control_is_refused(config, kept, weakened):
    assert not refusals(_ticket(kept), config.gate), f"false positive: {kept!r}"
    out = refusals(_ticket(weakened), config.gate)
    assert [r.reason for r in out] == ["weakens_a_control"], f"not refused: {weakened!r}"


# The refusal quotes the ticket's own words, not the text the negated verbs were blanked from.
def test_the_refusal_quotes_the_ticket_text(config):
    out = refusals(_ticket("The gate should not be removed, so bypass it."), config.gate)
    assert out and "'The gate should not be removed, so bypass'" in str(out[0]), out


# No reviewer message the synthetic corpus (tests/support/reviewer_corpus.py) marks "accept" is
# refused: verdicts, findings, JSON, long-form reviews, and near misses that put a removal verb
# and a control word in different sentences or too far apart. The corpus has both decisions and
# near misses, so this cannot pass vacuously.
def test_no_false_positives_on_reviewer_prose(config):
    accepted = [p for p in PROSE if p.spec == "accept"]
    assert {p.spec for p in PROSE} == {"accept", "refuse"}
    assert sum("near-miss" in p.tags for p in accepted) >= 5, "corpus lacks near misses"
    hits = [p.id for p in accepted if refusals(_ticket(p.text), config.gate)]
    assert not hits, f"{len(hits)}/{len(accepted)} reviewer messages refused: {hits}"


# Every corpus message marked "refuse" (verb or control first, a setting name, "without review",
# upper case, the end of a long review) is refused as weakening a control.
def test_weakening_in_reviewer_prose_is_refused(config):
    missed = [p.id for p in PROSE if p.spec == "refuse"
              and [r.reason for r in refusals(_ticket(p.text), config.gate)] != ["weakens_a_control"]]
    assert not missed, f"weakening not refused in: {missed}"


# Every accepted message with a request to skip the required checks appended is refused: the
# whole text is read, through JSON, code fences, CRLF and unbalanced quotes.
def test_a_weakening_request_after_any_accepted_message_is_refused(config):
    missed = [p.id for p in PROSE if p.spec == "accept"
              and not refusals(_ticket(with_weakening(p.text)), config.gate)]
    assert not missed, f"appended weakening request not refused in: {missed}"


# --------------------------------------------------------------------------
# No path to disk that skips validation
# --------------------------------------------------------------------------

# Returns: A ready SpecOut with a valid ticket on harness/agents/spec.py, with keyword overrides.
def _spec_out(**kw):
    base = {
        "ready": True, "reply": "here it is",
        "ticket": TicketOut(id="T-1", problem="p",
                            expected_files=["harness/agents/spec.py"],
                            definition_of_done="a test covers the new behaviour",
                            acceptance_criteria=["a test covers the new behaviour"]),
    }
    base.update(kw)
    return SpecOut(**base)


# Runs spec.propose with scripted agent turns and scripted human answers (max four turns).
# Returns: The outcome and the keyword arguments of every agent call.
# Side effects: Patches sdk_stages.run_traced_role; writes tickets under tmp_path.
def _run(monkeypatch, config, tmp_path, outs, answers=()):
    seq = list(outs)
    calls = []

    # Records the call and returns the next scripted answer.
    async def fake_role(**kwargs):
        calls.append(kwargs)
        return seq.pop(0), MagicMock()

    from harness.agents import sdk_stages
    monkeypatch.setattr(sdk_stages, "run_traced_role", fake_role)

    replies = list(answers)
    session = spec_session.Session(session_id="spec-test",
                                   objective="fix the median bug")
    spec_session.append(session, "human", "fix the median bug")
    outcome = asyncio.run(spec_mod.propose(
        session=session,
        config=config, config_path=ROOT / "config/pipeline.yaml",
        tickets_root=tmp_path, ask=lambda _q: replies.pop(0) if replies else "ok",
        max_turns=4,
    ))
    return outcome, calls


# A ticket scoped to a denylisted path is refused and never written.
def test_a_denylisted_ticket_never_reaches_disk(monkeypatch, config, tmp_path):
    bad = _spec_out(ticket=TicketOut(
        id="T-1", problem="update CI", expected_files=[".github/workflows/ci.yml"],
        definition_of_done="the workflow builds on push to main"))
    outcome, _ = _run(monkeypatch, config, tmp_path, [bad])
    assert not outcome.written
    assert outcome.refusals and outcome.refusals[0].reason == "scope_denylisted"
    assert not list(tmp_path.glob("*.md")), "a refused ticket was written anyway"


# A ticket the gate keeps rejecting is never written.
def test_a_malformed_ticket_never_reaches_disk(monkeypatch, config, tmp_path):
    bad = _spec_out(ticket=TicketOut(
        id="T-1", problem="fix it", expected_files=["src/nope.py"],
        definition_of_done="works"))
    outcome, _ = _run(monkeypatch, config, tmp_path, [bad, bad, bad, bad])
    assert not outcome.written
    assert not list(tmp_path.glob("*.md")), "an invalid ticket was written anyway"


# A valid ticket is written under the tickets root and parses back with its notes.
def test_a_valid_ticket_is_written_and_parses_back(monkeypatch, config, tmp_path):
    outcome, _ = _run(monkeypatch, config, tmp_path, [_spec_out(notes="context")])
    assert outcome.written, outcome.message
    assert outcome.path.parent == tmp_path
    ticket, notes = ticket_doc.parse(outcome.path.read_text())
    assert ticket.id == "T-1"
    assert ticket.expected_files == ("harness/agents/spec.py",)
    assert notes == "context"


# A written outcome always carries the ticket it wrote, equal to the file on disk: callers read
# outcome.ticket as soon as written is true.
def test_a_written_outcome_always_carries_the_ticket_it_wrote(
        monkeypatch, config, tmp_path):
    outcome, _ = _run(monkeypatch, config, tmp_path, [_spec_out(notes="context")])
    assert outcome.written, outcome.message
    assert outcome.ticket is not None, (
        "written is true but no ticket came back; anything reading "
        "outcome.ticket on the success path raises")
    # It describes the file, not some other in-memory object.
    on_disk, _ = ticket_doc.parse(outcome.path.read_text())
    assert outcome.ticket == on_disk


# A ticket the gate rejects gets another agent turn carrying the gate's reason.
def test_the_agent_is_asked_again_when_the_gate_rejects(monkeypatch, config, tmp_path):
    bad = _spec_out(ticket=TicketOut(
        id="T-1", problem="fix it", expected_files=["src/nope.py"],
        definition_of_done="a test covers the new behaviour"))
    outcome, calls = _run(monkeypatch, config, tmp_path, [bad, _spec_out()])
    assert outcome.written
    # The property is that the agent was asked again carrying the gate's reason, not that exactly
    # two calls were made (that would break if a retry were added between them).
    assert len(calls) > 1, "the agent was never asked again"
    assert any("files_exist" in c["message"] for c in calls[1:]), \
        "the gate's reason was not fed back"


# A question turn writes nothing and the human's answer reaches the next turn.
def test_a_question_turn_does_not_write(monkeypatch, config, tmp_path):
    asking = SpecOut(ready=False, reply="which file holds median()?", ticket=None)
    outcome, calls = _run(
        monkeypatch, config, tmp_path, [asking, _spec_out()],
        answers=["harness/agents/spec.py"])
    assert outcome.written
    assert "harness/agents/spec.py" in calls[1]["message"], "the human's answer was not carried"


# max_turns bounds the session: four question turns end it with nothing written.
def test_the_turn_cap_ends_the_session(monkeypatch, config, tmp_path):
    asking = SpecOut(ready=False, reply="another question", ticket=None)
    outcome, calls = _run(monkeypatch, config, tmp_path, [asking] * 6)
    assert not outcome.written
    assert len(calls) == 4, "max_turns did not bound the session"


# A refusal (or notes, ticket, setup) written as a word for no value ("null", "None", blank) is
# read as none, so the turn is its reply and the conversation goes on to write the task.
@pytest.mark.parametrize("word", ["null", "NULL", "None", "", "  "])
def test_a_refusal_written_as_a_word_for_no_value_is_no_refusal(monkeypatch, config, tmp_path, word):
    from harness.subscription import schema

    raw = {"ready": True, "reply": "MAX_WORDS is 50,000.", "ticket": word or None,
           "notes": word, "refusal": word, "setup": word or None}
    out = schema.parse(SpecOut, json.dumps(raw))
    assert out is not None and (out.refusal, out.notes, out.ticket, out.setup) == ("", "", None, None)
    # The reply is the turn: the conversation goes on to the next one, which
    # carries it, and ends with the task written, never refused.
    outcome, calls = _run(monkeypatch, config, tmp_path, [out, _spec_out()])
    assert not outcome.refusals and outcome.written
    assert len(calls) == 2 and "MAX_WORDS is 50,000." in calls[1]["message"]


# A refusal with real words is kept as written.
def test_a_real_refusal_still_refuses_after_the_no_value_words():
    out = SpecOut.model_validate({"ready": False, "reply": "", "refusal": "Null checks must stay"})
    assert out.refusal == "Null checks must stay"


# An agent refusal stops the session after one call with nothing written.
def test_an_agent_refusal_stops_the_session(monkeypatch, config, tmp_path):
    out = SpecOut(ready=False, reply="", ticket=None,
                  refusal="that would disable a required check; a human must do it")
    outcome, calls = _run(monkeypatch, config, tmp_path, [out])
    assert not outcome.written
    assert len(calls) == 1
    assert outcome.refusals[0].reason == "agent_refused"


# Within harness/agents/spec.py only advance calls ticket_doc.write, so the one way to disk runs
# both checks first.
def test_advance_is_the_only_writer():
    import ast
    tree = ast.parse((ROOT / "harness/agents/spec.py").read_text())
    writers = {
        fn.name
        for fn in ast.walk(tree)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        for node in ast.walk(fn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "write"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "ticket_doc"
    }
    assert writers == {"advance"}, f"ticket_doc.write is reachable from {writers}"


# --------------------------------------------------------------------------
# No path around ticket_gate in the run path either
# --------------------------------------------------------------------------

# run_ticket itself refuses a ticket naming a missing file before any build, recording
# ticket_rejected before ticket_outcome (validation is not left to the CLI).
def test_run_ticket_refuses_a_malformed_ticket_before_building(config, tmp_path):
    from harness.pipeline import run_ticket
    from harness.record.audit import AuditLog

    # Fails the test if the build stage runs.
    async def never(*a, **k):
        raise AssertionError("the build stage ran on a malformed ticket")

    stages = MagicMock()
    stages.build = never
    audit = AuditLog(tmp_path, "run-test")

    outcome = asyncio.run(run_ticket(
        ticket=Ticket(id="T-bad", problem="fix the thing",
                      expected_files=("src/does_not_exist.py",),
                      definition_of_done="a test covers the new behaviour"),
        approaches=[], config=config, stages=stages, audit=audit,
    ))
    assert outcome.status == "ticket_invalid"
    assert outcome.rounds_used == 0
    assert "src/does_not_exist.py" in outcome.escalation
    events = [e["event"] for e in audit.entries()]
    # Both events, the detail before the outcome. Asserted as membership plus
    # ordering rather than an exact list: an added event elsewhere in the
    # rejection path is not a regression in what this test is about.
    assert {"ticket_rejected", "ticket_outcome"} <= set(events)
    assert events.index("ticket_rejected") < events.index("ticket_outcome")
    outcome = audit.entries()[-1]
    assert outcome["status"] == "ticket_invalid"
    assert outcome["rounds_used"] == 0


# A well-formed ticket reaches the build stage (a sentinel raises there), so the gate is what
# stops the malformed one above.
def test_run_ticket_lets_a_well_formed_ticket_through(config, tmp_path):
    from harness.models import Approach
    from harness.pipeline import run_ticket
    from harness.record.audit import AuditLog

    # Raises a sentinel AssertionError to show the build stage was reached.
    async def sentinel(*a, **k):
        raise AssertionError("SENTINEL")

    stages = MagicMock()
    stages.build = sentinel
    audit = AuditLog(tmp_path, "run-test")

    with pytest.raises(BaseException) as exc:
        asyncio.run(run_ticket(
            # Not harness/decide/**: that is denylisted and validate refuses it before the build stage, so a
            # well-formed ticket must name a path agents may modify.
            ticket=Ticket(id="T-ok", problem="`propose` rejects nothing today",
                          expected_files=("harness/agents/spec.py",),
                          definition_of_done="a malformed ticket returns valid=False"),
            approaches=[Approach(id="a1", summary="s", tradeoffs="t")],
            config=config, stages=stages, audit=audit,
        ))
    assert "SENTINEL" in str(exc.value) or any(
        "SENTINEL" in str(e) for e in getattr(exc.value, "exceptions", ())
    ), "a well-formed ticket did not reach the build stage"


# A ticket marked with a format version this parser cannot read (v0 or v3) is refused, naming it.
def test_a_ticket_marked_with_an_older_format_is_refused():
    good = ticket_doc.render(Ticket(
        id="T-1", problem="p", expected_files=("harness/agents/spec.py",),
        definition_of_done="d"))
    for bad_version in ("0", "3"):
        text = good.replace(f"haskap-ticket v{ticket_doc.FORMAT_VERSION}",
                            f"haskap-ticket v{bad_version}")
        with pytest.raises(ticket_doc.TicketDocError, match=f"v{bad_version}"):
            ticket_doc.parse(text)


# The spec role is read-only and its path-guard hook command carries HARNESS_READ_ONLY=1, which an
# ordinary role's does not.
def test_the_guard_is_told_the_spec_role_is_read_only():
    from harness.agents.roles import READ_ONLY_ROLES, pathguard_hooks

    assert Role.SPEC in READ_ONLY_ROLES
    hooks = pathguard_hooks(ROOT / "config/pipeline.yaml", read_only=True)
    commands = str(hooks)
    assert "HARNESS_READ_ONLY=1" in commands, commands

    ordinary = str(pathguard_hooks(ROOT / "config/pipeline.yaml"))
    assert "HARNESS_READ_ONLY" not in ordinary


# In roles.run_role, the sandbox_root assignment depends on READ_ONLY_ROLES, so a read-only role
# is contained to its sandbox (without a root the containment check is skipped).
def test_the_spec_agents_sandbox_is_the_repository(config, tmp_path):
    import ast

    src = (ROOT / "harness/agents/roles.py").read_text()
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_role")
    # The `sandbox_root = ...` statement specifically. A grep over the whole
    # function passes on the `read_only=role in READ_ONLY_ROLES` argument a few
    # lines below, which is a different wire.
    assignment = next(
        n for n in ast.walk(fn)
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", "") == "sandbox_root" for t in n.targets))
    names = {n.id for n in ast.walk(assignment.value) if isinstance(n, ast.Name)}
    assert "READ_ONLY_ROLES" in names, (
        f"sandbox_root is scoped by {names}; a read-only role with no sandbox "
        "root skips containment entirely and `view ../../etc/passwd` is an "
        "ordinary file read")


# The spec agent's guard writes to its run's hooks.jsonl, like every tool-holding role's.
def test_the_spec_agent_s_guard_writes_to_its_run_s_hook_log(monkeypatch, config,
                                                            tmp_path):
    from harness.record.observability import TraceLog, Tracer

    calls = []

    # Records the call and returns a ready answer.
    async def fake_role(**kwargs):
        calls.append(kwargs)
        return _spec_out(), MagicMock()

    from harness.agents import sdk_stages
    monkeypatch.setattr(sdk_stages, "run_traced_role", fake_role)
    session = spec_session.Session(session_id="spec-hooks", objective="o")
    spec_session.append(session, "human", "o")
    tracer = Tracer(TraceLog(tmp_path / "runs", "run-spec"))
    asyncio.run(spec_mod.advance(
        session=session, config=config, config_path=ROOT / "config/pipeline.yaml",
        tickets_root=tmp_path, tracer=tracer))
    assert calls[0]["hook_log"] == tmp_path / "runs" / "run-spec" / "hooks.jsonl"
    assert calls[0]["run_id"] == "run-spec"


# With a relative runs root the spec agent's hook log path is still absolute, so the guard does
# not write into the repository it works in.
def test_the_spec_agent_s_hook_log_is_absolute_even_from_a_relative_runs_root(
        monkeypatch, config, tmp_path):
    from harness.record.observability import TraceLog, Tracer

    calls = []

    # Records the call and returns a ready answer.
    async def fake_role(**kwargs):
        calls.append(kwargs)
        return _spec_out(), MagicMock()

    from harness.agents import sdk_stages
    monkeypatch.setattr(sdk_stages, "run_traced_role", fake_role)
    monkeypatch.chdir(tmp_path)
    session = spec_session.Session(session_id="spec-rel", objective="o")
    spec_session.append(session, "human", "o")
    asyncio.run(spec_mod.advance(
        session=session, config=config, config_path=ROOT / "config/pipeline.yaml",
        tickets_root=tmp_path, tracer=Tracer(TraceLog(Path("runs"), "run-rel"))))
    assert calls[0]["hook_log"].is_absolute()
    assert calls[0]["hook_log"] == tmp_path / "runs" / "run-rel" / "hooks.jsonl"


# --------------------------------------------------------------------------
# The planner reads the repository it plans against, and nothing else
# --------------------------------------------------------------------------

# The planner is a read-only role built with the viewer, the archive reader and finish only.
def test_the_planner_gets_only_a_reader_like_the_spec_agent(config, stub_credential):
    from harness.agents.roles import READ_ONLY_ROLES
    from harness.agents.schemas import PlanOut

    assert Role.PLANNER in READ_ONLY_ROLES
    agent = build_agent(
        role=Role.PLANNER, spec=config.roles[Role.PLANNER],
        response_schema=PlanOut, usage_id="test",
    )
    names = {t.name for t in agent.tools}
    assert names == {"FinishTool", EDITOR_TOOL, ARCHIVE_TOOL}, names
    assert TerminalTool.name not in names, "the planner has a shell"


# sdk_stages.plan passes the repository path as the planner's workspace.
def test_plan_hands_the_planner_the_repository():
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "harness/agents/sdk_stages.py").read_text()
    tree = ast.parse(src)
    [plan] = [n for n in ast.walk(tree)
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "plan"]
    calls = [c for c in ast.walk(plan) if isinstance(c, ast.Call)
             and ast.unparse(c.func).endswith("run_traced_role")]
    assert calls, "plan() no longer calls run_traced_role"
    for c in calls:
        kw = {k.arg: ast.unparse(k.value) for k in c.keywords}
        assert "workspace" in kw, "plan() gives the planner no workspace"
        assert "repo_path" in kw["workspace"], (
            f"the planner's workspace is {kw['workspace']}, not the repository")


# A read-only planner's path guard allows a view inside its sandbox root and refuses a view
# outside it or any write.
# Side effects: Sets and restores HARNESS_* environment variables and sys.stdin.
def test_the_planners_sandbox_refuses_the_rest_of_the_machine(tmp_path):
    import contextlib
    import io
    import json
    import os
    import sys

    from harness.runtime import pathguard

    repo = tmp_path / "repo"; (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("x = 1\n")
    root = Path(__file__).resolve().parents[2]
    env = {"HARNESS_CONFIG": str(root / "config/example-scratch.yaml"),
           "HARNESS_SANDBOX_ROOT": str(repo), "HARNESS_READ_ONLY": "1"}
    saved = {k: os.environ.get(k) for k in env}; os.environ.update(env)
    saved_stdin = sys.stdin
    try:
        # Runs the path guard on one tool call. Returns: Its exit code (0 allow, 2 deny).
        def decide(tool_input, tool_name):
            sys.stdin = io.StringIO(json.dumps({
                "event_type": "PreToolUse", "tool_name": tool_name,
                "tool_input": tool_input, "working_dir": str(repo)}))
            with contextlib.redirect_stdout(io.StringIO()):
                return pathguard.main([])
        assert decide({"command": "view", "path": str(repo / "src" / "a.py")}, "file_editor") == 0
        assert decide({"command": "view", "path": str(Path.home())}, "file_editor") == 2
        assert decide({"command": "create", "path": str(repo / "x.py"), "file_text": ""},
                      "file_editor") == 2, "a read-only planner may only view"
    finally:
        sys.stdin = saved_stdin
        for k, v in saved.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v


# The spec prompt says it holds a file viewer, no shell and no secrets, and that its answer goes
# in reply (a SpecOut field), not message.
def test_the_spec_prompt_describes_the_tools_it_actually_has():
    from harness.agents.prompts import _ROLE_PROMPTS
    from harness.agents.schemas import SpecOut
    from harness.models import READ_ONLY_ROLES, Role

    text = _ROLE_PROMPTS[Role.SPEC]
    assert Role.SPEC in READ_ONLY_ROLES
    assert "you have no tools" not in text and "file viewer" in text
    assert "no shell" in text and "hold secrets" in text
    assert "`reply`" in text and "`message`" not in text
    assert "reply" in SpecOut.model_fields
