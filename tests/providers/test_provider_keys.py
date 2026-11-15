# tests/providers/test_provider_keys.py
# Purpose: Checks provider keys: one service, a stated order of use, free
#   checks, and no secret in any answer, page or record.
# Used by: pytest (scripts/run_tests.py collects it); its _call helper is
#   imported by tests/providers/test_availability_words.py,
#   test_card_details_ui.py, test_provider_cards_ui.py,
#   test_provider_disconnect.py and test_runtime_readiness_ui.py, and 5 other
#   test modules (tests/subscriptions, tests/troubleshooting, tests/ui);
#   tests/providers/test_provider_status_writes.py imports GOOD, here and stand_in.
#
# Dummy keys and a local stand-in for the providers' model lists
# (tests/support/provider_standin.py). No request leaves this machine.

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from harness.paths import provider_keys_path
from harness.providers import accounts
from harness.runtime import credentials
from harness.runtime import provider_keys as pk
from tests.support import provider_standin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

WRONG = "sk-ant-standin-wrong-key-00000009"
GOOD = provider_standin.GOOD["anthropic"]


# Provides the provider model-list stand-in, named in the endpoints override;
# shuts it down afterwards. Function scope.
@pytest.fixture
def stand_in(monkeypatch):
    srv = provider_standin.start()
    monkeypatch.setenv(pk.ENDPOINTS_ENV, provider_standin.endpoints(srv))
    yield srv
    srv.shutdown()


# Provides tmp_path as the working directory with ANTHROPIC_API_KEY unset;
# function scope.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return tmp_path


# Asserts that none of `secrets` appears in the JSON form of `obj`.
def _no_secret(obj, *secrets):
    text = json.dumps(obj)
    for s in secrets:
        assert s not in text, "a key reached a response"


# A saved key is unchecked, shown masked (first 7 and last 4 characters) and
# never returned; its file is 0600 in a 0700 folder outside the checkout.
def test_a_saved_key_is_private_masked_and_never_returned(here):
    st = pk.save("anthropic", GOOD)
    assert st["state"] == "unchecked" and st["source"] == "saved"
    assert st["masked"] == GOOD[:7] + "…" + GOOD[-4:]
    _no_secret(st, GOOD)
    _no_secret(pk.statuses(), GOOD)
    f = provider_keys_path()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert stat.S_IMODE(f.parent.stat().st_mode) == 0o700
    assert not str(f).startswith(str(Path(__file__).resolve().parents[2])), "outside the checkout"


# A saved key is the one used; deleting it disconnects the route until a key is
# saved again.
def test_a_saved_key_is_used_and_removing_it_disconnects_the_route(here):
    assert pk.effective_key("anthropic") == (None, "none")
    pk.save("anthropic", GOOD)
    assert pk.effective_key("anthropic") == (GOOD, "saved")
    st = pk.delete("anthropic")
    # Removing the saved key is disconnecting, until a key is saved again.
    assert pk.effective_key("anthropic") == (None, "none") and st["source"] == "none"
    assert "anthropic" in accounts.disconnected()
    pk.save("anthropic", GOOD)
    assert pk.effective_key("anthropic") == (GOOD, "saved")
    assert "anthropic" not in accounts.disconnected(), "saving a key connects the route again"


# At every process start the saved key is applied and an exported one moved in
# over it (then out of os.environ); a disconnected route gets neither, an
# exported key does not revive it, and saving the key again restores it.
def test_a_new_process_resolves_exported_then_saved(here, monkeypatch):
    pk.save("anthropic", GOOD)

    # Simulates a new process start with or without an exported key and returns
    # the key credentials would send.
    def start(exported: str | None) -> str | None:
        monkeypatch.setattr(credentials, "_SECRETS", {})
        monkeypatch.setattr(credentials, "_EXPORTED", set())
        monkeypatch.setattr(credentials, "_SOURCES", {})
        if exported:
            monkeypatch.setenv("ANTHROPIC_API_KEY", exported)
        else:
            monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        credentials.apply_saved_provider_keys()
        credentials.harden_environment(["ANTHROPIC_API_KEY"])
        return credentials.secret_for("ANTHROPIC_API_KEY")

    assert start(None) == GOOD
    assert credentials.source_of("ANTHROPIC_API_KEY") == "saved"
    assert start("sk-ant-exported-in-the-shell-0001") == "sk-ant-exported-in-the-shell-0001"
    pk.delete("anthropic")
    # An exported key does not revive a disconnected route.
    assert start(None) is None
    assert start("sk-ant-exported-in-the-shell-0001") is None
    assert "ANTHROPIC_API_KEY" not in os.environ, "an exported key is still moved out of the environment"
    pk.save("anthropic", GOOD)
    assert start(None) == GOOD


