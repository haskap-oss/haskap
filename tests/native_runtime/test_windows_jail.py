# tests/native_runtime/test_windows_jail.py
# Purpose: The Windows jail for catalog entries (harness.runtime.windows_jail): how each part
#   of a bubblewrap JailSpec becomes an AppContainer launch plan (grants, denies, the way out,
#   the rewritten command and environment), what is refused, the check every plan passes,
#   and the support rules and needs on Windows.
# Used by: pytest (scripts/run_tests.py collects it). Runs on any platform: the plan is data and
#   nothing is started in an AppContainer here (harness.runtime.windows_sandbox.available is the
#   Windows PC's own check).

from __future__ import annotations

import json
import os
import types
from pathlib import Path

import pytest

from harness.runtime import jail, windows_jail, winsock_unix


@pytest.fixture
def place(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    inst, work = tmp_path / "inst", tmp_path / "work"
    for d in (inst, work):
        d.mkdir()
    scratch = tmp_path / "s"
    scratch.mkdir()
    return types.SimpleNamespace(home=str(home), inst=inst, work=work, scratch=str(scratch),
                                 tmp=tmp_path)


def build(place, layout, inner=("prog.exe",), **kw):
    return windows_jail.build(layout, list(inner), home=place.home,
                              scratch_parent=place.scratch, python="/opt/py/python.exe", **kw)


def grants(made) -> dict[str, str]:
    return {os.path.realpath(p): a for p, a in made.plan["grants"]}


def test_binds_at_their_own_place_are_grants_and_the_jails_own_folders_are_its_own(place):
    layout = jail.JailSpec(chdir=place.work,
                           mounts=(jail.ro(place.inst), jail.rw(place.work)))
    made = build(place, layout)
    try:
        g = grants(made)
        assert g[os.path.realpath(place.inst)] == "read"
        assert g[os.path.realpath(place.work)] == "write"
        assert g[str(made.scratch / "home")] == "write"
        assert g[str(made.scratch / "tmp")] == "write"
        assert g[str(made.scratch / "run")] == "read"
        assert made.plan["cwd"] == str(place.work)
        assert made.plan["capabilities"] == []
        assert made.argv[1] == "-I" and made.argv[2].endswith("windows_launch.py")
        assert made.job_name == "Local\\" + made.name
        assert made.name.startswith(windows_jail.NAME_PREFIX)
    finally:
        made.close()
    assert not made.scratch.exists()


def test_the_real_home_and_whole_drives_are_never_granted(place):
    layout = jail.JailSpec(chdir=place.home, mounts=(jail.rw(place.home),))
    from harness.runtime.confine_check import ConfinementRefused

    with pytest.raises(ConfinementRefused):
        build(place, layout)


def test_a_hidden_folder_and_a_covered_program_are_denied(place):
    skills = place.work / ".skills"
    skills.mkdir()
    prog = place.inst / "cc.exe"
    prog.write_bytes(b"")
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), jail.tmpfs(skills), ("--remount-ro", str(skills)),
        jail.ro(place.inst), ("--ro-bind", "/dev/null", str(prog))))
    made = build(place, layout)
    try:
        g = grants(made)
        assert g[os.path.realpath(skills)] == "deny"
        assert g[os.path.realpath(prog)] == "deny"
        # A deny is put on after the grant around it, so it wins (narrower and explicit).
        order = [os.path.realpath(p) for p, _a in made.plan["grants"]]
        assert order.index(os.path.realpath(skills)) > order.index(os.path.realpath(place.work))
    finally:
        made.close()


# Each folder above a place it is given may only be looked at ("attrs": its attributes, never
# what is in it, as a stat everywhere on Linux and macOS); the drive's root is left alone, a
# place given keeps what it was given, and a hidden folder the jail could not read anyway is
# not changed at all.
@pytest.mark.skipif(os.name != "nt", reason="Windows' access lists")
def test_the_folders_above_a_given_place_may_only_be_looked_at(place):
    deep = place.work / "a" / "b"
    deep.mkdir(parents=True)
    outside = place.tmp / "elsewhere"
    outside.mkdir()
    layout = jail.JailSpec(chdir=deep, mounts=(jail.rw(deep), jail.tmpfs(outside),
                                               ("--remount-ro", str(outside))))
    made = build(place, layout)
    try:
        g = grants(made)
        assert g[os.path.realpath(deep)] == "write"
        for up in (place.work / "a", place.work, place.tmp):
            assert g[os.path.realpath(up)] == "attrs", up
        drive = os.path.splitdrive(os.path.realpath(place.tmp))[0] + os.sep
        assert drive not in g
        assert os.path.realpath(outside) not in g
    finally:
        made.close()


