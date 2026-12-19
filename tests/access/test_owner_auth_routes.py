# tests/access/test_owner_auth_routes.py
# Purpose: Checks that every UI server route refuses a request without the owner's
#   session, and refuses a pending sign-in the same way.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A pending sign-in is a correct password whose code was not entered yet. The
# refusal is checked on this computer, through an SSH tunnel and through the
# HTTPS gateway. The sign-in steps (/api/auth/) and the setup routes (/api/setup/,
# which need the terminal's grant) are left out as public. The route list is read
# from the Handler class in harness/ui/server.py: every path literal it compares a
# request with, every prefix it routes on (with an id after it) and every
# prefix-and-suffix pair it matches together, so a route added later is covered
# without editing this test.

from __future__ import annotations

import ast
from pathlib import Path

from tests.support import owner_auth_world
from tests.support.owner_auth_world import EMAIL, FWD, call

SERVER = Path(__file__).resolve().parents[2] / "harness/ui/server.py"
# Answered without a session, on purpose.
PUBLIC = {"/api/auth/status", "/api/auth/sign-in", "/api/auth/verify", "/api/auth/resend",
          "/api/auth/cancel"}

auth = owner_auth_world.auth


# Returns every string constant inside an AST node.
def _strings(node) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant)
            and isinstance(n.value, str)]


# Returns sorted concrete request paths for every route the server's Handler
# knows, with "x" standing for an id and known actions appended to id routes.
def routes() -> list[str]:
    tree = ast.parse(SERVER.read_text(encoding="utf-8"))
    handler = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Handler")
    out: set[str] = set()
    for n in ast.walk(handler):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and \
                n.value.startswith(("/api/", "/auth/")):
            out.add(n.value + "x" if n.value.endswith("/") else n.value)
        # path.startswith(A) and path.endswith(B): A + an id + B.
        if isinstance(n, ast.BoolOp):
            starts, ends = [], []
            for v in n.values:
                if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute):
                    args = [s for a in v.args for s in _strings(a)]
                    if v.func.attr == "startswith":
                        starts += [a for a in args if a.startswith("/api/")]
                    elif v.func.attr == "endswith":
                        ends += [a for a in args if a.startswith("/")]
            out |= {s + "x" + e for s in starts for e in ends}
    # Routes parsed further after their prefix: an id and an action.
    for prefix in ("/api/run/x", "/api/conversation/x", "/api/providers/x", "/api/machines/x",
                   "/api/subscriptions/x", "/api/agent-profiles/x"):
        out |= {prefix + s for s in ("/report", "/artifact", "/patch", "/stop", "/key",
                                     "/test", "/events", "/stream", "/download")}
    # A run's Results, answered for the host run page by harness.ui.entries_routes, and the
    # host run routes (harness.ui.host_runs): behind the same session.
    out |= {"/api/run/x/results", "/api/run/x/result", "/api/run/x/result-slides",
            "/api/run/x/result-frame", "/api/entry-runs", "/api/entry-runs/x",
            "/api/entry-runs/x/publish", "/api/entry-runs/x/stop", "/api/catalog",
            "/api/catalog/x/install", "/api/entry-signin/x"}
    return sorted(out)


# Returns True for the sign-in and setup routes that answer without a session.
def _public(path: str) -> bool:
    return path in PUBLIC or path.startswith(("/api/auth/", "/api/setup/"))


# Sends one request with the given method, session and optional base URL and
# headers (an empty JSON body for POST and PUT).
# Returns: (status, decoded body).
def _refused(w, path, *, method, session="", base="", headers=None):
    st, body, _ = call(base or w.base, path, method=method, session=session, headers=headers,
                       body={} if method in ("POST", "PUT") else None)
    return st, body


# Checks that the route list read from the server source holds known routes and
# more than 80 paths.
def test_the_route_list_is_read_from_the_server():
    found = routes()
    for expected in ("/api/meta", "/api/library/items", "/api/conversations", "/api/access", "/api/providers",
                     "/api/attachments", "/api/agent-profiles/x", "/api/github/connect"):
        assert expected in found, expected
    assert len(found) > 80


# Proves the session boundary: every non-public route and method refuses no
# session and a pending sign-in's binding and pending tokens, directly, through
# the tunnel and through the gateway, and a forged id directly, without leaking a
# session. The pending sign-in still completes afterwards: refusals do not consume it.
def test_every_protected_route_refuses_no_session_and_a_pending_sign_in(auth):
    w = auth
    w.enroll()
    st, pending = w.password()
    assert st == 200
    holding = {"none": "", "binding": pending["binding"], "pending": pending["pending"],
               "forged": "x" * 43}
    ways = {"direct": ("", None), "tunnel": (w.tunnel.base, None), "gateway": ("", FWD)}
    checked = 0
    for path in routes():
        if _public(path):
            continue
        for method in ("GET", "POST", "PUT", "DELETE"):
            for way, (base, headers) in ways.items():
                for name, sid in holding.items():
                    if way != "direct" and name in ("forged",):
                        continue
                    st, body = _refused(w, path, method=method, session=sid, base=base,
                                        headers=headers)
                    assert st in (401, 403, 405, 501), (path, method, way, name, st, body)
                    if st == 401:
                        assert body.get("locked") is True or body.get("reason") == "signed_out"
                    assert "session" not in body
                    checked += 1
    assert checked > 1000
    # Nothing of it made a session, and the pending sign-in still works for its
    # own browser: refusal did not consume it.
    st, done = w.code(pending, w.smtp.code_for(EMAIL))
    assert st == 200
    assert w.get("/api/meta", done["session"])[0] == 200


# Proves that before any owner is enrolled every non-public route answers 401 or
# 403, and auth status reports no owner.
def test_before_any_owner_exists_nothing_answers_either(auth):
    w = auth
    for path in routes():
        if _public(path):
            continue
        for method in ("GET", "POST"):
            st, _ = _refused(w, path, method=method)
            assert st in (401, 403), (path, method, st)
    st, status = w.get("/api/auth/status")
    assert status["owner"] is False
