# tests/execution/test_runtime_record_recovery.py
# Purpose: Checks that a resume takes up a finished answer a subscription runtime recorded but
#   Haskap lost, from the runtime's own session record and with its provenance, and asks again
#   saying why when that record gives no single valid answer.
# Used by: pytest (scripts/run_tests.py collects it).
# The records are synthetic: an invented task and invented answers in the record shapes of
# the pinned runtimes (Kimi Code CLI 2.1.1's wire.jsonl, Codex 0.160.0's rollout, Claude Code
# 2.1.285's transcript).

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from harness.agents import roles, sdk_stages
from harness.agents.schemas import CompareOut
from harness.config import ModelSpec, load_config
from harness.models import Role, Ticket
from harness.subscription import plan_role
from harness.subscription import runtime_records as rr

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"
SPEC = ModelSpec(model="kimi-code/k3-256k", api_key_env="KIMI_CODE_API_KEY")
SID = "session_00000000-0000-4000-8000-0000000000c9"
TICKET = Ticket(id="T-1", problem="add a tally counter to the invented demo app",
                definition_of_done="the demo app counts")
# The research task as the pipeline words it (harness.agents.sdk_stages).
MESSAGE = "Produce exactly three approaches for:\n\n" + sdk_stages._fmt_ticket(TICKET)
T0 = 1_800_000_000_000      # ms


# Returns a compact CompareOut JSON answer with three long approaches labelled tag, with the
# last cut characters removed when cut is set (an answer cut off at the end).
def answer(tag: str, *, cut: int = 0) -> str:
    text = json.dumps({"approaches": [
        {"id": f"A{i}", "overview": f"{tag} approach {i}: " + "detail " * 400,
         "tradeoffs": "t", "risks": "r", "sources": []} for i in (1, 2, 3)],
        "note": None, "ticket_invalid": False, "invalid_reason": None}, separators=(",", ":"))
    return text[:-cut] if cut else text


# ------------------------------------------------------------------ records, as the runtimes write them

# Writes a Kimi Code wire.jsonl journal with one turn per entry of turns.
# Inputs: each turn is {"prompt", "messages": [(text, tool_calls)]} with optional "reason"
#   (the turn's end reason, default completed) and "at" (start time in ms).
def kimi_journal(path: Path, turns: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "metadata", "protocol_version": "1.5", "created_at": T0}]
    for n, t in enumerate(turns):
        at = t.get("at", T0 + n * 60_000)
        lines += [
            {"message": {"message": {"role": "user", "content": [{"type": "text", "text": t["prompt"]}]},
                         "meta": {"source": "input"}}, "type": "agent.message.appended",
             "time": at, "kind": "event"},
            {"turnId": n, "type": "agent.turn.started", "time": at, "kind": "event"},
            {"type": "turn.prompt", "agentId": "main", "input": [{"type": "text", "text": t["prompt"]}],
             "turnId": n, "time": at},
            {"type": "llm.request", "agentId": "main", "time": at + 1}]
        for text, calls in t["messages"]:
            lines.append({"message": {"message": {"role": "assistant", "content": [
                {"type": "think", "think": "..."}, *([{"type": "text", "text": text}] if text else [])],
                "toolCalls": calls}, "meta": {"finish": {"finishReason": "completed"}}},
                "type": "agent.message.appended", "time": at + 2, "kind": "event"})
        lines += [{"turnId": n, "outcome": "done", "type": "agent.turn.ended", "time": at + 3},
                  {"type": "turn.ended", "agentId": "main", "turnId": n,
                   "reason": t.get("reason", "completed"), "time": at + 3}]
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))


