# tests/entries/test_macos_broker.py
# Purpose: The entry broker's launch path on macOS (harness.entries.broker with
#   harness.runtime.macos_jail), run on Linux by setting sys.platform and building the jail in
#   a temporary home and scratch: what an entry is given (its installation read-only, the run's
#   places writable, an empty private home, the risk socket at the real path it has on a Mac,
#   its way out on a loopback port of this launch's own) and what is refused in plain words
#   (commands checked at exec, a need macOS cannot give, the public web, a login shell, a live
#   preview). Also the browser need's one extra loopback endpoint, the signalling of a whole
#   jail through libproc, and what the run is told about the protections.
# Used by: pytest (scripts/run_tests.py collects it). Nothing is started under sandbox-exec
#   here (tests/native_runtime/test_macos_jail.py's darwin-marked check does that on a Mac).

from __future__ import annotations

import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, registry
from harness.entries.manifest import EntryManifest
from harness.runtime import macos_jail, winsock_unix
from tests.entries.test_manifest_and_registry import _m

# A Seatbelt policy built and checked (got.cmd()) on a POSIX computer standing in for a Mac:
# Windows cannot stand in, its paths (C:\...) being no Mac's and its libc no Mac's either.
POSIX_STAND_IN = pytest.mark.skipif(sys.platform == "win32",
                                    reason="a POSIX computer stands in for a Mac here; its "
                                           "Seatbelt policy is checked against this "
                                           "computer's paths and libc")


# A broker for a run on "macOS", with one installed entry made from ``changes`` to the
# manifest fixture, its way-out socket bound, and macos_jail building in this test's folders.
@pytest.fixture
def mac(tmp_path, monkeypatch):
    def make(**changes):
        inst, src, work, out = (tmp_path / n for n in ("inst", "src", "work", "out"))
        home, scratch, tmp = (tmp_path / n for n in ("home", "scratch", "tmp"))
        for d in (inst, src, work, out, home, scratch, tmp):
            d.mkdir(exist_ok=True)
        (inst / "python3").write_text("#!/bin/sh\n", encoding="utf-8")
        entry = SimpleNamespace(id="echo-agent",
                                manifest=EntryManifest.model_validate(_m(**changes)),
                                adapter_dir=src, source_dir=src)
        monkeypatch.setattr(registry, "get",
                            lambda eid, base=None: entry if eid == entry.id else None)
        monkeypatch.setattr(install, "installed", lambda e: inst)
        monkeypatch.setattr(install, "interpreter_root", lambda d: None)
        relay_sock = tmp / "relay.sock"
        srv = winsock_unix.unix_listen(str(relay_sock), 2)
        risk_sock = tmp / "risk.sock"
        risk = winsock_unix.unix_listen(str(risk_sock), 2)
        real_build = macos_jail.build
        monkeypatch.setattr(macos_jail, "build",
                            lambda layout, argv, **kw: real_build(
                                layout, argv, home=str(home), scratch_parent=str(scratch),
                                **kw))
        monkeypatch.setattr(sys, "platform", "darwin")
        # This Linux machine stands in for a Mac with sandbox-exec; nothing is started.
        monkeypatch.setattr(macos_jail, "problem", lambda: "")
        b = broker.Broker(tmp / "b.sock", private_tmp=tmp, writable=[work, out])
        request = {"op": "launch", "entry": entry.id, "proxy_socket": "/tmp/relay.sock",
                   "plan": {"argv": [str(inst / "python3"), "-c", "pass"],
                            "env": {"HTTPS_PROXY": f"http://127.0.0.1:{broker.PROXY_PORT}"},
                            "chdir": str(work), "ro": [str(inst), str(src)],
                            "rw": [str(work), str(out)]}}
        return SimpleNamespace(broker=b, request=request, entry=entry, inst=inst, work=work,
                               out=out, home=home, risk="/tmp/risk.sock",
                               risk_real=risk_sock.resolve(), close=lambda: (srv.close(),
                                                                             risk.close()))

    made: list = []

    def build(**changes):
        world = make(**changes)
        made.append(world)
        return world

    yield build
    for world in made:
        world.close()
        world.broker.stop()


def test_an_entry_on_a_mac_gets_its_places_an_empty_home_and_its_own_way_out(mac):
    world = mac()
    got = world.broker._launch({**world.request,
                                "risk_socket": world.risk})
    cmd = got.cmd()
    policy = got.mac.policy
    assert Path(cmd[0]).name == "sandbox-exec"
    assert f'(allow file-read* (subpath "{world.inst.resolve()}"))' in policy
    assert f'(allow file-write* (subpath "{world.work.resolve()}"))' in policy
    # Nothing of the owner's home, and no network but this launch's own loopback port.
    assert f'(subpath "{world.home.resolve()}")' not in policy
    port = got.mac.relay.port
    assert port and port != broker.PROXY_PORT
    assert f'(allow network-outbound (remote tcp "localhost:{port}"))' in policy
    env = got.program_env(got.env)
    assert env["HTTPS_PROXY"] == f"http://127.0.0.1:{port}"
    assert env["HOME"].startswith(str(Path(got.mac.scratch)))
    # Seatbelt cannot show a socket at another path: the entry is told where it really is.
    assert env["HASKAP_RISK_SOCKET"] == str(world.risk_real)
    assert f'(allow network-outbound (subpath "{world.risk_real}"))' in policy
    scratch = Path(got.mac.scratch)
    got.unmake()
    # Its private folders and its relay are gone with it.
    assert got.mac is None and not scratch.exists()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()