def test_places_shown_under_run_and_tmp_are_rewritten_to_where_they_are(place):
    data = place.tmp / "data"
    data.mkdir()
    layout = jail.JailSpec(chdir=Path("/tmp/w"), mounts=(
        ("--ro-bind", str(data), "/run/haskap-data"), jail.tmpfs("/tmp/w"),
        jail.setenv("DATA", "/run/haskap-data/x.json")))
    made = build(place, layout, inner=("prog.exe", "--in", "/run/haskap-data/a", "/tmp/w"))
    try:
        assert made.plan["argv"][2] == str(data / "a")
        assert made.plan["argv"][3] == str(made.scratch / "tmp" / "w")
        assert made.plan["cwd"] == str(made.scratch / "tmp" / "w")
        assert (made.scratch / "tmp" / "w").is_dir()
        assert made.setenv["DATA"] == str(data / "x.json")
        assert grants(made)[os.path.realpath(data)] == "read"
    finally:
        made.close()


def test_a_file_shown_at_a_place_no_jail_makes_is_refused(place):
    passwd = place.tmp / "passwd"
    passwd.write_text("x", encoding="utf-8")
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), ("--ro-bind", str(passwd), "/etc/passwd")))
    with pytest.raises(windows_jail.Unsupported, match="/etc/passwd"):
        build(place, layout)
    # Nothing is left behind.
    assert os.listdir(place.scratch) == []


@pytest.mark.parametrize("group,words", [
    (("--dev-bind", "/dev/dri", "/dev/dri"), "GPU"),
    (("--unshare-user",), "--unshare-user"),
])
def test_what_has_no_windows_form_is_refused(place, group, words):
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work), group))
    with pytest.raises(windows_jail.Unsupported, match=words):
        build(place, layout)


def test_a_container_root_and_a_transparent_way_out_are_refused(place):
    root = jail.Root(rootfs=place.inst, loader="/lib/ld.so", libdirs=())
    with pytest.raises(windows_jail.Unsupported, match="container"):
        build(place, jail.JailSpec(chdir=place.work, root=root))
    sock = place.tmp / "p.sock"
    sock.write_bytes(b"")
    fwd = jail.Forward(socket=sock, forwarder=Path("f.py"), port=18080, python="py",
                       transparent=True)
    with pytest.raises(windows_jail.Unsupported, match="network namespace"):
        build(place, jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),),
                                   forward=fwd))


@pytest.mark.parametrize("program", ["npm.cmd", r"C:\\x\\run.BAT", "tool.cmd. ", "a.bat."])
def test_a_batch_file_is_never_the_jails_program(place, program):
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),))
    with pytest.raises(windows_jail.Unsupported, match="batch file"):
        build(place, layout, inner=(program, "a & calc"))


def test_the_way_out_is_the_granted_socket_on_a_port_of_the_launchs_own(place):
    sock = place.tmp / "p.sock"
    srv = winsock_unix.unix_listen(str(sock))      # AF_UNIX on Windows too
    try:
        fwd = jail.Forward(socket=sock, forwarder=Path("f.py"), port=18080, python="py")
        layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),), forward=fwd)
        made = build(place, layout,
                     inner=("prog.exe", "--proxy", "http://127.0.0.1:18080"))
        try:
            f = made.plan["forward"]
            assert f["socket"] == os.path.realpath(sock)
            assert f["port"] == made.port and made.port != 18080
            assert f["script"].endswith("windows_forward.py")
            assert made.plan["argv"][2] == f"http://127.0.0.1:{made.port}"
            g = grants(made)
            assert g[os.path.realpath(sock)] == "use"         # never deletable or renamed
            assert g[os.path.dirname(os.path.realpath(f["script"]))] == "read"
            env = made.rewrite_env({"HTTPS_PROXY": "http://localhost:18080"})
            assert env["HTTPS_PROXY"] == f"http://localhost:{made.port}"
        finally:
            made.close()
    finally:
        srv.close()


