# tests/entries/test_mac_catalog.py
# Purpose: What a catalog entry is given or refused on a Mac (harness.entries.needs.mac_problem,
#   network_problem, support's MAC_EXEC_CHECK and mac_readiness), the browser relay's macOS
#   pieces (its Chrome policy command, its polled memory limit) and the Mac app's wiring, all
#   run on Linux by standing in for the platform; and, on a real Mac, the polled limit and the
#   relay's browser as the kernel keeps them.
# Used by: pytest.

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.entries import install, needs, registry, support
from harness.runtime import memory_limit

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

MAC = sys.platform == "darwin"
# The polled limit is macOS's, checked here on Linux by standing in for its readings: it holds
# POSIX process groups (os.getpgrp, os.killpg), which Windows has none of.
POSIX_GROUPS = pytest.mark.skipif(sys.platform == "win32",
                                  reason="the Mac's polled limit holds POSIX process groups "
                                         "(os.getpgrp, os.killpg), which Windows has none of")


def _m(entry_id):
    return registry.get(entry_id).manifest


# This process seen as the Mac app with its sandbox ready: platform, sandbox-exec, Chrome
# declared, the launcher's verified decision.
@pytest.fixture
def on_a_mac(monkeypatch):
    from harness.runtime import macos_jail, toolchain_install

    monkeypatch.setattr(support.sys, "platform", "darwin")
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    monkeypatch.setattr(macos_jail, "problem", lambda: "")
    real_access = os.access
    monkeypatch.setattr(os, "access", lambda p, m: True if str(p) == "/usr/bin/sandbox-exec"
                        else real_access(p, m))
    monkeypatch.setattr(toolchain_install, "chrome_unavailable", lambda: "")
    monkeypatch.setattr(memory_limit, "polled_problem", lambda: "")
    monkeypatch.setenv("HASKAP_NATIVE_DESKTOP", "1")
    monkeypatch.setenv("HASKAP_NATIVE_WORKFLOWS", "1")
    return monkeypatch


def test_each_need_has_its_mac_answer(on_a_mac):
    assert needs.problem("browser") == ""
    for need in ("display", "container", "container-engine", "container-daemon",
                 "service-stack", "gpu"):
        why = needs.problem(need)
        assert why == needs.MAC_REFUSALS[need] and "Linux so far" not in why
    assert "XQuartz" in needs.problem("display")
    assert "natively" in needs.problem("container")
    with pytest.raises(ValueError):
        needs.problem("teleporter")


def test_the_browser_is_refused_with_what_is_missing(on_a_mac):
    from harness.runtime import toolchain_install

    on_a_mac.setattr(toolchain_install, "chrome_unavailable",
                     lambda: "no verifiable Chrome is pinned for macOS")
    assert "no verifiable Chrome" in needs.problem("browser")
    on_a_mac.setattr(toolchain_install, "chrome_unavailable", lambda: "")
    on_a_mac.setattr(memory_limit, "polled_problem", lambda: "libproc answered nothing")
    assert "memory limit" in needs.problem("browser")


def test_hosts_are_given_and_the_public_web_and_interception_are_refused(on_a_mac):
    assert needs.network_problem(_m("osv-scanner")) == ""          # network.hosts only
    assert "network namespace" in needs.network_problem(_m("lychee"))   # web: public
    assert "hard-code" in needs.network_problem(_m("bambooai"))         # models.intercept
    assert "hard-code" in needs.network_problem(_m("ui-ux-pro-max"))    # pack.intercept


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_linux_and_windows_give_the_network(monkeypatch, platform):
    monkeypatch.setattr(needs.sys, "platform", platform)
    for eid in ("lychee", "bambooai", "osv-scanner"):
        assert needs.network_problem(_m(eid)) == ""


@pytest.mark.parametrize("entry_id,expected", [
    ("osv-scanner", ""),                                     # hosts through the way out
    ("claude-code", ""),
    ("openhands", ""),                                       # browser: verified Chrome
    # What macOS cannot hold natively runs in this Mac's Linux VM (harness.machines.local_vm):
    # until that VM is set up, the entry says so and how to set it up.
    ("goose", "checked before it runs, which on a Mac runs in this Mac's Linux VM"),
    ("lychee", "public web pages itself through Haskap's checks, which on a Mac runs in"),
    ("hermes-agent", "needs a virtual display, which on a Mac runs in this Mac's Linux VM"),
    ("trail-of-bits-skills", "Linux containers, which on a Mac runs in this Mac's Linux VM"),
    # The project's own Darwin build (Homebrew's libraries, named by its runner when missing).
    ("graphviz", ""),
    ("zaproxy", "runs only on Linux, which on a Mac runs in this Mac's Linux VM"),
])
def test_what_runs_on_a_mac_and_why_not(on_a_mac, entry_id, expected):
    m = _m(entry_id)
    conns = [c for c in support.CONNECTIONS if not support.adapter_refusal(m, c, "local")]
    whys = [support.here_refusal(m, c, "local") for c in conns]
    if expected:
        assert whys and all(expected in w for w in whys), whys
    else:
        assert "" in whys, whys


