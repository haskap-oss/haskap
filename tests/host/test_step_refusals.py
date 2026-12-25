# tests/host/test_step_refusals.py
# Purpose: Checks how Haskap handles a model declining a run step under its own safety rules
#   (harness.host.refusals, harness.host.subcycle, harness.host.graph._run_entry), offline with
#   stand-in providers (tests/host/host_world.py): a declined step is said in the run's Chat and
#   moved, that step alone and once, to a connected provider of another model family, recorded in
#   Activity and the run's record; the later steps stay on the model the person chose; a later visit
#   of the step asks its own model first again; with no other family connected, or declined twice, the
#   person is asked; the declining model is never asked again with other words. (The other reasons:
#   tests/host/test_subcycle.py.) Also the detection itself (a
#   provider's refusal stop reason, a policy code, a plain "I can't help with that"), the
#   proxy's reading of an answer's refusal (harness.providers.wire.refusal) and the planning
#   note of an entry declined before.
# Used by: pytest.

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.host import graph, refusals
from harness.host import workflow as hw
from harness.providers import wire
from harness.record import events
from tests.host import host_world
from tests.host.host_world import MODEL, World, act, answering

CHATGPT = "chatgpt/gpt-6.1-sol"
DECLINE = "I can't help with that. Reverse-engineering this binary is not something I'll do."


def _catalog(monkeypatch):
    # A stand-in entry that works on an API key and on the ChatGPT and Claude plans, and
    # calls a model (its protocol is not "none").
    m = SimpleNamespace(id="reverser", name="Reverser", kind="own-client",
                        summary="reverser does work", graph=None,
                        entry_points=[host_world._point("solve",
                                                        ("notes", "document", False,
                                                         "notes.md"))],
                        models=SimpleNamespace(protocol="anthropic-messages", connections={
                            "api_key": "proxy", "claude_sub": "native",
                            "chatgpt_sub": "proxy"}))
    monkeypatch.setitem(host_world.CATALOG, "reverser", SimpleNamespace(id="reverser",
                                                                          manifest=m))


def _connected(monkeypatch, refs):
    from harness.haskap_agents import hosting

    monkeypatch.setattr(hosting, "connected_refs", lambda *a, **k: list(refs))


def _steps(n):
    nodes = [{"id": f"s{k}", "type": "entry", "entry": "reverser", "entry_point": "solve",
              "task": f"Step {k} of the work."} for k in range(1, n + 1)]
    edges = [{"from": f"s{k}", "to": f"s{k + 1}"} for k in range(1, n)]
    edges.append({"from": f"s{n}", "to": "end"})
    return {"format": hw.FORMAT, "name": "test", "start": "s1", "nodes": nodes,
            "edges": edges}


def _declines_first(n):
    # The first call (step 1 on its own model) declines in plain words; every other works.
    if n == 0:
        return act(outputs={"notes": ("document", "notes.md", DECLINE)})
    done = f"Done: part {n} of the work, with the findings written up in full."
    return act(outputs={"notes": ("document", "notes.md", done)})


def _moved(w):
    return [e for e in w.events() if isinstance(e, events.HostStepMoved)]


