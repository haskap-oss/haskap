# tests/journeys/test_demo_isolation.py
# Purpose: Checks that the demo and the test stand-ins never use real credentials or
#   contact real endpoints.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Dummy secrets are first planted in every normal credential source: the
# environment the demo inherits, and the configuration's saved provider keys
# and GitHub token. Then the stand-in UI starts as the demo starts it. Nothing
# it shows, checks or gives its children may be one of them; Check access
# reaches only the local provider stand-in; and a configuration pointed at a
# real provider by mistake sends nothing.

from __future__ import annotations

import json
import os
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.runtime import confine
from harness.runtime.provider_keys import fingerprint
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin

ROOT = Path(__file__).resolve().parents[2]

# Each ends with a marker that appears nowhere else, so even a masked form
# (its last characters) would be found.
EXPORTED = {"ANTHROPIC_API_KEY": "sk-ant-api03-planted-export-000000000000000000000PLB1",
            "OPENAI_API_KEY": "sk-proj-planted-export-00000000000000000000000000PLB2",
            "GEMINI_API_KEY": "AIzaPlantedExport000000000000000000000PLB3",
            "GITHUB_TOKEN": "ghp_plantedexport00000000000000000PLB4"}
SAVED = {"anthropic": "sk-ant-api03-planted-saved-0000000000000000000000000PLC1",
         "openai": "sk-proj-planted-saved-00000000000000000000000000000PLC2"}
TOKEN = "ghp_plantedsaved000000000000000000000PLC4"
PLANTED = [*EXPORTED.values(), *SAVED.values(), TOKEN]
MARKERS = [v[-4:] for v in PLANTED]
FINGERPRINTS = {fingerprint(v) for v in PLANTED}


# Makes socket.create_connection record and refuse every connection to an address other
# than loopback, whatever opened it.
# Returns: The list that collects the refused addresses.
def _no_external(monkeypatch) -> list:
    import socket

    real, attempts = socket.create_connection, []

    # Refuses a non-loopback address with OSError after recording it; passes loopback to
    # the real create_connection.
    def guarded(address, *a, **kw):
        if address[0] not in ("127.0.0.1", "localhost", "::1"):
            attempts.append(address)
            raise OSError(f"test: an external connection to {address[0]} was attempted")
        return real(address, *a, **kw)
    monkeypatch.setattr(socket, "create_connection", guarded)
    return attempts