# Claude Code (and every entry that signs in to the Claude plan itself) keeps that sign-in in the
# Mac's Keychain, which its sandbox does not open: on the plan it is refused before it starts,
# saying why and what works instead; on an API key it runs.
def test_an_entry_on_its_own_claude_sign_in_is_refused_on_the_plan_in_the_mac_app(on_a_mac):
    m = _m("claude-code")
    why = support.here_refusal(m, "claude_sub", "local")
    assert "Keychain" in why and "Anthropic API key" in why, why
    assert support.here_refusal(m, "api_key", "local") == ""
    # Outside the Mac app (a source checkout, Linux) the plan is untouched.
    on_a_mac.delenv("HASKAP_NATIVE_DESKTOP")
    assert "Keychain" not in support.here_refusal(m, "claude_sub", "local")


def test_entries_run_on_a_mac_exactly_when_its_sandbox_is_ready(on_a_mac):
    from harness.runtime import macos_sandbox

    m = _m("osv-scanner")
    assert support.here_refusal(m, "api_key") == ""
    # The launcher found it NOT READY: "0" and its plain reason.
    on_a_mac.setenv("HASKAP_NATIVE_WORKFLOWS", "0")
    on_a_mac.setenv("HASKAP_NATIVE_NOT_READY_REASON", "the same-user checks did not all pass")
    why = support.here_refusal(m, "api_key")
    assert "verified macOS sandbox" in why and "did not all pass" in why
    # Outside the Mac app the controls themselves decide (once per process).
    on_a_mac.setenv("HASKAP_NATIVE_WORKFLOWS", "1")
    on_a_mac.delenv("HASKAP_NATIVE_DESKTOP")
    support._mac_available.cache_clear()
    on_a_mac.setattr(macos_sandbox, "available", lambda: (False, "signals leaked"))
    assert "signals leaked" in support.here_refusal(m, "api_key")
    support._mac_available.cache_clear()
    on_a_mac.setattr(macos_sandbox, "available", lambda: (True, ""))
    assert support.here_refusal(m, "api_key") == ""
    support._mac_available.cache_clear()


def test_platforms_read_as_families():
    assert support.platforms_name(("linux-x64", "linux-arm64")) == "Linux"
    assert support.platforms_name(("linux-x64",)) == "Linux x86-64"
    assert support.platforms_name(("linux-x64", "linux-arm64", "darwin-arm64")) == \
        "Linux and macOS on Apple silicon"
    assert support.platforms_name(("linux-x64", "linux-arm64", "darwin-x64",
                                   "darwin-arm64")) == "Linux and macOS"


def test_display_memory_limit_and_interception_refuse_on_a_mac(monkeypatch, tmp_path):
    from harness.entries import intercept
    from harness.runtime import display

    monkeypatch.setattr(sys, "platform", "darwin")
    memory_limit.problem.cache_clear()
    try:
        assert "cgroups" in memory_limit.problem()
    finally:
        monkeypatch.setattr(sys, "platform", "linux")
        memory_limit.problem.cache_clear()
    monkeypatch.setattr(sys, "platform", "darwin")
    assert display.problem() == needs.MAC_REFUSALS["display"]
    with pytest.raises(display.DisplayError):
        display.install()
    with pytest.raises(ValueError, match="network namespace"):
        intercept.prepare(tmp_path, (), {})


def test_install_brings_the_verified_chrome_on_a_mac(monkeypatch):
    from harness.runtime import toolchain_install

    monkeypatch.setattr(needs.sys, "platform", "darwin")
    calls = []
    monkeypatch.setattr(toolchain_install, "install_chrome",
                        lambda: calls.append("chrome") or "Google Chrome is installed")
    monkeypatch.setattr(toolchain_install, "install_pinned_tool",
                        lambda name: calls.append(name) or Path("/x"))
    entry = registry.get("openhands")
    out = needs.install_for(entry)
    assert "chrome" in calls and "relay_browser" not in calls
    assert any("Google Chrome" in line for line in out)