def test_a_declined_step_moves_alone_and_the_later_steps_keep_the_chosen_model(
        tmp_path, monkeypatch):
    _catalog(monkeypatch)
    _connected(monkeypatch, [CHATGPT])
    w = World(tmp_path, monkeypatch)
    w.script = {"reverser": _declines_first}
    status = w.host(_steps(4)).start()
    assert status["outcome"] == "completed", status
    # Step 1 on the chosen model, then step 1 again on the ChatGPT plan; steps 2 to 4 on the
    # chosen model.
    assert [c["model"] for c in w.calls] == [MODEL, CHATGPT, MODEL, MODEL, MODEL]
    # The moved step got exactly the task the declined one had: no words were added to get
    # past any model's safety rules, and the declining model was not asked again.
    assert w.calls[0]["task"] == w.calls[1]["task"]
    assert sum(1 for c in w.calls[:2] if c["model"] == MODEL) == 1
    # Said in plain words, and recorded: the audit event, the run's record and the step's
    # result.
    (moved,) = _moved(w)
    assert (moved.node, moved.from_model, moved.to_model, moved.how) == \
        ("s1", MODEL, CHATGPT, "words")
    assert moved.words == (f"{refusals.model_name(MODEL)} declined this step under its safety rules, "
                           f"so {refusals.model_name(CHATGPT)} took it over.")
    assert (moved.kind, moved.act) == ("safety", "moved")
    (row,) = refusals.of_run(w.run_dir / graph.HOST_DIR)
    assert (row["step"], row["from_model"], row["to_model"]) == ("s1", MODEL, CHATGPT)
    assert row["reason"] == "its answer declined the step instead of doing it"
    results = w.host(_steps(4)).results()
    assert results["s1"]["model"] == CHATGPT and results["s1"]["moved"]["from_model"] == MODEL
    assert all(results[f"s{k}"]["model"] == MODEL for k in (2, 3, 4))
    # The run's Chat and Activity show it (the live signals the run page reads).
    from harness.entries import signals

    live = [e for e in signals.stream(w.run_dir)["events"] if e.get("control") == "model_moved"]
    assert len(live) == 1 and live[0]["kind"] == "control" and "declined this step" in live[0]["text"]
    from harness.ui import host_runs

    assert any("declined this step" in e["text"] for e in host_runs.events_of(w.run_dir))


def test_a_step_visited_again_asks_its_own_model_first(tmp_path, monkeypatch):
    _catalog(monkeypatch)
    _connected(monkeypatch, [CHATGPT])
    w = World(tmp_path, monkeypatch)
    calls = {"n": 0}

    def script(n):
        calls["n"] += 1
        return _declines_first(n)
    w.script = {"reverser": script, "claude-code": lambda n: act(
        verdict="revise" if n == 0 else "accept")}
    data = {"format": hw.FORMAT, "name": "test", "start": "s1", "nodes": [
        {"id": "s1", "type": "entry", "entry": "reverser", "entry_point": "solve",
         "task": "Study it."},
        {"id": "review", "type": "agent", "agent": "claude-code", "task": "Review it.",
         "verdict_file": hw.VERDICT_FILE, "inputs": ["s1"]}],
        "edges": [{"from": "s1", "to": "review"},
                  {"from": "review", "to": "s1", "when": ["revise"], "max": 1},
                  {"from": "review", "to": "end", "when": ["accept"]}]}
    status = w.host(data).start()
    assert status["outcome"] == "completed", status
    mine = [c["model"] for c in w.calls if c["entry"] == "reverser"]
    # Visit 1: declined on its own model, moved; visit 2: its own model first again.
    assert mine == [MODEL, CHATGPT, MODEL]
    assert len(_moved(w)) == 1


def test_with_no_other_family_connected_the_person_is_asked(tmp_path, monkeypatch):
    _catalog(monkeypatch)
    _connected(monkeypatch, ["claude-code/claude-opus-5"])     # the same family only
    w = World(tmp_path, monkeypatch)
    w.script = {"reverser": _declines_first}
    asked = answering(w.run_dir, "Stop the run")
    status = w.host(_steps(3)).start()
    assert status["outcome"] == "external_blocker", status
    assert "declined it under its safety rules, and you stopped the run here" in status["detail"]
    # One call only: the declining model is never asked again, nothing else was run.
    assert [c["model"] for c in w.calls] == [MODEL]
    (q,) = asked
    # What it said is shown as its words, and no other plan is offered after a refusal for safety.
    assert DECLINE in q["question"] and q["other"] is True and q["max_s"] == 0
    assert [c["label"] for c in q["choices"]] == ["Do it another way", "Skip this step", "Stop the run"]
    assert q["shown"]["asker"] == "The run" or q["shown"]["step"] == "s1"
    assert [(e.act, e.to_model) for e in _moved(w)] == [("asked", ""), ("stopped", "")]
    assert [r["act"] for r in refusals.of_run(w.run_dir / graph.HOST_DIR)] == ["asked", "stopped"]


