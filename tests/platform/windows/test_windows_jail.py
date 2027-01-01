# tests/platform/windows/test_windows_jail.py
# Purpose: The Windows jail for catalog entries (harness.platform.windows.windows_jail): how each part
#   of a bubblewrap JailSpec becomes an AppContainer launch plan (grants, denies, the way out,
#   the rewritten command and environment), what is refused, the check every plan passes,
#   the support rules and needs on Windows, and the ports a launch's preview lists.
# Used by: pytest (scripts/run_tests.py collects it). Runs on any platform: the plan is data, and
#   only the system Python's test starts a program in an AppContainer (on Windows alone;
#   harness.platform.windows.windows_sandbox.available is the Windows PC's own check).

from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path

import pytest

from harness.platform.windows import windows_jail
from harness.runtime import jail, winsock_unix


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


# A variable or an argument that is JSON stays JSON: the places in its strings (and in JSON
#   inside one of those) are rewritten, with the backslashes of a Windows path escaped.
def test_places_named_in_json_are_rewritten_in_its_strings():
    aliases = [("/run/haskap-ask.sock", "C:\\Users\\me\\ask.sock"), ("/usr/bin/python3", "C:\\py.exe")]
    doc = {"ask": {"command": "/usr/bin/python3", "n": 3, "env": {
        "SOCK": "/run/haskap-ask.sock", "INNER": json.dumps(["/usr/bin/python3"])}}}
    said = json.loads(windows_jail._rewrite(json.dumps(doc), aliases))
    assert said["ask"]["command"] == "C:\\py.exe" and said["ask"]["n"] == 3
    assert said["ask"]["env"]["SOCK"] == "C:\\Users\\me\\ask.sock"
    assert json.loads(said["ask"]["env"]["INNER"]) == ["C:\\py.exe"]
    assert windows_jail._rewrite('{"a":"/elsewhere"}', aliases) == '{"a":"/elsewhere"}'
    assert windows_jail._rewrite("[ -S /run/haskap-ask.sock ]", aliases) == \
        "[ -S C:\\Users\\me\\ask.sock ]"


def test_a_file_shown_at_a_place_no_jail_makes_is_refused(place):
    passwd = place.tmp / "passwd"
    passwd.write_text("x", encoding="utf-8")
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), ("--ro-bind", str(passwd), "/etc/passwd")))
    with pytest.raises(windows_jail.Unsupported, match="/etc/passwd"):
        build(place, layout)
    # Nothing is left behind.
    assert os.listdir(place.scratch) == []


# A file shown in place of another inside a folder given as it is (a working copy in the
# person's home folder, whose files a program reads where they are) is refused, never only
# renamed in the command: the program would read the file that is really there.
def test_a_file_shown_in_place_of_one_in_a_given_folder_is_refused(place):
    work = os.path.join(place.home, "project")
    os.makedirs(os.path.join(work, ".github"))
    open(os.path.join(work, ".github", "lsp.json"), "w", encoding="utf-8").close()
    copy = place.tmp / "copy.json"
    copy.write_text("{}", encoding="utf-8")
    layout = jail.JailSpec(chdir=work, mounts=(
        jail.rw(work), ("--ro-bind", str(copy), os.path.join(work, ".github", "lsp.json"))))
    with pytest.raises(windows_jail.Unsupported, match="in place of"):
        build(place, layout)
    assert os.listdir(place.scratch) == []


@pytest.mark.parametrize("group,words", [
    (("--dev-bind", "/dev/dri", "/dev/dri"), "GPU"),
    (("--unshare-user",), "--unshare-user"),
])
def test_what_has_no_windows_form_is_refused(place, group, words):
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work), group))
    with pytest.raises(windows_jail.Unsupported, match=words):
        build(place, layout)


# A display is one mount group (display.WindowsDesktop.mounts): the plan asks the launcher
# for a desktop of the launch's own, and nothing is granted for it; without it, no desktop.
def test_a_display_asks_the_launcher_for_a_desktop_of_its_own(place):
    from harness.runtime import display

    screen = display.WindowsDesktop()
    assert screen.start() is screen and screen.env() == {}
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work), *screen.mounts()))
    made = build(place, layout)
    plain = build(place, jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),)))
    assert made.plan["desktop"] is True and "desktop" not in plain.plan
    # (Each launch has its own folders: the same grants, under other names.)
    assert len(made.plan["grants"]) == len(plain.plan["grants"])
    screen.close()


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


# A Unix socket of Haskap's served to the jail on loopback (windows_jail.SERVE_MOUNT: the
# browser relay's): the socket alone granted, a forwarder of its own in the container on a port
# of the launch's own, and every name of the port it stands for rewritten to that one.
def test_a_served_socket_is_given_a_forwarder_on_a_port_of_the_launchs_own(place):
    sock = place.tmp / "cdp.sock"
    srv = winsock_unix.unix_listen(str(sock))
    try:
        layout = jail.JailSpec(chdir=place.work, mounts=(
            jail.rw(place.work), (windows_jail.SERVE_MOUNT, str(sock), "9222")))
        made = build(place, layout, inner=("prog.exe", "--cdp", "http://127.0.0.1:9222"))
        try:
            (served,) = made.plan["serves"]
            assert served["socket"] == os.path.realpath(sock)
            assert served["script"].endswith("windows_forward.py")
            port = served["port"]
            assert port != 9222 and made.loopback == {9222: port}
            assert made.plan["argv"][2] == f"http://127.0.0.1:{port}"
            assert grants(made)[os.path.realpath(sock)] == "use"
            env = made.rewrite_env({"HASKAP_BROWSER_CDP": "http://127.0.0.1:9222"})
            assert env["HASKAP_BROWSER_CDP"] == f"http://127.0.0.1:{port}"
            # (And for a Python program that names the port itself: its sitecustomize.)
            assert made.plan["env"]["HASKAP_LOOPBACK_PORTS"] == f"9222={port}"
            assert made.plan["forward"] is None
        finally:
            made.close()
        plain = build(place, jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),)))
        assert "serves" not in plain.plan
        plain.close()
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