# ---------------------------------------------------------------------------------- the limit

def _table(rows):
    return lambda: {pid: {"ppid": pp, "pgrp": pg, "state": "S"} for pid, (pp, pg) in rows.items()}


@POSIX_GROUPS
def test_the_polled_limit_holds_the_supervisors_tree_and_its_groups():
    own = os.getpgrp()
    rows = {100: (os.getpid(), 100),   # the supervisor (its own group)
            101: (100, 101),           # sandbox-exec -> Chrome, leading its group
            102: (101, 101),           # a helper
            103: (1, 101),             # an orphan, still in the group
            200: (1, 200),             # someone else's
            300: (os.getpid(), own)}   # this process's own group: never held
    lim = memory_limit.PolledLimit(100, 100, table=_table(rows), footprint=lambda p: 1)
    assert lim.members() == {100, 101, 102, 103}


@POSIX_GROUPS
def test_over_the_limit_every_process_is_killed_and_the_run_told():
    rows = {100: (os.getpid(), 100), 101: (100, 101), 102: (101, 101)}
    killed, told = [], []
    lim = memory_limit.PolledLimit(
        100, 100, table=_table(rows), footprint=lambda p: 60 * 1024 * 1024,
        kill=lambda pid, sig: killed.append(("pid", pid, sig)),
        killpg=lambda pg, sig: killed.append(("pg", pg, sig)), on_exceeded=told.append)
    assert lim.check() is True
    assert ("pg", 101, SIGKILL) in killed and ("pid", 102, SIGKILL) in killed
    assert lim.oom and told and "memory limit of 100 MB" in told[0]
    assert lim.stop()["oom"] is True and lim.stop()["peak_mb"] == 180
    assert lim.check() is False            # once


@POSIX_GROUPS
def test_too_many_processes_are_ended_too_and_under_both_nothing_is():
    rows = {100: (os.getpid(), 100), **{p: (100, 100) for p in range(101, 110)}}
    killed = []
    lim = memory_limit.PolledLimit(100, 1000, tasks_max=20, table=_table(rows),
                                   footprint=lambda p: 1024, kill=lambda *a: killed.append(a),
                                   killpg=lambda *a: killed.append(a))
    assert lim.check() is False and not killed
    lim.tasks_max = 5
    assert lim.check() is True and lim.too_many and killed


@POSIX_GROUPS
def test_a_reading_that_fails_ends_the_browser():
    told = []

    def broken():
        raise OSError("libproc")

    lim = memory_limit.PolledLimit(100, 10, table=broken, kill=lambda *a: None,
                                   killpg=lambda *a: None, on_exceeded=told.append,
                                   interval=0.01).start()
    for _ in range(100):
        if told:
            break
        time.sleep(0.01)
    lim.stop()
    assert told and "could not be read" in told[0]


# ------------------------------------------------------------------------- the relay on a Mac

def test_the_relays_browser_policy_on_a_mac(monkeypatch, tmp_path):
    from harness.runtime import browser_relay, host_view, macos_seatbelt, sandbox

    app = tmp_path / "Google Chrome.app"
    exe = app / "Contents" / "MacOS" / "Google Chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(browser_relay, "MAC", True)
    monkeypatch.setattr(host_view, "mac_chrome", lambda: (app,))
    monkeypatch.setattr(sandbox, "secret_paths", list)
    monkeypatch.setattr(macos_seatbelt, "default_readable", lambda: ["/usr", "/bin"])
    svc = browser_relay.BrowserService(exe, record=None, downloads=tmp_path / "dl",
                                       local=True, parent=tmp_path)
    svc.downloads.mkdir()
    svc.gate_url = "http://127.0.0.1:41234"
    argv = svc.mac_argv()
    policy = argv[argv.index("--") - 1]
    assert "(deny default)" in policy
    assert '(allow network-outbound (remote tcp "localhost:41234"))' in policy
    assert policy.count("network-outbound (remote") == 1          # its gate, nothing else
    assert "MachPortRendezvousServer" in policy                    # the Chrome tool policy
    assert "(deny process-info*)" in policy                        # others stay invisible
    # Started as the Mac's other Chrome tools are: its real folder, the profile made first,
    # HOME and the temporary folders (and its working directory) in its own scratch folder.
    assert svc.dir == Path(os.path.realpath(svc.dir))
    assert (svc.dir / "profile").is_dir()
    env = svc.mac_env()
    scratch = svc.mac_scratch()
    assert scratch.is_dir() and scratch.parent == svc.dir
    assert {env[k] for k in ("HOME", "TMPDIR", "TMP", "TEMP")} == {str(scratch)}
    assert f"MAC_CHROMIUM_TMPDIR={scratch}" in argv
    inner = argv[argv.index("--") + 1:]
    assert str(exe) in inner and "--proxy-server=http://127.0.0.1:41234" in inner
    assert f"--user-data-dir={svc.dir / 'profile'}" in inner
    assert not any(a.startswith("--user-data-dir=/tmp/haskap-browser-profile") for a in inner)
    # The entry reaches it at its own loopback port, never a bound socket.
    svc.port = 45678
    assert svc.env() == {browser_relay.CDP_ENV: "http://127.0.0.1:45678"}
    assert svc.address() == "127.0.0.1:45678"
    assert svc.wrap(["agent"], "/usr/bin/python3") == ["agent"]
    with pytest.raises(browser_relay.BrowserError):
        svc.mounts()
    svc.close()


