# tests/subscriptions/test_kimi_windows_way.py
# Purpose: Checks the Kimi Code CLI's one way out of Windows' sandbox
#   (kimi_server._windows_way): a relay to the stand-in for the stand-in CLI, a gate that
#   connects the stand-in's own name alone for the pinned CLI against stand-ins (so the CLI
#   keeps one credential key across launches), the Kimi gate outside a local-only process, and
#   no way at all for a local-only process with no stand-in.
# Used by: pytest (scripts/run_tests.py collects it).
# Nothing is started but the gates themselves; nothing leaves this PC.

from __future__ import annotations

import sys

import pytest

from harness.subscription import claude_code as cc
from harness.subscription import kimi_server as ks
from harness.subscription import zai_gate

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows' sandbox")


@pytest.fixture(autouse=True)
def fresh_way():
    ks._close_way()
    yield
    ks._close_way()


def _local(monkeypatch, oauth: str, base: str, standin: bool) -> None:
    monkeypatch.setattr(ks, "_local_only", lambda: True)
    monkeypatch.setenv(ks.OAUTH_HOST_ENV, oauth)
    monkeypatch.setenv(ks.BASE_URL_ENV, base)
    if standin:
        monkeypatch.setenv(ks.STANDIN_ENV, "standin.py")
    else:
        monkeypatch.delenv(ks.STANDIN_ENV, raising=False)


# Checks that the stand-in CLI reaches its stand-in through a relay on the stand-in's own
# port, with nothing renamed and no proxy.
def test_the_standin_cli_gets_a_relay_to_the_standin(monkeypatch):
    _local(monkeypatch, "http://127.0.0.1:4100", "http://127.0.0.1:4100/coding/v1", True)
    forward, env = ks._windows_way()
    assert env == {} and forward.port == 4100
    (way,) = ks._WAY.values()
    assert isinstance(way, zai_gate.LoopbackRelay) and forward.socket == way.path


# Checks that the pinned CLI against stand-ins names the stand-in by a fixed name on its
# port, through a proxy whose gate admits that name alone, the same at every launch.
def test_the_pinned_cli_names_the_standin_through_a_gate_of_that_name_alone(monkeypatch):
    _local(monkeypatch, "http://127.0.0.1:4200", "http://127.0.0.1:4200/coding/v1", False)
    forward, env = ks._windows_way()
    assert env[ks.OAUTH_HOST_ENV] == f"http://{ks.STANDIN_HOST}:4200"
    assert env[ks.BASE_URL_ENV] == f"http://{ks.STANDIN_HOST}:4200/coding/v1"
    proxy = f"http://127.0.0.1:{cc.STANDIN_PORT}"
    assert env["HTTPS_PROXY"] == env["HTTP_PROXY"] == env["ALL_PROXY"] == proxy
    assert forward.port == cc.STANDIN_PORT
    (way,) = ks._WAY.values()
    assert way.hosts == frozenset({ks.STANDIN_HOST}) and way.target_port == 4200
    assert way.resolve(ks.STANDIN_HOST, 4200) == ("127.0.0.1", 4200)
    # Asked again: the same names, the same gate.
    assert ks._windows_way()[1] == env and list(ks._WAY.values()) == [way]


# Checks that stand-ins on two ports are refused (the sandbox has one way out), and that a
# local-only process with no loopback stand-in gets no way out at all.
def test_two_standin_ports_are_refused_and_no_standin_means_no_way(monkeypatch):
    _local(monkeypatch, "http://127.0.0.1:4300", "http://127.0.0.1:4301/coding/v1", False)
    with pytest.raises(ks.ServerError):
        ks._windows_way()
    _local(monkeypatch, "https://auth.kimi.ai", "https://api.kimi.com/coding/v1", False)
    assert ks._windows_way() == (None, {})
    assert not ks._WAY


# Checks that outside a local-only process the CLI's one way out is the Kimi gate, which
# admits Kimi's own hosts alone.
def test_a_real_process_reaches_kimi_through_the_kimi_gate(monkeypatch):
    from harness.runtime.macos_net import KIMI_HOSTS

    monkeypatch.setattr(ks, "_local_only", lambda: False)
    forward, env = ks._windows_way()
    (way,) = ks._WAY.values()
    assert way.hosts == frozenset(h.lower() for h in KIMI_HOSTS) and way.target_port == 443
    assert env["HTTPS_PROXY"] == f"http://127.0.0.1:{cc.STANDIN_PORT}" and env["NO_PROXY"] == ""
    assert forward.socket == way.path


# A sandboxed start of the CLI (its token's rotation, its server's first answer, its ACP
# session's initialize) waits as long as a Windows launch may take: the launch first waits on
# the one access-list lock every Haskap process on the computer takes, held by others for up
# to a minute or more.
def test_a_sandboxed_start_waits_as_long_as_a_windows_launch_may(monkeypatch, tmp_path):
    import subprocess

    assert ks.START_SECONDS >= 180
    seen: dict = {}

    def run(argv, **kw):
        seen["timeout"] = kw.get("timeout")
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(ks, "cli_argv", lambda found, *a: (["kimi", *a], ()))
    monkeypatch.setattr(ks, "jail_argv", lambda argv, **kw: argv)
    monkeypatch.setattr(ks, "_env", lambda home, **kw: {})
    monkeypatch.setattr(ks.subprocess, "run", run)
    with pytest.raises(ks.ServerError):
        ks._rotate({}, tmp_path, tmp_path)
    assert seen["timeout"] == ks.START_SECONDS
