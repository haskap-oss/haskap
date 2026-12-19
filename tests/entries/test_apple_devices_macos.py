# tests/entries/test_apple_devices_macos.py
# Purpose: The Apple device grants of a skill pack's entry point that drives the person's iPhone
#   or iPad with this Mac's Xcode (EntryPoint.apple_devices: gstack's ios-device), run on Linux by
#   setting sys.platform and building the Mac jail in temporary folders: the broker gives them
#   (macos_seatbelt.APPLE_DEVICES, the person's provisioning profiles, keychains and keychain
#   search list read-only and linked under the jail's home, Haskap's xcodebuild first on PATH,
#   USER) only to that entry point of a pack that declares it, on a Mac, without the public web;
#   never to its other entry points, another pack or a run that names no entry point; and refuses
#   it off a Mac and on a machine. The jail's links inside its own home land where the program
#   looks (macos_jail). The real grants are run under sandbox-exec on GitHub's Mac runners by
#   tests/native_runtime/test_macos_apple_devices.py.
# Used by: pytest (scripts/run_tests.py collects it). Nothing is started under sandbox-exec.

from __future__ import annotations

import dataclasses
import os
import socket
import sys
from pathlib import Path

import pytest

# The account database these tests stand in for macOS's is POSIX's: none on Windows.
pwd = pytest.importorskip("pwd", reason="POSIX's account database (pwd); none on Windows")

from harness.entries import broker, install, manifest, registry, support

# (macos_process imported before a test stands in for the account database: it names its marks'
# folder from the home it reads when first imported.)
from harness.runtime import jail, macos_jail, macos_process, macos_seatbelt  # noqa: F401

GRANT = macos_seatbelt.NAMED_GRANTS[broker.APPLE_DEVICES_GRANT]


def _rules(text: str) -> list[str]:
    return [line.strip() for line in text.strip().splitlines()
            if line.strip() and not line.strip().startswith(";")]


# gstack (or ``pack_id``) on Claude Code, through the real broker on "macOS": its installation and
# the person's home in this test's folders.
@pytest.fixture
def mac(tmp_path, monkeypatch):
    def make(pack_id: str = "gstack", other: bool = False):
        person = tmp_path / "person"
        for rel in ("Library/MobileDevice/Provisioning Profiles",
                    "Library/Developer/Xcode/UserData/Provisioning Profiles",
                    "Library/Keychains", "Library/Preferences"):
            (person / rel).mkdir(parents=True, exist_ok=True)
        (person / "Library/Keychains/login.keychain-db").write_bytes(b"kc")
        (person / "Library/Preferences/com.apple.security.plist").write_bytes(b"list")
        me = pwd.getpwuid(os.getuid())
        monkeypatch.setattr(pwd, "getpwuid",
                            lambda uid: pwd.struct_passwd((me.pw_name, me.pw_passwd, me.pw_uid,
                                                           me.pw_gid, me.pw_gecos, str(person),
                                                           me.pw_shell)))
        inst = tmp_path / "inst"
        for d in ("gstack/bin", "bun", "bin"):
            (inst / d).mkdir(parents=True, exist_ok=True)
        real = registry.load_one(pack_id)
        if other:
            # Another pack: gstack's manifest as a pack that reads no public web and declares
            # no entry point that drives Apple devices.
            m = real.manifest
            m = m.model_copy(update={
                "network": m.network.model_copy(update={"web": "none"}),
                "entry_points": tuple(p.model_copy(update={"apple_devices": False})
                                      for p in m.entry_points)})
            real = dataclasses.replace(real, manifest=m)
        host = registry.load_one("claude-code")
        monkeypatch.setattr(registry, "get",
                            lambda i, base=None: real if i == pack_id else host)
        monkeypatch.setattr(install, "installed", lambda e: inst)
        monkeypatch.setattr(install, "own_installed", lambda e: inst)
        monkeypatch.setattr(install, "interpreter_root", lambda p: None)
        monkeypatch.setattr(broker, "_pack_tool_mounts",
                            lambda req, base: (real, [("--ro-bind", str(inst), str(inst))]))
        monkeypatch.setattr(broker, "_checkout_mounts", lambda pack, env: [])
        # (Its second opinions' clients are not what is checked here.)
        monkeypatch.setattr(broker, "_client_mounts", lambda pack, base, **kw: ([], {}))
        jail_home, scratch, ptmp = tmp_path / "jh", tmp_path / "scratch", tmp_path / "ptmp"
        run, ws = tmp_path / "run", tmp_path / "run" / "ws"
        for d in (jail_home, scratch, ptmp, ws):
            d.mkdir(parents=True, exist_ok=True)
        relay = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        relay.bind(str(ptmp / "relay.sock"))
        relay.listen(2)
        real_build = macos_jail.build
        monkeypatch.setattr(macos_jail, "build",
                            lambda layout, argv, **kw: real_build(
                                layout, argv, home=str(jail_home), scratch_parent=str(scratch),
                                **kw))
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(macos_jail, "problem", lambda: "")
        b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
        home = run / "home"
        home.mkdir()
        req = {"op": "launch", "entry": "claude-code", "pack": pack_id,
               "proxy_socket": "/tmp/relay.sock",
               "plan": {"argv": ["/bin/true"], "env": {"PATH": "/usr/bin:/bin",
                                                         "HOME": str(home)},
                        "chdir": str(ws), "ro": [], "rw": [str(run)]}}
        made.append((b, relay))
        return b, req, person, home

    made: list = []
    yield make
    for b, relay in made:
        relay.close()
        b.stop()


