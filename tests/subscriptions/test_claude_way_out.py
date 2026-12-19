# tests/subscriptions/test_claude_way_out.py
# Purpose: Checks Claude Code's way out of its sandbox (claude_code._way_out): the confined
#   profile's allow-list gate when given, the stand-in of a local-only instance, the host's
#   network off Windows, and on Windows, whose sandbox has no network of its own, one
#   allow-list gate to the Claude subscription's hosts for the whole process.
# Used by: pytest (scripts/run_tests.py collects it).
# Nothing leaves 127.0.0.1: the gate is only asked for hosts it refuses.

from __future__ import annotations

import sys

import pytest

from adapters._shared.injail import unix_client
from harness.entries.support import NATIVE_HOSTS
from harness.subscription import claude_code as cc


# Checks that a given way out is used as it is, and that a confined profile without one
# gets none (its sandbox is then not started).
def test_a_given_way_out_is_used_and_a_confined_profile_gets_none_without_one():
    net = {"socket": "/run/x.sock", "ca": None}
    assert cc._way_out(cc.CLAUDE, net) is net
    assert cc._way_out(cc.GLM_CODING, net) is net
    assert cc._way_out(cc.GLM_CODING, None) is None


# Checks that a local-only instance's Claude Code reaches its stand-in alone, on every
# platform, and never Anthropic's gate.
def test_a_local_only_instance_reaches_its_stand_in_and_nothing_else(monkeypatch):
    stand = {"socket": "/run/standin.sock", "ca": "/run/ca.pem"}
    monkeypatch.setattr(cc, "local_only", lambda: True)
    monkeypatch.setattr(cc, "standin", lambda: stand)
    assert cc._way_out(cc.CLAUDE, None) is stand
    monkeypatch.setattr(cc, "standin", lambda: None)
    assert cc._way_out(cc.CLAUDE, None) is None


# Checks that off Windows the Claude subscription's sandbox shares the host's network.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows' sandbox has no network")
def test_off_windows_the_claude_plan_shares_the_hosts_network(monkeypatch):
    monkeypatch.setattr(cc, "local_only", lambda: False)
    assert cc._way_out(cc.CLAUDE, None) is None
    assert "HTTPS_PROXY" not in cc.env(cc.CLAUDE)


# Checks that on Windows the Claude subscription goes through one gate for the process, to
# the subscription's hosts alone, reached as Claude Code's proxy: any other host is refused.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' sandbox has no network")
def test_on_windows_the_claude_plan_goes_through_one_gate_to_anthropic_alone(monkeypatch):
    monkeypatch.setattr(cc, "local_only", lambda: False)
    monkeypatch.setattr(cc, "_GATE", [])
    try:
        way = cc._way_out(cc.CLAUDE, None)
        assert way is not None and way["ca"] is None
        assert cc._way_out(cc.CLAUDE, None)["socket"] == way["socket"], "one gate per process"
        gate = cc._GATE[0]
        assert gate.hosts == frozenset(NATIVE_HOSTS["claude_sub"])
        env = cc.env(cc.CLAUDE)
        assert env["HTTPS_PROXY"] == env["HTTP_PROXY"] == f"http://127.0.0.1:{cc.STANDIN_PORT}"
        s = unix_client.connect(str(way["socket"]), 10)
        try:
            s.sendall(b"CONNECT evil.example:443 HTTP/1.1\r\nHost: evil.example:443\r\n\r\n")
            assert s.recv(4096).startswith(b"HTTP/1.1 403")
        finally:
            s.close()
        assert gate.reached() == []
    finally:
        for g in cc._GATE:
            g.close()