# Writes run-origin0000, whose research call ended without an answer: its conversation
# record (status, a cut-off first answer), audit log with the failed plan_call, and span.
# Returns: the run directory.
def origin_run(runs: Path, key_hex: str, *, prompt: str = MESSAGE, status: str = "no_answer",
               ended_at: int = T0 + 120_000) -> Path:
    run = runs / "run-origin0000"
    (run / "conversations" / key_hex).mkdir(parents=True)
    (run / "conversations" / key_hex / "plan.json").write_text(json.dumps({
        "key": key_hex, "role": "rnd_compare", "model": "k3-256k", "provider": "kimi-code-signin",
        "thread_id": SID, "status": status, "answer": None, "started": (T0 - 1000) / 1000,
        "items": [{"type": "agentMessage", "text": answer("first", cut=85)}]}))
    iso = lambda ms: __import__("datetime").datetime.fromtimestamp(
        ms / 1000, __import__("datetime").UTC).isoformat().replace("+00:00", "Z")
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
        {"ts": iso(T0 - 2000), "event": "run_start"},
        {"ts": iso(T0 - 1500), "event": "plan", "tickets": [TICKET.model_dump(mode="json")]},
        {"ts": iso(ended_at), "event": "plan_call", "conversation_id": key_hex,
         "role": "rnd_compare", "stage": "compare", "outcome": "error", "thread_id": SID,
         "provider": "kimi-code-signin", "model": SPEC.model},
        {"ts": iso(ended_at), "event": "run_failed", "detail": "R&D compare returned no structured result"}]))
    (run / "spans.jsonl").write_text(json.dumps({
        "span_id": "s1", "parent_span_id": None, "conversation_id": key_hex, "prompt": prompt,
        "role": "rnd_compare"}) + "\n")
    return run


# Provides the scratch world for a research resume: Kimi Code home, config, the research
# call's conversation key and journal path, and a plan_role.session that records the request
# in asked and raises _Asked. Clears runtime_records' per-call attempt memory.
@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_KIMI_CODE_HOME", str(tmp_path / "kimi-code"))
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    key = roles.conversation_key(Role.RND_COMPARE, SPEC.model, CompareOut, MESSAGE,
                                 instructions=roles.role_instructions(Role.RND_COMPARE, config))
    journal = tmp_path / "kimi-code" / "cli" / "sessions" / "wd_work_0" / SID / "agents" / "main" \
        / "wire.jsonl"
    asked: list = []

    # Stand-in for plan_role.session: records the call and refuses to open a session.
    def no_session(**kw):
        asked.append(kw)
        raise _Asked()

    monkeypatch.setattr(plan_role, "session", no_session)
    rr._ATTEMPTED.clear()
    return {"tmp": tmp_path, "config": config, "key": key, "journal": journal, "asked": asked,
            "runs": tmp_path / "runs"}


# Raised when the call goes on to ask the model (a runtime session would be opened).
class _Asked(Exception):
    pass


# Resumes the research call of origin into run-resumed000 (after rr.prepare unless prepare is
# false), replaying from origin's conversations.
# Returns: (answer or None when the model was asked, recovery decisions, replayed sink, new
#   run directory).
def resume(world, origin: Path, *, prepare: bool = True):
    new = world["runs"] / "run-resumed000"
    if prepare:
        rr.prepare(origin, new)
    got: list = []
    replayed: list = []
    try:
        out, _ = asyncio.run(plan_role.run_role_on_plan(
            role=Role.RND_COMPARE, spec=SPEC, message=MESSAGE, response_schema=CompareOut,
            config=world["config"], config_path=CONFIG, resume_dir=new / "conversations",
            replay_from=origin / "conversations", replayed_sink=replayed,
            provider="kimi-code-signin", on_recovery=got.append))
    except _Asked:
        out = None
    return out, got, replayed, new


# Journal turns: the task answered completely, then the answer-only request answered
# completely again.
TURNS_C9D = [{"prompt": MESSAGE + "\n\nHOW TO ANSWER HERE: ...", "messages": [(answer("first"), [])]},
             {"prompt": plan_role.ANSWER_ONLY, "messages": [(answer("second"), [])]}]


