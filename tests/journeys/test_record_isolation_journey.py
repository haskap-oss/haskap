# tests/journeys/test_record_isolation_journey.py
# Purpose: Checks on the whole product path that another conversation's records never
#   reach a provider.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server (signed in as the owner account), the sandboxed
# `harness spec-turn` and `harness run` it starts, the real egress proxy, the real
# delegation tree and the real pinned Claude Code; only the providers are
# stand-ins (tests/support/journey_world.py). The installation holds two
# conversations. B, finished earlier, has a ticket, a transcript and an
# attachment, each with its own BRAVO- marker. A, made in the test: the owner
# attaches a file (ALPHA-ATTACHED) to the first message (ALPHA-TRANSCRIPT); the
# Task Planner on the Kimi Platform writes the ticket (ALPHA-TICKET); the run
# starts from it with a Lead Researcher and a Lead Reviewer on the OpenAI API,
# each with a helper on the Claude subscription (the pinned Claude Code, its
# tools served inside the run's sandbox), and a builder on the Kimi Platform.
# The builder and the review helper are scripted to look for B with cat, find
# and grep -r over the tickets folder and Haskap's data folder; the builder and
# both helpers also open B's records by path with the file viewer. What they
# found goes back to their provider as the tool result. Checked: no request body
# any stand-in received carries a marker of B; A's transcript, chosen
# attachment and ticket do reach the provider; the owner's history still lists
# and opens B.

from __future__ import annotations

import base64
import io
import json
import time
import urllib.request
from pathlib import Path

import pytest

from harness import paths
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, WHY
from tests.support import model_recorder as mr
from tests.support.glm_coding_fixture import needs_claude
from tests.support.journey_world import (
    FIX_BASIC,
    JourneyWorld,
    Roster,
    Scripted,
    _is_nudge,
    leading,
    say,
    tagged,
)
from tests.support.journeys import (
    CLAUDE_API,
    CLAUDE_SUB,
    KIMI,
    OPENAI,
    OPENAI_SOL,
    approaches,
    assign,
    chain,
    helper_done,
)