# Starts a local HTTP server that answers every GET and POST with a 307 redirect to `to`
# plus the request path.
# Returns: (server, its base URL, the list of (method, path) it received).
# Side effects: Starts a daemon thread; the caller shuts the server down.
def _redirector(to: str):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    hits = []

    # Request handler that records each request and redirects it.
    class H(BaseHTTPRequestHandler):
        # Silences the default request log.
        def log_message(self, *a):
            pass

        # Records the request and answers 307 with the redirect target.
        def _go(self):
            hits.append((self.command, self.path))
            self.send_response(307)
            self.send_header("Location", to + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()
        do_GET = do_POST = _go

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", hits


# Fills every normal source of a real credential with dummies: saved provider keys and
# GitHub token under scratch XDG directories, and exported variables.
# Returns: The key store path, its bytes as written, and the token path.
# Side effects: Changes the working directory and environment through monkeypatch.
def _plant(tmp_path, monkeypatch) -> dict:
    from harness import paths
    from harness.runtime import provider_keys

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    real = tmp_path / "real-home"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(real / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(real / "state"))
    for pid, key in SAVED.items():
        provider_keys.save(pid, key)
    paths.token_path().parent.mkdir(parents=True, exist_ok=True)
    paths.token_path().write_text(TOKEN)
    for k, v in EXPORTED.items():
        monkeypatch.setenv(k, v)
    store = paths.provider_keys_path()
    return {"store": store, "store_bytes": store.read_bytes(), "token": paths.token_path()}


# Asserts that text holds no planted secret and no planted marker (the last four
# characters of each).
def _no_planted(text: str, where: str) -> None:
    for v in PLANTED:
        assert v not in text, f"a planted secret in {where}"
    for m in MARKERS:
        assert m not in text, f"part of a planted secret ({m}) in {where}"


# Function-scoped fixture: planted credentials plus the stand-in UI started as the demo
# starts it, with the stand-in GitHub token selected.
# Returns: (the UI dict, the _plant() result plus the real GitHub transport).
# Side effects: Shuts down the UI and the provider stand-in and removes the switch
#   directory afterwards.
@pytest.fixture
def isolated(tmp_path, monkeypatch):
    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support import standin

    planted = _plant(tmp_path, monkeypatch)
    # The stand-in replaces GitHub's transport; the real one is kept to test
    # its guard, and put back afterwards.
    planted["real_transport"] = gh_client.urllib_transport
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("isolation", tmp_path.name)
    ui = standin.start_ui(tmp_path / "data", switches, scenario="walkthrough")
    auth.save_token(standin.TOKEN)
    assert ui["state"].github_select(standin.FULL)["ok"]
    yield ui, planted
    ui["httpd"].shutdown()
    ui["httpd"].server_close()
    ui["isolation"]["provider_standin"].shutdown()
    shutil.rmtree(switches, ignore_errors=True)


# The Model providers data holds no planted secret or key-file path, the model list
# reaches the local stand-in with its dummy key, and the planted key store and token are
# unchanged.
def test_the_stand_in_shows_and_uses_only_its_own_dummy_keys(isolated):
    ui, planted = isolated
    st = ui["state"]
    listing = st.providers()
    _no_planted(json.dumps(listing), "the Model providers data")
    # The page is told neither where the key file is nor a variable's name.
    from harness.paths import provider_keys_path

    assert str(provider_keys_path()) not in json.dumps(listing)
    assert {p["id"]: p["connected"] for p in listing["providers"]} == {
        "anthropic": True, "openai": True, "chatgpt": False, "claude-code": False, "kimi": False,
        "kimi-code": False, "glm-coding": False, "openrouter": False,
        # The media providers (harness.providers.media), with no key here.
        "elevenlabs": False, "fal": False, "replicate": False}, "the GLM API is no longer listed"
    # Reading the model list reaches the local provider stand-in, with the dummy key.
    stand_in = ui["isolation"]["provider_standin"]
    from tests.support import provider_standin

    r = st.provider_models("anthropic")
    _no_planted(json.dumps(r), "the model list's answer")
    assert r["ok"] and r["state"] == "accepted"
    [seen] = stand_in.seen
    headers = {k.lower(): v for k, v in seen["headers"].items()}
    assert headers.get("x-api-key") == provider_standin.GOOD["anthropic"]
    _no_planted(json.dumps(stand_in.seen), "what the local stand-in received")
    # The GitHub token is the stand-in's, not the exported or saved one.
    from harness.github import auth

    token, source = auth.load_token()
    assert token not in PLANTED and source == "file"
    # The real configuration was read by nobody and changed by nothing.
    assert planted["store"].read_bytes() == planted["store_bytes"]
    assert planted["token"].read_text() == TOKEN


# With configuration pointing at the real provider, the access check, the model proxy
# (403) and the GitHub client each refuse without opening an external connection.
def test_a_real_endpoint_by_mistake_is_never_contacted(isolated, monkeypatch):
    from harness.github import client as gh_client
    from harness.runtime import provider_keys
    from harness.runtime import proxy as proxy_mod

    _ui, planted = isolated
    assert gh_client.urllib_transport is not planted["real_transport"], "the stand-in's is in use"
    sent = _no_external(monkeypatch)
    monkeypatch.setenv(provider_keys.ENDPOINTS_ENV, json.dumps({"anthropic": "https://api.anthropic.com"}))
    r = provider_keys.refresh_models("anthropic")
    assert r["state"] == "unavailable" and r["check"]["endpoint"].startswith("GET https://api.anthropic.com")
    assert "only reaches local stand-ins" in r["check"]["detail"]
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "sk-ant-standin-not-a-key-0000"}).start()
    try:
        token, _ = p.state.mint(role="spec")
        req = urllib.request.Request(p.base_url + "/v1/messages", method="POST",
                                     data=json.dumps({"model": "claude-sonnet-5", "max_tokens": 10,
                                                      "messages": []}).encode(),
                                     headers={"x-api-key": token, "Content-Type": "application/json"})
        import http.client
        from urllib.parse import urlsplit

        u = urlsplit(p.base_url)
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
        conn.request("POST", "/v1/messages", body=req.data, headers=dict(req.header_items()))
        status = conn.getresponse().status
    finally:
        p.stop()
    assert status == 403
    with pytest.raises(gh_client.GitHubError, match="only reaches local stand-ins"):
        planted["real_transport"]("GET", "https://api.github.com/user", {}, None)
    assert sent == []


