# tests/access/test_remote_access_not_ready.py
# Purpose: Checks that another device cannot open Haskap until it is ready (harness.runtime
#   .remote_access.READY): a saved "on" reads as off, nothing turns it on or makes a device
#   certificate, the server refuses the gateway's address, Settings and the command line say why, the
#   page agrees, and a gateway an earlier version started is stopped, but never another Haskap's.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pytest

from harness.access import commands, device_certs
from harness.runtime import desktop_host, remote_access
from tests.support import owner_auth_world
from tests.support.owner_auth_world import FWD, REMOTE, call

gmail = owner_auth_world.gmail
WHY = "Not ready yet"


# As people have it: not being tested. Remote access was turned on (by an earlier version) first.
@pytest.fixture
def was_on(monkeypatch):
    remote_access.enable(REMOTE)
    monkeypatch.delenv(remote_access.TRY_ENV)
    monkeypatch.setattr(remote_access, "READY", False)


# Replaces docker with one whose gateway reads folder (None: there is no gateway; "down": Docker does
# not answer) and that answers a stop with stop. Returns: the list of what it was asked.
def _docker(monkeypatch, folder, stop: int = 0) -> list[str]:
    asked = []

    def run(args, timeout):
        asked.append(args[0])
        if args[0] == "stop":
            return stop, ""
        if folder is None:
            return 1, "Error: No such object: haskap-gateway"
        return (1, "Cannot connect to the Docker daemon") if folder == "down" else (0, str(folder))

    monkeypatch.setattr(remote_access, "_docker", run)
    return asked


# Returns: what the setting's file holds.
def _saved() -> dict:
    return json.loads(remote_access.settings_path().read_text(encoding="utf-8"))


# Checks that what was on reads as off, and that it cannot be turned on again.
def test_a_saved_on_is_off_and_nothing_turns_it_on(was_on):
    assert _saved()["enabled"] is True
    assert not remote_access.load().enabled and remote_access.load().origins == (REMOTE,)
    with pytest.raises(ValueError, match=WHY):
        remote_access.enable(REMOTE)
    assert WHY in desktop_host.remote_access_unavailable()


# Checks the server: the gateway's address is refused with a session too, Turn on and Add a device say
# why, and nothing about VPNs is offered.
def test_the_server_refuses_another_device_and_says_why(gmail, was_on):
    w = gmail
    sid, had = w.setup(w.grant(), "/api/setup/start", {})[1]["session"], device_certs.listing()
    assert w.get("/api/meta", sid)[0] == 200
    assert call(w.base, "/api/meta", session=sid, headers=FWD)[0] in (401, 403)
    st, got, _ = call(w.base, "/api/access/start", method="POST", body={"origin": REMOTE}, session=sid)
    assert st == 200 and not got["ok"] and WHY in got["error"], got
    st, got, _ = call(w.base, "/api/access/enable", method="POST", body={"origin": REMOTE}, session=sid)
    assert st == 200 and not got["ok"] and WHY in got["error"], got
    st, got, _ = call(w.base, "/api/access/device-cert", method="POST", body={"name": "Phone"}, session=sid)
    assert st == 200 and not got["ok"] and WHY in got["error"], got
    assert device_certs.listing() == had, "no certificate was made"
    shown = w.get("/api/access", sid)[1]
    assert WHY in shown["unavailable"] and not shown["enabled"] and shown["gateway"]["vpns"] == [], shown


# Checks the command line makes no device's file either.
def test_the_command_line_makes_no_device_file(was_on, tmp_path, capsys):
    out = tmp_path / "phone.p12"
    assert commands.cmd_certs_make(argparse.Namespace(name="Phone", out=str(out), legacy=False)) == 2
    assert not out.exists() and WHY in capsys.readouterr().err


# Checks that the page says what the server enforces.
def test_the_page_agrees_with_the_server():
    page = (Path(remote_access.__file__).parents[1] / "ui" / "index.html").read_text(encoding="utf-8")
    said = re.search(r"^const OTHER_DEVICES = (true|false);$", page, re.MULTILINE)
    assert said and (said.group(1) == "true") is remote_access.READY


# Checks that the gateway of this Haskap is stopped once and stays off, keeping its address.
def test_a_gateway_from_before_is_stopped(was_on, monkeypatch):
    asked = _docker(monkeypatch, remote_access.gateway_dir())
    assert remote_access.close() and asked == ["inspect", "stop"]
    assert _saved()["enabled"] is False and _saved()["origin"] == REMOTE
    assert not remote_access.close() and asked == ["inspect", "stop"], "only once"


# Checks that another Haskap's gateway of the same name is left alone.
def test_another_haskaps_gateway_is_left_alone(was_on, monkeypatch, tmp_path):
    asked = _docker(monkeypatch, tmp_path / "elsewhere")
    assert remote_access.close() and asked == ["inspect"]


# Checks that it is tried again at the next start when Docker did not answer or did not stop it, and
# that without a gateway it is simply off.
def test_it_is_tried_again_when_docker_could_not(was_on, monkeypatch):
    _docker(monkeypatch, "down")
    assert not remote_access.close() and _saved()["enabled"] is True
    _docker(monkeypatch, remote_access.gateway_dir(), stop=1)
    assert not remote_access.close() and _saved()["enabled"] is True
    _docker(monkeypatch, None)
    assert remote_access.close() and _saved()["enabled"] is False


# Checks that a gateway being tested is not stopped.
def test_a_gateway_being_tested_goes_on(monkeypatch):
    remote_access.enable(REMOTE)
    asked = _docker(monkeypatch, remote_access.gateway_dir())
    assert not remote_access.close() and asked == [] and remote_access.load().enabled
