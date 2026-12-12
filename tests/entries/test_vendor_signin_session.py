# tests/entries/test_vendor_signin_session.py
# Purpose: Checks the Sign in and Sign out buttons of a skill pack's own account with its vendor
#   (harness.entries.vendor_signin_session, through GET/POST /api/entry-signin/<id>): the
#   vendor's own command is put in a sandbox of its own (only its installation read-only and its
#   account folder writable; a window sign-in given the person's screen, a terminal one none);
#   a terminal sign-in's words are shown with its folders said in words, a password prompt is
#   said to be secret, the person's answer is written to it and never kept or recorded; it ends
#   signed in when the vendor's own marker says so, and each sign-in's start and end is
#   recorded beside the account folder. A stand-in vendor program, never a real sign-in; the
#   sandbox is a stand-in too (jail.argv returns the program itself), its layout checked.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import json
import time

import pytest

from harness.entries import install, registry
from harness.entries import vendor_signin_session as sessions
from harness.entries import vendor_signins as accounts
from harness.runtime import jail

# A stand-in for Impeccable's engine: `login` asks for a password, then writes the engine's own
# signed-in marker in its IMPECCABLE_HOME; `logout` writes it signed out. It prints its folder,
# which the page must see in words.
STANDIN = r"""#!/usr/bin/env python3
import json, os, pathlib, sys
home = pathlib.Path(os.environ["IMPECCABLE_HOME"])
state = home / "account" / "0123456789abcdef" / "state.json"
state.parent.mkdir(parents=True, exist_ok=True)
if sys.argv[1:] == ["login"]:
    print("Signing in; your account is kept in " + str(home), flush=True)
    print("Open https://impeccable.style/device?code=ABCD to approve", flush=True)
    sys.stdout.write("Password: "); sys.stdout.flush()
    got = sys.stdin.readline().strip()
    ok = got == "hunter2"
    state.write_text(json.dumps({"signed_in": ok}))
    print("Signed in." if ok else "Wrong password.", flush=True)
else:
    state.write_text(json.dumps({"signed_in": False}))
    print("Signed out.", flush=True)
"""


def _impeccable():
    return registry.get("impeccable")


@pytest.fixture
def standin(tmp_path, monkeypatch):
    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    engine = inst / "bin" / "impeccable"
    engine.write_text(STANDIN, encoding="utf-8")
    engine.chmod(0o755)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    seen = []

    # The sandbox's stand-in: its settings (--setenv) given as bubblewrap would, then the program.
    def fake(spec, inner, *, missing):
        seen.append(spec)
        sets = [f"{g[1]}={g[2]}" for g in spec.mounts if g[0] == "--setenv"]
        return ["/usr/bin/env", *sets, *inner]

    monkeypatch.setattr(jail, "argv", fake)
    sessions._SESSIONS.clear()
    yield inst, seen
    for s in list(sessions._SESSIONS.values()):
        sessions._stop(s, "test over")
    sessions._SESSIONS.clear()


# Returns: The view of entry_id's sign-in once ``done(view)`` holds (or after 15 s).
def _until(entry_id, done):
    end = time.monotonic() + 15
    v = sessions.view(entry_id)
    while time.monotonic() < end and not done(v):
        time.sleep(0.05)
        v = sessions.view(entry_id)
    return v


def test_the_sandbox_has_only_its_installation_and_its_account_folder(standin, monkeypatch):
    inst, seen = standin
    argv, env, scrub = sessions.jailed(_impeccable(), "signin")
    where = accounts.folder("impeccable")
    spec = seen[-1]
    flat = [x for group in spec.mounts for x in group]
    assert ("--ro-bind", str(inst), str(inst)) in spec.mounts
    assert ("--bind", str(where), str(where)) in spec.mounts
    assert ("--setenv", "IMPECCABLE_HOME", str(where)) in spec.mounts
    # A terminal sign-in is given no screen, and bubblewrap starts with a clean environment.
    assert "DISPLAY" not in flat and "WAYLAND_DISPLAY" not in flat
    assert spec.forward is None and set(env) == {"PATH", "LANG"}
    assert argv[-2:] == [f"{inst}/bin/impeccable", "login"]
    assert (str(where), "its sign-in folder") in scrub and (str(inst), "its installation") in scrub