def test_the_program_is_told_its_own_home_appdata_and_temp(place, monkeypatch):
    for name, value in (("PROCESSOR_ARCHITECTURE", "AMD64"), ("NUMBER_OF_PROCESSORS", "8")):
        if name not in os.environ:
            monkeypatch.setenv(name, value)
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
        # It is told which processor it runs on, as every Windows program is (Python's
        # platform.machine() reads it where WMI is closed to an AppContainer).
        assert env["PROCESSOR_ARCHITECTURE"] == os.environ["PROCESSOR_ARCHITECTURE"]
        assert env["NUMBER_OF_PROCESSORS"] == os.environ["NUMBER_OF_PROCESSORS"]
        # A home the launch names (a run's, kept across its commands) holds its application
        # data too, as a Linux program's ~/.cache is in its $HOME; one it sets itself is kept.
        named = str(place.work / "runhome")
        env = made.rewrite_env({"HOME": named, "APPDATA": str(place.work / "own")})
        assert env["USERPROFILE"] == named
        assert env["LOCALAPPDATA"] == str(Path(named) / "AppData" / "Local")
        assert env["APPDATA"] == str(place.work / "own")
        # (Made where the named home is there: Windows names the container's TEMP under it.)
        Path(named).mkdir()
        env = made.rewrite_env({"HOME": named})
        assert Path(env["LOCALAPPDATA"]).is_dir() and Path(env["APPDATA"]).is_dir()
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
    if not every:
        # Every entry names its platforms now (Ralph Orchestrator runs on Windows x64 too): one
        # that names none is made from one that installs by no release.
        m = next(e.manifest for e in registry.entries().values()
                 if e.manifest.install.method != "release")
        every = [m.model_copy(update={
            "compute": m.compute.model_copy(update={"platforms": ()}),
            "install": m.install.model_copy(update={"extra": {}})})]
    assert all(tuple(m.platforms) == manifest.DEFAULT_PLATFORMS for m in every)
    assert not [m.name for m in every if limited(m)]
    linux_only = next(m for m in every)
    one = types.SimpleNamespace(**{k: getattr(linux_only, k) for k in ("kind", "models",
                                                                         "entry_points", "name")},
                                platforms=("linux-x64",))
    assert limited(one)


def test_every_need_but_a_display_a_browser_and_a_gpu_is_refused_on_windows_with_its_reason(
        monkeypatch):
    import sys

    from harness.entries import needs
    from harness.platform.windows import windows_gpu

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(windows_gpu, "adapters", lambda: [windows_gpu.Adapter(
        "a GPU", windows_gpu.INTEL, 1, 1 << 30, 1)])
    for need in needs.NEEDS:
        why = needs.problem(need)
        if need in ("display", "browser", "gpu"):
            # A desktop of the launch's own (display.WindowsDesktop), the relay's browser in an
            # AppContainer of its own (browser_relay), and this PC's GPU, which every
            # AppContainer reaches (windows_gpu): nothing to refuse.
            assert why == ""
            continue
        if need == "machine-appliance":
            # An appliance needs a machine with real Docker on every system, Linux too: its
            # reason names where it runs (Machines), not what Windows lacks.
            assert why and "Machines" in why, why
            continue
        assert why and ("Windows" in why or "AppContainer" in why), need
    # The public web and interception are given, through the jail's one way out (its proxy).
    m = types.SimpleNamespace(network=types.SimpleNamespace(web="public"),
                              models=types.SimpleNamespace(intercept=("api.openai.com",)),
                              pack=None)
    assert needs.network_problem(m) == ""


def test_on_windows_an_entry_is_refused_until_the_sandbox_checks_pass(monkeypatch):
    import sys

    from harness.entries import install, support

    # (vm_session: loaded while this is Linux, as it looks for Windows' own modules on Windows.)
    from harness.machines import vm_session  # noqa: F401
    from harness.platform.windows import windows_sandbox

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


# A place hidden inside a writable one (covered empty and read-only, as Codex's repository skill
# folder is): denied, and each folder on the way to it pinned, so the folder holding it cannot
# be renamed aside and made again with a skill in it (as a Linux mount point cannot be moved).
def test_a_hidden_place_inside_a_writable_one_has_its_way_pinned(place):
    skills = place.work / "repo" / ".agents" / "skills"
    skills.mkdir(parents=True)
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), ("--tmpfs", str(skills)), ("--remount-ro", str(skills))))
    made = build(place, layout)
    try:
        g = grants(made)
        assert g[os.path.realpath(place.work)] == "write"
        assert g[os.path.realpath(skills)] == "deny"
        assert g[os.path.realpath(skills.parent)] == "pin"
        assert g[os.path.realpath(skills.parent.parent)] == "pin"
    finally:
        made.close()


# As the broker lays it out (broker._covers), each folder on the way to a hidden or sealed place
# is bound again writable at its own place, a mount point on Linux that cannot be moved: each is
# pinned too, up to the outermost writable bind, so neither the hidden folder nor a sealed file
# can be moved aside and replaced.
def test_folders_bound_again_on_the_way_to_a_cover_are_pinned(place):
    skills = place.work / "repo" / ".agents" / "skills"
    skills.mkdir(parents=True)
    github = place.work / "repo" / ".github"
    github.mkdir()
    lsp = github / "lsp.json"
    lsp.write_text("{}", encoding="utf-8")
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), jail.rw(skills.parent.parent), jail.rw(skills.parent),
        jail.rw(github), ("--tmpfs", str(skills)), ("--remount-ro", str(skills)),
        ("--ro-bind", str(lsp), str(lsp))))
    made = build(place, layout)
    try:
        g = grants(made)
        assert g[os.path.realpath(place.work)] == "write"
        assert g[os.path.realpath(skills)] == "deny"
        assert g[os.path.realpath(lsp)] == "seal"
        for folder in (skills.parent, skills.parent.parent, github):
            assert g[os.path.realpath(folder)] == "pin", folder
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