# An entry whose commands are each checked at exec stays refused on a Mac, in the words the
# catalog page uses, whatever the run asks for.
def test_commands_checked_at_exec_are_refused(mac):
    world = mac(controls__risky_commands="execve-audit")
    got = world.broker._launch({**world.request, "risk_socket": world.risk})
    with pytest.raises(broker.Refused, match="checks every command before it runs"):
        world.broker._exec_guard(got, {**world.request, "risk_socket": world.risk})
    got.unmake()


# A launch that only asked for a record of its execs runs, with no record kept: Linux's
# seccomp audit has no macOS form, and the run is told which protections it has.
def test_a_record_of_its_execs_is_not_kept(mac):
    world = mac()
    got = world.broker._launch(world.request)
    assert world.broker._exec_guard(got, {**world.request,
                                          "exec_record": str(world.out / "execs.jsonl")}) is None
    assert broker._protections() == {"start_env": "descriptor", "landlock": 0,
                                     "jail": "seatbelt", "exec_record": False}
    got.unmake()


@pytest.mark.parametrize("changes, words", [
    ({"sandbox": {"needs": ["display"]}}, "virtual X display"),
    ({"sandbox": {"needs": ["container"],
                  "image": {"ref": "docker.io/library/python",
                            "digest": "sha256:" + "b" * 64}}}, "Linux container image"),
    ({"sandbox": {"needs": ["container-engine"],
                  "engine_images": [{"ref": "docker.io/library/alpine",
                                     "digest": "sha256:" + "c" * 64}]}}, "container engine"),
    ({"compute": {"gpu": "required"}}, "GPU passed into its sandbox"),
    ({"network": {"web": "public"}}, "reads public web pages itself"),
    ({"models": {"protocol": "openai-chat", "intercept": ["api.openai.com"],
                 "env": {"base_url": "OPENAI_BASE_URL", "key": "OPENAI_API_KEY"},
                 "connections": {"api_key": "proxy", "openrouter": "proxy", "local": "proxy",
                                 "claude_sub": "rehost", "chatgpt_sub": "rehost",
                                 "kimi_sub": "rehost", "glm_sub": "rehost",
                                 "copilot_sub": "rehost"}}}, "stand in for model hosts"),
])
def test_what_a_mac_cannot_give_is_refused_before_anything_starts(mac, changes, words):
    world = mac(**changes)
    with pytest.raises(broker.Refused, match=words):
        world.broker._launch(world.request)


def test_a_login_shell_and_a_live_preview_are_refused(mac):
    world = mac(sandbox={"preview": True})
    plan = dict(world.request["plan"])
    with pytest.raises(broker.Refused, match="checked shell"):
        world.broker._launch({**world.request,
                              "plan": {**plan, "login_shell": str(world.inst / "bash")}})
    with pytest.raises(broker.Refused, match="live preview"):
        world.broker._launch({**world.request, "preview_dir": str(world.out / "preview")})


# The browser need: its relay is already listening on a loopback port of its own, which is the
# one more endpoint the entry's policy allows; nothing is bound into the jail for it.
@POSIX_STAND_IN
def test_the_browser_relay_is_the_one_extra_endpoint(mac, monkeypatch):
    from harness.entries import needs as entry_needs

    world = mac(sandbox={"needs": ["browser"]})
    monkeypatch.setattr(entry_needs, "mac_problem",
                        lambda need: "" if need == "browser" else "no")
    relay = SimpleNamespace(address=lambda: "127.0.0.1:45678",
                            env=lambda: {"HASKAP_BROWSER": "http://127.0.0.1:45678"},
                            wrap=staticmethod(lambda argv, python: list(argv)),
                            mounts=lambda: pytest.fail("nothing is bound in on a Mac"))
    got = world.broker._launch(world.request, browser=relay)
    assert got.endpoints == ("127.0.0.1:45678",)
    got.cmd()
    assert '(allow network-outbound (remote tcp "localhost:45678"))' in got.mac.policy
    assert got.program_env(got.env)["HASKAP_BROWSER"] == "http://127.0.0.1:45678"
    got.unmake()


