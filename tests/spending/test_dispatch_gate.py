# tests/spending/test_dispatch_gate.py
# Purpose: Checks that no billable model request and no web search leaves Haskap
#   unless the one dispatch decision (harness.runtime.dispatch_gate) allows it.
# Used by: pytest (scripts/run_tests.py collects it); tests/spending/test_paid_approval_terminal.py
#   imports _post and the upstream fixture.
#
# It is measured where requests leave: a stand-in upstream records every request
# the egress proxy and the paid search send, and the runtime sessions' own search
# permission point (the real broker.Session admission and its search allowance,
# over a stand-in runtime that tries to search) is exercised with the runtimes'
# tool configuration. Each test walks a whole product of conditions and compares
# what was sent with an oracle written from the rules, not from the code:
# * a paid API (Anthropic, OpenAI, Kimi Platform) as primary or backup 1 to 5,
#   enabled and approved, enabled but unapproved, or turned off in Model providers;
#   a fresh run, a retry, a resume, and a change made while the run is going, in
#   this process;
# * web search: Settings on or off, the agent's profile Auto, On or Off, the run
#   level (profile, Enable, Disable), the lead or its helper, search required or
#   not, on the agent's own subscription, a subscription helper or the paid search,
#   whose connection is approved, unapproved, paid search off in Settings, or
#   switched off; at the same four moments.
# Nothing is sent beyond loopback stand-ins.

from __future__ import annotations

import itertools
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.providers import accounts
from harness.runtime import dispatch_gate
from harness.runtime import proxy as proxy_mod

PAID_ROUTES = {"anthropic": ("/v1/messages", "ANTHROPIC_API_KEY", "claude-sonnet-5"),
               "openai": ("/chat/completions", "OPENAI_API_KEY", "gpt-5.6-terra"),
               "kimi": ("/chat/completions", "KIMI_API_KEY", "kimi-k3")}
STATES = ("approved", "unapproved", "off")
TIMINGS = ("fresh", "retry", "resume", "midrun")


# Stand-in provider upstream on loopback: records each POST path in `seen` (under
# a lock) and answers with a minimal message and chat completion.
class _Recorder(ThreadingHTTPServer):
    # Builds the request handler, binds a loopback port and starts serving in a daemon
    # thread.
    def __init__(self):
        self.seen: list[str] = []
        self.lock = threading.Lock()
        outer = self

        # Request handler that records and answers POSTs.
        class H(BaseHTTPRequestHandler):
            # Silences the request log.
            def log_message(self, *a):
                pass

            # Reads the body, records the path and answers 200 with a provider-shaped JSON
            # body.
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                with outer.lock:
                    outer.seen.append(self.path)
                body = json.dumps({
                    "id": "x", "type": "message", "role": "assistant", "model": "m",
                    "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": 1, "output_tokens": 1, "prompt_tokens": 1,
                              "completion_tokens": 1, "total_tokens": 2},
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": "ok"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    # Returns the recorder's base URL.
    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


# Provides, per test, a _Recorder with the proxy's upstreams for the three paid
# routes pointed at it and a test key held for each; shut down afterwards.
@pytest.fixture
def upstream(monkeypatch):
    from harness.runtime import credentials

    rec = _Recorder()
    for route, (_path, env, _model) in PAID_ROUTES.items():
        monkeypatch.setitem(proxy_mod.UPSTREAM, route,
                            rec.base + ("/v1" if route in ("openai", "kimi") else ""))
        monkeypatch.setitem(credentials._SECRETS, env, f"sk-test-{route}-0123456789")
    yield rec
    rec.shutdown()
    rec.server_close()


# Sends one minimal model request for `route` through the proxy with `token`.
# Returns: the HTTP status.
def _post(proxy, route: str, token: str) -> int:
    path, _env, model = PAID_ROUTES[route]
    body = json.dumps({"model": model, "max_tokens": 16,
                       "messages": [{"role": "user", "content": "hi"}]}).encode()
    req = urllib.request.Request(proxy.base_url + path, data=body, method="POST", headers={
        "Content-Type": "application/json", "x-api-key": token,
        "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


# Runs one paid-request case through the egress proxy: the route's permission
# state, the backup position and approval, and the timing (fresh, retry, resume, or
# a change mid-run).
# Returns: (requests that reached the upstream, requests the rules allow).
def _model_case(tmp_path, upstream, route, state, position, timing, n) -> tuple[int, int]:
    approved = 0.0 if state == "unapproved" else 5.0
    auth = dispatch_gate.Authorization(position=position, approved_usd=approved)
    allowed = state != "off" and (position == 0 or approved > 0)
    before = len(upstream.seen)
    if timing == "fresh" or timing == "retry":
        accounts.set_permitted(route, state != "off")
    else:
        accounts.set_permitted(route, True)
    with proxy_mod.egress(runs_root=tmp_path, run_id=f"run-{n}") as proxy:
        token, _ = proxy.state.mint(role="builder", adapter=route, auth=auth)
        sends = 2 if timing == "retry" else 1
        if timing == "midrun":
            # Sent while the connection was on (a request already on its way is
            # not recalled), then the person's change; the next is decided now.
            _post(proxy, route, token)
            accounts.set_permitted(route, state != "off")
            expect_first = position == 0 or approved > 0
            before += 1 if expect_first else 0
        elif timing == "resume":
            # The run was set up while it was on; the person changed it while
            # it was paused; the resumed process mints its grant anew.
            accounts.set_permitted(route, state != "off")
            token, _ = proxy.state.mint(role="builder", adapter=route, auth=auth)
        for _ in range(sends):
            _post(proxy, route, token)
    sent = len(upstream.seen) - before
    return sent, (2 if timing == "retry" else 1) * allowed


# Proves, over every route, state, position 0 to 5 and timing, that exactly the allowed requests
# reach the upstream: the connection must be on, and a backup needs an approved allowance.
def test_no_paid_request_leaves_unless_the_connection_is_on_and_its_position_is_approved(
        tmp_path, upstream, monkeypatch):
    wrong, total = [], 0
    for n, (route, state, position, timing) in enumerate(itertools.product(
            PAID_ROUTES, STATES, range(6), TIMINGS)):
        sent, allowed = _model_case(tmp_path, upstream, route, state, position, timing, n)
        total += sent
        if sent != allowed:
            wrong.append((route, state, position, timing, sent, allowed))
    assert wrong == [], f"dispatches differ from the rules: {wrong[:10]}"
    assert total >= 100, "the allowed requests were sent: the stand-in measures what leaves"


# ------------------------------------------------------------------ web search


