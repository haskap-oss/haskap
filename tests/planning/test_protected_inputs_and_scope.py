# tests/planning/test_protected_inputs_and_scope.py
# Purpose: Checks the task check's rules beyond a ticket's shape (protected inputs and unstated
#   scope reduction) and that the ticket file and reopened sessions record them.
# Used by: pytest (scripts/run_tests.py collects it).
# Protected inputs are stated one way: a file the person said not to change is under
# `protected_files`, never also under the files the task changes or creates, and a promise that a
# file stays unchanged is never made for one the task changes. A proposal that puts part of the
# requested work off says so under `limitations`, and is sent back otherwise. The ticket file
# carries both, and the earlier version a revision replaces. The fixture repository holds two
# placeholder source ZIPs.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.agents.schemas import SetupOut, SpecOut, TicketOut
from harness.config import load_config
from harness.decide import scope_fidelity, spec_session, ticket_doc, ticket_gate
from harness.models import Ticket

ROOT = Path(__file__).resolve().parents[2]
ZIPS = ("sample_276_step.zip", "sample_harder_40_step.zip")
CREATES = ("defectgen/__init__.py", "defectgen/generator.py", "tests/test_generator.py")


# Provides a git repository holding the two placeholder source archives in ZIPS (empty ZIP files).
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "caddefect"
    r.mkdir()
    for z in ZIPS:
        (r / z).write_bytes(b"PK\x05\x06" + b"\0" * 18)
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    return r


# Builds a T-1 ticket for a STEP defect generator that creates CREATES, with fields overridden.
def _ticket(**kw) -> Ticket:
    base = {"id": "T-1", "problem": "Build a local tool that writes realistic defective copies of "
            "the STEP models in the two archives.",
            "definition_of_done": "1. Each generated file carries the defect it names. "
            "2. The suite passes.", "new_files": CREATES}
    return Ticket(**{**base, **kw})


# Runs `ticket_gate.validate` on the ticket against the repository (at most 40 files).
# Returns: {check: detail} for each problem found.
def _problems(ticket: Ticket, repo: Path, promises: str = "") -> dict[str, str]:
    v = ticket_gate.validate(ticket=ticket, repo=repo, max_files=40, promises=promises)
    return {p.check: p.detail for p in v.problems}


# Both source archives listed as changed files, with a verification promising they stay
# byte-for-byte unchanged, is refused as `unchanged_but_changed`; the reason names
# `protected_files`.
def test_the_screenshot_s_proposal_is_refused_with_a_reason_the_planner_can_fix(repo):
    bad = _ticket(expected_files=ZIPS)
    found = _problems(bad, repo, promises="a test that the source zips are byte-for-byte "
                                          "unchanged after a run")
    assert "unchanged_but_changed" in found
    assert "sample_276_step.zip" in found["unchanged_but_changed"]
    assert "protected_files" in found["unchanged_but_changed"], "the reason names the fix"


# A protected file also listed as changed, or a new file under a protected path, is refused.
def test_a_protected_input_also_listed_as_changed_or_created_is_refused(repo):
    found = _problems(_ticket(expected_files=ZIPS[:1], protected_files=ZIPS), repo)
    assert "protected_conflict" in found and ZIPS[0] in found["protected_conflict"]
    inside = _problems(_ticket(new_files=(*CREATES, "inputs/new.step"),
                               protected_files=("inputs",)), repo)
    assert "protected_conflict" in inside or "protected_exists" in inside


# A definition of done promising a named file is never modified, without protecting it, is refused
# as `unchanged_not_protected`.
def test_a_promise_that_a_named_file_stays_unchanged_needs_it_protected(repo):
    found = _problems(_ticket(definition_of_done="1. sample_276_step.zip is never modified. "
                                                 "2. The generator writes new files."), repo)
    assert "unchanged_not_protected" in found and ZIPS[0] in found["unchanged_not_protected"]


# The archives protected (not changed), with the same unchanged promise, pass the check.
def test_the_corrected_proposal_passes(repo):
    good = _ticket(protected_files=ZIPS,
                   definition_of_done="1. Each generated file carries the defect it names. "
                                      "2. sample_276_step.zip and sample_harder_40_step.zip stay "
                                      "byte-for-byte unchanged. 3. The suite passes.")
    v = ticket_gate.validate(ticket=good, repo=repo, max_files=40,
                             promises="a test that the source zips are byte-for-byte unchanged")
    assert v.valid, v.report()


# A protected path that does not exist, or that leaves the repository, is refused.
def test_a_protected_input_must_exist_and_stay_inside_the_repository(repo):
    found = _problems(_ticket(protected_files=("missing.zip", "../outside.zip")), repo)
    assert "protected_exists" in found and "protected_path" in found


# Outputs written as new files and protected inputs promised never modified, in one sentence,
# raise no problem: the promise about outputs is not read as one about the inputs.
def test_outputs_promised_new_and_inputs_promised_unchanged_are_told_apart(repo):
    good = _ticket(protected_files=ZIPS,
                   definition_of_done="1. Outputs are written as new files under out/; the "
                                      "inputs are never modified. 2. The suite passes.")
    assert _problems(good, repo) == {}