# A research answer the collector lost is taken from the journal's first complete turn with no
# request; the dry run agrees, the new record carries its provenance, and the origin is unchanged.
def test_research_lost_by_the_collector_is_taken_up_from_the_journal_with_no_request(world):
    kimi_journal(world["journal"], TURNS_C9D)
    origin = origin_run(world["runs"], world["key"].hex)
    before = (origin / "conversations" / world["key"].hex / "plan.json").read_bytes()
    # The resume's dry run says the same: the call is the same call, and its
    # answer is recovered from the journal's first turn.
    from harness.record import resume_preview

    report = resume_preview.preview(origin, config_path=CONFIG, check_ticket=False)
    assert report["research_identity"]["state"] == "same call", report["research_identity"]
    [call] = rr.preview(origin)["calls"]
    assert (call["action"], call["turn_id"]) == ("recover", "0"), call
    assert [t["complete"] for t in call["turns"]] == [True, True]
    out, got, replayed, new = resume(world, origin)
    assert world["asked"] == [], "no runtime session was opened: no request"
    assert replayed == [True]
    assert [a.id for a in out.approaches] == ["A1", "A2", "A3"]
    # The first complete answer (the one the call would have accepted), not
    # the reply to the nudge.
    assert out.approaches[0].overview.startswith("first approach 1")
    [g] = got
    ev = g.event()
    first = answer("first")
    assert ev["kind"] == "recovered_from_runtime_record"
    assert ev["text_sha256"] == hashlib.sha256(first.encode()).hexdigest()
    assert ev["turn_id"] == "0" and ev["record_file"] == str(world["journal"])
    line = world["journal"].read_text().splitlines()[ev["record_index"]]
    assert json.loads(line)["message"]["message"]["content"][1]["text"] == first
    rec = json.loads((new / "conversations" / world["key"].hex / "plan.json").read_text())
    assert rec["status"] == "completed" and rec["answer"]["approaches"][2]["id"] == "A3"
    prov = rec["recovered_from_runtime_record"]
    assert prov["origin_status"] == "no_answer" and len(prov["later_valid_answers"]) == 1
    assert prov["record_sha256"] == hashlib.sha256(world["journal"].read_bytes()).hexdigest()
    # The run being resumed is only read.
    assert (origin / "conversations" / world["key"].hex / "plan.json").read_bytes() == before


# With the first recorded answer cut off and the second whole, the second is taken and the
# first's failed validation is noted.
def test_a_cut_first_answer_and_a_whole_second_one_takes_the_second(world):
    turns = [{"prompt": MESSAGE, "messages": [(answer("first", cut=85), [])]},
             {"prompt": plan_role.ANSWER_ONLY, "messages": [(answer("second"), [])]}]
    kimi_journal(world["journal"], turns)
    out, got, _, _ = resume(world, origin_run(world["runs"], world["key"].hex))
    assert out.approaches[0].overview.startswith("second") and world["asked"] == []
    assert got[0].event()["turn_id"] == "1"
    assert any("does not pass the role's validation" in n for n in got[0].notes)


# Without one valid recorded answer (fragments, an invalid answer, another task, a turn outside
# the call, a failed turn, no record, or a record not read before the run) the call is asked
# again and the recovery event says why.
@pytest.mark.parametrize("case", ["fragments", "invalid", "other_task", "outside_call",
                                  "turn_failed", "no_record", "not_prepared"])
def test_without_one_valid_recorded_answer_the_call_is_asked_again_and_says_why(world, case):
    first = answer("first")
    turns = [{"prompt": MESSAGE, "messages": [(first, [])]}]
    prompt = MESSAGE
    ended_at = T0 + 120_000
    if case == "fragments":
        # Never pieced together: two messages whose text joined would parse.
        turns = [{"prompt": MESSAGE, "messages": [(first[:5000], []), (first[5000:], [])]}]
    elif case == "invalid":
        turns = [{"prompt": MESSAGE, "messages": [(answer("first", cut=85), [])]}]
    elif case == "other_task":
        prompt = MESSAGE.replace("tally counter", "different thing")
    elif case == "outside_call":
        turns[0]["at"] = T0 + 3_600_000         # after the call's plan_call
    elif case == "turn_failed":
        turns[0]["reason"] = "failed"
    if case != "no_record":
        kimi_journal(world["journal"], turns)
    origin = origin_run(world["runs"], world["key"].hex, prompt=prompt, ended_at=ended_at)
    out, got, replayed, _ = resume(world, origin, prepare=case != "not_prepared")
    assert out is None and len(world["asked"]) == 1, "the call went on to ask"
    assert replayed == []
    [g] = got
    ev = g.event()
    assert ev["kind"] == "asked_again"
    why = {"fragments": "messages with text", "invalid": "does not pass the role's validation",
           "other_task": "not the call's recorded task", "outside_call": "outside the call's",
           "turn_failed": "recorded the turn as failed", "no_record": "was not found",
           "not_prepared": "not read before this run started"}[case]
    assert why in ev["detail"], ev["detail"]


# Recovery is attempted once per call: a second resume asks normally with no recovery event.
def test_one_attempt_per_call_then_the_normal_ask(world):
    kimi_journal(world["journal"], [{"prompt": MESSAGE, "messages": [(answer("x", cut=3), [])]}])
    origin = origin_run(world["runs"], world["key"].hex)
    _, got1, _, _ = resume(world, origin)
    _, got2, _, _ = resume(world, origin)
    assert [g.event()["kind"] for g in got1] == ["asked_again"] and got2 == []
    assert len(world["asked"]) == 2


