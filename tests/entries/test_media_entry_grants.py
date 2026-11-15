# tests/entries/test_media_entry_grants.py
# Purpose: The entry framework's side of the media connection: a manifest's ``media``
#   section (only services Haskap declares, each once); a run minting one grant per media
#   service (OpenAI's allowed image generation only), handing the tokens to the adapter in
#   RunContext.media_tokens, opening the proxy relay even for an entry that calls no model,
#   keeping every grant alive and revoking them all at the end; support refusing an entry
#   whose media connection is not usable, with the proxy's own reason; and a run pinning
#   the media prices of the entries its definition names.
# Used by: pytest (scripts/run_tests.py collects it). Nothing is jailed or sent: the
#   broker's launch is replaced by a stand-in that records what it was asked.

from __future__ import annotations

import shutil

import pytest
import yaml

from harness.entries import install, manifest, support, upstream
from harness.entries import run as entry_run
from harness.entries.contract import LaunchPlan, Outcome
from harness.providers import media
from harness.runtime import dispatch_gate, proxy
from tests.entries.test_manifest_and_registry import COMMIT, _m


def test_a_manifest_names_only_media_services_haskap_declares():
    m = manifest.EntryManifest.model_validate(_m(media={"services": ["fal", "openai"]}))
    assert m.media.services == ("fal", "openai")
    assert manifest.EntryManifest.model_validate(_m()).media.services == ()
    with pytest.raises(ValueError, match="not media services Haskap connects to"):
        manifest.EntryManifest.model_validate(_m(media={"services": ["midjourney"]}))
    with pytest.raises(ValueError, match="names a service twice"):
        manifest.EntryManifest.model_validate(_m(media={"services": ["fal", "fal"]}))


class _Recorder:
    # A runner that records its context and asks for nothing to be started.
    ctx = None

    def prepare(self, ctx):
        _Recorder.ctx = ctx
        return LaunchPlan(argv=("/usr/bin/true",), env={}, chdir=ctx.workspace)

    def interpret(self, ctx, returncode, outputs, problems):
        return Outcome(status="completed" if returncode == 0 else "failed")


@pytest.fixture
def co(tmp_path, monkeypatch):
    from harness.paths import harness_root

    co = tmp_path / "co"
    ad = co / "adapters" / "studio_adapter"
    ad.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["studio"]}))
    data = _m(id="studio", source__path="upstream/studio",
              media={"services": ["fal", "openai"]},
              models={"protocol": "none",
                      "connections": dict.fromkeys(manifest.CONNECTIONS, "unsupported")})
    (ad / "manifest.yaml").write_text(yaml.safe_dump(data))
    src = co / "upstream" / "studio"
    src.mkdir(parents=True)
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-14")
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path / "inst")
    monkeypatch.setattr(support, "media_refusal", lambda m: "")
    return co


def test_a_run_mints_one_grant_per_media_service_and_revokes_them_all(co, tmp_path,
                                                                       monkeypatch):
    seen = {}

    def launch(request, broker_path, keepalive, grant_id, controls, timeout, emit,
               also=None, hold=None, browser=None, stop_when=None):
        seen.update(request=request, grant_id=grant_id)
        # The wait loop keeps every grant alive through the one it names.
        assert keepalive.extend(grant_id, 120)
        return {"event": "exited", "returncode": 0}

    monkeypatch.setattr(entry_run, "_launch_and_wait", launch)
    state = proxy.ProxyState({}, generations={})
    run = tmp_path / "run"
    (run / "ws").mkdir(parents=True)
    outcome = entry_run.run_entry(
        "studio", "run", proxy_state=state, proxy_port=1, provider="openai",
        workspace=run / "ws", outputs_dir=run / "out", scratch=run / "scratch", inputs={},
        connection="claude_sub", model="", checker=None, broker_path="/nowhere",
        tmp=tmp_path, base=co, call_id="call-1", runner=_Recorder())
    assert outcome.status == "completed"
    tokens = _Recorder.ctx.media_tokens
    assert sorted(tokens) == ["fal", "openai"] and _Recorder.ctx.proxy_token == ""
    grants = {s: state.grant_for(t) for s, t in tokens.items()}
    assert grants["fal"].adapter == "fal" and grants["fal"].hosted_tools == frozenset()
    assert grants["openai"].hosted_tools == frozenset({media.IMAGE_PERMISSION})
    assert all(g.entry_id == "studio" and g.call_id == "call-1" for g in grants.values())
    assert all(state.refusal_of(g) == "grant revoked" for g in grants.values())
    # An entry that calls no model still gets the proxy relay for its media services.
    assert seen["request"]["proxy_socket"].startswith("/tmp/")
    assert seen["grant_id"] in {g.grant_id for g in grants.values()}


def test_support_refuses_an_entry_whose_media_connection_is_not_usable(monkeypatch):
    m = manifest.EntryManifest.model_validate(
        _m(media={"services": ["elevenlabs"]}))
    monkeypatch.setattr(dispatch_gate, "decide", lambda route, **kw: dispatch_gate.Decision(
        False, route, code=dispatch_gate.DISCONNECTED, reason="ElevenLabs is not connected"))
    why = support.refusal(m, "api_key")
    assert why == f"{m.name} needs the elevenlabs media connection: ElevenLabs is not connected"
    assert support.media_needs(m) == {"elevenlabs": why}
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda route, **kw: dispatch_gate.Decision(True, route))
    assert support.refusal(m, "api_key") == "" and support.media_needs(m) == {"elevenlabs": ""}


def test_a_run_pins_the_media_prices_of_the_entries_its_definition_names(monkeypatch):
    from types import SimpleNamespace

    from harness import cli
    from harness.entries import registry

    with_media = SimpleNamespace(manifest=manifest.EntryManifest.model_validate(
        _m(media={"services": ["fal"], "models": ["fal/fal-ai/flux/dev"]})))
    services = SimpleNamespace(manifest=manifest.EntryManifest.model_validate(
        _m(media={"services": ["elevenlabs", "replicate"]})))
    plain = SimpleNamespace(manifest=manifest.EntryManifest.model_validate(_m()))
    monkeypatch.setattr(registry, "entries", lambda base=None: {
        "a": with_media, "b": services, "c": plain})
    definition = {"steps": [{"entry": "a"}, {"nested": [{"entry": "b"}]}, {"entry": "c"},
                            {"entry": "unknown"}]}
    assert cli._entry_media(definition) == ("elevenlabs", "fal/fal-ai/flux/dev", "replicate")
    assert cli._entry_media({"steps": [{"agent": "x"}]}) == ()
    assert cli._entry_media(None) == ()