# `spec.validate` reads the unchanged promise in the setup's recommended verification
# (`spec._promises`): refused while the archives are changed files, accepted once protected.
def test_spec_validate_reads_the_promise_in_the_recommended_verification(repo):
    cfg = load_config(ROOT / "config" / "pipeline.yaml").model_copy(update={"repo_path": repo})
    out = SpecOut(ready=True, reply="Ticket ready.",
                  ticket=TicketOut(id="T-1", problem=_ticket().problem,
                                   expected_files=list(ZIPS), new_files=list(CREATES),
                                   definition_of_done=_ticket().definition_of_done,
                                   acceptance_criteria=[("Each generated file carries the defect "
                                                         "it names"), "The suite passes"]),
                  setup=SetupOut(stack=["prepare", "implement", "independent-review"], verification=[
                      "a test that the source zips are byte-for-byte unchanged after a run"]))
    ticket = spec_mod._to_ticket(out)
    refused = spec_mod.validate(ticket, cfg, promises=spec_mod._promises(out))
    assert any(p.startswith("unchanged_but_changed") for p in refused.ticket_problems)
    fixed = out.model_copy(update={"ticket": out.ticket.model_copy(update={
        "expected_files": [], "protected_files": list(ZIPS)})})
    assert spec_mod.validate(spec_mod._to_ticket(fixed), cfg,
                             promises=spec_mod._promises(fixed)).ticket_problems == ()


# ------------------------------------------------------------------ scope

# Builds a spec session whose person turns are `human` (objective: the first), each answered "ok".
def _session(*human: str) -> spec_session.Session:
    s = spec_session.Session(session_id="spec-scope", objective=human[0])
    for h in human:
        spec_session.append(s, "human", h)
        spec_session.append(s, "spec", "ok")
    return s


ONE_SHOT = ("I want this one-shotted. (DO not change source files). The first ticket should "
            "cover full implementation.")


# A ticket whose notes defer defect types after a one-shot request, with no limitations, gets one
# `scope_reduced` problem mentioning the one-shot request and `limitations`.
def test_a_proposal_that_shrinks_a_one_shot_request_without_saying_so_is_sent_back():
    s = _session("Generate realistic CAD defects.", ONE_SHOT)
    t = _ticket(notes="Start with 4-6 defect types; add more types in later tickets.")
    [problem] = scope_fidelity.problems(s, t, "Here is the plan.")
    assert problem.startswith("scope_reduced:") and "one-shot" in problem.lower()
    assert "limitations" in problem


# The same deferral passes when the ticket states it under `limitations`.
def test_the_same_reduction_stated_under_limitations_passes():
    s = _session("Generate realistic CAD defects.", ONE_SHOT)
    t = _ticket(notes="Start with 4-6 defect types; add more types in later tickets.",
                limitations=(("Only the six defect types the inputs support are covered; "
                              "others need geometry the archives lack."),))
    assert scope_fidelity.problems(s, t, "") == []


# A ticket and reply that defer nothing pass; a deferral in the reply alone is a problem too.
def test_a_proposal_covering_the_whole_request_needs_no_limitations():
    s = _session("Generate realistic CAD defects.", ONE_SHOT)
    assert scope_fidelity.problems(s, _ticket(), "One ticket that covers the whole tool.") == []
    # A deferral in the reply is held to the same rule as one in the ticket.
    assert scope_fidelity.problems(s, _ticket(), "We can add the rest later in a follow-up "
                                                 "ticket.")


# In `spec.advance` a deferral without limitations is not accepted: the planner gets the
# `scope_reduced` reason back in a system turn and no ticket is written (planner call stubbed).
def test_scope_problems_reach_the_planner_as_task_check_feedback(monkeypatch, tmp_path, repo):
    import asyncio

    cfg = load_config(ROOT / "config" / "pipeline.yaml").model_copy(update={"repo_path": repo})
    s = _session("Generate realistic CAD defects.", ONE_SHOT)
    s.turns.pop()           # the person spoke last
    shrunk = SpecOut(ready=True, reply="I'll start with 4-6 defect types; add more later.",
                     ticket=TicketOut(id="T-1", problem=_ticket().problem,
                                      new_files=list(CREATES), protected_files=list(ZIPS),
                                      definition_of_done=_ticket().definition_of_done),
                     notes="Start with a subset of defect types for now.")

    # Stands in for the planner call, returning the scope-reducing proposal.
    async def fake_ask(*a, **k):
        return shrunk, None

    monkeypatch.setattr(spec_mod, "_ask", fake_ask)
    monkeypatch.setattr(spec_mod, "planner_chain", lambda session: [])
    after = asyncio.run(spec_mod.advance(session=s, config=cfg, config_path=ROOT / "config/pipeline.yaml",
                                         tickets_root=tmp_path / "tickets"))
    assert after.status == "awaiting_human" and after.needs_agent and not after.ticket_path
    assert after.turns[-1].who == "system" and "scope_reduced" in after.turns[-1].text