# The Model providers page and HTML show no planted secret, and a conversation turn's
# own process holds none (by fingerprints the stand-in model reports).
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
def test_the_page_and_the_processes_it_starts_hold_no_planted_secret(isolated, tmp_path):
    from harness.decide import spec_session
    from tests.support.browser import Page

    ui, _ = isolated
    st = ui["state"]
    # Somewhere the turn can write from inside its sandbox (its /tmp is private,
    # and of the saved records it sees only its own): its own spec run.
    os.environ["HASKAP_JOURNEY_KEY_REPORT"] = str(Path(st.runs_root) / "{run}" / "keys-held.json")
    _, s = st.open_conversation("Count a partial last page in total_pages", "trial", "req-isolation")
    for _ in range(240):
        v = st.session_view(spec_session.load(st.tickets_root, s["session_id"]))
        if not v["in_flight"] and v["turns"] and v["turns"][-1]["who"] != "human":
            break
        time.sleep(0.5)
    assert v["turns"][-1]["who"] == "spec", v["turns"]
    run_id = spec_session.load(st.tickets_root, s["session_id"]).run_ids[-1]
    held = json.loads((Path(st.runs_root) / run_id / "keys-held.json").read_text())
    assert set(held.values()).isdisjoint(FINGERPRINTS), "the conversation's process held a planted secret"
    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, ui)
        text = page.js("location.hash = '#settings/providers';"
                       " await until(() => document.getElementById('provider-openai'), 15000);"
                       " return document.body.innerText")
        html = page.js("return document.documentElement.outerHTML")
    finally:
        page.close()
    _no_planted(text, "the Model providers page")
    _no_planted(html, "the page's HTML")


# The CLI's credential loading, as each conversation turn and run does it, yields only
# stand-in keys and no planted secret.
def test_a_stand_in_process_loads_only_its_own_dummy_keys(isolated):
    from harness import cli
    from harness.runtime import credentials
    from tests.support import provider_standin

    cli.load_credentials()
    for name, pid in (("ANTHROPIC_API_KEY", "anthropic"), ("OPENAI_API_KEY", "openai")):
        assert credentials.secret_for(name) in (provider_standin.GOOD[pid], "sk-standin-not-a-key")
    assert credentials.secret_for("GEMINI_API_KEY") is None
    _no_planted(json.dumps(credentials.snapshot()), "the CLI's credential store")


EXTERNAL = "http://192.0.2.10:8080"     # TEST-NET-1: an address that is not this machine


# A redirect from a local server to an external address is refused by the access check
# (redirect_refused), the model proxy (502) and the GitHub client, and no connection
# leaves the machine.
def test_a_local_stand_in_cannot_redirect_a_request_elsewhere(isolated, monkeypatch):
    from harness.runtime import provider_keys
    from harness.runtime import proxy as proxy_mod

    _ui, planted = isolated
    attempts = _no_external(monkeypatch)
    srv, local, hits = _redirector(EXTERNAL)
    try:
        monkeypatch.setenv(provider_keys.ENDPOINTS_ENV, json.dumps({"anthropic": local}))
        r = provider_keys.refresh_models("anthropic")
        assert r["state"] == "unavailable" and r["check"]["code"] == "redirect_refused", r
        monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", local)
        p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "sk-ant-standin-not-a-key-0000"}).start()
        try:
            token, _ = p.state.mint(role="spec")
            req = urllib.request.Request(p.base_url + "/v1/messages", method="POST",
                                         data=json.dumps({"model": "claude-sonnet-5", "max_tokens": 10,
                                                          "messages": []}).encode(),
                                         headers={"x-api-key": token, "Content-Type": "application/json"})
            try:
                status = urllib.request.urlopen(req, timeout=20).status
            except urllib.error.HTTPError as exc:
                status = exc.code
        finally:
            p.stop()
        assert status == 502, "the redirect was not followed"
        from harness.github import client as gh_client

        with pytest.raises(gh_client.GitHubError, match="only reaches local stand-ins"):
            planted["real_transport"]("GET", local + "/user", {}, None)
    finally:
        srv.shutdown()
        srv.server_close()
    assert len(hits) == 3, "each request reached the local server, which redirected it"
    assert attempts == [], "no redirect was followed off the machine"


# With HTTP(S)_PROXY set to an external address, a local-only request for 127.0.0.1
# still goes straight to 127.0.0.1.
def test_a_proxy_setting_does_not_take_a_local_request_elsewhere(isolated, monkeypatch):
    ui, _ = isolated
    attempts = _no_external(monkeypatch)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, EXTERNAL)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    r = ui["state"].provider_models("openai")
    assert r["ok"] and r["state"] == "accepted"
    assert attempts == []