def test_ios_device_on_a_mac_is_given_the_apple_device_grants(mac):
    b, req, person, home = mac()
    got = b._launch({**req, "entry_point": "ios-device"})
    try:
        got.cmd()
        policy = got.mac.policy
        lines = policy.splitlines()
        env = got.program_env(got.env)
        # Its grant, with its own temporary and cache folders, named in its environment.
        suffix = env[macos_seatbelt.RUN_DIRS_ENV]
        assert macos_seatbelt.apple_devices_grant(suffix).strip() in policy
        assert f"[TC]/{suffix}(/|$)" in policy and "@RUN_DIRS@" not in policy
        # The person's profiles, keychains and search list: read-only where they are, linked
        # where Xcode and codesign look under the jail's home, never writable.
        for rel in ("Library/MobileDevice/Provisioning Profiles",
                    "Library/Developer/Xcode/UserData/Provisioning Profiles",
                    "Library/Keychains", "Library/Preferences/com.apple.security.plist"):
            real = (person / rel).resolve()
            assert f'(allow file-read* (subpath "{real}"))' in lines, rel
            assert f'(allow file-write* (subpath "{real}"))' not in lines, rel
            assert os.readlink(home / rel) == str(real), rel
        assert f'(subpath "{person.resolve()}")' not in policy
        # Haskap's xcodebuild first, the person's name for Xcode's per-user data.
        xcode = env["PATH"].split(":")[0]
        assert Path(xcode).name == "xcode" and (Path(xcode) / "xcodebuild").is_file()
        assert f'(allow file-read* (subpath "{xcode}"))' in lines
        assert env["USER"] == env["LOGNAME"] == pwd.getpwuid(os.getuid()).pw_name
        # Not the public web its other entry points read (no transparent way out on a Mac),
        # and no live preview.
        assert got.layout.forward is not None and not got.layout.forward.transparent
    finally:
        got.unmake()


@pytest.mark.parametrize("point", ["", "review-change"])
def test_its_other_entry_points_and_a_run_naming_none_are_not(mac, point):
    b, req, _person, home = mac()
    asked = {**req, **({"entry_point": point} if point else {})}
    if point:
        # An entry point that does not drive Apple devices is refused by name.
        with pytest.raises(broker.Refused, match="not an entry point of its skill pack that "
                                                 "drives Apple devices"):
            b._launch(asked)
        return
    # Without the entry point, gstack reads the public web, which a Mac jail is not given.
    with pytest.raises(broker.Refused, match="public web"):
        b._launch(asked)
    assert not (home / "Library").exists()


def test_another_pack_is_never_given_them(mac):
    b, req, _person, home = mac(other=True)
    got = b._launch(req)
    try:
        got.cmd()
        assert "com.apple.CoreDevice.CoreDeviceService" not in got.mac.policy
        assert "com.apple.SecurityServer" not in got.mac.policy
        assert not (home / "Library" / "Keychains").exists()
        assert "USER" not in got.env
    finally:
        got.unmake()
    with pytest.raises(broker.Refused, match="not an entry point"):
        b._launch({**req, "entry_point": "ios-device"})


