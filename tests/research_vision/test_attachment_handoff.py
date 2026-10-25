# tests/research_vision/test_attachment_handoff.py
# Purpose: Follows one attached PDF from upload to the builder and the reviewer through
#   the production request-building code, and checks that a task dropping a referenced
#   page is not accepted.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The path covers the spec agent's transcript, the accepted task file, the
# builder's message, the reviewer's message and the task a resume reads. The
# PDF has a concrete requirement on page 2 and a page 3 with no text: the
# requirement must reach every agent that builds or judges the change with its
# citation, and page 3 must stay marked as having no text extracted at every
# step. The model calls are scripted; nothing is paid for.

from __future__ import annotations

import argparse
import asyncio
import io
from pathlib import Path

import pytest

from harness.agents import sdk_stages, spec
from harness.agents.schemas import BuilderOut, SpecOut, TicketOut
from harness.config import ModelSpec
from harness.decide import attachments as att
from harness.decide import spec_session, ticket_doc
from harness.models import Role
from harness.review.blind import to_review_packet
from tests.execution.test_repair_rounds import (
    GAME,
    TEST,
    _approaches,
    _git,
    _stages_for,
)
from tests.research_vision.test_attachments import text_pdf

REQUIREMENT = "REQUIREMENT: the snake moves one cell faster after every 5 points."


# Returns: A PDF with two text pages (the second holding REQUIREMENT) and a third page
#   that is only a blank picture.
def _pdf() -> bytes:
    from PIL import Image
    from pypdf import PdfReader, PdfWriter

    img = io.BytesIO()
    Image.new("RGB", (800, 400), "white").save(img, format="PDF")
    w = PdfWriter()
    for page in PdfReader(io.BytesIO(text_pdf(["The board is 20 by 20 cells.", REQUIREMENT]))).pages:
        w.add_page(page)
    w.add_page(PdfReader(io.BytesIO(img.getvalue())).pages[0])
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