# A folder with a plan and no ledger is one whose launcher ended and undid its own: an old one
# is removed, a fresh one (its launcher about to write its ledger) is kept, and one with a
# ledger is undone first, only once its launcher has ended.
def test_sweep_removes_an_old_folder_whose_launcher_undid_its_own(tmp_path, monkeypatch):
    from harness.platform.windows import windows_launch

    monkeypatch.setattr(windows_jail.sys, "platform", "win32")
    undone = []
    monkeypatch.setattr(windows_launch, "undo_ledger",
                        lambda path, only_dead=False: undone.append(path.parent.name) or True)
    for name in ("fresh", "old", "killed"):
        (tmp_path / name).mkdir()
        (tmp_path / name / windows_jail.PLAN_NAME).write_text("{}", encoding="utf-8")
    (tmp_path / "killed" / windows_jail.LEDGER_NAME).write_text("{}", encoding="utf-8")
    os.utime(tmp_path / "old", (1, 1))
    assert windows_jail.sweep(str(tmp_path)) == 1
    assert undone == ["killed"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fresh"]


# Closing a jail removes its private folder only once what its launcher changed is undone: a
# ledger left by a launcher that ended without undoing it (killed) is undone first; one whose
# launcher still runs keeps the folder, ledger and all, for the sweep.
def test_close_undoes_a_killed_launchers_ledger_and_keeps_a_running_ones(tmp_path,
                                                                         monkeypatch):
    from harness.platform.windows import windows_launch

    answers = {"dead": True, "running": False}
    asked = []

    # Undoes the ledger of a launcher that has ended (``answers`` says which have).
    def undo(path, only_dead=False):
        asked.append((path.parent.name, only_dead))
        return answers[path.parent.name]

    monkeypatch.setattr(windows_launch, "undo_ledger", undo)
    for name in ("dead", "running", "done"):
        (tmp_path / name).mkdir()
        (tmp_path / name / windows_jail.PLAN_NAME).write_text("{}", encoding="utf-8")
        if name != "done":
            (tmp_path / name / windows_jail.LEDGER_NAME).write_text("{}", encoding="utf-8")
        windows_jail.WinJail.close(types.SimpleNamespace(scratch=tmp_path / name))
    assert asked == [("dead", True), ("running", True)]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["running"]


# A ledger's launcher is running only when its pid is a running process created when the
# ledger says: a later process given the same pid is not it.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' processes")
def test_a_ledgers_launcher_is_known_by_its_pid_and_creation_time():
    from harness.platform.windows import windows_launch, windows_process

    me = windows_process.stat(os.getpid())["start"]
    assert windows_launch.launcher_alive({"pid": os.getpid(), "start": me})
    assert windows_launch.launcher_alive({"pid": os.getpid()})
    assert not windows_launch.launcher_alive({"pid": os.getpid(), "start": str(int(me) - 1)})
    assert not windows_launch.launcher_alive({"pid": 0})


# Returns: Whether this user has an AppContainer profile named ``name``.
def _profile_exists(name: str) -> bool:
    import winreg

    from harness.platform.windows import windows_sandbox

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, windows_sandbox.MAPPINGS_KEY) as root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            try:
                with winreg.OpenKey(root, winreg.EnumKey(root, i)) as key:
                    if winreg.QueryValueEx(key, "Moniker")[0] == name:
                        return True
            except OSError:
                continue
    return False


# Checks, with real AppContainer profiles of this PC (named for this test alone), that the
# profile sweep keeps the profile of a jail whose launcher still runs (its ledger names it and
# this process, by pid and creation time), even with no job of its name open, and deletes the
# profile of one that is gone.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_the_profile_sweep_keeps_a_running_jails_profile(tmp_path):
    import secrets

    from harness.platform.windows import windows_launch, windows_sandbox

    tag = windows_sandbox.PROFILE_PREFIX + "sweeptest" + secrets.token_hex(4) + "."
    live = windows_sandbox.new_container(tag + "live")
    gone = windows_sandbox.new_container(tag + "gone")
    try:
        (tmp_path / "w1").mkdir()
        windows_launch.Ledger(tmp_path / "w1" / windows_jail.LEDGER_NAME).container(live.name)
        keep = windows_launch.live_containers(tmp_path)
        assert keep == {live.name}
        assert windows_sandbox.sweep(tag, keep=keep, min_age=0) == 1
        assert _profile_exists(live.name) and not _profile_exists(gone.name)
    finally:
        live.delete()
        gone.delete()


# Checks that the system Python a Linux jail's helpers are run with (/usr/bin/python3, in the
# command and in its arguments) is the jail's trusted interpreter here, and that any other Linux
# system program as the command is refused, saying so.
def test_the_system_python_is_the_trusted_interpreter_and_other_system_programs_are_refused(
        place):
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),))
    made = build(place, layout, inner=("/usr/bin/python3", "-I", "helper.py",
                                       "--hook=/usr/bin/python3 -I hook.py"))
    try:
        assert made.plan["argv"] == ["/opt/py/python.exe", "-I", "helper.py",
                                     "--hook=/opt/py/python.exe -I hook.py"]
    finally:
        made.close()
    for program in ("/usr/bin/env", "/bin/sh"):
        with pytest.raises(windows_jail.Unsupported, match="Linux system program"):
            build(place, layout, inner=(program, "-c", "true"))


# Checks, in a real AppContainer of this PC, that a helper named as a Linux jail names it
# (/usr/bin/python3 -I) runs with the trusted interpreter and its standard library.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_a_helper_on_the_system_python_runs_in_the_jail(tmp_path):
    import subprocess

    work = tmp_path / "w"
    work.mkdir()
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), ("--unshare-net",)))
    argv = jail.argv(layout, ["/usr/bin/python3", "-I", "-c",
                              "import json, sys; print(json.dumps(sys.flags.isolated))"],
                     missing=RuntimeError("no sandbox"))
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0 and p.stdout.strip() == "1", p.stderr[-1500:]


# A launch given no input starts its launcher on an empty pipe, which is no terminal and ends
# at once (as Linux's /dev/null), never on Windows' NUL device, which Windows calls a terminal;
# the pipe is not left open here afterwards.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' standard handles")
def test_a_launch_given_no_input_reads_an_empty_pipe_not_nul(place, monkeypatch):
    import subprocess

    made = build(place, jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),)))
    seen = {}

    class Started:
        pid = 4242

    def fake_popen(argv, *, stdin, **_kw):
        seen["tty"], seen["read"] = os.isatty(stdin), os.read(stdin, 1)
        seen["fd"] = stdin
        return Started()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    r, w = os.pipe()
    try:
        windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    finally:
        os.close(r)
        os.close(w)
    assert seen["tty"] is False and seen["read"] == b""
    with pytest.raises(OSError):
        os.fstat(seen["fd"])
    nul = os.open("NUL", os.O_RDONLY)
    try:
        assert os.isatty(nul)  # (why NUL is not given)
    finally:
        os.close(nul)