def test_off_a_mac_and_on_a_machine_it_is_refused(monkeypatch):
    m = registry.load_one("gstack").manifest
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(broker.Refused, match="only a Mac"):
        broker._apple_devices_run({"entry_point": "ios-device"}, m, False)
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(broker.Refused, match="only a Mac"):
        broker._apple_devices_run({"entry_point": "ios-device"}, m, True)
    assert broker._apple_devices_run({"entry_point": "ios-device"}, m, False)
    assert not broker._apple_devices_run({}, m, False)
    # The run's support check says the same, and on a Mac it is not sent to the Linux VM.
    assert support.point_refusal(m, "ios-device", "machine")
    assert support.here_refusal.__code__.co_varnames[3] == "entry_point"


def test_only_a_skill_pack_entry_point_may_drive_apple_devices():
    with pytest.raises(ValueError, match="apple_devices"):
        manifest.EntryPoint.model_validate({"id": "x", "argv": ["a"], "apple_devices": True,
                                            "outputs": [{"name": "o", "kind": "files"}]})


# The grant itself: a named grant like the others, nothing broad, no other process, file write or
# network beyond its own ports.
def test_the_grant_is_narrow():
    rules = _rules(GRANT)
    joined = "\n".join(rules)
    assert "(allow default)" not in joined and "(allow mach-lookup)" not in rules
    assert "process-info" not in joined and "(global-name-prefix" not in joined
    # Writes inside the run's own temporary and cache folders (T/<suffix>, C/<suffix>), and beside
    # this user's own files there only SwiftPM's manifest-compile folders: not their other
    # temporary files, not xcrun's tool cache, not clang's shared module cache.
    assert joined.count("(allow file-read* file-write*") == 2
    folders = "(regex #\"^/private/var/folders/[^/]+/[^/]+/"
    assert f'(allow file-read* file-write* {folders}[TC]/@RUN_DIRS@(/|$)"))' in rules
    # (And the two names SwiftPM's manifest compile inside xcodebuild uses there.)
    assert f'(allow file-read* file-write* {folders}T/TemporaryDirectory\\.[^/]+(/|$)")' in rules
    assert any(r.startswith(f'{folders}T/[A-Za-z0-9_+]+-[A-Za-z0-9]') for r in rules)
    assert "ModuleCache" not in joined and "xcrun_db" not in joined and "NSIRD" not in joined
    assert "{" not in joined
    # The run's own name is put in; nothing else is accepted as one.
    mine = macos_seatbelt.apple_devices_grant("haskap-0123456789ab")
    assert "[TC]/haskap-0123456789ab(/|$)" in mine and "@RUN_DIRS@" not in mine
    for bad in ("", "../x", "haskap-0123", "haskap-0123456789ab/..", "T"):
        with pytest.raises(ValueError):
            macos_seatbelt.apple_devices_grant(bad)
    for rule in rules:
        if rule.startswith("(allow network"):
            assert '"localhost:9099"' in rule or '"*:9999"' in rule, rule
    layout = jail.JailSpec(chdir=Path("/"), mounts=(("--unshare-net",),),
                           mac_grants=(f"{broker.APPLE_DEVICES_GRANT}:haskap-0123456789ab",))
    assert layout.mac_grants == ("apple-devices:haskap-0123456789ab",)


# The planner is offered it only where it can run: on a Mac.
def test_the_planner_is_offered_it_only_on_a_mac(monkeypatch):
    from harness.haskap_agents import catalog_view

    m = registry.load_one("gstack").manifest
    monkeypatch.setattr(sys, "platform", "linux")
    assert "ios-device" not in [p.id for p in catalog_view.plannable(m)]
    assert "review-change" in [p.id for p in catalog_view.plannable(m)]
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "ios-device" in [p.id for p in catalog_view.plannable(m)]


# The compiler SwiftPM starts for a package manifest is given a module cache in the run's own
# home (SwiftPM's own setting), never the person's shared clang module cache.
def test_a_runs_manifests_get_a_module_cache_of_its_own(tmp_path):
    from harness.entries import broker

    _mounts, env = broker._apple_device_launch(tmp_path / "home", tmp_path / "shared")
    assert env[broker.MODULE_CACHE_ENV] == str(tmp_path / "home" / broker.APPLE_MODULE_CACHE)
    # And temporary and cache folders of its own, named for it alone.
    suffix = env[macos_seatbelt.RUN_DIRS_ENV]
    assert macos_seatbelt.RUN_DIRS.fullmatch(suffix)
    _m, again = broker._apple_device_launch(tmp_path / "home", tmp_path / "shared")
    assert again[macos_seatbelt.RUN_DIRS_ENV] != suffix
    assert broker.MODULE_CACHE_ENV == "SWIFTPM_MODULECACHE_OVERRIDE"