# A call recorded as completed is replayed with its own answer, never replaced from the
# runtime record.
def test_a_finished_call_is_never_overridden_by_the_runtime_record(world):
    kimi_journal(world["journal"], TURNS_C9D)
    origin = origin_run(world["runs"], world["key"].hex, status="completed")
    rec = json.loads((origin / "conversations" / world["key"].hex / "plan.json").read_text())
    rec["answer"] = CompareOut.model_validate_json(answer("recorded").replace(
        '"note":null', '"note":""').replace('"invalid_reason":null', '"invalid_reason":""')
    ).model_dump(mode="json")
    (origin / "conversations" / world["key"].hex / "plan.json").write_text(json.dumps(rec))
    out, got, replayed, _ = resume(world, origin)
    assert out.approaches[0].overview.startswith("recorded") and got == [] and replayed == [True]


# ------------------------------------------------------------------ the other runtimes' records

# Writes a Codex rollout in Codex 0.160.0's shapes.
# Inputs: each turn is (prompt, assistant messages, last_agent_message), where None writes no
#   task_complete event.
def _codex_rollout(path: Path, turns: list[tuple[str, list[str], str | None]]) -> None:
    rows = [{"type": "session_meta", "payload": {"id": SID}}]
    for n, (prompt, msgs, last) in enumerate(turns):
        tid = f"turn-{n}"
        rows += [{"type": "event_msg", "timestamp": "2026-10-12T09:27:33.878Z",
                  "payload": {"type": "task_started", "turn_id": tid}},
                 {"type": "response_item", "payload": {
                     "type": "message", "role": "user", "content": [{"type": "input_text", "text": prompt}],
                     "internal_chat_message_metadata_passthrough": {"turn_id": tid}}}]
        rows += [{"type": "response_item", "payload": {
            "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": m}],
            "internal_chat_message_metadata_passthrough": {"turn_id": tid}}} for m in msgs]
        if last is not None:
            rows.append({"type": "event_msg", "timestamp": "2026-10-12T09:27:34.000Z",
                         "payload": {"type": "task_complete", "turn_id": tid,
                                     "last_agent_message": last}})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


# A Codex turn's answer is its task_complete last_agent_message; a turn whose messages disagree
# with it, or that never completed, has no answer and a problem.
def test_codex_a_turn_s_answer_is_its_last_agent_message_as_the_turn_recorded_it(tmp_path):
    p = tmp_path / "rollout.jsonl"
    _codex_rollout(p, [("task", ["thinking aloud", "ANSWER"], "ANSWER"),
                       ("nudge", ["X"], "Y"),                  # disagrees with its own record
                       ("again", ["Z"], None)])                # never completed
    t = rr.turns_of("openai", p)
    assert [x["text"] for x in t] == ["ANSWER", None, None]
    assert "differs" in t[1]["problem"] and "no end" in t[2]["problem"]