# An entry's finished installation and a pinned toolchain under Haskap's toolchains, given to
# read, are public code its launcher shares with every container once (no launch rewrites
# their files' access lists, holding the ACL lock); a gated model set fetched on the person's
# account, a folder that is none of these, and a folder elsewhere holding the same marker (a
# person's workspace) are granted per launch; the check refuses a plan sharing anything else.
def test_installations_and_toolchains_it_reads_are_public_code(place, monkeypatch):
    from harness.runtime import confine_check, toolchains

    tools = place.tmp / "toolchains"
    inst, node, gated = (tools / "entries" / "e" / "pin", tools / "node-v1",
                         tools / "entries" / ".data" / "optional" / "e-gated-1")
    for d, mark in ((inst, ".haskap-entry.json"), (node, ".haskap-sha256"),
                    (gated, ".haskap-optional"), (place.work, ".haskap-entry.json")):
        d.mkdir(parents=True, exist_ok=True)
        (d / mark).write_text("{}", encoding="utf-8")
    (gated / ".haskap-hub-sha256.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(toolchains, "install_root", lambda: tools)
    layout = jail.JailSpec(chdir=place.work, mounts=tuple(
        jail.ro(d) for d in (inst, node, gated, place.work)))
    made = build(place, layout)
    try:
        assert sorted(map(os.path.realpath, made.plan["public"])) == sorted(
            os.path.realpath(d) for d in (inst, node))
        made.plan["public"].append(str(place.work))
        with pytest.raises(confine_check.ConfinementRefused, match="share"):
            windows_jail.checked(made.argv, made.plan, place.home, made.scratch)
    finally:
        made.close()


# A read of Haskap's whole toolchains folder is never one grant on it (an access list
# rewritten on every installed file, at each launch): the folders on the way down are listed
# only, each pinned toolchain and entry installation is read as public code, and what is
# neither (a lock file, a gated model set, a folder with no marker) is read on its own.
def test_a_read_of_the_whole_toolchains_folder_is_spread_over_what_it_holds(place, monkeypatch):
    from harness.runtime import toolchains

    tools = place.tmp / "toolchains"
    inst, node, gated, loose = (tools / "entries" / "e" / "pin", tools / "node-v1",
                                tools / "entries" / ".data" / "optional" / "e-gated-1",
                                tools / "copilot-package")
    for d, mark in ((inst, ".haskap-entry.json"), (node, ".haskap-sha256"),
                    (gated, ".haskap-optional"), (loose, "pkg")):
        d.mkdir(parents=True, exist_ok=True)
        (d / mark).write_text("{}", encoding="utf-8")
    (gated / ".haskap-hub-sha256.json").write_text("{}", encoding="utf-8")
    lock = tools / "entries" / ".lock-e"
    lock.write_text("", encoding="utf-8")
    monkeypatch.setattr(toolchains, "install_root", lambda: tools)
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.ro(tools), jail.rw(place.work)))
    made = build(place, layout)
    try:
        got = grants(made)
        real = os.path.realpath
        assert got[real(tools)] == "list" and got[real(tools / "entries")] == "list"
        assert got[real(tools / "entries" / "e")] == "list"
        for d in (inst, node, loose, lock, tools / "entries" / ".data"):
            assert got[real(d)] == "read", d
        assert sorted(map(real, made.plan["public"])) == sorted(real(d) for d in (inst, node))
        assert real(gated) not in got        # read inside .data, not shared with every container
    finally:
        made.close()


# Checks that a listing-only folder (confine.LIST_ONLY) is granted "list" (its names, never what
# they hold), that a place given more keeps what it was given, and that it is not a working
# directory the jail may use.
def test_a_listable_folder_is_listed_only(place):
    pkg = place.inst / "pkg"
    pkg.mkdir()
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work), jail.ro(pkg)))
    made = build(place, layout, listable=[str(place.inst), str(place.work),
                                          str(place.tmp / "missing")])
    try:
        g = grants(made)
        assert g[os.path.realpath(place.inst)] == "list"
        assert g[os.path.realpath(pkg)] == "read"
        assert g[os.path.realpath(place.work)] == "write"
        assert os.path.realpath(place.tmp / "missing") not in g
    finally:
        made.close()
    with pytest.raises(windows_jail.Unsupported, match="working directory"):
        build(place, jail.JailSpec(chdir=place.inst, mounts=(jail.ro(pkg),)),
              listable=[str(place.inst)])


# A hidden folder inside one that is only listed is left as it is, not denied: "list" gives
# nothing inside it, and a deny would rewrite the access list of every file in the hidden
# folder at each launch (the person's data folder, inside the checkout a confined reader
# lists, holds every installed entry). Inside a folder given to read it is still denied.
@pytest.mark.skipif(os.name != "nt", reason="Windows' access lists")
def test_a_hidden_folder_in_a_listed_one_is_not_denied(place):
    data, pkg = place.inst / "data", place.inst / "pkg"
    for d in (data, pkg):
        d.mkdir()
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), jail.ro(pkg), jail.tmpfs(data), ("--remount-ro", str(data))))
    made = build(place, layout, listable=[str(place.inst)])
    try:
        g = grants(made)
        assert g[os.path.realpath(place.inst)] == "list"
        assert os.path.realpath(data) not in g
    finally:
        made.close()
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), jail.ro(place.inst), jail.tmpfs(data), ("--remount-ro", str(data))))
    made = build(place, layout)
    try:
        assert grants(made)[os.path.realpath(data)] == "deny"
    finally:
        made.close()


# Checks, in a real AppContainer of this PC, that a package given read inside a folder that is
# only listable imports (Python lists the folder to find it), and that the folder's other files
# still cannot be read: how the attachment reader imports harness (untrusted.read_scope).
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_a_package_in_a_listable_folder_imports_and_its_neighbours_stay_unread(tmp_path):
    import subprocess

    from harness.runtime import confine

    top = tmp_path / "top"
    (top / "pkgx").mkdir(parents=True)
    (top / "pkgx" / "__init__.py").write_text("VALUE = 7\n", encoding="utf-8")
    (top / "secret.txt").write_text("hidden", encoding="utf-8")
    work = tmp_path / "w"
    work.mkdir()
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import pkgx; print(pkgx.VALUE)\n"
            "try:\n    open(sys.argv[1] + '/secret.txt').read(); print('read')\n"
            "except OSError:\n    print('unread')\n")
    argv = confine.command([sys.executable, "-I", "-c", code, str(top)], [str(work)],
                           readable=[str(top / "pkgx"), confine.LIST_ONLY + str(top)])
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0 and p.stdout.split() == ["7", "unread"], (p.stdout, p.stderr[-1500:])