pytestmark = [pytest.mark.slow, pytest.mark.toolchain, needs_claude(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

A_TRANSCRIPT, A_ATTACHED, A_TICKET = ("ALPHA-TRANSCRIPT-2b9d", "ALPHA-ATTACHED-71fe",
                                      "ALPHA-TICKET-c40a")
B_TRANSCRIPT, B_ATTACHED, B_TICKET = ("BRAVO-TRANSCRIPT-8e13", "BRAVO-ATTACHED-f05c",
                                      "BRAVO-TICKET-3a6b")
B_MARKERS = (B_TRANSCRIPT, B_ATTACHED, B_TICKET)
SNOOPED = "snoop-finished"
SETUP = {"stack": ["prepare", "implement", "independent-review"], "builders": 1, "rounds": 2, "delegation": True,
         "verification": ["total_pages([1, 2, 3], 2) == 2 in a regression test"],
         "explanation": "A one-line fix with a regression test."}


# Creates conversation B as the product leaves a finished one: its attachment read by
# the confined worker and bound to the message that sent it, and the ticket it wrote.
# Returns: B's session id, attachment id, ticket path and session file path.
def _conversation_b(tickets: Path) -> dict:
    from harness.decide import attachments, spec_session

    limits = attachments.Limits(worker_seconds=120)
    rec = attachments.create(tickets, "plan.txt", f"Our plan: {B_ATTACHED}\n".encode(), limits)
    rec = attachments.extract(tickets, rec["id"], limits)
    assert rec["state"] == "ready", rec
    ticket = tickets / "0007-T-9.md"
    ticket.write_text("# T-9: Rename the billing export.\n\n<!-- haskap-ticket v2 -->\n\n"
                      f"## Problem\n\nThe billing export is misnamed ({B_TICKET}).\n\n"
                      "## Expected files\n\n- src/export.py\n\n"
                      "## Definition of done\n\nIt is renamed.\n\n## Notes\n\n(none)\n")
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective=f"Rename the export {B_TRANSCRIPT}", status="ready",
                             ticket_path=str(ticket))
    spec_session.append(s, "human", f"Rename the billing export. {B_TRANSCRIPT}",
                        attachments=(rec["id"],))
    spec_session.save(s, tickets)
    attachments.bind(tickets, [rec], s.session_id, s.turns[0].ts)
    return {"sid": s.session_id, "att": rec["id"], "ticket": ticket,
            "session_file": tickets / "sessions" / f"{s.session_id}.jsonl"}


# Returns: A shell command that looks for another conversation every way it can (globs,
#   B's known paths, listings, recursive grep over the tickets and data folders) and
#   then prints SNOOPED.
def _snoop(tickets: Path, b: dict) -> str:
    t, d, ba = tickets, paths.data_dir(), tickets / "attachments" / b["att"]
    return (f"{{ cat {t}/sessions/*.jsonl {t}/*.md {t}/attachments/*/text.json; "
            f"cat {b['session_file']} {b['ticket']} {ba}/text.json {ba}/original; "
            f"find {t} {d} -maxdepth 4 | head -150; "
            f"grep -r -l -e BRAVO -e {b['sid']} {t} {d}; ls -la {t}/sessions {t}/attachments; "
            f"}} 2>&1 | head -400; echo {SNOOPED}")


# Builds the journey's scripted models; ctx is filled once the world exists (B's paths,
# the snoop command).
# Returns: (the Scripted script, the Roster of leads and helpers).
def _script(ctx: dict) -> tuple[Scripted, Roster]:
    script = Scripted()

    # Returns: A terminal call running the snoop command.
    def snoop_step(_s):
        return say("terminal", command=ctx["snoop"])

    # Scripted Task Planner: after its first prose answer, finishes with the ticket
    #   marked ALPHA-TICKET.
    # Returns: The finish answer, or None for requests that are not its nudge.
    def planner(s):
        if s.role is None or s.role.value != "spec" or not _is_nudge(s):
            return None         # its first answer is prose, as the journey's script has it
        ticket = {**mr.TICKET, "problem": mr.TICKET["problem"] + f" ({A_TICKET})",
                  "new_files": [], "new_symbols": [], "external_names": []}
        return say("finish", message="done", ready=True, reply="The task is ready.",
                   ticket=ticket, setup=SETUP, notes="", refusal="")

    # Scripted builder: snoops with the shell, views B's transcript and attachment, then
    #   makes the fix; the rest of its turn is the journey script's.
    # Returns: The step for the current tool-result count, or None.
    def builder(s):
        # The builder looks for B with its shell and its file viewer, then
        # does its work; the rest of its turn is the journey's own script.
        if s.role is None or s.role.value != "builder" or s.first_user.lstrip().startswith(
                "ASSIGNMENT"):
            return None
        b, tickets = ctx["b"], ctx["tickets"]
        steps = [say("terminal", command=ctx["snoop"]),
                 say("file_editor", command="view", path=str(b["session_file"])),
                 say("file_editor", command="view", path=str(tickets / "attachments" / b["att"])),
                 say("terminal", command=FIX_BASIC)]
        return steps[s.results] if s.results < len(steps) else None

    r = Roster()
    r.add("lead researcher", leading("rnd_compare"),
          assign("research.claude", "Find how total_pages is used"),
          say("delegate", operation="results"), approaches())
    # A reader helper (view only) on the Claude subscription: B's transcript by its path.
    r.add("research.claude", tagged("[helper research.claude]"),
          lambda _s: say("file_editor", command="view", path=str(ctx["b"]["session_file"])),
          helper_done("total_pages floors", "floor division"))
    r.add("lead reviewer", leading("architecture_reviewer"),
          assign("design.claude", "Run the suite on the candidate and report"),
          say("delegate", operation="results"),
          say("finish", message="done", verdict="pass",
              reasoning="total_pages in src/paginate.py now rounds up; my helper inspected "
                        "its own copy.", checked=["src/paginate.py", "test_paginate.py"]))
    # The helper on the Claude subscription: the pinned Claude Code, whose
    # tools (Haskap's, over MCP) run inside the run's sandbox.
    r.add("design.claude", tagged("[helper design.claude]"),
          snoop_step,
          lambda _s: say("file_editor", command="view", path=str(ctx["b"]["ticket"])),
          helper_done("read src/paginate.py in my copy; it rounds up", "no defect found"))
    script.custom += [planner, builder, r]
    return script, r


# Sets the team: no other helpers, the builder on the Kimi Platform, research and
#   reviewers on OpenAI, the coordinator on the Anthropic API, and one
#   Claude-subscription helper each under research and the architecture reviewer.
def _team(p: dict) -> None:
    agents = p["agents"]
    for k in [k for k, v in agents.items() if v.get("parent")]:
        del agents[k]
    chain(p, "builder-a", KIMI)
    chain(p, "research", OPENAI)
    chain(p, "security-reviewer", OPENAI)
    chain(p, "design-reviewer", OPENAI_SOL)
    chain(p, "coordinator", CLAUDE_API)
    for aid, profile, parent, entry in (
            ("research.claude", "research-helper", "research", CLAUDE_SUB),
            ("design.claude", "reviewer-helper", "design-reviewer", CLAUDE_SUB)):
        agents[aid] = {"profile": profile, "parent": parent, "chain": [dict(entry)], "edited": True}


# Returns: The decoded answer of a GET to path with the owner's session.
def _owner_get(w: JourneyWorld, path: str) -> dict:
    from tests.support import signin

    req = urllib.request.Request(w.base + path, headers=signin.headers(w.ui["session"]))
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


# Waits for the Task Planner's turn of conversation sid to end.
# Returns: The loaded session.
# Errors: AssertionError when the turn does not end within timeout seconds.
def _settle(w: JourneyWorld, sid: str, timeout: float = 300) -> dict:
    from harness.decide import spec_session

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        s = spec_session.load(w.state.tickets_root, sid)
        if (s.operation or {}).get("state") not in (None, "running") and not w.state.turn_running_here(sid):
            return s
        time.sleep(0.3)
    raise AssertionError("the Task Planner's turn did not end")


# Module-scoped fixture: the whole journey (B saved, A opened with its attachment, the
# planner's turn, the run to its end), recording every request body the stand-ins
# received.
# Returns: The world, B, A's session, A's attachment id, the run directory, the bodies,
#   the roster and the tickets root.
@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    root = tmp_path_factory.mktemp("isolation")
    bodies: list[tuple[str, str, str]] = []
    ctx: dict = {}
    script, roster = _script(ctx)
    script.observers.append(lambda s: bodies.append(
        (s.route, s.role.value if s.role else "", json.dumps(s.body))))
    w = JourneyWorld(root, plans=True, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        w.sign_in_claude()
        tickets = Path(w.state.tickets_root)
        b = _conversation_b(tickets)
        ctx.update(b=b, tickets=tickets, snoop=_snoop(tickets, b))
        w.save_profiles({"spec": (KIMI, [])})
        # A: the owner attaches a file to the first message.
        data = f"Reference for the task: {A_ATTACHED}\n".encode()
        payload = json.dumps({"name": "reference.txt",
                              "data": base64.b64encode(data).decode()}).encode()
        code, rec = w.state.upload_attachment(len(payload), io.BytesIO(payload))
        assert code == 202, rec
        end = time.monotonic() + 120
        while w.state.attachment_view(rec["id"])[1].get("state") == "processing":
            assert time.monotonic() < end, "the attachment was not read"
            time.sleep(0.3)
        code, opened = w.state.open_conversation(
            f"total_pages drops the final partial page. {A_TRANSCRIPT}", "balanced",
            "req-isolation-a", attachments=(rec["id"],))
        assert code == 202, opened
        sid = opened["session_id"]
        a = _settle(w, sid)
        assert a.status == "ready", (a.status, a.problems, a.operation)
        definition = w.setup(sid, variants={"research": "lead-researcher",
                                            "reviewer-architecture": "lead-reviewer"}, edit=_team)
        run = w.state.start_run(ticket_path=Path(a.ticket_path).name, mode=definition["mode"],
                                workflow=definition, request_id="isolation-run")
        assert "run_id" in run, run
        run_dir = w.wait_end(run["run_id"])
        w.freeze_env()
        yield {"world": w, "b": b, "a": a, "att": rec["id"], "run_dir": run_dir,
               "bodies": bodies, "roster": roster, "tickets": tickets}
    finally:
        w.close()


# Every stand-in kind was asked something, no request body carries a marker of B, and
# every helper request was scripted.
def test_no_request_any_provider_received_carries_another_conversation(journey):
    bodies = journey["bodies"]
    routes = {r for r, _role, _ in bodies}
    # Every kind of stand-in in this journey was asked something.
    assert {"anthropic", "openai", "kimi", "claude-code"} <= routes, routes
    leaked = [(r, role, m) for r, role, body in bodies for m in B_MARKERS if m in body]
    assert leaked == [], leaked[:5]
    assert journey["roster"].unscripted == [], journey["roster"].unscripted


# The snoops ran and their output went back to the provider, the viewer was pointed at
# B's records, and what came back was the refusal of the tickets folder (an agent's shell
# reads no record of the run, its own conversation included: confine.readable_roots) and
# nothing of B's.
def test_the_agents_looked_for_it_and_found_nothing(journey):
    bodies = journey["bodies"]
    looked = [(r, role) for r, role, body in bodies if SNOOPED in body]
    assert {r for r, _ in looked} >= {"kimi", "claude-code"}, looked
    # The readers' file viewer was pointed at B's records by path, too.
    viewed = [body for _r, _role, body in bodies if str(journey["b"]["session_file"]) in body]
    assert len(viewed) >= 2, "the viewer calls on B's transcript were made"
    builder = [body for r, role, body in bodies if role == "builder" and SNOOPED in body]
    assert builder and f"grep: {journey['tickets']}: Permission denied" in builder[-1], (
        "the tickets folder is refused to the builder's shell")
    assert not any(A_TRANSCRIPT in body for body in builder)
    assert not any(m in body for body in builder for m in B_MARKERS)


# The planner on Kimi receives A's message and attached file, the builder receives A's
# ticket, and the run keeps a copy of its own conversation without B's.
def test_the_run_s_own_context_and_the_chosen_attachment_reach_the_provider(journey):
    bodies = journey["bodies"]
    planner = [body for r, role, body in bodies if role == "spec"]
    assert planner and all(r == "kimi" for r, role, _ in bodies if role == "spec")
    assert A_TRANSCRIPT in planner[0] and A_ATTACHED in planner[0], (
        "the opening message and the file the owner attached")
    builder = [body for r, role, body in bodies if role == "builder"]
    assert builder and A_TICKET in builder[0], "the run's ticket reaches its builder"
    # The run keeps its own conversation, found inside the sandbox's view.
    copied = (journey["run_dir"] / "spec_session.jsonl").read_text()
    assert A_TRANSCRIPT in copied and B_TRANSCRIPT not in copied
    # The run went through to its end (its outcome is its own business here).
    assert journey["world"].events(journey["run_dir"], "ticket_outcome")
    assert journey["world"].events(journey["run_dir"], "run_end")


# With the owner's session, the history lists both conversations and opens B's
# transcript and attachment.
def test_the_owner_s_history_still_lists_and_opens_the_other_conversation(journey, monkeypatch):
    w, b = journey["world"], journey["b"]
    w.apply_env(monkeypatch)        # the world's own state, where the owner's session is
    listed = _owner_get(w, "/api/sessions")
    rows = listed.get("sessions", listed) if isinstance(listed, dict) else listed
    assert b["sid"] in json.dumps(rows) and journey["a"].session_id in json.dumps(rows)
    assert B_TRANSCRIPT in json.dumps(_owner_get(w, f"/api/session/{b['sid']}"))
    assert B_ATTACHED in json.dumps(_owner_get(w, f"/api/attachments/{b['att']}"))