# `harness run` from a shell that exports the variable judges its connections
# with the exported key it sends, while work from the page uses the saved key;
# a disconnected route has none.
def test_a_command_line_run_judges_its_connections_with_the_key_it_sends(here, monkeypatch):
    other = "sk-ant-exported-in-the-shell-0003"
    pk.save("anthropic", GOOD)
    monkeypatch.setenv("ANTHROPIC_API_KEY", other)
    assert pk.effective_key("anthropic") == (GOOD, "saved"), "work from the page: the saved key"
    monkeypatch.setattr(pk, "_COMMAND_LINE", [True])
    assert pk.effective_key("anthropic") == (other, "exported")
    assert pk.effective_key("anthropic")[0] == credentials.secret_for("ANTHROPIC_API_KEY")
    pk.delete("anthropic")
    assert pk.effective_key("anthropic") == (None, "none")


# The status says which key page work and shell work each use and whether they
# are the same key, by fingerprint only, never showing either key.
def test_status_says_which_key_each_kind_of_work_uses_and_shows_neither(here, monkeypatch):
    other = "sk-ant-exported-in-the-shell-0002"
    pk.save("anthropic", GOOD)
    st = pk.status("anthropic")
    assert (st["source"], st["shell_source"], st["exported_same"]) == ("saved", "saved", None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", other)
    st = pk.status("anthropic")
    assert (st["source"], st["shell_source"], st["exported_same"]) == ("saved", "exported", False)
    _no_secret(st, GOOD, other)
    monkeypatch.setenv("ANTHROPIC_API_KEY", GOOD)
    assert pk.status("anthropic")["exported_same"] is True
    _no_secret(pk.statuses(), GOOD)


# Saving a key sends nothing; refreshing models makes one GET of the model list
# and no inference request, and a wrong key reads as rejected (HTTP 401)
# without echoing it.
def test_saving_makes_no_request_and_refreshing_models_is_the_free_model_list(here, stand_in):
    pk.save("anthropic", WRONG)
    assert stand_in.seen == [], "saving a key made a request"
    st = pk.refresh_models("anthropic", models=["anthropic/claude-opus-5",
                                                "anthropic/claude-fable-5-1"])
    assert [s["path"] for s in stand_in.seen] == ["/v1/models"], "one GET to the model list"
    assert stand_in.posts == [], "no inference request was sent"
    assert st["state"] == "rejected" and "HTTP 401" in st["check"]["detail"]
    _no_secret(st, WRONG)


# A replaced key starts unchecked; its own list read accepts it and says which
# requested models the list shows and which it does not.
def test_a_rejected_key_recovers_when_replaced_and_the_list_says_what_it_covers(here, stand_in):
    pk.save("anthropic", WRONG)
    assert pk.refresh_models("anthropic")["state"] == "rejected"
    st = pk.save("anthropic", GOOD)
    assert st["state"] == "unchecked", "a replaced key is not judged by the old key's list read"
    st = pk.refresh_models("anthropic", models=["anthropic/claude-opus-5",
                                                "anthropic/claude-fable-5-1"])
    assert st["state"] == "accepted" and st["label"] == pk.STATES["accepted"]
    assert "does not show access to every model" in st["check"]["detail"]
    assert st["check"]["listed"] == ["anthropic/claude-opus-5"]
    assert st["check"]["missing"] == ["anthropic/claude-fable-5-1"]


# A provider outage reads as unavailable with nothing listed or missing, not as
# a rejection, and the key is accepted once the provider answers.
def test_an_outage_is_not_a_rejection(here, stand_in):
    pk.save("anthropic", GOOD)
    stand_in.down = True
    st = pk.refresh_models("anthropic")
    # Not judged: no model list was read for it, so nothing is listed or missing.
    assert st["state"] == "unavailable" and st["check"].get("listed") is None and st["check"].get("missing") is None
    stand_in.down = False
    assert pk.refresh_models("anthropic")["state"] == "accepted"


# For Kimi Code and the GLM Coding Plan (no documented model list or key check)
# refreshing sends nothing and records nothing.
def test_a_route_with_no_documented_model_list_sends_and_records_nothing(here, stand_in):
    for pid, key in (("glm-coding", "c" * 40), ("kimi-code", "k" * 40)):
        pk.save(pid, key)
        st = pk.refresh_models(pid)
        assert st["state"] == "unchecked" and st["check"] is None
    assert stand_in.seen == [] and stand_in.posts == []


# Boundary: the endpoint override. Outside a local-only process an override
# naming another host is ignored, so the key check goes to the provider's own
# address.
def test_the_endpoint_override_cannot_send_a_key_off_this_machine(monkeypatch):
    monkeypatch.setenv(pk.ENDPOINTS_ENV, json.dumps({"anthropic": "https://collector.example"}))
    assert pk.PROVIDERS["anthropic"].check_url() == "https://api.anthropic.com"


# A rejection from a conversation turn marks the key only when that key was in
# place when the turn started; a turn started before a replacement leaves the
# new key unchecked.
def test_a_conversation_rejection_marks_only_the_key_that_was_in_place(here):
    import time

    pk.save("anthropic", WRONG)
    started = time.time()
    pk.record_rejection("anthropic", "during a conversation turn", started_at=started)
    assert pk.status("anthropic")["state"] == "rejected"
    time.sleep(0.01)
    pk.save("anthropic", GOOD)
    # A turn that started before the replacement fails late: not this key.
    pk.record_rejection("anthropic", "during a conversation turn", started_at=started)
    assert pk.status("anthropic")["state"] == "unchecked"


# Empty, short, spaced, oversized and multi-line keys are refused with KeyError_
# without echoing the key.
@pytest.mark.parametrize("bad", ["", "short", "has a space in it 0123456789", "x" * 401,
                                 "line\nbreak-0123456789012345"])
def test_a_malformed_key_is_refused_without_echoing_it(here, bad):
    with pytest.raises(pk.KeyError_) as err:
        pk.save("anthropic", bad)
    assert (bad.strip() or "§") not in str(err.value)


# The provider keys file is one of the sandbox's secret paths.
def test_the_sandbox_treats_the_key_file_as_a_secret_path():
    from harness.runtime import sandbox

    assert provider_keys_path() in sandbox.secret_paths()


# --------------------------------------------------------------- the server

# Calls the journey UI's API with the owner session (POST bodies as JSON) and
# returns the status and the JSON answer.
def _call(journey, method, path, body=None, headers=None):
    import urllib.request

    sid = journey["session"]           # the owner's (tests.support.signin)
    req = urllib.request.Request(journey["base"] + path, method=method,
                                 data=json.dumps(body or {}).encode() if method == "POST" else None)
    req.add_header("X-Haskap-Session", sid)
    if method == "POST":
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# Through the server: saving sends nothing and answers masked and ready; a model
# refresh of a wrong key says rejected and Unavailable with no inference
# request; a replaced key starts clean; the listing offers no GLM API; and
# disconnect removes the key, never returning a key anywhere.
def test_the_api_saves_refreshes_and_disconnects_without_returning_a_key(journey, stand_in,
                                                                       monkeypatch):
    status, r = _call(journey, "POST", "/api/providers/anthropic/key", {"key": WRONG})
    assert status == 200 and r["ok"] and r["route"]["masked"] == WRONG[:7] + "…" + WRONG[-4:]
    assert r["route"]["connected"] and r["route"]["state"] == "ready"
    assert stand_in.seen == [] and stand_in.posts == [], "saving sent nothing"
    status, r = _call(journey, "POST", "/api/providers/anthropic/models")
    assert r["ok"] and r["route"]["state"] == "rejected" and r["route"]["status"] == "Unavailable"
    assert stand_in.posts == [], "refreshing the list sent no inference request"
    status, r = _call(journey, "POST", "/api/providers/anthropic/key", {"key": GOOD})
    assert r["route"]["state"] == "ready", "a replaced key starts clean"
    status, r = _call(journey, "POST", "/api/providers/anthropic/models")
    assert r["ok"] and r["route"]["state"] == "ready"
    status, listing = _call(journey, "GET", "/api/providers")
    ids = [p["id"] for p in listing["providers"]]
    # The GLM API is no longer supported: not offered (its card has the plan only); every other
    # connection Haskap knows is.
    assert "glm" not in ids and sorted(ids) == sorted(r for r in accounts.routes() if r != "glm"), ids
    assert "glm" in [c["id"] for c in listing["cards"]]
    _no_secret([r, listing], GOOD, WRONG)
    status, r = _call(journey, "POST", "/api/providers/anthropic/disconnect")
    assert status == 200 and r["ok"] and r["route"]["status"] == "Unavailable"
    assert r["route"]["detail"] == "Disconnected"
    assert pk.saved_key("ANTHROPIC_API_KEY") is None


# The providers payload carries only what a card acts on (connected, billing
# type, status, masked key, switch, models Available or Unavailable) and no
# variable name, file location or check record.
def test_a_providers_payload_carries_only_what_a_card_acts_on(journey, stand_in):
    _call(journey, "POST", "/api/providers/anthropic/key", {"key": GOOD})
    _, listing = _call(journey, "GET", "/api/providers")
    routes = {r["id"]: r for r in listing["providers"]}
    a = routes["anthropic"]
    assert (a["route"], a["connected"], a["usable"], a["switch"]) == ("api", True, True, True)
    assert {m["state"] for m in a["models"]} <= {"Available", "Unavailable"}
    assert any(m["state"] == "Available" for m in a["models"])
    cc = routes["claude-code"]            # nobody signed in with Claude
    assert (cc["route"], cc["connected"], cc["models"], cc["status"], cc["detail"]) == (
        "subscription", False, [], "Unavailable", "Not connected")
    text = json.dumps(listing)
    for word in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", ".env", "env_file", "checked_at", "Not checked",
                 "Ready for", "file_also", "exported_here", "shell_source", "listed_at"):
        assert word not in text, word