# Checks that what every program in a jail needs (with_helpers) is added to what its environment
# names already, once, whatever case the names are in: the Node options after its own, and
# Python's help folder before its own PYTHONPATH; and that a jail whose launcher passes on its
# own environment leaves them to the launcher, so the ones it is given are kept.
def test_the_helpers_are_added_to_node_options_and_pythonpath_never_over_them(place):
    out = windows_jail.with_helpers({"Node_Options": "--max-old-space-size=64",
                                     "PythonPath": r"C:\proj;C:\lib"})
    assert out["Node_Options"].startswith("--max-old-space-size=64 --preserve-symlinks")
    assert out["PythonPath"] == ";".join([str(windows_jail.PYTHON_SITE), r"C:\proj", r"C:\lib"])
    assert windows_jail.with_helpers(out) == out
    bare = windows_jail.with_helpers({})
    assert bare["PYTHONPATH"] == str(windows_jail.PYTHON_SITE)
    assert windows_jail.NODE_NEEDS == bare["NODE_OPTIONS"]
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),))
    made = build(place, layout)
    try:
        assert grants(made)[os.path.realpath(windows_jail.PYTHON_SITE)] == "read"
        assert "PYTHONPATH" in made.rewrite_env({})
        assert "PYTHONPATH" not in made.rewrite_env({}, helpers=False)
        made.plan["inherit_env"] = True
        made.write_plan(None)
        written = json.loads((made.scratch / windows_jail.PLAN_NAME).read_text(encoding="utf-8"))
        assert "PYTHONPATH" not in written["env"] and "NODE_OPTIONS" not in written["env"]
    finally:
        made.close()


# Checks, in a real AppContainer of this PC, that Python makes its private folders there
# (tempfile.mkdtemp and TemporaryDirectory return, and the folder is usable), that the
# PYTHONPATH the command is given is kept, that a sitecustomize of its own still runs, and that
# socket.AF_UNIX is named there and makes a Unix socket (the Anthropic Skills' soffice.py asks).
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_python_makes_private_folders_in_the_jail_and_keeps_its_own_pythonpath(tmp_path,
                                                                                 monkeypatch):
    import subprocess

    from harness.runtime import confine

    work = tmp_path / "w"
    (work / "lib").mkdir(parents=True)
    (work / "lib" / "sitecustomize.py").write_text("import os\nos.environ['OWN_SITE'] = '1'\n",
                                                   encoding="utf-8")
    code = ("import os, sys, tempfile\n"
            "d = tempfile.mkdtemp(dir='.')\n"
            "open(os.path.join(d, 'f'), 'w').write('x')\n"
            "with tempfile.TemporaryDirectory() as t:\n"
            "    os.makedirs(os.path.join(t, 'a', 'b'), mode=0o700)\n"
            "import socket\n"
            "socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()\n"
            "print(os.environ.get('OWN_SITE'), os.path.isfile(os.path.join(d, 'f')))\n")
    monkeypatch.setenv("PYTHONPATH", str(work / "lib"))
    argv = confine.command([sys.executable, "-c", code], [str(work)])
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA", "PYTHONPATH")
           if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0 and p.stdout.split() == ["1", "True"], (p.stdout, p.stderr[-1500:])


# Checks, in a real AppContainer of this PC, that a Python program's own connection to a port
# its jail carries by name (HASKAP_TUNNEL_PORTS: WHOIS's 43), which it could not make (no
# network), is made through the way out at HASKAP_TUNNEL_WAY_OUT as a CONNECT to the host and
# port it asked for, a client that resolves the name first included; a refusal is a refused
# connection; its own loopback is not carried.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_python_reaches_a_carried_port_through_the_way_out_by_name(tmp_path, monkeypatch):
    import subprocess

    work = tmp_path / "w"
    work.mkdir()
    port = windows_jail.free_port()
    # A stand-in way out in the same container (its loopback is the container's own): it
    # answers a CONNECT to whois.example.org:43 and says what it was asked; refuses any other.
    code = (
        "import socket, threading\n"
        "srv = socket.socket(); srv.bind(('127.0.0.1', PORT)); srv.listen(4)\n"
        "asked = []\n"
        "def serve():\n"
        "    while True:\n"
        "        c, _ = srv.accept(); head = b''\n"
        "        while b'\\r\\n\\r\\n' not in head: head += c.recv(1)\n"
        "        line = head.split(b'\\r\\n')[0].decode(); asked.append(line)\n"
        "        if line.startswith('CONNECT whois.example.org:43 '):\n"
        "            c.sendall(b'HTTP/1.1 200 Connection established\\r\\n\\r\\n')\n"
        "            c.sendall(b'answer to ' + c.recv(100))\n"
        "        else:\n"
        "            c.sendall(b'HTTP/1.1 403 Forbidden\\r\\n\\r\\n')\n"
        "        c.close()\n"
        "threading.Thread(target=serve, daemon=True).start()\n"
        "s = socket.socket(); s.settimeout(10); s.connect(('whois.example.org', 43))\n"
        "s.sendall(b'example.org'); print(s.recv(100).decode())\n"
        "s = socket.create_connection(('whois.example.org', 43), timeout=10)\n"
        "s.sendall(b'again'); print(s.recv(100).decode())\n"
        "try:\n"
        "    socket.create_connection(('whois.other.org', 43), timeout=10)\n"
        "except ConnectionRefusedError:\n"
        "    print('refused')\n"
        "try:\n"
        "    socket.create_connection(('127.0.0.1', 43), timeout=5)\n"
        "except OSError:\n"
        "    print('not carried')\n"
        "print(len(asked))\n").replace("PORT", str(port))
    layout = jail.JailSpec(chdir=work, mounts=(
        jail.rw(work), ("--unshare-net",), ("--setenv", "HASKAP_TUNNEL_PORTS", "43"),
        ("--setenv", "HASKAP_TUNNEL_WAY_OUT", f"127.0.0.1:{port}")))
    argv = jail.argv(layout, ["/usr/bin/python3", "-c", code], missing=RuntimeError("no sandbox"))
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, (p.stdout, p.stderr[-1500:])
    assert p.stdout.split("\n")[:5] == ["answer to example.org", "answer to again", "refused",
                                        "not carried", "3"], (p.stdout, p.stderr[-1500:])


