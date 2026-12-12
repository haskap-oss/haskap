# tests/host/test_step_refusals.py
# Purpose: Checks how Haskap handles a model declining a run step under its own safety rules
#   (harness.host.refusals, harness.host.graph._run_entry), offline with stand-in providers
#   (tests/host/host_world.py): a declined step is said in the run's Chat and moved, that step
#   alone, to a connected provider of another model family, recorded in Activity and the run's
#   record; the later steps stay on the model the person chose; a later visit of the step asks
#   its own model first again; with no other family connected the step stops with what to do;
#   the declining model is never asked again with other words. Also the detection itself (a
#   provider's refusal stop reason, a policy code, a plain "I can't help with that"), the
#   proxy's reading of an answer's refusal (harness.providers.wire.refusal) and the planning
#   note of an entry declined before.
# Used by: pytest.

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.host import graph, refusals
from harness.host import workflow as hw
from harness.providers import wire
from harness.record import events
from tests.host import host_world
from tests.host.host_world import MODEL, World, act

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
    assert moved.words.startswith("Claude declined s1 (its safety rules). Moving it to ")
    assert "on your ChatGPT plan" in moved.words
    (row,) = refusals.of_run(w.run_dir / graph.HOST_DIR)
    assert (row["step"], row["from_model"], row["to_model"]) == ("s1", MODEL, CHATGPT)
    assert row["reason"] == "its answer declined the step instead of doing it"
    results = w.host(_steps(4)).results()
    assert results["s1"]["model"] == CHATGPT and results["s1"]["moved"]["from_model"] == MODEL
    assert all(results[f"s{k}"]["model"] == MODEL for k in (2, 3, 4))
    # The run's Chat and Activity show it (the live signals the run page reads).
    from harness.entries import signals

    live = [e for e in signals.stream(w.run_dir)["events"] if e.get("control") == "model_moved"]
    assert len(live) == 1 and live[0]["kind"] == "control" and "Claude declined" in live[0]["text"]
    from harness.ui import host_runs

    assert any("Claude declined s1" in e["text"] for e in host_runs.events_of(w.run_dir))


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


def test_with_no_other_family_connected_the_step_stops_and_says_so(tmp_path, monkeypatch):
    _catalog(monkeypatch)
    _connected(monkeypatch, ["claude-code/claude-opus-5"])     # the same family only
    w = World(tmp_path, monkeypatch)
    w.script = {"reverser": _declines_first}
    status = w.host(_steps(3)).start()
    assert status["outcome"] == "external_blocker", status
    assert "No provider of another model family than Claude is connected" in status["detail"]
    assert "connect another plan in Model providers" in status["detail"]
    # One call only: the declining model is never asked again, nothing else was run.
    assert [c["model"] for c in w.calls] == [MODEL]
    (moved,) = _moved(w)
    assert moved.to_model == "" and "the step has stopped" in moved.words
    (row,) = refusals.of_run(w.run_dir / graph.HOST_DIR)
    assert row["to_model"] == ""


def test_declined_again_after_the_move_stays_the_steps_failure(tmp_path, monkeypatch):
    _catalog(monkeypatch)
    _connected(monkeypatch, [CHATGPT])
    w = World(tmp_path, monkeypatch)
    w.script = {"reverser": lambda n: act(outputs={"notes": ("document", "notes.md", DECLINE)})}
    status = w.host(_steps(2)).start()
    # Its own model, then one other family; never a third try, never back to the first, and
    # the run stops there, saying so.
    assert [c["model"] for c in w.calls] == [MODEL, CHATGPT]
    assert [e.to_model for e in _moved(w)] == [CHATGPT, ""]
    assert status["outcome"] == "external_blocker" and status["node"] == "s1", status
    assert status["detail"].startswith("GPT declined s1 (its safety rules). It was already "
                                       "moved here from Claude")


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
            w.proxy.state.calls.append({"refusal": "refusal", "model": MODEL})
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


def test_the_alternative_is_another_family_on_a_connection_the_entry_works_on():
    m = SimpleNamespace(models=SimpleNamespace(connections={"api_key": "proxy",
                                                            "chatgpt_sub": "unsupported",
                                                            "kimi_sub": "rehost"}))
    got, why = refusals.alternative(MODEL, m, pool=["anthropic/claude-sonnet-5"],
                                    connected=["claude-code/claude-opus-5", CHATGPT,
                                               "kimi-code/kimi-k3"])
    assert got == "kimi-code/kimi-k3" and not why
    got, why = refusals.alternative(MODEL, m, connected=[CHATGPT])
    assert got == "" and "another model family than Claude" in why


def test_the_planner_is_told_of_an_entry_its_model_declined_before(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    assert refusals.planning_note("reverser", "Reverser", MODEL) == ""
    refusals.remember(tmp_path / "host", {"step": "s1", "entry": "reverser", "visit": 1,
                                          "from_model": MODEL, "to_model": CHATGPT,
                                          "reason": "r", "how": "words", "code": ""})
    note = refusals.planning_note("reverser", "Reverser", "anthropic/claude-sonnet-5")
    assert note.startswith("Claude declined Reverser once before (its safety rules).")
    assert refusals.planning_note("reverser", "Reverser", CHATGPT) == ""
    from harness.haskap_agents import planner

    assert planner._refused_before({"entry": "reverser", "name": "Reverser"}, MODEL) == note
    assert json.loads((tmp_path / "host" / refusals.RECORD).read_text(encoding="utf-8"))[0]["step"] == "s1"


# The rule written where the move is made: only the provider changes, never the words.
def test_the_no_tricks_rule_is_written_in_the_code():
    import inspect

    src = inspect.getsource(refusals)
    assert "never adds prompts, framing or any other trick" in src
    assert "never sent back to the model" in src
    assert "Never re-prompts the declining model" in inspect.getsource(graph)


@pytest.mark.parametrize("model,word", [(MODEL, "Claude"), (CHATGPT, "GPT")])
def test_the_announcement_names_the_family_in_plain_words(model, word):
    assert refusals.words("s2", model, why_none="None").startswith(f"{word} declined s2")
