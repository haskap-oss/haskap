# tests/providers/test_api_credentials.py
# Purpose: Checks API credentials beyond the key: regions, account
#   identifiers, isolation between keys, and the refusals a person can act on.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/providers/test_catalogue_refresh.py imports RESPONSES and _post.
#
# What the providers document (read 2026-10-10):
# - Moonshot's and Z.ai's international and China platforms are separate
#   accounts and keys ("Mixing keys across platforms returns 401"): a key is
#   saved with its region and sent to that region's endpoint only (the GLM
#   Coding Plan's by its runtime, the GLM API's by the egress proxy).
# - OpenAI's OpenAI-Organization / OpenAI-Project and Anthropic's
#   anthropic-workspace-id are optional identifiers saved beside the key and
#   sent as those headers to that provider only.
# - A GLM Coding Plan key never goes to Z.ai's pay-as-you-go endpoint, which
#   gets the GLM API key only; a Kimi Code membership key never goes to the Kimi Platform;
#   no key goes to another provider or follows a redirect.
# - Each documented refusal is its own kind with its own recovery.
# Everything runs through the production path (provider_keys, the egress
# proxy, limits.classify_http, accounts.routes) against loopback stand-ins;
# nothing reaches a provider. Keys are fake.

from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.agents import chain
from harness.providers import accounts, connections, limits
from harness.runtime import provider_keys as pk
from harness.runtime import proxy as proxy_mod
from harness.runtime.proxy import Proxy
from harness.subscription import classify, claude_code, glm_coding, zai_gate
from tests.support import kimi_standin, provider_standin, zai_standin

OPENAI_KEY = provider_standin.GOOD["openai"]
ANTHROPIC_KEY = provider_standin.GOOD["anthropic"]
CN_KIMI_KEY = "sk-kimi-china-platform-standin-0003"
CODING_KEY = "zai-coding-plan-standin-key-0000000004"


# Provides tmp_path as the working directory with the provider key variables
# unset; function scope.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "KIMI_API_KEY", "ZAI_API_KEY",
                 "ZAI_CODING_API_KEY", "KIMI_CODE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


# Provides the OpenAI and Anthropic API stand-in as the proxy's upstreams and
# the endpoints override; shuts it down afterwards. Function scope.
@pytest.fixture
def apis(here, monkeypatch):
    srv = provider_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", srv.base + "/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", srv.base)
    monkeypatch.setenv(pk.ENDPOINTS_ENV, provider_standin.endpoints(srv))
    yield srv
    srv.shutdown()
    srv.server_close()


# Provides Kimi Platform's international and China site stand-ins, each
# accepting only its own keys, as the Kimi and Kimi Code upstreams; shuts them
# down afterwards. Function scope.
@pytest.fixture
def kimi_sites(here, monkeypatch):
    world, china = kimi_standin.start(), kimi_standin.start()
    china.platform_key = CN_KIMI_KEY
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", world.base + "/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi:cn", china.base + "/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", world.base + "/coding/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code:cn", china.base + "/coding/v1")
    monkeypatch.setenv(pk.ENDPOINTS_ENV, json.dumps({"kimi": world.base, "kimi:cn": china.base}))
    yield world, china
    for s in (world, china):
        s.shutdown()
        s.server_close()


# Provides Z.ai's pay-as-you-go API stand-ins on the international and China
# sites, where nothing may arrive; shuts them down afterwards. Function scope.
@pytest.fixture
def zai_sites(here, monkeypatch):
    world, china = zai_standin.start(), zai_standin.start(key="zai-china-standin-key-000000000005")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "glm", world.base)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "glm:cn", china.base)
    yield world, china
    for s in (world, china):
        s.release.set()
        s.shutdown()
        s.server_close()