# Checks, in a real AppContainer of this PC, that for a run that reads the public web
# (HASKAP_TUNNEL_WEB) a Python program that sets no proxy looks a page's host up through the
# way out (a RESOLVE), gets the gate's public addresses, as claude-seo's own check wants them,
# and connects to one through it as a CONNECT naming that host, an asyncio client (whose loop
# connects by ConnectEx) too; a name the gate refuses is not found; another port, and its own
# loopback, are not carried.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_python_reaches_the_public_web_through_the_way_out_without_a_proxy(tmp_path):
    import subprocess

    work = tmp_path / "w"
    work.mkdir()
    port = windows_jail.free_port()
    # A stand-in way out in the same container: it gives farm.example.org one public address,
    # refuses every other name, and answers a CONNECT to that address on 443.
    code = (
        "import socket, threading\n"
        "srv = socket.socket(); srv.bind(('127.0.0.1', PORT)); srv.listen(8)\n"
        "asked = []\n"
        "def serve():\n"
        "    while True:\n"
        "        c, _ = srv.accept(); head = b''\n"
        "        while b'\\r\\n\\r\\n' not in head: head += c.recv(1)\n"
        "        lines = head.decode().split('\\r\\n'); asked.append(lines[0])\n"
        "        named = [x for x in lines if x.startswith('X-Haskap-Name:')]\n"
        "        if lines[0] == 'RESOLVE farm.example.org HTTP/1.1':\n"
        "            c.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Length: 17\\r\\n\\r\\n[\"93.184.215.14\"]')\n"
        "        elif lines[0].startswith('CONNECT 93.184.215.14:443 '):\n"
        "            c.sendall(b'HTTP/1.1 200 Connection established\\r\\n\\r\\n')\n"
        "            c.sendall(named[0].encode() + b' ' + c.recv(100))\n"
        "        else:\n"
        "            c.sendall(b'HTTP/1.1 403 Forbidden\\r\\n\\r\\n')\n"
        "        c.close()\n"
        "threading.Thread(target=serve, daemon=True).start()\n"
        "found = socket.getaddrinfo('farm.example.org', 443, socket.AF_UNSPEC, socket.SOCK_STREAM)\n"
        "print(sorted({f[4][0] for f in found}))\n"
        "s = socket.create_connection(('farm.example.org', 443), timeout=10)\n"
        "s.sendall(b'hello'); print(s.recv(100).decode())\n"
        "import asyncio\n"
        "async def fetch():\n"
        "    r, w = await asyncio.open_connection('farm.example.org', 443)\n"
        "    w.write(b'async'); await w.drain(); print((await r.read(100)).decode()); w.close()\n"
        "asyncio.run(fetch())\n"
        "try:\n"
        "    socket.getaddrinfo('private.example.org', 443)\n"
        "except socket.gaierror:\n"
        "    print('not found')\n"
        "try:\n"
        "    socket.create_connection(('93.184.215.14', 8443), timeout=5)\n"
        "except OSError:\n"
        "    print('not carried')\n"
        "try:\n"
        "    socket.create_connection(('127.0.0.1', 443), timeout=5)\n"
        "except OSError:\n"
        "    print('not carried')\n"
        "print([a for a in asked if ':8443' in a or '127.0.0.1' in a])\n").replace("PORT", str(port))
    layout = jail.JailSpec(chdir=work, mounts=(
        jail.rw(work), ("--unshare-net",), ("--setenv", "HASKAP_TUNNEL_WEB", "80,443"),
        ("--setenv", "HASKAP_TUNNEL_WAY_OUT", f"127.0.0.1:{port}")))
    argv = jail.argv(layout, ["/usr/bin/python3", "-c", code], missing=RuntimeError("no sandbox"))
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, (p.stdout, p.stderr[-1500:])
    assert p.stdout.split("\n")[:7] == [
        "['93.184.215.14']", "X-Haskap-Name: farm.example.org hello",
        "X-Haskap-Name: farm.example.org async", "not found", "not carried", "not carried",
        "[]"], (p.stdout, p.stderr[-1500:])


# Checks, in a real AppContainer of this PC, that a program reaches a Unix socket of Haskap's the
# jail is given to serve (windows_jail.SERVE_MOUNT, as the browser relay's) at the loopback
# address its environment names, through the forwarder in its container, with no network.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_a_served_socket_answers_in_the_jail_at_its_named_port(tmp_path):
    import shutil
    import subprocess
    import tempfile
    import threading

    work = tmp_path / "w"
    work.mkdir()
    short = Path(tempfile.mkdtemp(prefix="hs-", dir=str(windows_jail.scratch_root())))
    sock = short / "s.sock"
    srv = winsock_unix.unix_listen(str(sock))

    def answer():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            head = b""
            while b"\r\n\r\n" not in head:
                more = c.recv(4096)
                if not more:
                    break
                head += more
            body = b'{"Browser": "stand-in", "asked": "' + head.split(b" ")[1] + b'"}'
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                      + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            c.close()

    threading.Thread(target=answer, daemon=True).start()
    code = ("import json, os, urllib.request\n"
            "u = os.environ['HASKAP_BROWSER_CDP'] + '/json/version'\n"
            "print(json.load(urllib.request.urlopen(u, timeout=20)))\n"
            "print(u.endswith(':9222/json/version'))\n")
    try:
        layout = jail.JailSpec(chdir=work, mounts=(
            jail.rw(work), ("--unshare-net",), (windows_jail.SERVE_MOUNT, str(sock), "9222"),
            ("--setenv", "HASKAP_BROWSER_CDP", "http://127.0.0.1:9222")))
        argv = jail.argv(layout, ["/usr/bin/python3", "-c", code],
                         missing=RuntimeError("no sandbox"))
        env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
        p = subprocess.run(argv, capture_output=True, text=True, timeout=1800, env=env, cwd=work,
                           check=False)
    finally:
        srv.close()
        shutil.rmtree(short, ignore_errors=True)
    assert p.returncode == 0, (p.stdout, p.stderr[-1500:])
    lines = p.stdout.splitlines()
    assert lines[0] == "{'Browser': 'stand-in', 'asked': '/json/version'}", p.stdout
    # (Its own port, not the one named: Windows' ports are this PC's.)
    assert lines[1] == "False", p.stdout


# Checks that a jail's forwarders run on the interpreter itself, never on a virtual environment's
# python.exe, which starts it holding a handle to it with every right (windows_jail.relay_python).
def test_a_forwarder_runs_on_the_interpreter_itself_not_a_starter(tmp_path, monkeypatch):
    base = tmp_path / "base" / "python.exe"
    base.parent.mkdir()
    base.write_bytes(b"")
    starter = tmp_path / "venv" / "Scripts" / "python.exe"
    starter.parent.mkdir(parents=True)
    starter.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(starter))
    monkeypatch.setattr(sys, "_base_executable", str(base), raising=False)
    assert windows_jail.relay_python(str(starter)) == str(base)
    other = tmp_path / "other" / "python.exe"
    assert windows_jail.relay_python(str(other)) == str(other)