def test_no_network_means_no_way_out_and_no_capability(place):
    sock = place.tmp / "p.sock"
    sock.write_bytes(b"")
    fwd = jail.Forward(socket=sock, forwarder=Path("f.py"), port=18080, python="py")
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work), ("--unshare-net",)),
                           forward=fwd)
    made = build(place, layout)
    try:
        assert made.plan["forward"] is None
        assert os.path.realpath(sock) not in grants(made)
    finally:
        made.close()


def test_the_program_is_told_its_own_home_appdata_and_temp(place):
    made = build(place, jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),)))
    try:
        env = made.rewrite_env({"PATH": "x", "TEMP": "/tmp/mine"})
        home = str(made.scratch / "home")
        assert env["USERPROFILE"] == env["HOME"] == home
        assert env["APPDATA"] == str(Path(home) / "AppData" / "Roaming")
        assert (Path(home) / "AppData" / "Local").is_dir()
        assert env["TEMP"] == str(made.scratch / "tmp" / "mine")
        assert env["TMP"] == str(made.scratch / "tmp")
        assert "SystemRoot" in env
    finally:
        made.close()


def test_a_working_directory_it_may_not_use_is_refused(place):
    with pytest.raises(windows_jail.Unsupported, match="working directory"):
        build(place, jail.JailSpec(chdir=place.inst, mounts=(jail.rw(place.work),)))


def test_the_plan_is_written_with_the_environment_handle(place):
    made = build(place, jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),)))
    try:
        path = made.write_plan(1234)
        plan = json.loads(path.read_text(encoding="utf-8"))
        assert plan["env_handle"] == 1234
        assert plan["argv"] == ["prog.exe"]
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert oct(path.stat().st_mode & 0o777) == "0o600"
    finally:
        made.close()


def test_the_check_refuses_a_plan_that_writes_its_own_run_folder_or_has_capabilities(place):
    from harness.runtime.confine_check import ConfinementRefused

    made = build(place, jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),)))
    try:
        bad = dict(made.plan, grants=[*made.plan["grants"], [str(made.scratch / "run"), "write"]])
        with pytest.raises(ConfinementRefused, match="stands for"):
            windows_jail.checked(made.argv, bad, place.home, made.scratch)
        # A write grant on a folder around its private folder is one on its plan and ledger.
        for around in (made.scratch, made.scratch.parent):
            bad = dict(made.plan, grants=[*made.plan["grants"], [str(around), "write"]])
            with pytest.raises(ConfinementRefused, match="its own launch plan"):
                windows_jail.checked(made.argv, bad, place.home, made.scratch)
        bad = dict(made.plan, capabilities=["internetClient"])
        with pytest.raises(ConfinementRefused, match="capabilities"):
            windows_jail.checked(made.argv, bad, place.home, made.scratch)
        with pytest.raises(ConfinementRefused, match="launcher"):
            windows_jail.checked(["bwrap", "--", "x"], made.plan, place.home, made.scratch)
    finally:
        made.close()


def test_jobs_are_found_by_the_launchers_pid():
    windows_jail.started(4242, "Local\\haskap.jail.ab")
    assert windows_jail.job_of(4242) == "Local\\haskap.jail.ab"
    windows_jail.ended(4242)
    assert windows_jail.job_of(4242) is None


@pytest.mark.skipif(os.name == "nt", reason="this is the check off Windows")
def test_off_windows_there_is_no_windows_sandbox():
    assert windows_jail.problem() == "the Windows sandbox is only on Windows"
    assert windows_jail.sweep() == 0


# ---------------------------------------------------------------- support and needs on Windows


def test_windows_platform_names_and_default_platforms():
    from harness.entries import manifest, support

    assert support.platform_name("windows-x64") == "Windows on x64"
    assert support.platforms_name(["windows-x64", "windows-arm64"]) == "Windows"
    assert support.platforms_name(list(manifest.DEFAULT_PLATFORMS)) == "Linux and macOS"
    assert not set(manifest.WINDOWS_PLATFORMS) & set(manifest.DEFAULT_PLATFORMS)