# Function-scoped fixture: a git repository with a README and a passing test in one
# commit.
# Returns: Its path.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "tests").mkdir(parents=True)
    (r / "README.md").write_text("# proj\n")
    (r / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


# Stand-in for the conversation record a scripted role returns; it has no agent.
class _Conversation:
    agent = None


# The cited page-2 requirement and the page-3 no-text note reach the spec agent, the
# accepted task's notes, the builder's message and the reviewer's message, and a resume
# refuses the task file once it changed.
def test_a_cited_requirement_reaches_the_task_the_builder_and_the_reviewer(
        config, repo, tmp_path, monkeypatch):
    from harness import cli

    tickets = tmp_path / "tickets"
    rec = att.create(tickets, "rules.pdf", _pdf(), att.Limits(worker_seconds=120))
    rec = att.extract(tickets, rec["id"], att.Limits(worker_seconds=120))
    assert rec["state"] == "partial" and rec["unreadable"] == [3], rec

    # 1. The spec agent: its request is built by the production transcript.
    s = spec_session.Session(session_id="spec-00000000000c", objective="snake game",
                             repo_path=str(repo))
    spec_session.append(s, "human", "Add a snake game following the attached rules.",
                        attachments=(rec["id"],))
    seen: dict = {}

    # Scripted spec agent: records its message and returns a ready task that cites
    #   rules.pdf p. 2.
    async def spec_agent(*, message, **kw):
        seen["spec"] = message
        return SpecOut(ready=True, reply="Written up.", ticket=TicketOut(
            id="T-1",
            problem=("Add a snake game in game.py. The snake speeds up by one cell per "
                     "tick after every 5 points (rules.pdf p. 2)."),
            expected_files=[], new_files=["game.py", "tests/test_game.py"],
            new_symbols=["spawn"],
            definition_of_done="1. Speed rises every 5 points (rules.pdf p. 2). 2. The suite passes.",
            acceptance_criteria=["Speed rises every 5 points (rules.pdf p. 2)",
                                 "The suite passes"])), \
            _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", spec_agent)
    cfg = config.model_copy(update={"repo_path": repo, "roles": {
        **config.roles, Role.SPEC: ModelSpec(model="anthropic/claude-sonnet-5")}})
    s = asyncio.run(spec.advance(session=s, config=cfg, config_path=tmp_path / "c.yaml",
                                 tickets_root=tickets))
    assert "[rules.pdf p. 2]\n" + REQUIREMENT in seen["spec"], "the spec agent got the page"
    assert "[rules.pdf p. 3: no text extracted" in seen["spec"]
    assert s.status == "ready", s.problems

    # 2. The accepted task: citation, supplied page content, recorded digest,
    #    and the unread page, as the file every run and resume reads.
    text = Path(s.ticket_path).read_text()
    task, _ = ticket_doc.parse(text)
    assert "(rules.pdf p. 2)" in task.problem
    assert "Attachments recorded" in task.notes and rec["sha256"] in task.notes
    assert "no text extracted from p. 3" in task.notes
    assert "Page content supplied to builders and reviewers" in task.notes
    assert "[rules.pdf p. 2]\n" + REQUIREMENT in task.notes
    # Page 3 was never cited, so it is not supplied; page 1 was not cited either.
    assert "[rules.pdf p. 1]" not in task.notes

    # 3. The builder's message, built by the production build stage.
    built: dict = {}

    # Scripted builder: records its message, writes the game and its test, and reports
    #   done.
    async def builder(*, span_ids=None, **kw):
        built["message"] = kw["message"]
        ws = Path(kw["workspace"])
        (ws / "game.py").write_text(GAME)
        (ws / "tests" / "test_game.py").write_text(TEST)
        return BuilderOut(implemented=True, what_changed="w"), _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", builder)
    stages = _stages_for(cfg, repo, tmp_path)
    b = asyncio.run(stages.build(task, _approaches()[0], 1, ""))
    assert "(rules.pdf p. 2)" in built["message"]
    assert "[rules.pdf p. 2]\n" + REQUIREMENT in built["message"]

    # 4. The reviewer's message, from the production packet and review call.
    reviewed: dict = {}

    # Scripted reviewer: records its message, then raises RuntimeError to stop once the
    #   request is built.
    async def reviewer(*, message, **kw):
        reviewed["message"] = message
        raise RuntimeError("scripted: stop after the request is built")

    monkeypatch.setattr(sdk_stages, "run_traced_role", reviewer)
    packet = to_review_packet(ticket=task, build=b, config=cfg)
    with pytest.raises(RuntimeError, match="scripted"):
        asyncio.run(stages.review(packet, cfg.security_reviewers[0], Role.SECURITY_REVIEWER,
                                  tmp_path / "snap", b.candidate_id, 1))
    assert "[rules.pdf p. 2]\n" + REQUIREMENT in reviewed["message"]
    assert "no text extracted from p. 3" in reviewed["message"]

    # 5. A resume reads the same task, byte for byte, or refuses.
    started = cli._file_sha256(s.ticket_path)
    again = cli._approved_ticket(argparse.Namespace(ticket=s.ticket_path,
                                                    expect_ticket_sha256=started), audit=None)
    assert again.notes == task.notes and rec["sha256"] in again.notes
    Path(s.ticket_path).write_text(text.replace(REQUIREMENT, "REQUIREMENT: none."))
    refused = cli._approved_ticket(argparse.Namespace(ticket=s.ticket_path,
                                                      expect_ticket_sha256=started), audit=None)
    assert isinstance(refused, str) and "not the one the run being resumed started from" in refused


# Returns: A ready SpecOut whose task problem is problem.
def _spec_answer(problem: str):
    return SpecOut(ready=True, reply="Written up.", ticket=TicketOut(
        id="T-1", problem=problem, expected_files=[],
        new_files=["game.py", "tests/test_game.py"], new_symbols=["spawn"],
        definition_of_done="1. The snake moves. 2. The suite passes.",
        acceptance_criteria=["The snake moves one cell per tick", "The suite passes"]))


# When the person cites rules.pdf p. 2 and the agent's task leaves it out, the task is
# sent back; it is accepted once it cites the page, or once the person (never the agent)
# chooses to leave the page out, and a page never referred to cannot be left out.
def test_a_task_that_drops_the_person_s_page_reference_is_not_accepted(
        config, repo, tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.ui import server

    tickets = tmp_path / "tickets"
    lim = att.Limits(worker_seconds=120)
    rec = att.extract(tickets, att.create(tickets, "rules.pdf", _pdf(), lim)["id"], lim)
    cfg = config.model_copy(update={"repo_path": repo, "roles": {
        **config.roles, Role.SPEC: ModelSpec(model="anthropic/claude-sonnet-5")}})

    # Returns: A new conversation whose first message cites rules.pdf p. 2 with the
    #   attachment.
    def session():
        s = spec_session.Session(session_id=spec_session.new_session_id(), objective="snake",
                                 repo_path=str(repo))
        spec_session.append(s, "human", "Add a snake game that follows the attached rules "
                                        "(rules.pdf p. 2).", attachments=(rec["id"],))
        return s

    answers: list = []

    # Scripted spec agent: drops the page reference on its first answer (or every answer
    #   while dropping is set), cites it otherwise.
    async def agent(*, message, **kw):
        answers.append(message)
        return (_spec_answer("Add a snake game in game.py." if len(answers) == 1 or dropping
                             else "Add a snake game in game.py (rules.pdf p. 2)."), _Conversation())

    # Returns: The session after one spec.advance turn.
    def advance(s):
        return asyncio.run(spec.advance(session=s, config=cfg, config_path=tmp_path / "c.yaml",
                                        tickets_root=tickets))

    # The agent corrects the task once told.
    dropping = False
    monkeypatch.setattr(sdk_stages, "run_traced_role", agent)
    s = advance(session())
    assert s.status != "ready" and not s.ticket_path, "the dropped reference is not accepted"
    assert any("the person referred to rules.pdf p. 2; the task does not cite it" in p
               for p in s.problems)
    assert s.turns[-1].who == "system" and "rules.pdf p. 2" in s.turns[-1].text
    s = advance(s)
    assert s.status == "ready"
    task, _ = ticket_doc.parse(Path(s.ticket_path).read_text())
    assert "[rules.pdf p. 2]\n" + REQUIREMENT in task.notes

    # The agent keeps dropping it: never accepted on the agent's say-so.
    dropping, answers[:] = True, []
    s = advance(session())
    s = advance(s)
    assert s.status != "ready" and len(answers) == 2
    # The person leaves it out, explicitly, and the transcript says so.
    ui = server.UIState(cfg, Path(__file__).resolve().parents[2] / "config/pipeline.yaml", tickets)
    code, _v = ui.exclude_reference(s.session_id, "rules.pdf", 2)
    assert code == 200
    s = spec_session.load(tickets, s.session_id)
    assert s.excluded_references[0]["page"] == 2
    assert s.turns[-1].text == "The person chose to leave rules.pdf p. 2 out of the task."
    s = advance(s)
    assert s.status == "ready"
    task, _ = ticket_doc.parse(Path(s.ticket_path).read_text())
    assert "[rules.pdf p. 2]" not in task.notes and rec["sha256"] in task.notes
    # A page they never referred to cannot be "left out".
    assert ui.exclude_reference(s.session_id, "rules.pdf", 1)[0] == 400
    _ = load_config