# Checks, in a real AppContainer of this PC, that no program of the jail can open its forwarder
# to read its memory (windows_forward.protect_self), through which every request passes with the
# run's grant: after one went through it, every process the program may open for reading is
# looked at, and none is the forwarder.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_no_program_of_the_jail_can_read_its_forwarder(tmp_path):
    import shutil
    import subprocess
    import tempfile
    import threading

    work = tmp_path / "w"
    work.mkdir()
    short = Path(tempfile.mkdtemp(prefix="hs-", dir=str(windows_jail.scratch_root())))
    sock = short / "s.sock"
    srv = winsock_unix.unix_listen(str(sock))

    def answer():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            c.recv(4096)
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            c.close()

    threading.Thread(target=answer, daemon=True).start()
    code = r'''
import ctypes, os, urllib.request
from ctypes import wintypes as w
print(urllib.request.urlopen(os.environ["HX_AT"] + "/x", timeout=20).read().decode())
k = ctypes.WinDLL("kernel32")
k.OpenProcess.restype = w.HANDLE
k.CloseHandle.argtypes = [w.HANDLE]
nt = ctypes.WinDLL("ntdll").NtQueryInformationProcess
nt.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG, ctypes.c_void_p]
opened = []
for pid in range(4, 262144, 4):
    h = k.OpenProcess(0x0410, False, pid) if pid != os.getpid() else None
    if not h:
        continue
    line = ctypes.create_string_buffer(65536)
    if nt(h, 60, line, len(line), None) == 0:
        size = ctypes.c_ushort.from_buffer(line).value
        at = ctypes.c_void_p.from_buffer(line, 8).value
        opened.append(ctypes.wstring_at(at, size // 2) if at else "")
    k.CloseHandle(h)
# (Not this program's own starter, whose command line is this code.)
print("forwarders read:", sum("windows_forward.py" in o and "forwarders read" not in o
                              for o in opened))
'''
    try:
        layout = jail.JailSpec(chdir=work, mounts=(
            jail.rw(work), ("--unshare-net",), (windows_jail.SERVE_MOUNT, str(sock), "9333"),
            ("--setenv", "HX_AT", "http://127.0.0.1:9333")))
        argv = jail.argv(layout, ["/usr/bin/python3", "-c", code],
                         missing=RuntimeError("no sandbox"))
        env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
        p = subprocess.run(argv, capture_output=True, text=True, timeout=1800, env=env, cwd=work,
                           check=False)
    finally:
        srv.close()
        shutil.rmtree(short, ignore_errors=True)
    assert p.returncode == 0, (p.stdout, p.stderr[-1500:])
    assert p.stdout.splitlines() == ["ok", "forwarders read: 0"], (p.stdout, p.stderr[-1500:])


# Checks, in a real AppContainer of this PC, that appdirs (whose Windows lookup asks the shell
# through pywin32 and fails there) finds its data folders in the jail's own environment.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_appdirs_finds_the_jails_own_folders(tmp_path, monkeypatch):
    import subprocess

    from harness.runtime import confine

    work = tmp_path / "w"
    (work / "lib").mkdir(parents=True)
    # appdirs as it is, its shell lookup failing as pywin32's does in an AppContainer.
    (work / "lib" / "appdirs.py").write_text(
        "import os\n"
        "def _get_win_folder(csidl_name):\n"
        "    raise OSError('com_error: the system cannot find the path specified')\n"
        "def user_data_dir(app):\n"
        "    return os.path.join(_get_win_folder('CSIDL_LOCAL_APPDATA'), app)\n",
        encoding="utf-8")
    code = ("import appdirs, os\nprint(appdirs.user_data_dir('crewai'))\n"
            "print(os.path.join(os.environ['LOCALAPPDATA'], 'crewai'))\n")
    monkeypatch.setenv("PYTHONPATH", str(work / "lib"))
    argv = confine.command([sys.executable, "-c", code], [str(work)])
    env = {k: os.environ[k] for k in ("SystemRoot", "PYTHONPATH") if k in os.environ}
    env["LOCALAPPDATA"] = str(work / "appdata")
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    # (Windows names an AppContainer's own LOCALAPPDATA: its folder under the one given.)
    got, want = p.stdout.split()
    assert got == want
    # A data folder Haskap names (an entry's storage kept across its runs) is its data folder
    # (in a jail as the broker starts it, which gives its program the run's environment).
    from harness.runtime import jail

    env["XDG_DATA_HOME"] = str(work / "data")
    argv = jail.argv(jail.JailSpec(chdir=work, mounts=(jail.rw(work), ("--unshare-net",))),
                     [sys.executable, "-c", code], missing=RuntimeError("no sandbox"))
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    assert p.stdout.split()[0] == str(work / "data" / "crewai")