def test_an_entry_on_every_default_platform_declares_no_platform_limit():
    # Windows is never assumed, so an entry that names no platform (DEFAULT_PLATFORMS) must
    # not gain an "Only on Linux and macOS" limit on its page (Linux shows what it did).
    from harness.entries import manifest, registry, support

    def limited(m) -> bool:
        return any(x["what"] == "Where it runs" for x in support.declared(m))

    every = [e.manifest for e in registry.entries().values()
             if tuple(e.manifest.platforms) == manifest.DEFAULT_PLATFORMS]
    assert every
    assert not [m.name for m in every if limited(m)]
    linux_only = next(m for m in every)
    one = types.SimpleNamespace(**{k: getattr(linux_only, k) for k in ("kind", "models",
                                                                         "entry_points", "name")},
                                platforms=("linux-x64",))
    assert limited(one)


def test_every_need_is_refused_on_windows_with_its_reason(monkeypatch):
    import sys

    from harness.entries import needs

    monkeypatch.setattr(sys, "platform", "win32")
    for need in needs.NEEDS:
        why = needs.problem(need)
        assert why and ("Windows" in why or "AppContainer" in why), need
    m = types.SimpleNamespace(network=types.SimpleNamespace(web="public"),
                              models=None, pack=None)
    assert "administrator" in needs.network_problem(m)


def test_on_windows_an_entry_is_refused_until_the_sandbox_checks_pass(monkeypatch):
    import sys

    from harness.entries import install, support
    from harness.runtime import windows_sandbox

    registry_entry = None
    from harness.entries import registry

    for e in registry.entries().values():
        m = e.manifest
        if not m.sandbox.needs and m.kind != "skill-pack" and \
                m.controls.get("risky_commands") != "execve-audit":
            registry_entry = e
            break
    assert registry_entry is not None
    m = registry_entry.manifest
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(install, "platform_key", lambda: "windows-x64")
    # Not pinned for Windows: refused by platform first, named plainly.
    if "windows-x64" not in m.platforms:
        assert "this computer is Windows on x64" in support.here_refusal(m, "api_key")
    monkeypatch.setattr(type(m), "platforms", property(lambda self: ("windows-x64",)))
    monkeypatch.setattr(windows_sandbox, "problem", lambda: "")
    monkeypatch.setattr(windows_sandbox, "available", lambda: (False, "control 7 failed"))
    monkeypatch.delenv("HASKAP_NATIVE_WORKFLOWS", raising=False)
    support._windows_available.cache_clear()
    try:
        why = support.here_refusal(m, "api_key")
        assert "verified Windows sandbox" in why and "control 7 failed" in why
        support._windows_available.cache_clear()
        monkeypatch.setattr(windows_sandbox, "available", lambda: (True, ""))
        assert support.here_refusal(m, "api_key") == ""
        monkeypatch.setenv("HASKAP_NATIVE_WORKFLOWS", "0")
        assert "switched off" in support.here_refusal(m, "api_key")
    finally:
        support._windows_available.cache_clear()


def test_a_read_only_place_inside_a_writable_one_is_sealed_and_its_way_pinned(place):
    hooks = place.work / "repo" / ".git" / "hooks"
    hooks.mkdir(parents=True)
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work), jail.ro(hooks)))
    made = build(place, layout)
    try:
        g = grants(made)
        assert g[os.path.realpath(place.work)] == "write"
        assert g[os.path.realpath(hooks)] == "seal"
        assert g[os.path.realpath(hooks.parent)] == "pin"
        assert g[os.path.realpath(hooks.parent.parent)] == "pin"
        # A read-only bind outside every writable one stays a plain grant.
        assert g[str(made.scratch / "run")] == "read"
    finally:
        made.close()


def test_sweep_leaves_a_launch_under_way(tmp_path, monkeypatch):
    # A folder with neither ledger nor plan is a launch between build() and popen(): only an
    # old one is left over.
    monkeypatch.setattr(windows_jail.sys, "platform", "win32")
    fresh, old = tmp_path / "fresh", tmp_path / "old"
    fresh.mkdir()
    old.mkdir()
    os.utime(old, (1, 1))
    windows_jail.sweep(str(tmp_path))
    assert fresh.exists() and not old.exists()
