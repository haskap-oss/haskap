# tests/entries/test_claude_code_machine.py
# Purpose: Claude Code (the claude-code entry) on a machine on the Claude plan: real Claude Code
#   there, its API base at Haskap's proxy here, holding only the run's grant as its OAuth token;
#   the proxy relays each of its requests, checked to be in its own shape, with the plan's
#   sign-in read here (harness.subscription.claude_relay, harness.runtime.proxy PLAN_RELAY
#   "claude-code"), which never reaches the machine. Checked: the support matrix has no
#   exception left; the relay sends the plan's token and Claude Code's own headers, never the
#   grant, and records each request on the plan; a grant not marked for it, or a request not in
#   Claude Code's shape, is refused unsent; a token about to expire is renewed by Claude Code
#   itself first; no sign-in is refused with the reason; its adapter's machine launch holds the
#   grant as CLAUDE_CODE_OAUTH_TOKEN, kept from its commands. And a whole run: the pinned Claude
#   Code on machine "m1" (this computer through LocalTransport) on the Claude plan, its request
#   through the tunnel and the proxy to a stand-in for Anthropic, which got the plan's token; the
#   machine got neither the plan's token nor its configuration folder.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import registry, support
from harness.runtime import proxy
from harness.subscription import claude_code as cc
from harness.subscription import claude_relay

PLAN = "sk-ant-oat01-plan-fixture-never-real-0123456789"
RENEWED = "sk-ant-oat01-renewed-fixture-never-real-0123456789"


