# tests/record/test_approve_everything.py
# Purpose: Checks durable Approve everything decisions, scoped host proxies and install pauses.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.record import interruptions
from harness.runtime import run_python, terminal_net


def _approve(run, made, action=interruptions.APPROVE_ONCE):
    return interruptions.decide(run, request_id=made["id"], request_sha256=made["sha256"],
                                action=action, key="person-tab")


@pytest.mark.parametrize("kind", ["download", "install", "host", "handoff"])
def test_once_run_and_declined_decisions_are_durable(tmp_path, kind):
    kwargs = {"kind": kind, "agent": "builder-a", "question": f"Approve this {kind}?"}
    with pytest.raises(interruptions.PersonPaused) as caught:
        interruptions.require_approval(tmp_path, key="one", **kwargs)
    made = caught.value.request
    assert made["options"] == list(interruptions.APPROVAL_OPTIONS)
    _approve(tmp_path, made)
    assert interruptions.require_approval(tmp_path, key="one", **kwargs)["allowed"]
    with pytest.raises(interruptions.PersonPaused):
        interruptions.require_approval(tmp_path, key="two", **kwargs)

    second = interruptions.pending(tmp_path)[0]
    _approve(tmp_path, second, interruptions.APPROVE_RUN)
    assert interruptions.require_approval(tmp_path, key="three", **kwargs)["allowed"]

    declined = interruptions.request(
        tmp_path, agent="builder-a", conversation_id="other", question="Decline this?",
        kind="approval", approval_kind=kind, details={"approval_key": "declined"},
        request_id="declined-action")
    _approve(tmp_path, declined, interruptions.DECLINE)
    with pytest.raises(interruptions.ApprovalDeclined):
        interruptions.require_approval(tmp_path, key="declined", **kwargs)


def test_host_run_approval_is_for_that_host_only(tmp_path):
    kwargs = {"kind": "host", "agent": "builder-a", "question": "Connect?",
              "run_scope": "key"}
    with pytest.raises(interruptions.PersonPaused) as caught:
        interruptions.require_approval(tmp_path, key="example.test:443", **kwargs)
    _approve(tmp_path, caught.value.request, interruptions.APPROVE_RUN)
    assert interruptions.require_approval(tmp_path, key="example.test:443", **kwargs)["allowed"]
    with pytest.raises(interruptions.PersonPaused):
        interruptions.require_approval(tmp_path, key="other.test:443", **kwargs)


def test_each_agent_call_gets_its_own_host_approval_proxy(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    with terminal_net.approve_everything(first, "builder-a"):
        one = terminal_net.proxy()
        with pytest.raises(interruptions.PersonPaused) as caught:
            one.connect("pypi.org", 443)
        one.paused = caught.value
        with pytest.raises(interruptions.PersonPaused):
            terminal_net.raise_if_paused()
        import http.client
        from urllib.parse import urlsplit

        proxy_url = urlsplit(one.url)
        connection = http.client.HTTPConnection(proxy_url.hostname, proxy_url.port, timeout=2)
        connection.request("CONNECT", "pypi.org:443")
        response = connection.getresponse()
        assert response.status == 403
        response.read()
        connection.close()
        with pytest.raises(interruptions.PersonPaused):
            terminal_net.raise_if_paused()
    with terminal_net.approve_everything(second, "builder-b"):
        two = terminal_net.proxy()
        assert two is not one
        assert two.approval["run_dir"] == str(second)
        assert terminal_net.raise_if_paused() is None


def test_open_terminal_uses_public_approval_proxy_and_install_commands_pause(tmp_path):
    with terminal_net.approve_everything(tmp_path, "builder-a"):
        mode = terminal_net.MODE.set(terminal_net.OPEN)
        try:
            assert terminal_net.confine_env(terminal_net.OPEN).startswith("public=")
            assert terminal_net.proxy().public
        finally:
            terminal_net.MODE.reset(mode)
        with pytest.raises(interruptions.PersonPaused) as caught:
            terminal_net.require_command_approval("python -m pip install example")
        _approve(tmp_path, caught.value.request)
        terminal_net.require_command_approval("python -m pip install example")
        terminal_net.require_command_approval("printf 'pip install is only text'")


def test_declared_install_pauses_before_uv_and_run_approval_covers_changes(
        tmp_path, monkeypatch):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "requirements.txt").write_text("example==1\n")
    place = tmp_path / "environment"
    monkeypatch.setattr(run_python, "current", lambda: SimpleNamespace(place=place))
    monkeypatch.setattr(run_python, "_installed", {})
    monkeypatch.setattr(run_python, "_uv", lambda: None)
    monkeypatch.setattr(run_python, "identity", lambda _rp: {})
    monkeypatch.setattr(run_python, "note_changes", lambda *_a, **_kw: None)
    approval = {"run_dir": str(tmp_path), "agent": "builder-a"}
    with pytest.raises(interruptions.PersonPaused) as caught:
        run_python.install_declared(tree, tree_kind="candidate", approval=approval)
    _approve(tmp_path, caught.value.request, interruptions.APPROVE_RUN)
    (tree / "requirements.txt").write_text("example==2\n")
    out = run_python.install_declared(tree, tree_kind="candidate", approval=approval)
    assert out == {"outcome": "failed", "detail": "uv is not installed"}


def test_research_handoff_uses_its_effective_interrupts(tmp_path):
    from harness.loop import engine

    phase = SimpleNamespace(index=0, blueprint="implement", name="Build", steps=None,
                            handoff={"from": "prepare", "artifacts": [
                                {"artifact": "plan", "into": "plan"}]})
    config = SimpleNamespace(effective_agent_settings={
        "research": {"interrupts": "approve_all"}})
    ticket = SimpleNamespace(id="ticket", evaluator=None)
    audit = SimpleNamespace(record=lambda _event: None, dir=tmp_path)
    kwargs = {"phases": [phase], "known": None, "done_docs": {}, "plan_handed": {"approaches": []},
              "dirs": [tmp_path], "run_dir": tmp_path, "audit": audit, "ticket": ticket,
              "config": config}
    with pytest.raises(interruptions.PersonPaused) as caught:
        engine._handoff_for(phase, **kwargs)
    assert caught.value.request["agent"] == "research"
    _approve(tmp_path, caught.value.request)
    handed, stop = engine._handoff_for(phase, **kwargs)
    assert stop == "" and handed["from"]["blueprint"] == "prepare"