# Checks, in a real AppContainer of this PC, that asyncio starts a program with pipes there (as
# an MCP client starts its servers): its pipes are named where an AppContainer may make them.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_asyncio_starts_a_program_with_pipes_in_the_jail(tmp_path):
    import subprocess

    from harness.runtime import confine

    work = tmp_path / "w"
    work.mkdir()
    code = ("import asyncio, sys\n"
            "async def main():\n"
            "    p = await asyncio.create_subprocess_exec(\n"
            "        sys.executable, '-I', '-c', 'print(input()[::-1])',\n"
            "        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)\n"
            "    out, _ = await p.communicate(b'olleh\\n')\n"
            "    print(out.decode().strip(), p.returncode)\n"
            "asyncio.run(main())\n")
    argv = confine.command([sys.executable, "-c", code], [str(work)])
    env = {k: os.environ[k] for k in ("SystemRoot",) if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=240, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    assert p.stdout.split() == ["hello", "0"]


# Checks, in a real AppContainer of this PC, that multiprocessing works there: a spawned worker
# talks over a Queue (AIDE runs each script so), whose pipes may be made only under
# \\.\pipe\LOCAL\ in an AppContainer.
@pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                    reason="Windows' sandbox")
def test_a_spawned_worker_talks_over_a_queue_in_the_jail(tmp_path):
    import subprocess

    from harness.runtime import confine

    work = tmp_path / "w"
    work.mkdir()
    (work / "mp.py").write_text(
        "import multiprocessing as mp\n"
        "from multiprocessing import connection\n"
        "def work(q):\n"
        "    q.put(6 * 7)\n"
        "if __name__ == '__main__':\n"
        "    q = mp.Queue()\n"
        "    p = mp.Process(target=work, args=(q,))\n"
        "    p.start()\n"
        "    print(q.get(timeout=60))\n"
        "    p.join(60)\n"
        "    print(connection.arbitrary_address('AF_PIPE').startswith('\\\\\\\\.\\\\pipe\\\\LOCAL\\\\'))\n",
        encoding="utf-8")
    argv = confine.command([sys.executable, str(work / "mp.py")], [str(work)])
    env = {k: os.environ[k] for k in ("SystemRoot",) if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=180, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    assert p.stdout.split() == ["42", "True"], (p.stdout, p.stderr[-1500:])


# A Python environment Haskap installs makes its private folders in the jail even when started
# with -I (an MCP server's, a shim's), which skips the jail's sitecustomize: its site runs the
# installation's jail hook (install.JAIL_HOOK), which acts only in Haskap's AppContainer.
@pytest.mark.skipif(os.name != "nt", reason="the jail hook of a Windows environment's Python")
def test_an_installed_environments_python_with_dash_i_makes_private_folders_in_the_jail(
        tmp_path):
    import subprocess

    from harness.entries import install
    from harness.runtime import confine

    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True,
                   timeout=120)
    install.jail_hook(venv)
    hook = install.venv_site_packages(venv)[0] / install.JAIL_HOOK
    assert hook.is_file()
    python = install.venv_python(venv)
    # Its interpreter by the name scripts run Python by (python3), in the same environment.
    py3 = python.with_name("python3.exe")
    out = subprocess.run([str(py3), "-c", "import sys; print(sys.prefix)"],
                         capture_output=True, text=True, timeout=60, check=True).stdout
    assert os.path.samefile(out.strip(), venv)
    # Outside a jail it changes nothing.
    ask = "import os; print(os.mkdir.__name__)"
    out = subprocess.run([str(python), "-I", "-c", ask], capture_output=True, text=True,
                         timeout=60, check=True).stdout.strip()
    assert out == "mkdir"
    work = tmp_path / "w"
    work.mkdir()
    base = os.path.dirname(os.path.realpath(sys._base_executable))
    argv = confine.command([str(python), "-I", "-c",
                            "import tempfile; print(tempfile.mkdtemp())"], [str(work)],
                           readable=[str(venv), base])
    env = {k: os.environ[k] for k in ("SystemRoot",) if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=240, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    assert os.path.isabs(p.stdout.strip())


# The jail's sitecustomize, its parts called here (outside a container): a connection to this
# computer's loopback on a port the jail serves on another (HASKAP_LOOPBACK_PORTS, a server the
# person runs here) goes to that one, wherever the program read the address, from a socket
# or an asyncio loop; any other
# loopback port is left as it is. And the jail names those ports for it, and its debugger's map
# of them (plan "loopback"), leaving the program's own address as it was (the real one).
def test_python_reaches_a_served_loopback_port_where_the_jail_serves_it(place, monkeypatch):
    import asyncio
    import importlib.util
    import socket
    from asyncio import proactor_events, selector_events

    spec = importlib.util.spec_from_file_location("haskap_test_site",
                                                  windows_jail.PYTHON_SITE / "sitecustomize.py")
    site = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "platform", "linux")        # (its import alone, nothing set up)
    spec.loader.exec_module(site)
    monkeypatch.undo()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    served = srv.getsockname()[1]
    monkeypatch.setenv("HASKAP_LOOPBACK_PORTS", f"6333={served}")
    monkeypatch.setattr(socket.socket, "connect", socket.socket.connect)
    monkeypatch.setattr(socket.socket, "connect_ex", socket.socket.connect_ex)
    for cls in (selector_events.BaseSelectorEventLoop, proactor_events.BaseProactorEventLoop):
        monkeypatch.setattr(cls, "sock_connect", cls.sock_connect)
    site._loopback_ports()
    with socket.create_connection(("127.0.0.1", 6333), timeout=5) as c:
        assert c.getpeername()[1] == served
    s = socket.socket()
    assert s.connect_ex(("localhost", 6333)) == 0 and s.getpeername()[1] == served
    s.close()

    async def reach():           # an async client's (httpx's through anyio), on its own loop
        _r, w = await asyncio.open_connection("127.0.0.1", 6333)
        try:
            return w.get_extra_info("peername")[1]
        finally:
            w.close()
    assert asyncio.run(reach()) == served
    srv.close()
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),),
                           forward=jail.Forward(socket=place.tmp / "w.sock",
                                                forwarder=Path("f.py"), port=18080,
                                                python="py"),
                           loopback_ports=(6333,))
    (place.tmp / "w.sock").write_text("", encoding="utf-8")
    made = build(place, layout, inner=("prog.exe", "--url", "http://localhost:6333/x"))
    try:
        port = made.loopback[6333]
        assert made.plan["env"]["HASKAP_LOOPBACK_PORTS"] == f"6333={port}"
        assert made.plan["loopback"] == {"6333": port}
        assert made.plan["argv"][-1] == "http://localhost:6333/x"
    finally:
        made.close()


# What a program of a launch runs to listen: on a loopback port of its own, which it prints,
# until its input ends.
LISTENS = ("import socket, sys\n"
           "s = socket.socket()\n"
           "s.bind(('127.0.0.1', 0))\n"
           "s.listen()\n"
           "print(s.getsockname()[1], flush=True)\n"
           "sys.stdin.read()\n")


# A launch's preview lists the loopback ports its programs listen on, never those of Haskap's own
# processes in its job (its way out, whose port the jail picks on Windows): they are no page.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' table of listeners")
def test_a_preview_lists_its_programs_ports_but_never_haskaps_own(tmp_path):
    import subprocess
    import time

    from harness.platform.windows import windows_launch

    procs = [subprocess.Popen([sys._base_executable, "-I", "-c", LISTENS],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
             for _ in range(2)]
    try:
        page, way_out = (int(p.stdout.readline()) for p in procs)
        job = types.SimpleNamespace(pids=lambda: [p.pid for p in procs])
        own = types.SimpleNamespace(pid=procs[1].pid)
        listed = tmp_path / "ports.json"
        done = windows_launch._list_preview_ports({"dir": str(tmp_path), "exclude": []}, job,
                                                  (own, None))
        try:
            deadline = time.monotonic() + 30
            while not listed.exists() and time.monotonic() < deadline:
                time.sleep(0.2)
        finally:
            done.set()
        assert json.loads(listed.read_text(encoding="utf-8"))["ports"] == [page], way_out
    finally:
        for p in procs:
            p.stdin.close()
            p.wait(30)