# Writes a Claude Code transcript in Claude Code 2.1.285's shapes.
# Inputs: each turn is (prompt, [(StructuredOutput input, accepted)]).
def _claude_transcript(path: Path, turns: list[tuple[str, list[tuple[dict, bool]]]]) -> None:
    rows = []
    for n, (prompt, calls) in enumerate(turns):
        pid = f"prompt-{n}"
        rows.append({"type": "user", "promptId": pid, "uuid": f"u{n}", "isSidechain": False,
                     "timestamp": "2026-10-12T09:28:07.939Z",
                     "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}})
        for k, (inp, ok) in enumerate(calls):
            tid = f"toolu_{n}_{k}"
            rows.append({"type": "assistant", "isSidechain": False, "timestamp": "2026-10-12T09:28:08Z",
                         "message": {"role": "assistant", "model": "claude-sonnet-5", "content": [
                             {"type": "tool_use", "id": tid, "name": "StructuredOutput", "input": inp}]}})
            rows.append({"type": "user", "promptId": pid, "isSidechain": False, "toolEndsTurn": ok,
                         "message": {"role": "user", "content": [
                             {"type": "tool_result", "tool_use_id": tid, "is_error": not ok,
                              "content": "Structured output provided successfully" if ok else "invalid"}]}})
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


# A Claude Code turn's answer is its single accepted StructuredOutput; two accepted outputs or
# only refused ones give no answer and a problem.
def test_claude_code_a_turn_s_answer_is_its_one_accepted_structured_output(tmp_path):
    p = tmp_path / "t.jsonl"
    _claude_transcript(p, [("task", [({"a": 1}, False), ({"a": 2}, True)]),
                           ("nudge", [({"a": 3}, True), ({"a": 4}, True)]),
                           ("again", [({"a": 5}, False)])])
    t = rr.turns_of("claude-code", p)
    assert [x["text"] for x in t] == ['{"a": 2}', None, None]
    assert "2 accepted" in t[1]["problem"] and "refused" in t[2]["problem"]


# A Kimi Code journal is located by its exact session id only: not by another id, a glob or a
# path, and not when the id appears under two directories.
def test_each_runtime_s_record_is_found_by_its_own_session_id_only(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_KIMI_CODE_HOME", str(tmp_path / "k"))
    j = tmp_path / "k" / "cli" / "sessions" / "wd_a" / SID / "agents" / "main" / "wire.jsonl"
    kimi_journal(j, TURNS_C9D)
    assert rr.locate("kimi-code-signin", SID) == j
    assert rr.locate("kimi-code-signin", "session_other") is None
    assert rr.locate("kimi-code-signin", "*") is None and rr.locate("kimi-code-signin", "../x") is None
    # The same session id under two directories: ambiguous, none.
    shutil.copytree(tmp_path / "k" / "cli" / "sessions" / "wd_a", tmp_path / "k" / "cli" / "sessions" / "wd_b")
    assert rr.locate("kimi-code-signin", SID) is None


# ------------------------------------------------------------------ one decision, for a call that edits

# Returns a recovery preview of a Claude Code call with one in-call recorded answer.
def _call_with_answer() -> dict:
    text = answer("first")
    return {"lookup": "found", "task_matches": True, "origin_status": "interrupted",
            "thread_id": SID, "provider": "claude-code", "runtime_record": "transcript",
            "turns": [{"turn": "0", "index": 3, "in_call": True, "text": text,
                       "sha256": hashlib.sha256(text.encode()).hexdigest()}]}


# A recorded answer of a call that edits is taken only when its edits were kept; otherwise the
# call continues in its session, or is asked again when there is no session to go on in.
@pytest.mark.parametrize(("writes", "kept", "status", "want"), [
    (True, True, "interrupted", "recover"),        # its edits kept: the answer and the edits
    (True, False, "interrupted", "continue"),      # edits not kept: never the answer alone
    (True, None, "interrupted", "continue"),       # not known to be kept: not the answer alone
    (True, False, "no_answer", "ask_again"),       # no session to go on in
    (False, None, "interrupted", "recover"),       # a call that edits nothing
])
def test_an_answer_describing_edits_is_taken_only_with_its_edits(writes, kept, status, want):
    got = rr.decide(CompareOut, _call_with_answer(), {"status": status, "thread_id": SID},
                    writes=writes, work_kept=kept)
    assert got.action == want, got.reason
    assert (got.answer is not None) == (want == "recover")
    if want == "continue":
        # Said in plain words: no session id, which the record's redaction would turn into
        # "[redacted session]" on the run page.
        from harness.record.redaction import redact

        said = got.event()["detail"]
        assert got.event()["kind"] == "continued_in_session" and SID not in said
        assert "The same conversation goes on where it stopped" in said and redact(said) == said


# work_of reports whether a call edits and whether a stopped builder's edits were kept (a
# saved candidate for its round and builder); a reviewer edits nothing.
def test_the_dry_run_knows_whether_a_stopped_builder_s_edits_were_kept(tmp_path):
    run = tmp_path / "run-x"
    (run / "working-state").mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps({
        "event": "plan_call", "conversation_id": "k1", "role": "builder", "round": 1,
        "builder_id": "builder-a"}) + "\n")
    rec = {"role": "builder", "status": "interrupted", "thread_id": SID}
    assert rr.work_of(run, "k1", rec) == (True, False)
    (run / "working-state" / "index.jsonl").write_text(json.dumps({
        "kind": "candidate", "commit": "c" * 40, "round": 1, "builder_id": "builder-a",
        "snapshot": "interrupted", "parent": "b" * 40, "branch": "x"}) + "\n")
    assert rr.work_of(run, "k1", rec) == (True, True)
    assert rr.work_of(run, "k1", {"role": "security_reviewer"}) == (False, None)