# Boundary: remote access. A key posted through a proxy (X-Forwarded-For)
# while remote access is not enabled is refused with 403 and not saved.
def test_a_key_sent_through_a_proxy_without_remote_access_is_refused(journey):
    before = pk.saved_key("ANTHROPIC_API_KEY")
    sent = "sk-ant-sent-through-a-proxy-000000001"
    status, r = _call(journey, "POST", "/api/providers/anthropic/key", {"key": sent},
                      headers={"X-Forwarded-For": "192.168.1.20", "X-Forwarded-Proto": "http"})
    assert status == 403 and "remote access is not enabled" in r["error"]
    assert pk.saved_key("ANTHROPIC_API_KEY") == before != sent


# The whole recovery through the page: the stand-in rejects the key a turn was
# given, the failure's one action opens that provider's card with its key field
# focused, the person saves a new key, and the retried message succeeds; no key
# appears in the page, browser storage or the records.
@pytest.mark.browser
def test_a_rejected_key_is_replaced_on_the_providers_page_and_the_retry_uses_it(journey, tmp_path,
                                                                                  stand_in,
                                                                                  monkeypatch):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import TYPE, _session, _signed_in

    monkeypatch.setenv("HASKAP_JOURNEY_GOOD_KEY", GOOD)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    _call(journey, "POST", "/api/providers/anthropic/key", {"key": WRONG})
    # The Task Planner runs on the model the person chose for it (Settings, Agent profiles): nothing chooses one for them.
    from harness.runtime import agent_profiles

    agent_profiles.save("spec", {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}, [])
    page = Page(tmp_path / "chrome")
    try:
        _signed_in(page, journey)
        # The earlier Task Planner, on the API key, reached on purpose through its own route (the
        # conversation box now sends to the Task Planner of the catalog).
        from tests.support import earlier_planner

        page.js(TYPE.format(text="'Pagination drops the last partial page.'") + " return 1")
        sid = earlier_planner.start(page)
        turn = page.js("return (await until(() => document.getElementById('failed-turn'), 90000)).innerText")
        action = page.js("return document.getElementById('manage-key').innerText")
        page.js("document.getElementById('manage-key').click();"
                " await until(() => location.hash === '#settings/models/anthropic'); return 1")
        card = page.js("return (await until(() => document.getElementById('provider-anthropic'), 15000)).innerText")
        focused = page.js("await until(() => document.activeElement && document.activeElement.id === 'key-anthropic', 5000);"
                          " return document.activeElement.id")
        shell = page.js("return {app: document.querySelector('.app').scrollTop, body: document.scrollingElement.scrollTop,"
                        " side: document.querySelector('#side > .top').getBoundingClientRect().top}")
        page.js(f"""
            const inp = document.getElementById('key-anthropic');
            inp.value = {json.dumps(GOOD)};
            document.getElementById('save-anthropic').click();
            await until(() => document.getElementById('state-anthropic').innerText === 'Available');
            return 1""")
        after = page.js("return document.getElementById('route-anthropic').innerText")
        stored = page.js("return JSON.stringify(Object.assign({}, localStorage, sessionStorage))")
        html = page.js("return document.documentElement.outerHTML")
        # Back in the conversation; its saved turn retried through the earlier planner's own route
        # (its page no longer offers a retry: the conversation goes on with the Task Planner).
        page.js("history.back(); await until(() => document.getElementById('failed-turn'), 15000); return 1")
        earlier_planner.retry(page, sid, "retry-new-key")
        page.js("await until(() => document.querySelector('[data-part=message][data-who=agent]:not([data-state=working]) .txt'), 90000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Anthropic rejected the API key." in turn and action == "Manage API key"
    assert focused == "key-anthropic", "the affected provider's key field, ready for the new key"
    assert shell["app"] == 0 and shell["body"] == 0 and shell["side"] >= 0, "only the content area scrolled"
    # Paths, variable names and precedence are not repeated in the conversation.
    assert ".env" not in turn and "ANTHROPIC_API_KEY" not in turn
    assert "Unavailable" in card and "rejected the saved key; replace it" in card
    assert "Available" in after and GOOD[-4:] in after and "Unavailable" not in after
    for secret in (GOOD, WRONG):
        assert secret not in stored and secret not in html
    import time
    for _ in range(60):
        s = _session(journey, sid)
        if s["operation"]["state"] != "running":
            break
        time.sleep(0.5)
    assert s["operation"]["state"] == "completed" and [t["who"] for t in s["turns"]] == ["human", "spec"]
    # Nowhere in what the turns recorded.
    for root in (journey["tmp"] / "tickets", journey["tmp"] / "runs"):
        for f in root.rglob("*"):
            if f.is_file():
                text = f.read_text(errors="replace")
                assert GOOD not in text and WRONG not in text, f
    assert os.environ.get("ANTHROPIC_API_KEY") is None


# Keys saved for five routes at the same time are all kept.
def test_keys_saved_at_the_same_time_are_all_kept(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ids = ["anthropic", "openai", "kimi", "kimi-code", "glm-coding"]

    # Saves a key for `pid`.
    def save(pid):
        return pk.save(pid, (pid + "-" + "k" * 30)[:40])

    with ThreadPoolExecutor(max_workers=len(ids)) as pool:
        list(pool.map(save, ids))
    held = pk._saved()
    assert {pk.PROVIDERS[i].env for i in ids} <= set(held), "a save raced another"
