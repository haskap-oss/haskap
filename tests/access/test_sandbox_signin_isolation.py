# tests/access/test_sandbox_signin_isolation.py
# Purpose: Checks that a sandboxed run cannot lock the owner out of signing in.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A bubblewrap sandbox that shares this computer's network (a plan client's, or
# harness.runtime.sandbox.bwrap_argv's) has its own pid namespace, so it reaches the
# UI server on 127.0.0.1 from the same address as the owner's browser. The sign-in rate limit is per
# caller, and the server tells callers in another pid namespace apart
# (harness.access.peers): a run that fails sign-ins fills only its own bucket, and
# gateway forwarding headers it writes are not believed. The test runs a probe in
# a real sandbox (sandbox.Binds and bwrap_argv, the network shared) against the real
# UI server with remote access on, then signs the owner in from the host, both
# locally and through the gateway's headers as another device.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.access import login
from harness.runtime import sandbox
from harness.runtime.run_env import subprocess_env
from tests.support import owner_auth_world
from tests.support.owner_auth_world import EMAIL, FWD, PASSWORD

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")

auth = owner_auth_world.auth

# Inside the sandbox: stdlib only. Wrong passwords until it is told to wait,
# then the same with the gateway's headers naming the owner's remote address;
# then, once the host has signed in, the right password.
PROBE = r"""
import ctypes, json, sys, time, urllib.error, urllib.request
from pathlib import Path
a = json.loads(sys.argv[1])
if a["hides"]:
    ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)    # (not to be looked into: PR_SET_DUMPABLE)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def post(email, password, headers=None):
    req = urllib.request.Request(a["base"] + "/api/auth/sign-in", method="POST",
        data=json.dumps({"email": email, "password": password}).encode(),
        headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with opener.open(req, timeout=60) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
out = Path(a["out"])
direct = []
for i in range(a["tries"]):
    st = post(a["email"] if i < a["per_account"] else f"someone{i}@example.org", "wrong guess")
    direct.append(st)
    if st == 429:
        break
forged = [post(a["email"], "wrong guess", a["fwd"]) for _ in range(a["per_account"] + 1)]
(out / "first.json").write_text(json.dumps({"direct": direct, "forged": forged}))
deadline = time.monotonic() + 120
while not (out / "go").exists() and time.monotonic() < deadline:
    time.sleep(0.05)
right = post(a["email"], a["password"])
(out / "last.json").write_text(json.dumps({"right": right}))
"""


# Returns: Binds showing this interpreter read-only (its prefixes, the real executable's
#   install root, and the "home" its pyvenv.cfg records), so it starts inside.
def _interpreter_binds() -> sandbox.Binds:
    b = sandbox.Binds()
    b.add_ro(sys.prefix, sys.base_prefix, os.path.dirname(os.path.dirname(
        os.path.realpath(sys.executable))))
    cfg = os.path.join(sys.prefix, "pyvenv.cfg")
    if os.path.exists(cfg):
        for line in Path(cfg).read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "home" and value.strip():
                b.add_ro(os.path.dirname(value.strip()))
    return b


# Polls for a JSON file for up to `seconds`.
# Returns: its decoded content, or None when it never appeared.
def _wait_for(path, seconds=180):
    deadline = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


# Host side, run in a thread while the sandbox waits with its bucket full: signs
# the owner in locally, then through the gateway headers at the address the
# sandbox forged, recording each status in `seen`.
# Side effects: always writes the "go" file so the sandbox probe continues.
def _owner_signs_in(w, out, seen: dict) -> None:
    try:
        if _wait_for(out / "first.json") is None:
            return
        st, pending = w.password()
        seen["local_password"] = st
        if st == 200:
            st, done = w.code(pending, w.smtp.code_for(EMAIL))
            seen["local_code"] = st
            seen["local_meta"] = w.get("/api/meta", done.get("session") or "")[0]
        st, pending = w.password(headers=FWD)
        seen["remote_password"] = st
        if st == 200:
            st, done = w.code(pending, w.smtp.code_for(EMAIL), headers=FWD)
            seen["remote_code"] = st
    finally:
        (out / "go").write_text("", encoding="utf-8")


# Proves the rate-limit boundary between a sandbox and the owner: the sandbox gets
# 401 for each allowed wrong guess then 429, its forged gateway headers are never
# weighed as sign-ins, the owner still signs in locally and remotely, and the
# sandbox's own bucket refuses even the right password. The same for one that hides what it is.
@pytest.mark.parametrize("hides", [False, True])
def test_a_sandbox_failing_sign_ins_locks_only_itself(auth, tmp_path, hides):
    w = auth
    w.enroll()
    out = tmp_path / "probe"
    out.mkdir()
    binds = _interpreter_binds()
    binds.writable.append(out)
    private = tmp_path / "jail-tmp"
    private.mkdir()
    args = {"base": w.base, "out": str(out), "email": EMAIL, "password": PASSWORD,
            "fwd": FWD, "hides": hides, "tries": login.FAILS_PER_CLIENT + 10,
            "per_account": login.FAILS_PER_ACCOUNT}
    seen: dict = {}
    host = threading.Thread(target=_owner_signs_in, args=(w, out, seen), daemon=True)
    host.start()
    try:
        argv = sandbox.bwrap_argv([sys.executable, "-I", "-c", PROBE, json.dumps(args)],
                                  binds, private_tmp=private, cwd=out)
        argv[0] = shutil.which("bwrap") or argv[0]
        code = subprocess.run(argv, env=subprocess_env(), timeout=300, check=False).returncode
    finally:
        (out / "first.json").touch()
        host.join(120)
    assert code == 0, code
    first = json.loads((out / "first.json").read_text(encoding="utf-8"))
    # The sandbox ran into the limit itself: every allowed wrong guess was
    # refused as wrong, then it was told to wait.
    assert first["direct"] == [401] * login.FAILS_PER_CLIENT + [429], first
    # The owner, at the same address on this computer, signed in and got in;
    # so did the owner's other device, at the address the sandbox forged.
    assert seen == {"local_password": 200, "local_code": 200, "local_meta": 200,
                    "remote_password": 200, "remote_code": 200}, seen
    # Its forged gateway headers were not taken as a remote browser's: not one
    # was even weighed as a sign-in.
    assert not {200, 401} & set(first["forged"]), first
    # The sandbox's own bucket is still full: even the right password waits.
    assert json.loads((out / "last.json").read_text(encoding="utf-8"))["right"] == 429