def test_linux_keeps_its_relay(monkeypatch, tmp_path):
    from harness.runtime import browser_relay

    monkeypatch.setattr(browser_relay, "MAC", False)
    svc = browser_relay.BrowserService(Path("/bin/true"), record=None, downloads=tmp_path,
                                       local=True, parent=tmp_path)
    assert svc.env() == {browser_relay.CDP_ENV: f"http://127.0.0.1:{browser_relay.CDP_PORT}"}
    assert svc.address() == ""
    assert svc.wrap(["a"], "py")[:2] == ["py", "-I"]
    svc.close()


# On a Mac the relay's CDP endpoint is a loopback port, which every program on the Mac (of
# any user) can reach: only the entry's own jail is served, as its way out's relay serves it
# alone (macos_jail.LoopbackRelay), never another program that asks /json/version for the
# endpoint and then drives the browser.
def test_the_relays_loopback_port_serves_the_entrys_jail_alone(monkeypatch, tmp_path):
    import http.client

    from harness.runtime import browser_relay, macos_jail

    monkeypatch.setattr(browser_relay, "MAC", True)
    monkeypatch.setattr(macos_jail.LoopbackRelay, "OWNER_WAIT", 0.2)
    svc = browser_relay.BrowserService(Path("/bin/true"), record=None, downloads=tmp_path,
                                       local=True, parent=tmp_path)
    svc.version = {}
    asked: list = []

    def verify(owner, peer, port):
        asked.append((owner, port))
        return owner == 4242

    svc._verify = verify

    def get() -> tuple[int, bytes]:
        c = http.client.HTTPConnection("127.0.0.1", svc.port, timeout=5)
        try:
            c.request("GET", "/json/version", headers={"Host": f"127.0.0.1:{svc.port}"})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    try:
        svc._serve()
        # No jail named yet, or another one: refused, and the endpoint is never told.
        status, body = get()
        assert status == 403 and svc.endpoint.encode() not in body
        svc.owned_by(1111)
        status, body = get()
        assert status == 403 and svc.endpoint.encode() not in body
        assert asked and asked[-1] == (1111, svc.port)
        # The entry's own jail is served.
        svc.owned_by(4242)
        status, body = get()
        assert status == 200 and svc.endpoint.encode() in body
        # A caller that starts the jail itself (broker.command) opens it to this Mac.
        svc.owned_by(1111)
        svc.open_to_this_mac()
        assert get()[0] == 200
    finally:
        svc.close()


# --------------------------------------------------------------- the Chrome policy's controls

@pytest.mark.skipif(sys.platform == "win32",
                    reason="the Seatbelt controls' folder is under macOS's /tmp "
                           "(macos_seatbelt.PROBE_BASE), which Windows has none of")