# A stand-in for Anthropic's Messages API on a Claude sign-in: records each request, answers a
# model request (streamed when asked) and a token count.
class Anthropic(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    # A file its first answer asks Claude Code to write ("" for none).
    write_to: ClassVar[str] = ""

    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        doc = json.loads(raw or b"{}")
        Anthropic.seen.append({"path": self.path, "headers": dict(self.headers), "body": doc})
        if self.path.startswith("/v1/messages/count_tokens"):
            return self._send(b'{"input_tokens": 12}', "application/json")
        model = doc.get("model", "")
        if Anthropic.write_to and not _has_tool_result(doc):
            # Its first turn: Claude Code's own Write tool, for a file in its working copy.
            return self._send(_events(model, [
                ("content_block_start", {"type": "content_block_start", "index": 0,
                                         "content_block": {"type": "tool_use", "id": "toolu_1",
                                                           "name": "Write", "input": {}}}),
                ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {
                    "type": "input_json_delta", "partial_json": json.dumps({
                        "file_path": Anthropic.write_to, "content": "hi\n"})}}),
                ("content_block_stop", {"type": "content_block_stop", "index": 0})],
                "tool_use"), "text/event-stream")
        if not doc.get("stream"):
            return self._send(json.dumps({
                "id": "msg_1", "type": "message", "role": "assistant", "model": model,
                "content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn",
                "stop_sequence": None, "usage": {"input_tokens": 5, "output_tokens": 1}}).encode(),
                "application/json")
        self._send(_events(model, [
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": "done"}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0})], "end_turn"),
            "text/event-stream")

    def _send(self, data: bytes, kind: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


# Returns: Whether a Messages request's conversation carries a tool's result.
def _has_tool_result(doc: dict) -> bool:
    return any(isinstance(m, dict) and isinstance(m.get("content"), list)
               and any(isinstance(b, dict) and b.get("type") == "tool_result"
                       for b in m["content"]) for m in doc.get("messages") or [])


# Returns: A streamed Messages answer of ``blocks`` (its content's events), ending on ``stop``.
def _events(model: str, blocks: list, stop: str) -> bytes:
    events = [("message_start", {"type": "message_start", "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 5, "output_tokens": 1}}}), *blocks,
        ("message_delta", {"type": "message_delta", "delta": {
            "stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}}),
        ("message_stop", {"type": "message_stop"})]
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()


@pytest.fixture
def anthropic(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Anthropic)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Anthropic.seen = []
    monkeypatch.setitem(proxy.UPSTREAM, "claude-code", f"http://127.0.0.1:{srv.server_address[1]}")
    yield srv
    srv.shutdown()


# Claude Code's stored sign-in on this computer, in the shape it keeps it, in a folder of the
# test's own; returns the folder.
def _signed_in(monkeypatch, tmp_path: Path, token: str = PLAN, left_s: float = 8 * 3600) -> Path:
    config = tmp_path / "claude-config"
    config.mkdir(exist_ok=True)
    _store(config, token, left_s)
    monkeypatch.setattr(cc, "signin_dir", lambda: config)
    return config


def _store(config: Path, token: str, left_s: float) -> None:
    (config / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {
        "accessToken": token, "refreshToken": "sk-ant-ort01-never-read",
        "expiresAt": int((time.time() + left_s) * 1000),
        "scopes": ["user:inference", "user:profile"], "subscriptionType": "max"}}), encoding="utf-8")


# The headers and body of a request as the pinned Claude Code sends it on a Claude sign-in
# (seen from 2.1.328, not re-seen on 2.1.332, with CLAUDE_CODE_OAUTH_TOKEN and
# ANTHROPIC_BASE_URL).
def _claude_request(token: str, **over) -> tuple[dict, dict]:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
               "User-Agent": f"claude-cli/{cc.pinned_version()} (external, sdk-cli)",
               "x-app": "cli", "anthropic-version": "2023-06-01",
               "anthropic-beta": ("oauth-2025-04-20,interleaved-thinking-2025-05-14,"
                                  "claude-code-20250219"),
               "anthropic-dangerous-direct-browser-access": "true",
               "X-Claude-Code-Session-Id": "6aab6441-7911-4a97-b484-2bab0b9ce801",
               "X-Stainless-Lang": "js"}
    body = {"model": "claude-haiku-5-5", "max_tokens": 64, "stream": False,
            "system": [{"type": "text", "text": "x-anthropic-billing-header: cc_version="
                        f"{cc.pinned_version()}.2a3; cc_entrypoint=sdk-cli;"},
                       {"type": "text", "text": "You are a Claude agent."}],
            "messages": [{"role": "user", "content": "say done"}]}
    for k, v in over.items():
        if k in headers or k.lower() in {h.lower() for h in headers}:
            headers = {h: x for h, x in headers.items() if h.lower() != k.lower()}
            if v is not None:
                headers[k] = v
        elif v is None:
            body.pop(k, None)
        else:
            body[k] = v
    return headers, body


def _post(p, path: str, headers: dict, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(p.base_url + path, data=json.dumps(body).encode(),
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def _grant(state, relay: bool = True) -> tuple[str, str]:
    token, gid = state.mint(role="entry:claude-code", entry_id="claude-code",
                            adapter="claude-code", call_id="call-1", ttl=600)
    if relay:
        assert state.set_relay(gid)
    return token, gid


def test_claude_code_has_no_exception_on_a_machine_on_the_claude_plan():
    m = registry.entries()["claude-code"].manifest
    assert m.exceptions == ()
    assert support.adapter_refusal(m, "claude_sub", "machine") == ""
    assert support.relayed_on_machine(m, "claude_sub")
    # An entry that only holds the plan's sign-in for its agents (not the plan's own client)
    # is not relayed: the sign-in itself still never leaves this computer.
    assert not support.relayed_on_machine(m, "chatgpt_sub")


def test_the_relay_sends_the_plans_token_and_claude_codes_own_request(anthropic, tmp_path,
                                                                     monkeypatch):
    _signed_in(monkeypatch, tmp_path)
    with proxy.Proxy({}, generations={}) as p:
        token, gid = _grant(p.state)
        headers, body = _claude_request(token)
        status, answer = _post(p, "/v1/messages?beta=true", headers, body)
        assert status == 200, answer
        assert answer["content"][0]["text"] == "done"
        h2, b2 = _claude_request(token)
        status, counted = _post(p, "/v1/messages/count_tokens?beta=true", h2,
                                {k: v for k, v in b2.items() if k in ("model", "messages")})
        assert status == 200 and counted == {"input_tokens": 12}, counted
        calls = list(p.state.calls)
    first, second = Anthropic.seen
    assert first["path"] == "/v1/messages?beta=true"
    assert second["path"] == "/v1/messages/count_tokens?beta=true"
    sent = {k.lower(): v for k, v in first["headers"].items()}
    # The plan's sign-in in place of the grant, which never went on.
    assert sent["authorization"] == f"Bearer {PLAN}"
    assert token not in json.dumps(Anthropic.seen)
    # Claude Code's own headers as it sent them.
    assert sent["user-agent"].startswith(f"claude-cli/{cc.pinned_version()} ")
    assert sent["x-app"] == "cli" and "oauth-2025-04-20" in sent["anthropic-beta"]
    assert sent["x-claude-code-session-id"] == headers["X-Claude-Code-Session-Id"]
    assert first["body"]["system"][0]["text"].startswith("x-anthropic-billing-header")
    # Each recorded, on the plan.
    assert [c.status for c in calls] == [200, 200]
    assert all(c.grant_id == gid and c.provider == "claude-code"
               and c.billing == "subscription" for c in calls)


@pytest.mark.parametrize("change,said", [
    ({"User-Agent": "python-urllib/3.12"}, "pinned Claude Code"),
    ({"User-Agent": "claude-cli/0.0.1 (external, cli)"}, "pinned Claude Code"),
    ({"anthropic-beta": "claude-code-20250219"}, "oauth-2025-04-20"),
    ({"x-app": None}, "client headers"),
    ({"system": "You are a helpful assistant."}, "system prompt"),
    ({"messages": None}, "model and its messages"),
])
def test_a_request_not_in_claude_codes_own_shape_is_refused_unsent(anthropic, tmp_path,
                                                                   monkeypatch, change, said):
    _signed_in(monkeypatch, tmp_path)
    with proxy.Proxy({}, generations={}) as p:
        token, _gid = _grant(p.state)
        headers, body = _claude_request(token, **change)
        status, answer = _post(p, "/v1/messages", headers, body)
    assert status == 403 and said in json.dumps(answer) and "not sent" in json.dumps(answer), answer
    assert Anthropic.seen == []


def test_only_its_messages_paths_and_a_marked_grant_are_relayed(anthropic, tmp_path, monkeypatch):
    _signed_in(monkeypatch, tmp_path)
    with proxy.Proxy({}, generations={}) as p:
        token, _gid = _grant(p.state)
        headers, body = _claude_request(token)
        assert _post(p, "/v1/messages?beta=true&x=1", headers, body)[0] == 403
        assert _post(p, "/chat/completions", headers, body)[0] == 403
        assert _post(p, "/responses", headers, body)[0] == 403
        # A grant on the plan's route not marked for the relay (the plan's own client on this
        # computer, whose requests go through its gate): nothing relayed.
        other, _ = _grant(p.state, relay=False)
        h2, b2 = _claude_request(other)
        status, answer = _post(p, "/v1/messages", h2, b2)
        assert status == 403 and "route not permitted" in json.dumps(answer), answer
        # And a re-hosted grant is never marked.
        _t, rg = p.state.mint(role="entry:x", entry_id="x", adapter="claude-code",
                              rehost="claude_sub", ttl=60)
        assert not p.state.set_relay(rg)
    assert Anthropic.seen == []


def test_a_token_about_to_expire_is_renewed_by_claude_code_first(anthropic, tmp_path,
                                                                 monkeypatch):
    config = _signed_in(monkeypatch, tmp_path, left_s=60)
    from harness.providers import quota_claude

    renewals = []

    def usage_read():
        # Claude Code's own usage read renews the sign-in it finds this close to its expiry.
        renewals.append(1)
        _store(config, RENEWED, 8 * 3600)
        return {}

    monkeypatch.setattr(quota_claude, "get_usage", usage_read)
    with proxy.Proxy({}, generations={}) as p:
        token, _gid = _grant(p.state)
        headers, body = _claude_request(token)
        assert _post(p, "/v1/messages", headers, body)[0] == 200
        assert _post(p, "/v1/messages", headers, body)[0] == 200
    assert renewals == [1]
    assert all(s["headers"].get("Authorization") == f"Bearer {RENEWED}" for s in Anthropic.seen)


def test_no_claude_signin_here_is_refused_with_the_reason(anthropic, tmp_path, monkeypatch):
    config = tmp_path / "empty"
    config.mkdir()
    monkeypatch.setattr(cc, "signin_dir", lambda: config)
    with proxy.Proxy({}, generations={}) as p:
        token, _gid = _grant(p.state)
        headers, body = _claude_request(token)
        status, answer = _post(p, "/v1/messages", headers, body)
    assert status == 502 and "not signed in with a Claude account" in json.dumps(answer)
    assert Anthropic.seen == []
    # An expired one Claude Code could not renew.
    _store(config, PLAN, -10)
    from harness.providers import quota_claude

    monkeypatch.setattr(quota_claude, "get_usage", dict)
    assert claude_relay.access_token() is None and "expired" in claude_relay.why()


def test_its_machine_launch_holds_the_grant_as_its_oauth_token(tmp_path, monkeypatch):
    from harness.entries import install
    from harness.entries.contract import RunContext
    from harness.entries.run import load_runner

    entry = registry.entries()["claude-code"]
    if cc.installed() is None or install.installed(entry) is None:
        pytest.skip("the pinned Claude Code is not installed here")
    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD, "apiKeySource": None})
    config = _signed_in(monkeypatch, tmp_path)
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir()
    task = tmp_path / "task.md"
    task.write_text("Say done.", encoding="utf-8")
    grant = "hx-" + "g" * 32
    ctx = RunContext(entry=entry, entry_point=entry.manifest.entry_points[0],
                     install_dir=install.installed(entry), workspace=tmp_path / "ws",
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                     inputs={"task": task}, connection="claude_sub",
                     model="claude-code/anthropic/claude-haiku-5-5", proxy_port=4141,
                     proxy_token=grant, compute="machine")
    plan = load_runner(entry).prepare(ctx)
    env = dict(plan.env)
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == grant
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:4141"
    # Its grant kept from every command it runs (its shell prefix drops these).
    assert set(env["HASKAP_CLIENT_ONLY"].split(",")) == {"ANTHROPIC_AUTH_TOKEN",
                                                         "CLAUDE_CODE_OAUTH_TOKEN"}
    if sys.platform == "win32":
        # (On Windows by its own documented scrub of its credentials: adapters/claude_code_adapter.)
        assert env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"
    else:
        prefix = Path(env["CLAUDE_CODE_SHELL_PREFIX"])
        assert prefix.name == "tool_shell.py" or "claude_shell.py" in prefix.read_text("utf-8")
    # No sign-in of this computer's, and no gate: its own configuration folder, which on Linux
    # keeps its sessions and nothing else.
    assert _own_config(env, tmp_path / "scratch", ctx.workspace)
    assert "HTTPS_PROXY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert str(config) not in json.dumps([[str(x) for x in (*plan.rw, *plan.ro)], env])
    # Its steering notes still reach it as user turns of its own session.
    assert any(a.endswith("session_notes.py") for a in plan.argv)


# ---------------------------------------------------------------------------------------
# A whole run on a machine (this computer through LocalTransport)


def _ready() -> bool:
    from harness.entries import install
    from tests.entries.test_run_entry import _bwrap_works

    entry = registry.entries().get("claude-code")
    return (entry is not None and cc.installed() is not None
            and install.installed(entry) is not None and _bwrap_works())


# Runs the claude-code entry on machine "m1", which is ``transport`` (its folder there
#   ``remote_root``), on the Claude plan, through a real proxy here relaying to the stand-in for
#   Anthropic, which first asks for a file to be written (Claude Code's Write tool) and then
#   answers "done". Returns: {"outcome", "events", "calls" (the proxy's records), "revoked"
#   (whether each grant its requests used was revoked), "config" (this computer's Claude Code
#   folder, stood in for), "ws" (its working copy here)}.
def run_on_machine(tmp_path: Path, monkeypatch, transport, remote_root: str) -> dict:
    from harness.entries import broker
    from harness.entries import run as entry_run
    from tests.entries.test_run_entry import _Checker

    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD, "apiKeySource": None})
    config = _signed_in(monkeypatch, tmp_path)
    (config / "settings.json").write_text('{"marker": "this-computers-own-config"}', encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxcc-", dir=None if sys.platform == "win32" else "/tmp"))
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    ws.mkdir()
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Write hello.txt saying hi, then say done.", encoding="utf-8")
    Anthropic.write_to = str(ws / "hello.txt")
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path],
                      machines=lambda _mid: transport, remote_root=remote_root).start()
    events: list[dict] = []
    try:
        with proxy.Proxy({}, generations={}) as p:
            outcome = entry_run.run_entry(
                "claude-code", "change", proxy_state=p.state,
                proxy_port=int(p.base_url.rsplit(":", 1)[1]),
                provider="claude-code", workspace=ws, outputs_dir=out, scratch=scratch,
                inputs={"task": task}, connection="claude_sub",
                model="claude-code/anthropic/claude-haiku-5-5", checker=_Checker(),
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, machine="m1",
                on_event=events.append)
            calls = list(p.state.calls)
            used = {c.grant_id for c in calls}
            revoked = [g.revoked for g in p.state._grants.values() if g.grant_id in used]
    finally:
        Anthropic.write_to = ""
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return {"outcome": outcome, "events": events, "calls": calls, "revoked": revoked,
            "config": config, "ws": ws}


# Checks what run_on_machine returned, ``sent`` being every byte the machine was sent.
def check_machine_run(got: dict, sent: bytes) -> None:
    outcome, events, calls = got["outcome"], got["events"], got["calls"]
    assert outcome.status == "completed", (outcome, events[-5:])
    assert events[0]["event"] == "adapter_started" and events[0].get("machine") == "m1"
    # It wrote the file on the machine with its own tool, brought back here.
    assert (got["ws"] / "hello.txt").read_text(encoding="utf-8") == "hi\n"
    # Its model requests went through the tunnel and the proxy, to Anthropic's stand-in, with
    # the plan's sign-in, in Claude Code's own shape; each recorded on the plan.
    assert len(Anthropic.seen) >= 2, calls
    for s in Anthropic.seen:
        h = {k.lower(): v for k, v in s["headers"].items()}
        assert h["authorization"] == f"Bearer {PLAN}"
        assert h["user-agent"].startswith(f"claude-cli/{cc.pinned_version()} ")
        assert "oauth-2025-04-20" in h["anthropic-beta"]
        assert s["body"]["model"] == "claude-haiku-5-5"
    assert len(calls) == len(Anthropic.seen)
    assert all(c.provider == "claude-code" and c.billing == "subscription"
               and c.status == 200 for c in calls), calls
    # The machine got the grant and nothing of this computer's sign-in: not the plan's token,
    # not its configuration folder.
    assert PLAN.encode() not in sent
    assert b"this-computers-own-config" not in sent and str(got["config"]).encode() not in sent
    # Its grant was revoked when the run ended.
    assert got["revoked"] == [True]


@pytest.mark.skipif(not _ready(), reason="the pinned Claude Code is not installed here, or no "
                                         "sandbox")
@pytest.mark.skipif(sys.platform == "win32", reason="a machine runs Haskap's Linux machine agent "
                    "(remote_agent.py: bubblewrap, Linux's resource limits), so this Windows PC "
                    "cannot stand in for one, and a Linux machine is refused an installation "
                    "made here for windows-x64 (remote.Machine's platform check)")
def test_claude_code_runs_on_a_machine_on_the_claude_plan(anthropic, tmp_path, monkeypatch):
    from tests.entries.test_remote_entry import _Recording

    t = _Recording()
    rroot = Path(tempfile.mkdtemp(prefix="hxr-", dir=None if sys.platform == "win32" else "/tmp"))
    try:
        got = run_on_machine(tmp_path, monkeypatch, t, str(rroot))
    finally:
        shutil.rmtree(rroot, ignore_errors=True)
    check_machine_run(got, b"".join(t.sent))


# Returns: Whether the run has the configuration folder of a run without the plan's sign-in: its
#   project's kept one on Linux (adapters/claude_code_adapter/own_runs.py), elsewhere its scratch's.
def _own_config(env: dict, scratch: Path, ws: Path) -> bool:
    from adapters._shared import own_sessions
    from harness.entries import homes, project_names

    config = Path(env["CLAUDE_CONFIG_DIR"])
    if not sys.platform.startswith("linux"):
        return config == scratch / "config"
    # (By its project's name: other tests' projects are in the home too.)
    return config == homes.home("claude-code") / own_sessions.APART / project_names.of(ws) / "config"


# A stand-in for this Mac's Linux VM session (harness.machines.vm_session.Session): its entry
# installed and prepared here by its own adapter; the launch it is sent is kept, and refused.
class _StandinVm:
    def __init__(self):
        self.ctx = self.request = None

    def installed(self, entry, emit):
        from harness.entries import install

        return install.installed(entry)

    def there(self, path):
        return str(path)

    def prepare(self, ctx, extra=(), kept=None):
        from harness.entries.run import load_runner

        self.ctx = ctx
        return load_runner(ctx.entry).prepare(ctx)

    def broker(self, request, tmp):
        self.request = request
        raise ValueError("stopped here by the test")


@pytest.mark.skipif(sys.platform == "win32",
                    reason="the Linux VM is the Mac app's; Windows runs no Linux VM (no WSL or "
                           "virtual machine), so Claude Code's entry is never relayed into one there")
def test_in_the_macs_linux_vm_claude_code_is_relayed_as_on_a_machine(tmp_path, monkeypatch):
    from harness.entries import install
    from harness.entries import run as entry_run
    from tests.entries.test_run_entry import _Checker

    entry = registry.entries()["claude-code"]
    if cc.installed() is None or install.installed(entry) is None:
        pytest.skip("the pinned Claude Code is not installed here")
    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD, "apiKeySource": None})
    config = _signed_in(monkeypatch, tmp_path)
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Say done.", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxvm-", dir=None if sys.platform == "win32" else "/tmp"))
    vm = _StandinVm()
    try:
        with proxy.Proxy({}, generations={}) as p:
            with pytest.raises(entry_run.EntryRefused, match="stopped here by the test"):
                entry_run.run_entry(
                    "claude-code", "change", proxy_state=p.state,
                    proxy_port=int(p.base_url.rsplit(":", 1)[1]),
                    provider="claude-code", workspace=ws, outputs_dir=out, scratch=scratch,
                    inputs={"task": task}, connection="claude_sub",
                    model="claude-code/anthropic/claude-haiku-5-5", checker=_Checker(),
                    broker_path=str(ptmp / "unused.sock"), tmp=ptmp, _vm=vm)
            relayed = [g for g in p.state._grants.values() if getattr(g, "relay", False)]
    finally:
        shutil.rmtree(ptmp, ignore_errors=True)
    # Its adapter prepared it as on a machine: the run's grant as its OAuth token, no sign-in.
    assert vm.ctx.compute == "machine"
    env = vm.request["plan"]["env"]
    assert env["CLAUDE_CODE_OAUTH_TOKEN"].startswith("hx-")
    assert _own_config(env, scratch, ws)
    # Not through a gate with the sign-in in its jail: relayed by the proxy on the Mac.
    assert not vm.request.get("signin") and relayed
    assert str(config) not in json.dumps(vm.request)
