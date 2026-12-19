# tests/entries/test_vendor_signins.py
# Purpose: Checks a skill pack's own account with its vendor (harness.entries.vendor_signins,
#   manifest pack.account; Impeccable's): its folder in Haskap's state folder, private, among
#   the sandbox's secret paths; bound read-write into its host's jail with the engine's own
#   settings pointed at it, and not on a machine; the vendor's own sign-in and sign-out commands
#   (launch, run by the Sign in button in a sandbox: test_vendor_signin_session.py), never shown
#   as a command or path; signed in or out read from the vendor's own marker only; the entry's
#   card saying so (an optional account says what it adds); and a manifest's account checked.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import stat
import sys

import pytest

from harness.entries import broker, install, manifest, registry
from harness.entries import vendor_signins as accounts
from tests.entries.test_impeccable_pack import _standin_install


def _impeccable():
    return registry.get("impeccable")


def test_its_folder_is_private_and_a_secret_path():
    from harness.runtime import sandbox

    d = accounts.ensure("impeccable")
    assert d == accounts.folder("impeccable") and d.parent == accounts.root()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert accounts.root() in sandbox.secret_paths()


def test_signed_in_is_read_from_the_vendors_marker_only(tmp_path):
    a = _impeccable().manifest.pack.account
    assert not accounts.signed_in(a, tmp_path / "none")
    state = tmp_path / "account" / "0123456789abcdef" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"signed_in": False}), encoding="utf-8")
    assert not accounts.signed_in(a, tmp_path)
    state.write_text(json.dumps({"signed_in": True, "issuer": "https://api.impeccable.style"}), encoding="utf-8")
    assert accounts.signed_in(a, tmp_path)


def test_the_sign_in_is_the_vendors_own_command_and_the_card_shows_no_path(tmp_path,
                                                                           monkeypatch):
    inst = tmp_path / "inst"
    _standin_install(inst)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    card = accounts.card(_impeccable())
    where = accounts.folder("impeccable")
    assert card["name"] == "Impeccable account" and card["signed_in"] is False
    # Optional: what signing in adds, never shown as missing; a Sign in button, no command.
    assert card["required"] is False and "critiques and audits" in card["adds"]
    assert card["how"] == "terminal" and card["can_sign_in"] and card["can_sign_out"]
    assert not any(str(where) in str(v) or str(inst) in str(v) for v in card.values())
    assert accounts.blocker(_impeccable()) == ""
    got = accounts.launch(_impeccable(), "signin")
    if sys.platform == "win32":
        # A script, which Windows cannot start by its first line: started on the interpreter
        # it names (as a pack's tools are there), whose folder the sign-in's sandbox reads.
        from pathlib import Path

        assert got["argv"][-2:] == [str(inst / "bin" / "impeccable"), "login"]
        assert got["reads"] == [Path(got["argv"][0]).parent]
    else:
        assert got["argv"] == [f"{inst}/bin/impeccable", "login"] and got["reads"] == []
    assert got["env"] == {"IMPECCABLE_HOME": str(where), "IMPECCABLE_CREDENTIAL_STORE": "file"}
    assert accounts.launch(_impeccable(), "signout")["argv"][-1] == "logout"
    monkeypatch.setattr(install, "installed", lambda e: None)
    assert accounts.card(_impeccable())["can_sign_in"] is False
    with pytest.raises(ValueError, match="Install"):
        accounts.launch(_impeccable())


def _req(tmp_path, monkeypatch):
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (ws, ptmp):
        d.mkdir(parents=True)
    engine = _standin_install(inst)
    program = "/bin/true"
    if sys.platform == "win32":
        # (The engine's name there, and a program in a place its host is given.)
        engine.with_name("impeccable.exe").write_bytes(b"MZ")
        program = str(ws / "host.exe")
        (ws / "host.exe").write_bytes(b"MZ")
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    return b, {"op": "launch", "entry": "claude-code", "pack": "impeccable",
               "proxy_socket": "/tmp/relay.sock",
               "plan": {"argv": [program], "env": {}, "chdir": str(ws), "ro": [],
                        "rw": [str(ws)]}}


def test_the_host_is_given_the_account_folder_read_write(tmp_path, monkeypatch):
    b, req = _req(tmp_path, monkeypatch)
    got = b._launch(req)
    where = str(accounts.folder("impeccable").resolve())
    assert got.env["IMPECCABLE_HOME"] == where
    assert got.env["IMPECCABLE_CREDENTIAL_STORE"] == "file"
    assert ("--bind", where, where) in got.layout.mounts
    # A machine's run has no sign-in (it stays on this computer); its tools work signed out.
    got = b._launch(req, remote=True)
    assert "IMPECCABLE_HOME" not in got.env


@pytest.mark.parametrize("change, why", [
    ({"env": {}}, "env"), ({"env": {"IMPECCABLE_HOME": "/x"}}, "account folder"),
    ({"signin": " "}, "signin"), ({"state_file": "../x"}, "state_file"),
    ({"env": {"PATH": "{account}"}}, "env"),
])
def test_a_manifests_account_is_checked(change, why):
    good = {"name": "A", "env": {"X_HOME": "{account}"}, "signin": "x login {account}",
            "state_file": "s.json"}
    manifest.PackAccount(**good)
    with pytest.raises(ValueError, match=why):
        manifest.PackAccount(**{**good, **change})