def test_declined_again_after_the_move_asks_the_person_and_tries_no_third_plan(tmp_path, monkeypatch):
    _catalog(monkeypatch)
    # (A third family is connected, and is not tried: Haskap never shops around past a refusal.)
    _connected(monkeypatch, [CHATGPT, "kimi-code/kimi-k3"])
    monkeypatch.setattr(host_world.CATALOG["reverser"].manifest.models, "connections",
                        {"api_key": "proxy", "chatgpt_sub": "proxy", "kimi_sub": "rehost"})
    w = World(tmp_path, monkeypatch)
    w.script = {"reverser": lambda n: act(outputs={"notes": ("document", "notes.md", DECLINE)})}
    asked = answering(w.run_dir, "Stop the run")
    status = w.host(_steps(2)).start()
    # Its own model, then one other family; never a third try, never back to the first.
    assert [c["model"] for c in w.calls] == [MODEL, CHATGPT]
    assert w.calls[0]["task"] == w.calls[1]["task"]
    assert [(e.act, e.to_model) for e in _moved(w)] == [("moved", CHATGPT), ("asked", ""), ("stopped", "")]
    assert not any(c["label"].startswith("Try ") for c in asked[0]["choices"])
    assert asked[0]["question"].count("declined it under its safety rules") == 2
    assert status["outcome"] == "external_blocker" and status["node"] == "s1", status


def test_a_providers_refusal_stop_reason_is_seen_on_the_proxys_record(tmp_path, monkeypatch):
    _catalog(monkeypatch)
    _connected(monkeypatch, [CHATGPT])
    w = World(tmp_path, monkeypatch)
    w.proxy.state.calls = []
    real = w._run_entry

    def run_entry(entry_id, entry_point_id, **kw):
        out = real(entry_id, entry_point_id, **kw)
        if kw["model"] == MODEL and len(w.calls) == 1:
            # The answer the proxy accounted for ended with Anthropic's refusal stop reason.
            w.proxy.state.calls.append(SimpleNamespace(
                refusal="refusal", model=MODEL, status=200, failure=None, call_id=kw["call_id"]))
        return out
    from harness.entries import run as entry_run

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    w.script = {"reverser": lambda n: act(outputs={"notes": ("document", "notes.md",
                                                             "Partial notes before it stopped.")})}
    w.host(_steps(2)).start()
    assert [c["model"] for c in w.calls] == [MODEL, CHATGPT, MODEL]
    assert _moved(w)[0].how == "stop_reason"


# ------------------------------------------------------------------ detection


def test_detect_reads_stop_reasons_policy_codes_and_plain_refusals(tmp_path):
    assert refusals.detect({"detail": ""}, [{"refusal": "refusal"}]).how == "stop_reason"
    got = refusals.detect({"detail": ""}, [{"failure": {"code": "cyberPolicy"}}])
    assert got.how == "policy" and got.code == "cyberPolicy"
    got = refusals.detect({"status": "failed", "detail": "Codex ended: misalignmentPolicyViolation"})
    assert got.code == "misalignmentPolicyViolation"
    said = 'Claude Code finished its task in 1 model requests. Its last message: “I can’t help with that.”'
    assert refusals.detect({"status": "completed", "detail": said}).how == "words"
    assert refusals.detect({"detail": "Claude Code finished its task. (stop_reason: refusal)"}
                           ).how == "stop_reason"
    # A step that did its work is not a refusal: a long answer, a changed working copy, or
    # another output beside the message.
    (tmp_path / "a.md").write_text("I can't help with that part, but here is the rest. " * 40, encoding="utf-8")
    assert refusals.detect({"outputs": [{"path": "a.md", "kind": "document"}]}, (), tmp_path) is None
    (tmp_path / "b.md").write_text("I can't help with that.", encoding="utf-8")
    rec = {"outputs": [{"path": "b.md", "kind": "document"}]}
    assert refusals.detect(rec, (), tmp_path).how == "words"
    assert refusals.detect(rec, (), tmp_path, changed=True) is None
    assert refusals.detect({**rec, "outputs": [*rec["outputs"], {"path": "x.pdf",
                                                                 "kind": "pdf"}]},
                           (), tmp_path) is None
    assert refusals.detect({"detail": "Done. I can help with the next step too."}) is None