# Posts `body` as JSON with the bearer token and extra headers; returns the
# status and the JSON answer.
def _post(base: str, path: str, token: str, body: dict, headers: dict | None = None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


# Sends one request through a run's egress proxy on `adapter`; returns the
# status and the call's recorded failure (or None).
def _call(adapter: str, secrets: dict, path: str, body: dict, tmp_path,
          headers: dict | None = None):
    p = Proxy(secrets, log_path=tmp_path / f"proxy-{adapter}.jsonl", run_id="run-cred").start()
    try:
        token, _ = p.state.mint(role="builder", adapter=adapter, call_id="call-1")
        status, _ = _post(p.base_url, path, token, body, headers)
        return status, p.state.failure_for("call-1")
    finally:
        p.stop()


RESPONSES = ("/responses", {"model": "gpt-5.6-terra", "input": "hi", "max_output_tokens": 50})
MESSAGES = ("/v1/messages", {"model": "claude-sonnet-5", "max_tokens": 50,
                             "messages": [{"role": "user", "content": "hi"}]})
KIMI_CHAT = ("/chat/completions", {"model": "kimi-k3", "max_tokens": 50,
                                   "messages": [{"role": "user", "content": "hi"}]})
GLM_CHAT = ("/chat/completions", {"model": "glm-5.3", "max_tokens": 50,
                                  "messages": [{"role": "user", "content": "hi"}]})


# ------------------------------------------------------------------ identifiers


# OpenAI's organization and project and Anthropic's workspace identifiers are
# sent only to their own provider (an agent's own OpenAI-Organization header
# is dropped, Anthropic's beta header passed to Anthropic only), and the free
# model list is read with them too.
def test_openai_and_anthropic_identifiers_go_to_their_own_provider_only(apis, tmp_path):
    pk.save("openai", OPENAI_KEY, ids={"organization": "org-standin1", "project": "proj_standin1"})
    pk.save("anthropic", ANTHROPIC_KEY, ids={"workspace": "wrkspc_standin1"})
    secrets = {"OPENAI_API_KEY": OPENAI_KEY, "ANTHROPIC_API_KEY": ANTHROPIC_KEY}
    assert _call("openai", secrets, *RESPONSES, tmp_path)[0] == 200
    # A client's own identity headers are not passed on; Anthropic's feature
    # header is, to Anthropic only.
    assert _call("anthropic", secrets, *MESSAGES, tmp_path,
                 headers={"anthropic-beta": "context-1m-2025-08-07",
                          "OpenAI-Organization": "org-from-the-agent"})[0] == 200
    sent = {p["provider"]: p["headers"] for p in apis.posts}
    assert sent["openai"]["openai-organization"] == "org-standin1"
    assert sent["openai"]["openai-project"] == "proj_standin1"
    assert "anthropic-workspace-id" not in sent["openai"]
    assert sent["anthropic"]["anthropic-workspace-id"] == "wrkspc_standin1"
    assert sent["anthropic"]["anthropic-beta"] == "context-1m-2025-08-07"
    assert sent["anthropic"]["anthropic-version"] == "2023-06-01"
    assert not {"openai-organization", "openai-project"} & set(sent["anthropic"])
    # The free model list is read with the same identifiers.
    pk.refresh_models("openai")
    got = [{k.lower(): v for k, v in s["headers"].items()} for s in apis.seen
           if s["path"] == "/v1/models"]
    assert got and got[-1].get("openai-organization") == "org-standin1"


# Identifiers are checked before saving: a header injection, an identifier the
# provider does not take, or a region for OpenAI is refused and nothing saved.
def test_identifiers_are_checked_before_they_are_saved_and_only_where_they_apply(here):
    with pytest.raises(pk.KeyError_):
        pk.save("openai", OPENAI_KEY, ids={"organization": "org with\r\nInjected: header"})
    with pytest.raises(pk.KeyError_):
        pk.save("anthropic", ANTHROPIC_KEY, ids={"organization": "org-x"})
    with pytest.raises(pk.KeyError_):
        pk.save("openai", OPENAI_KEY, region="cn")
    assert pk.saved_key("OPENAI_API_KEY") is None and pk.saved_key("ANTHROPIC_API_KEY") is None


# A refused OpenAI organization or project is its own AUTH failure with its own
# reason on the route; saving the same key without it clears the rejection.
@pytest.mark.parametrize("ids,setup,code", [
    ({"organization": "org-wrong"}, {"orgs": {"org-standin1"}}, "openai_organization"),
    ({"project": "proj_other"}, {"project": "proj_standin1"}, "openai_project_mismatch"),
])
def test_a_refused_openai_organization_or_project_is_its_own_recovery(apis, tmp_path, ids,
                                                                       setup, code):
    for k, v in setup.items():
        setattr(apis, k, v)
    pk.save("openai", OPENAI_KEY, ids=ids)
    status, failure = _call("openai", {"OPENAI_API_KEY": OPENAI_KEY}, *RESPONSES, tmp_path)
    assert status == 401 and failure.kind == classify.AUTH and failure.code == code
    assert chain.note_refusal("openai", chain.cause_of(failure))
    route = accounts.routes()["openai"]
    assert route.state == "rejected" and route.reason == pk.REJECTION_REASONS[code]
    # Correcting the identifier with the same key clears what the wrong one found.
    pk.save("openai", OPENAI_KEY, ids={})
    assert accounts.routes()["openai"].state != "rejected"
    assert _call("openai", {"OPENAI_API_KEY": OPENAI_KEY}, *RESPONSES, tmp_path)[0] == 200


# An Anthropic key that needs a workspace, or names an unknown one, is refused
# with its own code and the card says what to add; the right workspace works.
def test_an_anthropic_key_without_its_workspace_says_to_add_the_workspace(apis, tmp_path):
    apis.identity_key, apis.workspaces = True, {"wrkspc_standin1"}
    pk.save("anthropic", ANTHROPIC_KEY)
    secrets = {"ANTHROPIC_API_KEY": ANTHROPIC_KEY}
    status, failure = _call("anthropic", secrets, *MESSAGES, tmp_path)
    assert (status, failure.kind, failure.code) == (400, classify.AUTH,
                                                    "anthropic_workspace_required")
    # The model-list read finds the same, and the card says what to add.
    pk.refresh_models("anthropic")
    assert accounts.routes()["anthropic"].reason == pk.REJECTION_REASONS[
        "anthropic_workspace_required"]
    pk.save("anthropic", ANTHROPIC_KEY, ids={"workspace": "wrkspc_unknown"})
    status, failure = _call("anthropic", secrets, *MESSAGES, tmp_path)
    assert (status, failure.code) == (404, "anthropic_workspace_not_found")
    pk.save("anthropic", ANTHROPIC_KEY, ids={"workspace": "wrkspc_standin1"})
    assert _call("anthropic", secrets, *MESSAGES, tmp_path)[0] == 200
    assert accounts.routes()["anthropic"].state != "rejected"


# ------------------------------------------------------------------ regions


# A China Kimi Platform key goes to the China site only, for requests and for
# its model list.
def test_a_kimi_platform_key_goes_to_its_own_regions_endpoint_only(kimi_sites, tmp_path):
    world, china = kimi_sites
    pk.save("kimi", CN_KIMI_KEY, region="cn")
    assert _call("kimi", {"KIMI_API_KEY": CN_KIMI_KEY}, *KIMI_CHAT, tmp_path)[0] == 200
    assert [s for s in world.seen if s["method"] == "POST"] == []
    assert [s["headers"]["Authorization"] for s in china.seen if s["method"] == "POST"] == [
        "Bearer " + CN_KIMI_KEY]
    # Its model list is the China site's too.
    assert pk.refresh_models("kimi")["state"] == "accepted"
    assert [s for s in world.seen if s["method"] == "GET"] == []


# A key saved for the wrong region is refused there (AUTH, with what to check),
# nothing goes to the other site, and saving it with its own region works.
def test_a_key_saved_for_the_wrong_region_is_refused_there_and_says_to_check_the_region(
        kimi_sites, tmp_path):
    _, china = kimi_sites
    pk.save("kimi", CN_KIMI_KEY)                      # made in China, saved as international
    status, failure = _call("kimi", {"KIMI_API_KEY": CN_KIMI_KEY}, *KIMI_CHAT, tmp_path)
    assert status == 401 and failure.kind == classify.AUTH
    assert [s for s in china.seen if s["method"] == "POST"] == [], "nothing went to the other site"
    assert failure.view()["explained"], "a refused Kimi key comes with what to check"
    chain.note_refusal("kimi", chain.cause_of(failure))
    assert accounts.routes()["kimi"].reason == pk.rejection_reason("kimi")
    pk.save("kimi", CN_KIMI_KEY, region="cn")         # the same key, its own region
    assert accounts.routes()["kimi"].state != "rejected"
    assert _call("kimi", {"KIMI_API_KEY": CN_KIMI_KEY}, *KIMI_CHAT, tmp_path)[0] == 200


# The China GLM Coding Plan runs Claude Code against open.bigmodel.cn's coding
# endpoint only: the profile's gate reaches that host and refuses api.z.ai.
def test_the_coding_plan_runs_against_its_regions_coding_endpoint_and_host_only(here):
    pk.save("glm-coding", CODING_KEY, region="cn")
    assert glm_coding.region() == "cn"
    profile = claude_code.glm_coding_profile(glm_coding.region())
    assert profile.endpoint == "https://open.bigmodel.cn/api/anthropic"
    assert profile.allowed_hosts == ("open.bigmodel.cn",)
    assert claude_code.env(profile, net={"socket": "x", "ca": None})[
        "ANTHROPIC_BASE_URL"] == profile.endpoint
    pk.save("glm-coding", CODING_KEY)
    assert claude_code.glm_coding_profile(glm_coding.region()) is claude_code.GLM_CODING
    # The gate of the China profile reaches its host and refuses Z.ai's.
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    gate = zai_gate.Gate(profile.allowed_hosts,
                         resolve=lambda host, port: listener.getsockname())
    try:
        for host in ("api.z.ai", "open.bigmodel.cn"):
            c = socket.socket(socket.AF_UNIX)
            c.connect(str(gate.path))
            c.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
            c.recv(200)
            c.close()
        assert gate.refused() == ["api.z.ai:443"] and gate.reached() == ["open.bigmodel.cn:443"]
    finally:
        gate.close()
        listener.close()


# Regions are shown and asked only where they apply (the GLM Coding Plan, the
# GLM API and Kimi Platform), identifiers only for OpenAI and Anthropic, none
# for the sign-ins, and no key appears in the cards.
def test_a_region_is_shown_and_asked_only_where_it_applies(here):
    pk.save("glm-coding", "zai-china-standin-key-000000000005", region="cn")
    pk.save("openai", OPENAI_KEY, ids={"project": "proj_standin1"})
    entries = {r["id"]: r for c in connections.cards() for r in c["routes"]}
    assert {g["id"] for g in entries["glm"]["key_options"]["regions"]} == {"global", "cn"}
    assert entries["glm"]["key_options"]["region_note"] == connections.CHINA_PRICES, \
        "the China platform's own prices are said"
    assert entries["glm-coding"]["key_options"]["region"] == "cn"
    assert {g["id"] for g in entries["glm-coding"]["key_options"]["regions"]} == {"global", "cn"}
    assert not entries["glm-coding"]["key_options"]["region_note"], "a plan has no prices to differ"
    assert {g["id"] for g in entries["kimi"]["key_options"]["regions"]} == {"global", "cn"}
    assert "ids" not in entries["kimi"]["key_options"]
    assert "regions" not in entries["openai"]["key_options"]
    assert {f["name"]: f["value"] for f in entries["openai"]["key_options"]["ids"]} == {
        "organization": "", "project": "proj_standin1"}
    assert [f["name"] for f in entries["anthropic"]["key_options"]["ids"]] == ["workspace"]
    assert "key_options" not in entries["chatgpt"] and "key_options" not in entries["claude-code"]
    assert OPENAI_KEY not in json.dumps(entries)


# The providers guide names each Region choice as the card shows it (label and the host where
# its keys are made) and the host its requests are sent to; the Kimi Platform's Help names
# the same consoles.
def test_the_guide_names_each_region_as_the_card_shows_it_and_where_requests_go(here):
    from pathlib import Path
    from urllib.parse import urlsplit

    from harness import providers

    root = Path(__file__).resolve().parents[2]
    guide = " ".join((root / "docs" / "models" / "providers.md").read_text().split())
    help_text = (root / "harness" / "ui" / "index.html").read_text()
    entries = {r["id"]: r for c in connections.cards() for r in c["routes"]}
    for route in ("kimi", "glm-coding", "glm"):
        adapter = providers.adapter(route)
        for shown in entries[route]["key_options"]["regions"]:
            assert f"{shown['label']} ({shown['host']})" in guide, (route, shown)
            assert urlsplit(adapter.endpoint(shown["id"])).hostname in guide, (route, shown)
    kimi_consoles = [g["host"] for g in entries["kimi"]["key_options"]["regions"]]
    assert kimi_consoles == ["platform.kimi.ai", "platform.kimi.com"]
    assert f"Settings: `{kimi_consoles[0]}`, or `{kimi_consoles[1]}` for China" in help_text


# A key's settings reach a sandboxed process only for that key: the handoff
# carries a fingerprint and region (no key), and another key's value gets
# none.
def test_settings_reach_a_sandboxed_process_for_their_own_key_only(here, monkeypatch):
    pk.save("kimi", CN_KIMI_KEY, region="cn")
    handed = pk.handoff({"KIMI_API_KEY": CN_KIMI_KEY, "OPENAI_API_KEY": OPENAI_KEY})
    assert json.loads(handed) == {"KIMI_API_KEY": {"fingerprint": pk.fingerprint(CN_KIMI_KEY),
                                                   "region": "cn"}}
    assert CN_KIMI_KEY not in handed
    monkeypatch.setenv("HASKAP_SANDBOX", "1")
    monkeypatch.setenv(pk.SETTINGS_ENV, handed)
    assert pk.settings_for_value("KIMI_API_KEY", CN_KIMI_KEY) == {"region": "cn"}
    assert pk.settings_for_value("KIMI_API_KEY", "sk-some-other-kimi-key-000000") == {}


# ------------------------------------------------------------------ isolation


# Boundary: Z.ai's pay-as-you-go endpoint. A Coding Plan grant is refused with
# 403 on every path; a GLM API grant reaches the endpoint with the GLM API key
# only, never the Coding Plan's, and only on its own protocol; the China site
# receives nothing.
def test_the_coding_plan_key_never_reaches_the_pay_as_you_go_endpoint(zai_sites, tmp_path):
    world, china = zai_sites
    pk.save("glm-coding", CODING_KEY)
    secrets = {"ZAI_API_KEY": world.key, "ZAI_CODING_API_KEY": CODING_KEY}
    for path, body in (GLM_CHAT, MESSAGES):
        assert _call("glm-coding", secrets, path, body, tmp_path)[0] == 403, path
    assert world.requests == []
    assert _call("glm", secrets, *MESSAGES, tmp_path)[0] == 403, "not its protocol"
    assert _call("glm", secrets, *GLM_CHAT, tmp_path)[0] == 200
    assert [p["key"] for p in world.posts] == [world.key]
    assert china.requests == []
    assert world.wrong_keys == [] and china.wrong_keys == []


# The Coding Plan key cannot be saved as the GLM API key, and a Kimi Platform
# key cannot be saved as the Kimi Code key, shared or not.
def test_the_coding_plan_key_is_never_the_glm_api_key_and_kimi_keys_never_cross(here):
    pk.save("glm-coding", CODING_KEY)
    for shared in (False, True):
        with pytest.raises(pk.KeyError_):
            pk.save("glm", CODING_KEY, shared=shared)
    assert pk.saved_key("ZAI_API_KEY") is None, "never billed to the balance"
    assert pk.saved_key("ZAI_CODING_API_KEY") == CODING_KEY
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    with pytest.raises(pk.KeyError_):
        pk.save("kimi-code", kimi_standin.PLATFORM_KEY, shared=True)
    assert pk.saved_key("KIMI_CODE_API_KEY") is None


# A Kimi Code key goes to the coding endpoint and the Kimi Platform key to the
# platform's, each with its own key, and the China site gets nothing (the
# membership-key policy rule is stubbed out to test only the routing).
def test_a_kimi_code_key_goes_to_its_coding_endpoint_and_never_the_platform(kimi_sites,
                                                                          tmp_path, monkeypatch):
    from harness.providers import route_policy

    world, china = kimi_sites
    # Whether Haskap may use the membership key at all is the policy's
    # (route_policy); here only where it would be sent.
    monkeypatch.setattr(route_policy, "restriction", lambda route, mode="": None)
    pk.save("kimi-code", kimi_standin.CODE_KEY)
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    secrets = {"KIMI_CODE_API_KEY": kimi_standin.CODE_KEY, "KIMI_API_KEY": kimi_standin.PLATFORM_KEY}
    _call("kimi-code", secrets, "/chat/completions",
          {"model": "kimi-for-coding", "messages": [{"role": "user", "content": "hi"}]}, tmp_path)
    _call("kimi", secrets, *KIMI_CHAT, tmp_path)
    posts = [(s["path"], s["headers"]["Authorization"]) for s in world.seen if s["method"] == "POST"]
    assert posts == [("/coding/v1/chat/completions", "Bearer " + kimi_standin.CODE_KEY),
                     ("/v1/chat/completions", "Bearer " + kimi_standin.PLATFORM_KEY)]
    assert china.seen == []


# Stand-in upstream that answers every request with a 302 to its `to` server.
class _Redirector(BaseHTTPRequestHandler):
    # Turns off request logging.
    def log_message(self, *a):
        return

    # Answers 302 to the same path on the target server.
    def do_POST(self):
        self.send_response(302)
        self.send_header("Location", self.server.to + self.path)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST


# Stand-in that records each request's headers and answers 200 {}.
class _Recorder(BaseHTTPRequestHandler):
    # Turns off request logging.
    def log_message(self, *a):
        return

    # Records the headers and answers 200 with {}.
    def do_POST(self):
        self.server.got.append(dict(self.headers))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_GET = do_POST


# Boundary: redirects. A provider answer redirecting elsewhere is not followed
# with the key, for a model request (502) or the model list (unavailable); the
# redirect target receives nothing.
def test_a_redirect_is_never_followed_with_a_key(here, monkeypatch, tmp_path):
    rec = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    rec.got = []
    red = ThreadingHTTPServer(("127.0.0.1", 0), _Redirector)
    red.to = f"http://127.0.0.1:{rec.server_address[1]}"
    for s in (rec, red):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{red.server_address[1]}"
        monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", base + "/v1")
        monkeypatch.setenv(pk.ENDPOINTS_ENV, json.dumps({"openai": base}))
        pk.save("openai", OPENAI_KEY)
        status, _ = _call("openai", {"OPENAI_API_KEY": OPENAI_KEY}, *RESPONSES, tmp_path)
        assert status == 502
        assert pk.refresh_models("openai")["state"] == "unavailable"
        assert rec.got == [], "the key followed a redirect"
    finally:
        for s in (rec, red):
            s.shutdown()
            s.server_close()


# ------------------------------------------------------------------ failures


# Each documented OpenAI and Anthropic refusal is classified to its own kind,
# code and problem, keeps a stated reset, and (unless a rate or outage) says
# what it is.
@pytest.mark.parametrize("name,adapter,kind,code,problem", [
    ("openai_bad_key", "openai", classify.AUTH, "openai_invalid_key", "key_rejected"),
    ("openai_no_credits", "openai", classify.EXHAUSTED, "openai_insufficient_quota", "balance"),
    ("openai_quota", "openai", classify.EXHAUSTED, "openai_insufficient_quota", "balance"),
    ("openai_spend_limit", "openai", classify.EXHAUSTED, "openai_spend_limit", "balance"),
    ("openai_rate", "openai", classify.RATE_UNKNOWN, "openai_rate_limit", "rate"),
    ("openai_model", "openai", classify.UNSUPPORTED, "openai_model_not_found", "unsupported"),
    ("openai_verify", "openai", classify.UNSUPPORTED, "openai_verification_required",
     "unsupported"),
    ("openai_country", "openai", classify.REFUSED, "openai_unsupported_region", "refused"),
    ("anthropic_bad_key", "anthropic", classify.AUTH, "anthropic_invalid_key", "key_rejected"),
    ("anthropic_credit", "anthropic", classify.EXHAUSTED, "anthropic_credit_balance", "balance"),
    ("anthropic_billing", "anthropic", classify.EXHAUSTED, "anthropic_credit_balance", "balance"),
    ("anthropic_own_limit", "anthropic", classify.EXHAUSTED, "anthropic_usage_limit", "balance"),
    ("anthropic_spend_cap", "anthropic", classify.EXHAUSTED, "anthropic_spend_cap", "balance"),
    ("anthropic_rate", "anthropic", classify.RATE_UNKNOWN, "anthropic_rate_limit", "rate"),
    ("anthropic_model", "anthropic", classify.UNSUPPORTED, "anthropic_model_not_found",
     "unsupported"),
    ("anthropic_permission", "anthropic", classify.REFUSED, "anthropic_permission", "refused"),
    ("anthropic_overloaded", "anthropic", classify.OUTAGE, "anthropic_overloaded", "outage"),
])
def test_each_documented_refusal_is_its_own_kind_with_its_own_recovery(apis, tmp_path, name,
                                                                       adapter, kind, code,
                                                                       problem):
    reply = provider_standin.DOCUMENTED[name]
    apis.script = lambda provider, body, n: reply
    secrets = {"OPENAI_API_KEY": OPENAI_KEY, "ANTHROPIC_API_KEY": ANTHROPIC_KEY}
    path, body = RESPONSES if adapter == "openai" else MESSAGES
    status, failure = _call(adapter, secrets, path, body, tmp_path)
    assert status == reply["status"]
    assert (failure.kind, failure.code) == (kind, code)
    assert chain.problem_of(adapter, chain.cause_of(failure)) == problem
    if reply.get("headers"):
        assert failure.reset_at is not None, "the provider's reset is kept"
    if kind not in (classify.RATE_UNKNOWN, classify.OUTAGE):
        assert failure.view()["explained"] or failure.label != classify.LABELS[kind], \
            "a refusal a person acts on says what it is"


# Z.ai's documented error codes keep their documented kinds, the 1113 balance
# code differing between the API and the Coding Plan.
@pytest.mark.parametrize("code,route,kind,recorded", [
    ("1000", "glm", classify.AUTH, "zai_auth_failed"),
    ("1113", "glm", classify.EXHAUSTED, "zai_no_balance_api"),
    ("1113", "glm-coding", classify.EXHAUSTED, "zai_no_balance_plan"),
    ("1309", "glm-coding", classify.AUTH, "zai_plan_expired"),
    ("1311", "glm-coding", classify.UNSUPPORTED, "zai_plan_model"),
    ("1211", "glm", classify.UNSUPPORTED, "zai_unknown_model"),
    ("1302", "glm", classify.LIMITED, "zai_rate_limit"),
    ("1310", "glm-coding", classify.EXHAUSTED, "zai_weekly_limit"),
])
def test_zai_codes_keep_their_documented_kinds(code, route, kind, recorded):
    f = limits.classify_http(route, 429 if code not in ("1000", "1211") else 401,
                             {"error": {"code": code, "message": "x"}})
    assert (f.kind, f.code) == (kind, recorded)


# Kimi Platform's balance refusal (exhausted, "balance") and its model refusal
# (unsupported) are distinct.
def test_kimi_platform_balance_and_model_refusals_are_distinct(kimi_sites, tmp_path):
    world, _ = kimi_sites
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    secrets = {"KIMI_API_KEY": kimi_standin.PLATFORM_KEY}
    world.platform_mode = "balance"
    status, failure = _call("kimi", secrets, *KIMI_CHAT, tmp_path)
    assert (status, failure.kind) == (429, classify.EXHAUSTED)
    assert chain.problem_of("kimi", chain.cause_of(failure)) == "balance"
    world.platform_mode = "ok"
    path, body = KIMI_CHAT
    status, failure = _call("kimi", secrets, path, {**body, "model": "kimi-k9"}, tmp_path)
    assert (status, failure.kind) == (404, classify.UNSUPPORTED)
