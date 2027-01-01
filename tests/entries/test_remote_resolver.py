# Purpose: The jail a machine starts (harness.entries.remote_agent._command) looks no names up
#   through the machine's resolver when it has no network of its own or a transparent way out,
#   whatever home's own view had, and never has its command changed for it.
from __future__ import annotations

import shutil

from harness.entries import remote_agent
from harness.runtime import host_view, jail_tie

RESOLVER = "/run/systemd/resolve"
PAIR = ["--tmpfs", RESOLVER]


def _has(cmd, pair):
    return any(cmd[i:i + 2] == pair for i in range(len(cmd) - 1))


def _command(monkeypatch, opts, inner, *, here=True, netjail=None):
    monkeypatch.setattr(host_view, "outside_tools", list)
    monkeypatch.setattr(host_view, "runtime_args", lambda: ["--ro-bind", "/usr", "/usr"])
    monkeypatch.setattr(host_view, "resolver_dirs", lambda: [RESOLVER] if here else [])
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/bin/bwrap")
    monkeypatch.setattr(remote_agent.os, "access", lambda *a, **k: True)
    argv = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", *opts,
            "--chdir", "/w", "--", *inner]
    req = {"argv": argv, "view_at": 4, **({"netjail": netjail} if netjail else {})}
    cmd = remote_agent._command(req)
    if netjail:
        cmd = cmd[cmd.index("--") + 1:]
    return cmd


def test_no_network_hides_the_machines_resolver(monkeypatch):
    cmd = _command(monkeypatch, ["--unshare-net"], ["/bin/true"])
    assert _has(cmd[:cmd.index("--")], PAIR)
    assert cmd.index("--tmpfs") < cmd.index("--chdir")


def test_homes_cover_is_dropped_where_the_machine_has_no_resolver(monkeypatch):
    cmd = _command(monkeypatch, ["--unshare-net", *PAIR], ["/bin/true"], here=False)
    assert not _has(cmd, PAIR)


def test_a_transparent_way_out_keeps_it_hidden(monkeypatch):
    cmd = _command(monkeypatch, PAIR, ["/bin/true"], netjail={"tcp": 1, "dns": 2})
    assert _has(cmd[:cmd.index("--")], PAIR)


def test_a_shared_network_keeps_the_resolver(monkeypatch):
    cmd = _command(monkeypatch, [], ["/bin/true"])
    assert not _has(cmd, PAIR)


def test_its_command_is_left_as_it_is(monkeypatch):
    cmd = _command(monkeypatch, ["--unshare-net"], ["/bin/echo", *PAIR])
    assert cmd[cmd.index("--") + 1:] == jail_tie.started(["/bin/echo", *PAIR])