# The covers a plan asks for: a folder it must see empty and never write is denied outright
# (macOS cannot show an empty folder at another place, and an unreadable one is not weaker),
# and a folder it may read but never change keeps its reads with every write denied, the
# unlinking of the folders on the way to it included.
@POSIX_STAND_IN
def test_hidden_and_sealed_places(mac):
    world = mac()
    hidden = world.work / "skills"
    sealed = world.work / "links"
    sealed.mkdir()
    (sealed / "a.md").write_text("x", encoding="utf-8")
    plan = {**world.request["plan"], "hidden": [str(hidden)], "sealed": [str(sealed)]}
    got = world.broker._launch({**world.request, "plan": plan})
    got.cmd()
    policy = got.mac.policy
    assert f'(deny file-read* file-write* (subpath "{hidden.resolve()}"))' in policy
    assert f'(deny file-write* (subpath "{sealed.resolve()}"))' in policy
    assert f'(deny file-write-unlink (literal "{sealed.resolve()}"))' in policy
    got.unmake()


# A plan whose builds use only its pinned toolchain gets none of this Mac's own compilers:
# /usr/bin's shims, what they load in the active developer directory, Homebrew's and the
# headers of both are denied (on Linux they are covered with an empty device instead).
@POSIX_STAND_IN
def test_no_system_build_tools_on_a_mac(mac, monkeypatch, tmp_path):
    from harness.entries import broker as broker_mod
    from harness.runtime import macos_seatbelt

    clt = tmp_path / "CommandLineTools"
    (clt / "usr" / "bin").mkdir(parents=True)
    (clt / "usr" / "bin" / "clang").write_text("#!/bin/sh\n", encoding="utf-8")
    (clt / "SDKs").mkdir()
    monkeypatch.setattr(macos_seatbelt, "developer_readable", lambda: [str(clt)])
    world = mac()                      # this Linux machine as a Mac, from here on
    groups = broker_mod._without_build_tools()
    assert ("--ro-bind", "/dev/null", str(clt / "usr" / "bin" / "clang")) in groups
    assert ("--tmpfs", str(clt / "SDKs")) in groups
    got = world.broker._launch({**world.request,
                                "plan": {**world.request["plan"],
                                         "no_system_build_tools": True}})
    got.cmd()
    assert f'(deny file-read* file-write* (subpath "{clt / "SDKs"}"))' in got.mac.policy
    assert f'(deny process-exec (subpath "{clt / "usr" / "bin" / "clang"}"))' in got.mac.policy
    got.unmake()


# A pause, a resume and a stop reach every process of the jail, each signalled only while it is
# still the process that was read (Darwin has no pidfd).
def test_a_whole_jail_is_signalled_through_libproc(monkeypatch):
    from harness.runtime import macos_process

    rows = {7: {"ppid": 1, "pgrp": 7, "start": "100"},
            8: {"ppid": 7, "pgrp": 7, "start": "200"}}
    sent: list[tuple] = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(macos_process, "table", lambda: rows)
    monkeypatch.setattr(macos_process, "send",
                        lambda pid, start, sig: sent.append((pid, start, sig)) or True)
    broker._signal_tree(7, 19)
    assert sorted(sent) == [(7, "100", 19), (8, "200", 19)]
    assert sorted(broker._tree(7)) == [7, 8]


# A process spawned out of the jail's group (posix_spawn with SETSID), whose parent may be gone,
# is still reached by a pause, a resume and a stop: through the jail's policy mark, checked
# again just before it is signalled.
def test_a_process_that_left_the_group_is_signalled_by_its_mark(monkeypatch):
    from harness.runtime import macos_process

    mark = "c" * 32
    rows = {7: {"ppid": 1, "pgrp": 7, "start": "100"},
            8: {"ppid": 7, "pgrp": 7, "start": "200"},
            9: {"ppid": 1, "pgrp": 9, "start": "300"}}       # escaped: own session
    sent: list[tuple] = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(macos_process, "table", lambda: rows)
    monkeypatch.setattr(macos_process, "send",
                        lambda pid, start, sig: sent.append(("tree", pid, sig)) or True)
    monkeypatch.setattr(macos_process, "jail_members",
                        lambda m: {p: rows[p] for p in (7, 8, 9)} if m == mark else {})
    monkeypatch.setattr(macos_process, "signal_member",
                        lambda pid, start, m, sig: sent.append(("mark", pid, sig)) or True)
    broker._signal_tree(7, 19, mark)
    assert sorted(sent) == [("mark", 9, 19), ("tree", 7, 19), ("tree", 8, 19)]
    sent.clear()
    broker._signal_tree(7, 19)
    assert ("mark", 9, 19) not in sent


# A jail whose own process has already exited is still swept when it is stopped: what it
# spawned out of its group does not outlive it.
def test_stopping_an_ended_jail_sweeps_its_mark(mac, monkeypatch):
    from harness.runtime import macos_process

    world = mac()
    swept: list[str] = []
    monkeypatch.setattr(macos_process, "sweep", lambda m: swept.append(m) or [])
    class Ended:
        pid = 7

        def poll(self):
            return 0

    proc = Ended()
    world.broker._marks[proc] = "d" * 32
    world.broker._end(proc)
    assert swept == ["d" * 32]
