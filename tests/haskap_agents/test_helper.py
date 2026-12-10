# tests/haskap_agents/test_helper.py
# Purpose: Checks Help, the "?" chat (harness.haskap_agents.helper and harness.ui.help_chat_routes),
#   offline: search_docs finds the documentation section a question needs; read_doc reads only
#   Haskap's English documentation (no path out of docs/); check looks without starting or
#   stopping anything and says no secret; propose takes only the fixed actions; a turn runs on the
#   plan's own client with only the four read-only tools, and its reply carries the sections it read
#   and the actions it proposed; with no model it still answers with the matching sections; the
#   routes' answers, one turn at a time (409) and the same-site rule.
# Used by: pytest (scripts/run_tests.py collects it); no model or provider is contacted (sessions
#   are tests/haskap_agents/test_haskap_agents.py's fake host sessions).

from __future__ import annotations

import json

import pytest

from harness.haskap_agents import conversation, helper
from tests.haskap_agents.test_haskap_agents import CLAUDE, _error, opener
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture

AWAY = "docs/install/remote.md#from-anywhere"


# ----------------------------------------------------------------- the documentation

def test_search_docs_finds_from_anywhere_for_away_from_home():
    hits = helper.search("use haskap away from home")
    assert hits, "nothing found"
    top = hits[0]
    assert (top["path"], top["anchor"], top["title"]) == (
        "docs/install/remote.md", "from-anywhere", "From anywhere")
    assert "away from home" in top["excerpt"].lower()
    assert len(hits) <= helper.TOP and all(set(h) == {"path", "anchor", "title", "excerpt"}
                                           for h in hits)
    # Only the English documentation: never a translation, never the test suite's notes.
    assert not any(h["path"].startswith(("docs/i18n/", "docs/testing/"))
                   for q in ("Haskap README", "live testing", "security") for h in
                   helper.search(q))
    assert helper.search("the of and") == []


def test_read_doc_reads_one_section_and_nothing_outside_docs():
    got = helper.read("docs/install/remote.md", "from-anywhere")
    assert got["href"] == AWAY and got["title"] == "From anywhere"
    assert got["text"].startswith("### From anywhere") and "### On the other device" not in got["text"]
    assert helper.read("install/remote.md#from-anywhere")["href"] == AWAY
    whole = helper.read("docs/install/remote.md")
    assert whole["anchor"] == "" and len(whole["text"]) <= helper.SECTION_CHARS
    for bad in ("../harness/paths.py", "docs/../README.md", "docs/install/../../setup.sh",
                "/etc/passwd", "docs\\install\\remote.md", "docs/i18n/fr/README.md",
                "harness/ui/server.py", "docs/install", "docs/nope.md"):
        with pytest.raises(ValueError):
            helper.read(bad)
    with pytest.raises(ValueError, match="no section"):
        helper.read("docs/install/remote.md", "nowhere")


# ----------------------------------------------------------------- this install's state

