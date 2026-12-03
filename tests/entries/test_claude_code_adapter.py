# tests/entries/test_claude_code_adapter.py
# Purpose: Checks the Claude Code entry: a proprietary program listed without a copy of its
#   source, pinned by its binary (its version must be the pinned toolchain's); on a Claude
#   plan it is the plan's own client, reached through an allow-list gate to Anthropic alone
#   with its own sign-in in its sandbox, which the broker binds for it and for no other
#   entry; on an API key through Haskap's proxy with the run's grant token.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py claude-code.

from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

import pytest

from harness.entries import broker, manifest, registry, support


def _entry():
    return registry.entries().get("claude-code")


def _doc(**over) -> dict:
    doc = _entry().manifest.model_dump(by_alias=True)
    for k, v in over.items():
        doc[k] = v
    return doc


def test_it_is_listed_without_a_source_copy_and_pinned_by_its_binary():
    e = _entry()
    assert e.source_dir is None and e.manifest.source is None
    assert e.manifest.upstream.commit == "" and e.manifest.pin == e.manifest.upstream.tag
    assert e.source_refusal() == ""


def test_its_version_must_be_the_pinned_binarys(monkeypatch):
    from harness.entries import install

    monkeypatch.setattr(install, "declared_version", lambda t: "9.9.9")
    assert "tested with" in _entry().source_refusal()


def test_only_a_proprietary_binary_may_have_no_source():
    doc = _doc()
    doc["upstream"] = {**doc["upstream"], "licence": "MIT"}
    with pytest.raises(ValueError, match="only a proprietary program"):
        manifest.EntryManifest.model_validate(doc)
    doc = _doc()
    doc["upstream"] = {**doc["upstream"], "tag": ""}
    with pytest.raises(ValueError, match="pinned version"):
        manifest.EntryManifest.model_validate(doc)


def test_on_a_claude_plan_it_is_the_plans_own_client_through_a_gate():
    m = _entry().manifest
    assert support.refusal(m, "claude_sub") == ""
    assert support.refusal(m, "api_key") == ""
    assert support.NATIVE_WAY["claude_sub"] == "gate"
    assert set(support.NATIVE_HOSTS["claude_sub"]) >= {"api.anthropic.com"}
    assert m.sandbox.signin == "claude-code"
    # On the ChatGPT plan it is not the plan's client: it is re-hosted there instead.
    assert m.models.connections["chatgpt_sub"] == "rehost"
    assert support.refusal(m, "chatgpt_sub") == ""


# The broker binds a plan's sign-in folder only for an entry whose manifest keeps that
# sign-in, and only when the run asks for it; any other entry asking to write there is
# refused.
@pytest.mark.parametrize("signin,asked,ok", [("claude-code", True, True),
                                             ("claude-code", False, False),
                                             ("", True, False)])
def test_the_broker_binds_the_sign_in_only_for_its_own_client(tmp_path, monkeypatch, signin,
                                                              asked, ok):
    from harness.entries import install
    from harness.subscription import claude_code

    signin_dir = tmp_path / "claude-config"
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (signin_dir, inst, ws, ptmp):
        d.mkdir(parents=True)
    (ptmp / "relay.sock").touch()
    fake = SimpleNamespace(
        id="x", source_dir=None, adapter_dir=tmp_path,
        manifest=SimpleNamespace(name="X", sandbox=SimpleNamespace(signin=signin)))
    monkeypatch.setattr(registry, "get", lambda i, base=None: fake)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    monkeypatch.setattr(claude_code, "config_dir", lambda profile=None: signin_dir)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "x", "signin": asked, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws), str(signin_dir)]}}
    if ok:
        cmd, _env, _tok = b.command(req)
        if sys.platform == "darwin":
            # Granted writable in the jail's Seatbelt policy, at the place it really is.
            assert (f'(allow file-write* (subpath {json.dumps(os.path.realpath(signin_dir))}))'
                    in cmd[2])
        else:
            assert str(signin_dir) in cmd
    else:
        with pytest.raises(broker.Refused, match="may not write"):
            b.command(req)


# The Mac app lives at "/Applications/Haskap OSS.app": the meter hook's command line keeps a
# folder with a space in it as one argument, so Claude Code's hooks find their script.
def test_the_meter_hook_survives_a_folder_with_a_space(tmp_path):
    import shlex

    from adapters.claude_code_adapter import runner
    from harness.entries import meter_service

    shared = tmp_path / "Haskap OSS.app" / "injail"
    hooks = runner._meter_hooks(shared)
    for entries in hooks.values():
        for e in entries:
            for h in e["hooks"]:
                argv = shlex.split(h["command"])
                assert argv[:2] == ["/usr/bin/python3", "-I"]
                assert argv[2] == str(shared / runner.METER_HOOK)
                assert argv[3] == str(meter_service.SOCKET_INSIDE)