# ------------------------------------------------------------------ the ticket file

# A written ticket parses back with its protected files and limitations, and `revision_of` reads
# the earlier version it names; a plain ticket has neither.
def test_the_ticket_file_carries_protected_inputs_limitations_and_the_version_it_revises(tmp_path):
    t = _ticket(protected_files=ZIPS, limitations=("No 3D preview.",))
    path = ticket_doc.write(t, tmp_path, source="spec", revises=str(tmp_path / "0001-T-1.md"),
                            revises_sha256="ab" * 32)
    text = path.read_text()
    parsed, _ = ticket_doc.parse(text)
    assert parsed.protected_files == ZIPS and parsed.limitations == ("No 3D preview.",)
    assert ticket_doc.revision_of(text) == {"name": "0001-T-1.md", "sha256": "ab" * 32}
    plain = ticket_doc.write(_ticket(), tmp_path)
    assert ticket_doc.revision_of(plain.read_text()) == {}
    assert ticket_doc.parse(plain.read_text())[0].protected_files == ()


# `reopen_for_change` makes the ticket version 1, reopens the session with its messages and
# settings, shows the accepted text in a CHANGE REQUESTED system turn, and keeps the link.
def test_reopening_a_ready_task_keeps_the_conversation_and_links_the_earlier_version(tmp_path):
    s = spec_session.Session(session_id="spec-abc", objective="x", repo_path="/r",
                             test_command="pytest -q", planner={"route": "claude-code"},
                             recommendation={"stack": ["prepare", "implement", "independent-review"]})
    spec_session.append(s, "human", "x", request_id="r1", attachments=("att-0000000000000001",))
    spec_session.append(s, "spec", "Ticket ready.")
    path = ticket_doc.write(_ticket(), tmp_path)
    s.status, s.ticket_path = "ready", str(path)
    rec = spec_session.reopen_for_change(s, sha256="cd" * 32, ticket_text=path.read_text(),
                                         request_id="r2")
    assert rec["version"] == 1 and rec["path"] == str(path)
    assert s.status == "awaiting_human" and s.ticket_path == "" and not s.awaiting_human
    assert s.turns[-1].who == "system" and s.turns[-1].text.startswith("CHANGE REQUESTED.")
    assert "## Problem" in s.turns[-1].text and "<!--" not in s.turns[-1].text
    # Kept: messages, attachments, repository, test command, planner, recommendation.
    assert s.turns[0].attachments == ("att-0000000000000001",)
    assert (s.repo_path, s.test_command, s.planner["route"]) == ("/r", "pytest -q", "claude-code")
    spec_session.save(s, tmp_path)
    back = spec_session.load(tmp_path, "spec-abc")
    assert back.ticket_versions[0]["sha256"] == "cd" * 32
    # The earlier version still names this conversation.
    assert spec_session.find_for_ticket(tmp_path, path).stem == "spec-abc"
    with pytest.raises(spec_session.SessionError):
        spec_session.reopen_for_change(back, sha256="", ticket_text="")


# A sandboxed turn's staged session that names another conversation's ticket as an earlier
# version is not promoted (earlier versions link a ticket to its conversation, so they are the
# supervisor's); a staged change that names only its own earlier version is promoted.
def test_a_sandboxed_turn_cannot_claim_another_conversation_s_task_as_an_earlier_version(tmp_path):
    from harness.runtime import record_scope

    root = tmp_path / "tickets"
    mine = ticket_doc.write(_ticket(), root)
    theirs = ticket_doc.write(_ticket(id="T-9"), root)
    for sid, path in (("spec-mine", mine), ("spec-theirs", theirs)):
        s = spec_session.Session(session_id=sid, objective="x", status="ready", ticket_path=str(path))
        spec_session.append(s, "human", "x")
        spec_session.save(s, root)
    s = spec_session.load(root, "spec-mine")
    spec_session.reopen_for_change(s, sha256="", ticket_text=mine.read_text())
    spec_session.save(s, root)
    scope = record_scope.build("spec-turn", tickets_root=root, runs_root=tmp_path / "runs",
                               session_id="spec-mine", writable=True)
    view = record_scope.View(scope)
    staged = view.stage / "sessions" / "spec-mine.jsonl"
    staged.parent.mkdir(parents=True, exist_ok=True)
    forged = spec_session.load(root, "spec-mine")
    forged.ticket_versions.append({"path": str(theirs), "sha256": "", "version": 2})
    staged.write_text(spec_session.path_for(root, "spec-mine").read_text().replace(
        '"ticket_versions": [', '"ticket_versions": [' + json.dumps(forged.ticket_versions[-1]) + ", ", 1))
    assert view.promote() == []
    assert spec_session.find_for_ticket(root, theirs).stem == "spec-theirs"
    # Its own earlier version is promoted as usual.
    staged.write_text(spec_session.path_for(root, "spec-mine").read_text().replace(
        '"objective": "x"', '"objective": "x2"', 1))
    assert view.promote() == ["spec-mine"]
    view.close()