def test_the_controls_fixture_is_short_enough_for_a_socket(monkeypatch, tmp_path):
    import tempfile

    from harness.runtime import macos_seatbelt

    deep = tmp_path / ("d" * 60) / ("e" * 60)
    deep.mkdir(parents=True)
    monkeypatch.setenv("TMPDIR", str(deep))
    monkeypatch.setattr(tempfile, "tempdir", None)
    seen = []

    def profile(writable, **_kw):
        seen.append(Path(writable[0]))
        return "(version 1)"

    monkeypatch.setattr(macos_seatbelt, "profile", profile)
    monkeypatch.setattr(macos_seatbelt, "SANDBOX_EXEC", str(tmp_path / "no-sandbox-exec"))
    assert macos_seatbelt._controls(chrome=True) is None
    own = seen[0]
    assert str(own).startswith(os.path.realpath(macos_seatbelt.PROBE_BASE))
    assert len(str(own / "hk.sock").encode()) < 104
    # A control that cannot run says why, not just that it did not.
    assert macos_seatbelt.LAST_FAILURE and "no-sandbox-exec" in macos_seatbelt.LAST_FAILURE[0]


def test_a_control_that_prints_nothing_reports_its_error(monkeypatch):
    import types

    from harness.runtime import macos_seatbelt

    done = types.SimpleNamespace(stdout="", returncode=1,
                                 stderr="Traceback\nOSError: AF_UNIX path too long\n")
    with pytest.raises(ValueError, match="AF_UNIX path too long"):
        macos_seatbelt._parsed(done, "the Chrome controls")
    monkeypatch.setattr(macos_seatbelt.sys, "platform", "darwin")
    monkeypatch.setattr(macos_seatbelt.os.path, "isfile", lambda p: True)

    def fails(**_kw):
        macos_seatbelt.LAST_FAILURE[:] = ["the Chrome controls printed no result (exit 1)"]

    monkeypatch.setattr(macos_seatbelt, "_controls", fails)
    macos_seatbelt.chrome_probe.cache_clear()
    try:
        _, problems = macos_seatbelt.chrome_probe()
    finally:
        macos_seatbelt.chrome_probe.cache_clear()
        macos_seatbelt.LAST_FAILURE.clear()
    assert "printed no result" in problems[0]


# ------------------------------------------------------------------------- the Mac app

def test_the_mac_app_offers_catalog_runs_with_its_workflows():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "desktop" / "native-macos"
                           / "runtime"))
    import launcher

    offered = launcher.workflow_capabilities()["catalog_entries"]
    if sys.platform != "darwin":
        assert offered is False   # not a Mac
    else:
        # On a Mac: exactly when the Seatbelt readiness controls pass.
        from harness.runtime import macos_sandbox

        assert offered is macos_sandbox.available()[0]


# ------------------------------------------------------------------------- a real Mac

@pytest.mark.skipif(not MAC, reason="needs macOS")
def test_the_polled_limit_ends_a_real_group_on_this_mac():
    assert memory_limit.polled_problem() == ""
    assert memory_limit.footprint(os.getpid()) > 0
    p = subprocess.Popen(["/bin/sh", "-c", "sleep 30 & sleep 30 & wait"],
                         start_new_session=True)
    try:
        time.sleep(0.3)
        told = []
        lim = memory_limit.PolledLimit(p.pid, 1, on_exceeded=told.append, interval=0.05).start()
        p.wait(timeout=10)
        lim.stop()
        assert told and lim.oom
        assert p.returncode == -SIGKILL
    finally:
        if p.poll() is None:
            p.kill()


@pytest.mark.skipif(not MAC, reason="needs macOS")
def test_the_relays_browser_runs_confined_on_this_mac(tmp_path):
    from harness.runtime import browser_relay, confine_check

    try:
        exe = browser_relay.mac_browser()
    except browser_relay.BrowserError as exc:
        pytest.skip(str(exc))
    if confine_check.chrome_problems():
        pytest.skip("the Chrome tool policy's controls do not pass here")
    svc = browser_relay.BrowserService(exe, record=tmp_path / "b.jsonl",
                                       downloads=tmp_path / "dl", local=True)
    try:
        svc.start()
        assert svc.version.get("product", "").startswith(("Chrome", "HeadlessChrome"))
        assert svc.address().startswith("127.0.0.1:")
        assert svc.limit is not None and svc.limit.members()
    finally:
        svc.close()


# Haskap's checks pass over a reviewer whose agent cannot run here: in the Mac app, Claude
# Code on the Claude plan (its sign-in is in the Keychain), never Codex on a ChatGPT plan.
def test_a_claude_plan_reviewer_is_passed_over_in_the_mac_app(on_a_mac):
    from harness.host import checks

    assert "Keychain" in checks._reviewer_refusal("claude-code/claude-sonnet-5-5")
    assert "Keychain" not in checks._reviewer_refusal("chatgpt/gpt-6.1-sol")
