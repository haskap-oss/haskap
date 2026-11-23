# tests/host/test_mixed_model_steps.py
# Purpose: Checks that a plan mixing models runs each step on a model its agent can use
#   (harness.host.step_model, harness.host.graph._run_entry): a Codex-like step (OpenAI's
#   Responses API) on a Claude run runs on the connected ChatGPT model, said in the run's Chat,
#   while a step that can use the run's model stays on it; with no model it can use, the step
#   is tried as given (its entry says why it cannot).
# Used by: pytest. Offline, with stand-in providers (tests/host/host_world.py).

from __future__ import annotations

from types import SimpleNamespace

from harness.host import step_model
from harness.host import workflow as hw
from harness.record import events
from tests.host import host_world
from tests.host.host_world import MODEL, World, act

CHATGPT = "chatgpt/gpt-6.1-sol"


def _entry(monkeypatch, eid, protocol, connections):
    m = SimpleNamespace(id=eid, name=eid.title(), kind="own-client", summary=f"{eid} works",
                        graph=None,
                        entry_points=[host_world._point("solve", ("notes", "document", False,
                                                                  "notes.md"))],
                        models=SimpleNamespace(protocol=protocol, connections=connections))
    monkeypatch.setitem(host_world.CATALOG, eid, SimpleNamespace(id=eid, manifest=m))
    return m


def _plan():
    nodes = [{"id": "s1", "type": "entry", "entry": "writer", "entry_point": "solve",
              "task": "Write it."},
             {"id": "s2", "type": "entry", "entry": "coder", "entry_point": "solve",
              "task": "Code it."}]
    return {"format": hw.FORMAT, "name": "mixed", "start": "s1", "nodes": nodes,
            "edges": [{"from": "s1", "to": "s2"}, {"from": "s2", "to": "end"}]}


def _done(n):
    return act(outputs={"notes": ("document", "notes.md", f"Done part {n}, written up in full.")})


def _setup(tmp_path, monkeypatch, connected):
    from harness.haskap_agents import hosting

    _entry(monkeypatch, "writer", "anthropic-messages",
           {"api_key": "proxy", "claude_sub": "native", "chatgpt_sub": "rehost"})
    # An agent whose manifest marks API keys unsupported (only its own plan): on the run's
    # Anthropic key it cannot run at all, so its step moves to a model it can use. (Every
    # pairing a manifest declares runs as declared: Haskap's proxy translates the protocol.)
    coder = _entry(monkeypatch, "coder", "openai-responses",
                   {"api_key": "unsupported", "chatgpt_sub": "native"})
    monkeypatch.setattr(hosting, "connected_refs", lambda *a, **k: list(connected))
    w = World(tmp_path, monkeypatch)
    w.script = {"writer": _done, "coder": _done}
    return w, coder


def test_each_step_runs_on_a_model_its_agent_can_use(tmp_path, monkeypatch):
    w, coder = _setup(tmp_path, monkeypatch, [CHATGPT])
    assert not step_model.speaks(coder, MODEL) and step_model.speaks(coder, CHATGPT)
    status = w.host(_plan()).start()
    assert status["outcome"] == "completed", status
    assert [c["model"] for c in w.calls] == [MODEL, CHATGPT]
    (moved,) = [e for e in w.events() if isinstance(e, events.HostStepMoved)]
    assert (moved.node, moved.from_model, moved.to_model, moved.how) == ("s2", MODEL, CHATGPT,
                                                                         "model")
    assert "cannot use" in moved.words and "so this step runs on" in moved.words


def test_with_nothing_it_can_use_the_step_is_tried_as_given(tmp_path, monkeypatch):
    w, _coder = _setup(tmp_path, monkeypatch, [])
    w.host(_plan()).start()
    assert [c["model"] for c in w.calls][:1] == [MODEL]
    assert all(c["model"] == MODEL for c in w.calls)
    assert not [e for e in w.events() if isinstance(e, events.HostStepMoved)]


def test_a_step_set_to_a_model_its_agent_cannot_use_moves_too(tmp_path, monkeypatch):
    # Spread models (or the plan) set the Codex-like step to the Claude model: it still runs on
    # one it can use.
    w, _coder = _setup(tmp_path, monkeypatch, [CHATGPT])
    plan = _plan()
    plan["nodes"][1]["model"] = MODEL
    status = w.host(plan).start()
    assert status["outcome"] == "completed", status
    assert [c["model"] for c in w.calls] == [MODEL, CHATGPT]


def test_a_second_model_that_is_no_longer_connected_is_not_chosen(monkeypatch):
    m = SimpleNamespace(models=SimpleNamespace(protocol="none", connections={}))
    monkeypatch.setattr(step_model, "_route_available", lambda route: False)
    assert step_model.alternative(m, pool=["gone/model"], connected=[CHATGPT]) == CHATGPT
    monkeypatch.setattr(step_model, "_route_available", lambda route: True)
    assert step_model.alternative(m, pool=["gone/model"], connected=[CHATGPT]) == "gone/model"