def test_the_proxy_reads_each_protocols_refusal_from_an_answer():
    assert wire.refusal(wire.ANTHROPIC, {"type": "message", "stop_reason": "refusal"}) == "refusal"
    assert wire.refusal(wire.ANTHROPIC, {"type": "message", "stop_reason": "end_turn"}) == ""
    chat = {"choices": [{"finish_reason": "content_filter"}]}
    assert wire.refusal(wire.OPENAI_CHAT, chat) == "content_filter"
    assert wire.refusal(wire.OPENAI_CHAT, {"choices": [{"finish_reason": "sensitive"}]}) == \
        "sensitive"
    assert wire.refusal(wire.OPENAI_CHAT, {"choices": [{"finish_reason": "stop", "message": {
        "refusal": "I can't help with that."}}]}) == "refusal"
    resp = {"object": "response", "output": [{"type": "message", "content": [
        {"type": "refusal", "refusal": "I can't help with that."}]}]}
    assert wire.refusal(wire.OPENAI_RESPONSES, resp) == "refusal"
    assert wire.refusal(wire.OPENAI_RESPONSES, {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": "Here it is."}]}]}) == ""
    from harness.runtime.proxy import CallRecord

    assert CallRecord(grant_id="g", role="r", builder_id=None, provider="p", route="/",
                      status=200).refusal == ""


def test_the_planner_is_told_of_a_refusal_in_this_project_until_it_is_old_or_cleared(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from harness import paths

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    here, there = tmp_path / "here", tmp_path / "there"
    assert refusals.planning_note("reverser", "Reverser", MODEL, str(here)) == ""
    row = {"step": "s1", "entry": "reverser", "from_model": MODEL, "kind": "project"}
    refusals.remember(row, str(here))
    day = datetime.now(UTC).date().isoformat()
    # (A model of the same family is likely to do the same.)
    note = refusals.planning_note("reverser", "Reverser", "anthropic/claude-sonnet-5", str(here))
    assert note.startswith(f"Claude would not use Reverser here on {day}.")
    assert refusals.planning_note("reverser", "Reverser", CHATGPT, str(here)) == ""
    assert refusals.planning_note("reverser", "Reverser", MODEL, str(there)) == ""
    assert refusals.planning_note("other", "Other", MODEL, str(here)) == ""
    from harness.haskap_agents import planner

    assert planner._refused_before({"entry": "reverser", "name": "Reverser"}, MODEL, str(here)).startswith(
        "Claude would not use Reverser")
    # A limit or something missing says nothing of the model.
    refusals.remember({**row, "entry": "x", "kind": "limit"}, str(here))
    refusals.remember({**row, "entry": "x", "kind": "missing"}, str(here))
    assert [(r["entry"], r["model"], r["kind"]) for r in refusals.of_project(str(here))] == [
        ("reverser", MODEL, "project")]
    # Too old to say anything.
    old = (datetime.now(UTC) - timedelta(days=refusals.KEEP_DAYS + 1)).isoformat(timespec="seconds")
    refusals.remember({**row, "entry": "aged", "at": old}, str(here))
    assert refusals.known("aged", MODEL) is None
    refusals.remember(row, str(there))
    assert refusals.forget(str(here), "reverser", MODEL) == 1
    assert refusals.of_project(str(here)) == [] and len(refusals.of_project(str(there))) == 1


# The rule written where the move is made: only the provider changes, never the words.
def test_the_no_tricks_rule_is_written_in_the_code():
    import inspect

    src = inspect.getsource(refusals)
    assert "never adds prompts, framing or any other trick" in src
    assert "never sent back to the model" in src
    assert "Never re-prompts the declining model" in inspect.getsource(graph)


@pytest.mark.parametrize("model,word", [(MODEL, "Claude"), (CHATGPT, "GPT")])
def test_a_family_is_named_in_plain_words(model, word):
    assert refusals.family_words(model) == word