def test_a_window_sign_in_is_given_the_persons_screen_or_says_it_cannot(standin, monkeypatch,
                                                                       tmp_path):
    _inst, seen = standin
    # A vendor whose sign-in is a window of its own (Impeccable's account, made a window here:
    # no listed entry signs in with one since Unity was removed).
    imp = _impeccable()
    pack = imp.manifest.pack.model_copy(update={"account": imp.manifest.pack.account.model_copy(
        update={"signin_how": "window", "vendor": "Windowed"})})
    windowed = dataclasses.replace(imp, manifest=imp.manifest.model_copy(update={"pack": pack}))
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(ValueError, match="Windowed's window cannot open"):
        sessions.jailed(windowed, "signin")
    sock = tmp_path / "wayland-7"
    sock.touch()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-7")
    sessions.jailed(windowed, "signin")
    spec = seen[-1]
    assert ("--ro-bind", str(sock), str(sock)) in spec.mounts
    assert ("--setenv", "WAYLAND_DISPLAY", str(sock)) in spec.mounts


def test_a_terminal_sign_in_asks_hides_paths_and_never_keeps_the_answer(standin):
    v = sessions.start(_impeccable(), "signin")
    assert v["state"] == "running" and v["how"] == "terminal" and v["can_answer"]
    v = _until("impeccable", lambda v: v["secret"])
    assert v["secret"] and v["prompt"].startswith("Password")
    shown = "\n".join(v["lines"])
    where = str(accounts.folder("impeccable"))
    assert where not in shown and "(its sign-in folder)" in shown
    assert v["links"] == ["https://impeccable.style/device?code=ABCD"]
    sessions.send("impeccable", "hunter2")
    v = _until("impeccable", lambda v: v["state"] != "running")
    assert v["state"] == "ended" and v["signed_in"] is True, v
    assert v["said"] == "Signed in to Impeccable."
    assert "hunter2" not in json.dumps(v)
    rows = sessions.records("impeccable")
    assert [r["event"] for r in rows][-2:] == ["started", "ended"]
    assert rows[-1]["signed_in"] is True and "hunter2" not in sessions.records_path(
        "impeccable").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="No sign-in is waiting"):
        sessions.send("impeccable", "again")
    # Sign out: the vendor's own command, the same way.
    sessions.start(_impeccable(), "signout")
    v = _until("impeccable", lambda v: v["state"] != "running")
    assert v["signed_in"] is False and v["said"] == "Signed out."


def test_one_sign_in_at_a_time_and_stop(standin):
    sessions.start(_impeccable(), "signin")
    assert sessions.start(_impeccable(), "signin").get("joined") is True
    _until("impeccable", lambda v: v["secret"])
    v = sessions.cancel("impeccable")
    v = _until("impeccable", lambda v: v["state"] != "running")
    assert v["state"] == "stopped" and v["signed_in"] is False and "Stopped" in v["said"]


def test_the_routes_start_answer_and_refuse(standin, monkeypatch):
    from harness.ui import entry_accounts_routes as routes

    class H:
        def __init__(self):
            self.out = None

        def _json(self, status, body):
            self.out = (status, body)

    h = H()
    assert routes.get(h, "/api/entry-signin/impeccable", {}) and h.out[1]["state"] == "idle"
    assert routes.post(h, "/api/entry-signin/gitleaks", {}) and h.out[0] == 404
    assert routes.post(h, "/api/entry-signin/impeccable", {}) and h.out[0] == 200
    _until("impeccable", lambda v: v["secret"])
    assert routes.post(h, "/api/entry-signin/impeccable/answer", {"text": "nope"})
    v = _until("impeccable", lambda v: v["state"] != "running")
    assert v["signed_in"] is False and "without signing in" in v["said"]