def test_check_access_starts_and_stops_nothing_and_says_no_secret(monkeypatch):
    from harness.access import device_certs
    from harness.runtime import desktop_host, remote_access

    made = device_certs.make("My phone")

    def never(*_a, **_k):
        raise AssertionError("check started, stopped or changed something")

    for name in ("start_gateway", "stop_gateway", "enable", "disable", "reload_gateway",
                 "apply_device_change", "save_caddyfile", "write_trust_files"):
        monkeypatch.setattr(remote_access, name, never)
    docker: list[list[str]] = []

    def fake_docker(args, timeout):
        docker.append(list(args))
        return 0, "true"

    monkeypatch.setattr(remote_access, "_docker", fake_docker)
    monkeypatch.setattr(remote_access.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(remote_access, "vpns", lambda: [
        {"name": "Tailscale", "interface": "tailscale0", "address": "100.64.0.5"}])
    monkeypatch.setattr(remote_access, "firewall", lambda: "ufw")
    monkeypatch.setattr(desktop_host, "remote_access_unavailable", lambda: "")
    monkeypatch.setattr(remote_access, "load", lambda: remote_access.Remote(
        enabled=True, origin="https://192.168.1.20:8443", extra=("https://100.64.0.5:8443",),
        anywhere=True))
    text = helper.check("access")
    got = json.loads(text)
    assert got["on"] is True and got["from_anywhere"] is True
    assert got["addresses"] == ["https://192.168.1.20:8443", "https://100.64.0.5:8443"]
    assert got["gateway"] == "running" and got["ufw_on"] is True
    assert got["vpns"] == [{"name": "Tailscale", "address": "100.64.0.5"}]
    assert got["device_certificates_active"] == 1
    assert all(a[0] == "inspect" for a in docker), docker
    for secret in ("BEGIN", made.password, made.record["fingerprint"][:16], "pem", "key"):
        assert secret not in text, secret
    with pytest.raises(ValueError):
        helper.check("passwords")


def test_check_connections_and_crews_give_names_only():
    conns = json.loads(helper.check("connections", CLAUDE))
    assert conns["where"] == "Settings > Models" and isinstance(conns["connected"], list)
    assert conns["help_runs_on"]
    crews = json.loads(helper.check("crews"))
    assert crews["on"] is False and set(crews) >= {"can_run_here", "running", "people", "crews"}


# ----------------------------------------------------------------- proposed actions

def test_propose_takes_only_the_fixed_actions():
    for ok in ("theme:dark", "theme:light", "theme:system", "open:settings/access",
               "open:settings/models", "open:help/getting-started"):
        assert helper.refusal(ok) == "", ok
    for bad in ("access_on", "delete", "open:settings/passwords", "theme:neon",
                "open:help/../x", "open:settings/access/turn-on", ""):
        assert helper.refusal(bad).startswith("Not proposed"), bad


# ----------------------------------------------------------------- a turn

def test_a_turn_reads_the_docs_and_its_reply_carries_sources_and_actions(tmp_path):
    op, made = opener([[
        ("names",),
        ("call", "search_docs", {"query": "away from home"}),
        ("call", "read_doc", {"path": "docs/install/remote.md", "anchor": "from-anywhere"}),
        ("call", "read_doc", {"path": "../setup.sh"}),
        ("call", "check", {"topic": "crews"}),
        ("call", "propose", {"action": "access_on", "label": "Turn on"}),
        ("call", "propose", {"action": "delete", "label": "Delete"}),
        ("call", "propose", {"action": "open:settings/access", "label": "Open Access & devices",
                             "why": "From anywhere is there"}),
        ("call", "propose", {"action": "theme:dark", "label": "Dark theme"}),
        ("text", "Install Tailscale on both devices, then turn on From anywhere.")]])
    v = helper.ask("How do I use Haskap away from home?", CLAUDE, root=tmp_path, opener=op)
    s = made[0]
    assert set(s.listed) == {"search_docs", "read_doc", "check", "propose"}
    assert s.kw["provider"] == "claude-code" and "# Help" in s.kw["instructions"]
    assert "<!--" not in s.kw["instructions"]
    results = s.results
    assert not _error(results[0])[0] and "from-anywhere" in _error(results[0])[1]
    assert not _error(results[1])[0]
    assert _error(results[2])[0], "a path out of docs/ is refused"
    assert not _error(results[3])[0]
    assert _error(results[4])[0] and _error(results[5])[0], "access_on and delete are refused"
    assert not _error(results[6])[0] and not _error(results[7])[0]
    assert v["id"].startswith("help-") and v["busy"] is False
    assert v["model"]["ready"] is True and v["model"]["name"]
    assert [m["who"] for m in v["messages"]] == ["person", "helper"]
    reply = v["messages"][-1]
    assert reply["text"].startswith("Install Tailscale")
    assert reply["sources"] == [{"title": "From anywhere", "href": AWAY}]
    assert reply["actions"] == [{"action": "open:settings/access",
                                 "label": "Open Access & devices"},
                                {"action": "theme:dark", "label": "Dark theme"}]
    # The next question goes on in the same conversation and session; its reply carries only
    # what that turn read.
    op2, _made2 = opener()
    s.turns.append([("text", "Yes.")])
    v2 = helper.ask("Is that all?", CLAUDE, root=tmp_path, opener=op2)
    assert v2["id"] == v["id"] and len(made) == 1
    assert "sources" not in v2["messages"][-1] and "actions" not in v2["messages"][-1]
    # New starts over; the newest is the one read.
    fresh = helper.new(CLAUDE, root=tmp_path)
    assert fresh["id"] != v["id"] and fresh["messages"] == []
    assert helper.view(CLAUDE, root=tmp_path)["id"] == fresh["id"]


def test_a_turn_that_fails_is_said_in_the_chat(tmp_path):
    op, _made = opener([[("fail", "the runtime broke")]])
    v = helper.ask("What is a catalog entry?", CLAUDE, root=tmp_path, opener=op)
    reply = v["messages"][-1]
    assert reply["who"] == "helper" and reply["stop"] == "failed"
    assert reply["text"].startswith("Help’s turn did not finish")


def test_without_a_model_it_answers_with_the_matching_sections(tmp_path):
    v = helper.ask("use haskap away from home", "", root=tmp_path)
    assert v["model"] == {"ready": False, "name": ""}
    person, reply = v["messages"]
    assert person["who"] == "person" and reply["who"] == "helper"
    assert "No model is connected" in reply["text"] and reply["text"].count(".") == 1
    assert reply["sources"][0] == {"title": "From anywhere", "href": AWAY}
    v = helper.ask("zzqx", "", root=tmp_path)
    assert "sources" not in v["messages"][-1]
    assert v["messages"][-1]["actions"] == [{"action": "open:settings/models",
                                             "label": "Connect a model"}]


def test_one_turn_at_a_time_and_questions_are_bounded(tmp_path):
    helper.ask("spending limit", "", root=tmp_path)
    conv = helper.latest(tmp_path)
    lock = conversation._lock(conv.id)
    assert lock.acquire(blocking=False)
    try:
        assert helper.view(root=tmp_path)["busy"] is True
        with pytest.raises(conversation.Busy):
            helper.ask("again", "", root=tmp_path)
    finally:
        lock.release()
    with pytest.raises(conversation.AgentError):
        helper.ask("  ", "", root=tmp_path)
    with pytest.raises(conversation.AgentError):
        helper.ask("x" * (helper.MAX_TEXT + 1), "", root=tmp_path)
    assert len(helper.latest(tmp_path).doc["messages"]) == 2


# ----------------------------------------------------------------- the routes

def _cross_site(u, path, body):
    import urllib.error
    import urllib.request

    from tests.support import signin

    req = urllib.request.Request(u["base"] + path, data=json.dumps(body).encode(), method="POST")
    req.add_header(signin.HEADER, u["session"])
    req.add_header("Content-Type", "application/json")
    req.add_header("Origin", "https://evil.example")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_the_routes_answer_the_chat_one_turn_at_a_time(ui, monkeypatch):  # noqa: F811
    from harness.ui import help_chat_routes

    monkeypatch.setattr(help_chat_routes, "connection", lambda state: "")
    assert call(ui, "GET", "/api/help-chat", session=False)[0] == 401
    status, got = call(ui, "GET", "/api/help-chat")
    assert status == 200 and got == {"id": "", "messages": [], "busy": False,
                                     "model": {"ready": False, "name": ""}}
    assert call(ui, "POST", "/api/help-chat", {"text": ""})[0] == 400
    assert call(ui, "POST", "/api/help-chat", {"text": "x" * 2001})[0] == 400
    assert _cross_site(ui, "/api/help-chat", {"text": "hello"}) == 403
    status, got = call(ui, "POST", "/api/help-chat", {"text": "use haskap away from home"})
    assert status == 200 and got["id"].startswith("help-") and not got["busy"]
    assert [m["who"] for m in got["messages"]] == ["person", "helper"]
    assert got["messages"][1]["sources"][0]["href"] == AWAY
    assert set(got["messages"][0]) == {"who", "text", "at"}
    assert call(ui, "GET", "/api/help-chat")[1]["messages"] == got["messages"]
    lock = conversation._lock(got["id"])
    assert lock.acquire(blocking=False)
    try:
        status, busy = call(ui, "POST", "/api/help-chat", {"text": "again"})
        assert status == 409 and busy["error"]
        assert call(ui, "GET", "/api/help-chat")[1]["busy"] is True
    finally:
        lock.release()
    status, fresh = call(ui, "POST", "/api/help-chat/new", {})
    assert status == 200 and fresh["id"] != got["id"] and fresh["messages"] == []
    assert call(ui, "GET", "/api/help-chat")[1]["id"] == fresh["id"]


def test_a_route_turn_runs_on_the_planners_model(ui, monkeypatch):  # noqa: F811
    from harness.subscription import broker
    from harness.ui import help_chat_routes

    op, made = opener([[("call", "read_doc", {"path": "docs/install/remote.md",
                                              "anchor": "from-anywhere"}),
                        ("text", "Use From anywhere.")]])
    monkeypatch.setattr(help_chat_routes, "connection", lambda state: CLAUDE)
    monkeypatch.setattr(broker, "session", op)
    status, got = call(ui, "POST", "/api/help-chat", {"text": "away from home?"})
    assert status == 200, got
    assert got["model"]["ready"] is True and made[0].kw["provider"] == "claude-code"
    assert got["messages"][-1] == {**got["messages"][-1], "who": "helper",
                                   "text": "Use From anywhere.",
                                   "sources": [{"title": "From anywhere", "href": AWAY}]}
