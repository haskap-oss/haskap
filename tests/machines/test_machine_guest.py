# tests/machines/test_machine_guest.py
# Purpose: A saved Linux machine reached by SSH alone as the guest of a run's session from
#   Windows (harness.machines.machine_guest), offline with stand-ins: this PC's paths cross under
#   Haskap's folder in the machine user's home and come back; the session is Haskap's link over
#   the machine's ssh with its pinned host keys (StrictHostKeyChecking=yes, Haskap's known-hosts
#   file alone, never trust on first use); setting up Haskap's Linux side there stays in that
#   folder, needs no root, checks the pinned uv here and unpacks it there with tarfile's data
#   filter, installs the pinned wheels by hash, and is not done again once its record says so;
#   a uv download that is not the pinned file is refused; a non-Linux machine is refused; a
#   session on the machine ships places, starts its broker and names itself as the machine;
#   ssh on Windows is Windows' own OpenSSH with the same pinned checks; and run_entry on Windows
#   sends a saved machine's run there (an Incus machine and a step that does not fit refused);
#   connected accounts go as to any machine: the jail there gets placeholders (the run's own store
#   there), every key is taken out of what is shipped and of the launch, the way out goes home
#   through the run's KeyGate, and what comes back gets the keys back only where they were.
#   ARTEX runs from Windows on a saved machine and is installed there at its first run: this
#   PC installs and fetches nothing of it, and its card offers no Install here.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from harness.machines import machine_guest, tunnel, vm_link, vm_session, windows_vm

BASE = "/home/haskap-steps/.cache/haskap-remote/linux"
MACHINE = {"id": "m-1", "kind": "ssh", "label": "lab-box",
           "ssh": {"user": "haskap-steps", "host": "box.example.org", "port": 2222}}
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows' paths")


# A stand-in for the machine's SSH: each command recorded, answered by ``answers`` (the first
# whose text is in the command: (exit code, its output)), else exit 0 and nothing.
class _Transport:

    def __init__(self, answers=None):
        self.ran: list[str] = []
        self.fed: list[bytes] = []
        self.answers = answers or {}

    def run(self, command, *, stdin=None, stdout=None, timeout=0):
        self.ran.append(command)
        if isinstance(stdin, bytes):
            self.fed.append(stdin)
        elif stdin is not None:
            self.fed.append(stdin.read())
        for text, (code, out) in self.answers.items():
            if text in command:
                return subprocess.CompletedProcess(command, code, out.encode(), b"")
        return subprocess.CompletedProcess(command, 0, b"", b"")


# Returns: A guest of MACHINE on ``transport`` whose probe reads ``platform`` (nothing run for it).
def _guest(transport, platform="linux-x64", **kw) -> machine_guest.MachineGuest:
    g = machine_guest.MachineGuest(MACHINE, transport=transport, **kw)
    g.machine.facts = {"root": BASE.rsplit("/", 1)[0], "platform": platform}
    return g


@WINDOWS
def test_this_pcs_paths_cross_under_haskaps_folder_there_and_come_back():
    g = _guest(_Transport())
    assert g.base == BASE and g.runs_dir == BASE + "/runs"
    assert g.guest_path(r"C:\Users\ray\w") == BASE + "/hx/c/Users/ray/w"
    assert g.host_path(BASE + "/hx/c/Users/ray/w") == r"C:\Users\ray\w"
    # A path only the machine has keeps its form; the VM's own folder is not the machine's.
    assert g.host_path("/hx/c/Users/ray") == "/hx/c/Users/ray"
    assert g.guest_data({"a": [r"D:\x", "text"], "b": (Path(r"C:\y"),)}) == {
        "a": [BASE + "/hx/d/x", "text"], "b": (BASE + "/hx/c/y",)}
    # The session's helpers follow it.
    assert vm_session.there(r"C:\a", g) == BASE + "/hx/c/a"
    assert vm_session.name(g) == "the machine lab-box"


def test_a_folder_the_machine_does_not_name_as_its_own_is_refused():
    g = machine_guest.MachineGuest(MACHINE, transport=_Transport())
    g.machine.facts = {"root": "relative", "platform": "linux-x64"}
    with pytest.raises(vm_session.VmRefused, match="named no folder"):
        _ = g.base


def test_the_session_is_haskaps_link_over_the_machines_ssh_with_its_pinned_keys(monkeypatch):
    monkeypatch.setattr(tunnel, "dies_with_parent", list)
    g = _guest(_Transport())
    argv = g.ssh_argv("PY -m harness.machines.vm_guest broker",
                      local=(("here.sock", "/there/b.sock"),), reverse=(("/there/r", "r.sock"),))
    assert argv[1:4] == ["-I", str(Path(vm_link.__file__).resolve()), "client"]
    spec = json.loads(argv[4])
    assert spec == {"command": "PY -m harness.machines.vm_guest broker",
                    "local": [["here.sock", "/there/b.sock"]], "reverse": [["/there/r", "r.sock"]]}
    ssh = argv[argv.index("--") + 1:]
    assert ssh[0] == tunnel.ssh_program()
    joined = " ".join(ssh)
    assert "StrictHostKeyChecking=yes" in joined and "accept-new" not in joined
    assert "StrictHostKeyChecking=no" not in joined and "UpdateHostKeys=no" in joined
    assert "ForwardAgent=no" in joined
    assert ssh[ssh.index("-l") + 1] == "haskap-steps" and ssh[ssh.index("-p") + 1] == "2222"
    # (The link forwards the sockets itself: ssh is asked for none.)
    assert "-R" not in ssh and "-L" not in ssh
    assert ssh[-2:] == ["box.example.org", (f"exec {BASE}/haskap-env/bin/python -I "
                                            f"{BASE}/haskap/harness/machines/vm_link.py serve")]


# Returns: (a uv declaration for a stand-in archive, the archive's bytes).
def _uv() -> tuple[dict, bytes]:
    data = b"a stand-in for uv's archive"
    return ({"version": "0.13.9", "url": "https://example.org/uv.tar.gz",
             "sha256": hashlib.sha256(data).hexdigest(),
             "binary": "uv-x86_64-unknown-linux-gnu/uv"}, data)


# The provision's stand-ins: Haskap's source as a small archive, its stamp "S", the pinned uv's
# declaration, and what was shipped by digest.
@pytest.fixture
def setup(monkeypatch):
    decl, data = _uv()

    @contextlib.contextmanager
    def archive(root):
        yield io.BytesIO(b"source archive")

    monkeypatch.setattr(machine_guest.local_vm, "_source_archive", archive)
    monkeypatch.setattr(machine_guest.local_vm, "source_stamp", lambda root: "S")
    monkeypatch.setattr(machine_guest, "uv_decl", lambda tag: decl)
    shipped = []
    return SimpleNamespace(decl=decl, data=data, shipped=shipped,
                           opener=lambda url, timeout=0: io.BytesIO(data))


def test_haskaps_linux_side_is_set_up_in_the_users_own_folder_without_root(setup):
    t = _Transport()
    g = _guest(t, opener=setup.opener)
    g.machine._ship = lambda real, digest, dest: setup.shipped.append((real.name, digest, dest))
    g.provision()
    every = "\n".join(t.ran)
    assert "sudo" not in every and " su " not in every and "/usr/local" not in every.replace(
        "PATH=/usr/local/bin", "")
    # Its folder is the user's alone, and the source goes into its copy there.
    assert t.ran[1].startswith(f"mkdir -p -m 700 -- {BASE} && chmod 700 -- {BASE}")
    assert any(c.startswith(f"mkdir -p {BASE}/haskap && cd {BASE}/haskap") and "tar -xzf -" in c
               for c in t.ran)
    assert b"source archive" in t.fed
    # The pinned uv: checked here, sent checked by digest, unpacked there with the data filter.
    assert setup.shipped == [("uv.tar.gz", setup.shipped[0][1], BASE + "/uv.tar.gz")]
    unpack = next(c for c in t.ran if "extractall" in c)
    assert "extractall(sys.argv[2], filter=" in unpack and "data" in unpack
    assert "/usr/bin/python3 -I" in unpack
    assert setup.decl["sha256"] in unpack and f"mv -- {BASE}/uv.new {BASE}/uv" in unpack
    # Python and Haskap's environment by uv, the wheels pinned by hash, then the import checked.
    env = next(c for c in t.ran if "pip install" in c)
    uv = f"{BASE}/uv/uv-x86_64-unknown-linux-gnu/uv"
    assert f"{uv} python install 3.12" in env and f"{uv} venv" in env
    assert "--require-hashes" in env and "--only-binary :all:" in env and "--no-deps" in env
    assert env.index("native_build needed") < env.index(
        "import harness.machines.vm_guest, harness.entries.broker")
    assert any(b"--hash=sha256:" in f for f in t.fed)
    # The pinned uv put where Haskap's Linux side there looks for it, then the record written.
    assert any("uv_home_dir" in c and f"HASKAP_HOME={BASE}/haskap-data" in c for c in t.ran)
    assert t.ran[-1].startswith("printf '%s' ") and f"S:{setup.decl['sha256']}" in t.ran[-1]
    assert t.ran[-1].endswith(f" > {BASE}/ready")


def test_a_machine_already_set_up_is_not_set_up_again(setup):
    t = _Transport({"/ready": (0, "S:" + setup.decl["sha256"])})
    g = _guest(t, opener=setup.opener)
    g.machine._ship = lambda *a: setup.shipped.append(a)
    g.provision()
    assert len(t.ran) == 1 and setup.shipped == []


def test_a_uv_already_there_is_not_sent_again(setup):
    t = _Transport({"cat " + BASE + "/uv/.haskap-sha256": (0, setup.decl["sha256"] + "\n")})
    g = _guest(t, opener=lambda *a, **k: pytest.fail("downloaded again"))
    g.machine._ship = lambda *a: setup.shipped.append(a)
    g.provision()
    assert setup.shipped == [] and not any("extractall" in c for c in t.ran)


def test_a_uv_download_that_is_not_the_pinned_file_is_refused(tmp_path):
    decl, _data = _uv()
    with pytest.raises(vm_session.VmRefused, match="not the pinned"):
        machine_guest.fetch_uv(decl, tmp_path, opener=lambda url, timeout=0: io.BytesIO(b"bad"))


def test_the_pinned_uv_is_read_for_the_machines_platform():
    x64, arm = machine_guest.uv_decl("linux-x64"), machine_guest.uv_decl("linux-arm64")
    assert x64["binary"] == "uv-x86_64-unknown-linux-gnu/uv"
    assert arm["binary"] == "uv-aarch64-unknown-linux-gnu/uv"
    assert x64["sha256"] != arm["sha256"] and len(arm["sha256"]) == 64


def test_a_machine_that_is_not_linux_is_refused(setup):
    g = _guest(_Transport(), platform="darwin-arm64", opener=setup.opener)
    with pytest.raises(vm_session.VmRefused, match="Linux machine"):
        g.provision()


def test_a_failed_step_there_says_what_failed():
    t = _Transport({"tar -xzf": (2, "tar: no space left")})
    g = _guest(t)
    with pytest.raises(vm_session.VmRefused, match="could not be copied there"):
        g._ok("tar -xzf -", 10, "Haskap could not be copied there")


@WINDOWS
def test_a_session_on_the_machine_ships_and_starts_its_broker_there(tmp_path, monkeypatch):
    monkeypatch.setattr(tunnel, "dies_with_parent", list)
    t = _Transport()
    g = _guest(t)
    started = []

    def popen(argv):
        started.append(argv)
        return SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(b"ready\n"),
                               stderr=io.BytesIO(), kill=lambda: None, wait=lambda timeout=0: 0)

    s = vm_session.Session(transport=t, popen=popen, guest="PY", backend=g)
    (tmp_path / "w").mkdir()
    shipped = []
    monkeypatch.setattr(s.m, "_agent", lambda *a, **kw: subprocess.CompletedProcess(a, 3, b"",
                                                                                    b""))
    monkeypatch.setattr(s.m, "_ship", lambda real, digest, dest: shipped.append((real, dest)))
    s.push([tmp_path / "w"])
    assert shipped == [(tmp_path / "w", g.guest_path(tmp_path / "w"))]
    tmp = tmp_path / "t"
    tmp.mkdir()
    request = {"op": "launch", "workspace": str(tmp_path / "w")}
    here = s.broker(request, tmp)
    spec = json.loads(started[0][4])
    assert spec["local"] == [[here, f"{BASE}/runs/hx-vm-{s.id}/broker.sock"]]
    assert started[0][started[0].index("--") + 1] == tunnel.ssh_program()
    assert request["workspace"] == g.guest_path(tmp_path / "w")
    made = next(c for c in t.ran if c.startswith("mkdir -p -m 700"))
    assert "C:" not in made and "/tmp/hx-vm" not in made
    # What the machine refuses is said as the machine's.
    t.answers = {"vm_guest installed": (1, "")}
    with pytest.raises(vm_session.VmRefused, match="^the machine lab-box refused"):
        s._guest("installed", "x")


# The run's private tmp is a short folder of the run's own there, so each socket the machine is
# given in it (the run's way out, forwarded home) is within a Unix socket's 107 bytes there,
# however long this PC's folders are; the machine's broker is told that folder as its tmp.
@WINDOWS
def test_the_runs_sockets_there_are_in_a_short_folder_of_its_own(tmp_path, monkeypatch):
    from harness.runtime import winsock_unix

    monkeypatch.setattr(tunnel, "dies_with_parent", list)
    t = _Transport()
    g = _guest(t)
    # (Its input kept readable after the session closes it.)
    class Kept(io.BytesIO):
        def close(self):
            pass

    started, stdin = [], Kept()

    def popen(argv):
        started.append(argv)
        return SimpleNamespace(stdin=stdin, stdout=io.BytesIO(b"ready\n"),
                               stderr=io.BytesIO(), kill=lambda: None, wait=lambda timeout=0: 0)

    s = vm_session.Session(transport=t, popen=popen, guest="PY", backend=g)
    monkeypatch.setattr(s.m, "_agent", lambda *a, **kw: subprocess.CompletedProcess(a, 3, b"",
                                                                                    b""))
    monkeypatch.setattr(s.m, "_ship", lambda real, digest, dest: None)
    tmp = tmp_path / ("a-long-folder-name-of-this-pc-" * 3) / "t"
    tmp.mkdir(parents=True)
    relay = winsock_unix.unix_listen(str(tmp / "relay.sock"), 1)
    try:
        s.broker({"op": "launch", "proxy_socket": "/tmp/relay.sock"}, tmp)
    finally:
        relay.close()
    own = f"{BASE}/runs/hx-vm-{s.id}"
    spec = json.loads(started[0][4])
    assert spec["reverse"] == [[f"{own}/t/relay.sock", str(tmp / "relay.sock")]]
    assert len(g.guest_path(tmp / "relay.sock").encode()) > 107
    conf = json.loads(stdin.getvalue().splitlines()[0])
    assert conf["private_tmp"] == f"{own}/t"
    # The machine is the sandbox boundary: an entry's appliance runs on its own Docker there.
    assert conf["own_docker"] is True
    made = next(c for c in t.ran if c.startswith("mkdir -p -m 700"))
    assert f"{own}/t" in made and "/hx/" not in made
    # (Its folder there, tmp and all, is removed at the end.)
    s.close()
    assert any(c.startswith("rm -rf") and own in c for c in t.ran)


# After a run the folders that held its places' copies there are removed when left empty, up
# to the folders just inside Haskap's folder of this PC's drives (hx), never hx or above it;
# a folder still holding another run's copy stays (rmdir removes only an empty one).
def test_the_empty_folders_that_held_a_runs_copies_there_are_removed_up_to_hx():
    hx = f"{BASE}/hx"
    gone = [f"{hx}/c/Users/x/run/ws", f"{hx}/c/Users/x/run/out", f"{BASE}/runs/hx-vm-1",
            f"{hx}/d/w", "/elsewhere/a/b"]
    assert vm_session._emptied_parents(gone, hx) == [
        f"{hx}/c/Users/x/run", f"{hx}/c/Users/x", f"{hx}/c/Users", f"{hx}/c", f"{hx}/d"]
    assert vm_session._emptied_parents(gone, None) == []
    # Through a session's end on the machine.
    t = _Transport()
    s = vm_session.Session(transport=t, popen=None, guest="PY", backend=_guest(t))
    s.places = [Path("C:/Users/x/run/ws")]
    s.close()
    rm = next(c for c in t.ran if c.startswith("rmdir -- "))
    assert rm.split()[2:6] == [f"{BASE}/hx/c/Users/x/run", f"{BASE}/hx/c/Users/x",
                               f"{BASE}/hx/c/Users", f"{BASE}/hx/c"]
    assert f"{BASE}/hx" not in rm.split() and BASE not in rm.split()


def test_the_plans_own_sign_in_is_never_sent_to_the_machine():
    s = vm_session.Session(transport=_Transport(), popen=None, guest="PY",
                           backend=_guest(_Transport()))
    with pytest.raises(vm_session.VmRefused, match="cannot run in the machine lab-box"):
        s.broker({"signin": "/tmp/s"}, Path("."))


# ---------------------------------------------------------------- ssh on Windows


def test_windows_ssh_is_its_own_openssh_with_the_same_pinned_checks(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setattr(tunnel, "known_hosts", lambda: PureWindowsPath(r"C:\Users\a b\kh"))
    opts = tunnel.options()
    assert opts[:2] == ["-F", "none"]
    joined = " ".join(opts)
    assert 'UserKnownHostsFile="C:/Users/a b/kh"' in joined
    assert "GlobalKnownHostsFile=none" in joined and "StrictHostKeyChecking=yes" in joined
    assert "/dev/null" not in joined and "accept-new" not in joined
    assert tunnel.ssh_program() == str(Path(r"C:\Windows") / "System32" / "OpenSSH" / "ssh.exe")
    assert tunnel.argv(MACHINE, command="true")[0] == tunnel.ssh_program()
    # No parent-death signal there: the command as it is, when Windows' client is there.
    ssh = tmp_path / "ssh.exe"
    ssh.write_bytes(b"")
    assert tunnel.dies_with_parent([str(ssh), "x"]) == [str(ssh), "x"]
    with pytest.raises(tunnel.MachineError, match="OpenSSH client is not installed"):
        tunnel.dies_with_parent([str(tmp_path / "none.exe")])


def test_windows_ssh_gets_only_windows_folders_and_the_profile(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("USERPROFILE", r"C:\Users\ray")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-for-ssh")
    monkeypatch.setenv("HASKAP_SOMETHING", "x")
    env = tunnel.subprocess_env()
    assert env["USERPROFILE"] == r"C:\Users\ray"
    assert env["PATH"] == os.pathsep.join([
        str(Path(r"C:\Windows") / "System32"),
        str(Path(r"C:\Windows") / "System32" / "OpenSSH"), r"C:\Windows"])
    assert "OPENAI_API_KEY" not in env and "HASKAP_SOMETHING" not in env
    assert set(env) <= {"SystemRoot", "windir", "PATH", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
                        "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "USERNAME", "SystemDrive",
                        "ProgramData", "SSH_AUTH_SOCK"}


# ---------------------------------------------------------------- run_entry on Windows


# Stand-ins for run_entry's dispatch: the machine named, the session opened (its backend
# kept), the run made again with it.
@pytest.fixture
def dispatch(monkeypatch):
    from harness.entries import run, support
    from harness.machines import placement

    monkeypatch.setattr(run.sys, "platform", "win32")
    monkeypatch.setattr(support, "refusal", lambda *a, **k: "")
    got = SimpleNamespace(opened=[], again=[], events=[], target=None)

    def target(name):
        if got.target is None:
            raise placement.registry.MachineError("no machine is named “{name}”", name=name)
        return got.target

    monkeypatch.setattr(placement, "target", target)
    monkeypatch.setattr(placement, "misfit", lambda t, launch: "")

    @contextlib.contextmanager
    def session(backend=None, **kw):
        got.opened.append(backend)
        yield "the session"

    monkeypatch.setattr(vm_session, "open_session", session)
    real = got.real = run.run_entry
    monkeypatch.setattr(run, "run_entry", lambda **kw: got.again.append(kw) or "outcome")
    got.call = lambda **kw: real(**{
        "entry_id": "mini-swe-agent", "entry_point_id": "run", "proxy_state": None,
        "proxy_port": 0, "provider": "openrouter", "workspace": Path("w"),
        "outputs_dir": Path("o"), "scratch": Path("s"), "inputs": {}, "connection": "api_key",
        "model": "m", "checker": None, "broker_path": "", "on_event": got.events.append,
        "machine": "lab-box", **kw})
    return got


def test_a_saved_ssh_machine_runs_the_entry_as_a_sessions_guest(dispatch):
    from harness.machines import placement

    dispatch.target = placement.Target(remote="", project=None, machine=MACHINE)
    assert dispatch.call() == "outcome"
    backend = dispatch.opened[0]
    assert isinstance(backend, machine_guest.MachineGuest) and backend.m == MACHINE
    again = dispatch.again[0]
    assert again["_vm"] == "the session" and again["machine"] == "lab-box"
    assert dispatch.events[0]["control"] == "linux_vm"
    assert "the machine lab-box" in dispatch.events[0]["reason"]


# ARTEX, whose appliance needs a machine's own Docker, runs from Windows on a saved machine as
# any entry does (its broker there makes the appliance ready on that Docker: own_docker), the
# machine checked for its memory first; never in this PC's Linux VM, which has no Docker of its
# own for it (as a Linux PC's own VM has none: kvm_vm.PACKAGES).
def test_artex_runs_from_windows_on_a_saved_machine(dispatch, monkeypatch):
    from harness.entries import registry
    from harness.machines import placement

    m = registry.get("artex").manifest
    fits = []
    dispatch.target = placement.Target(remote="", project=None, machine=MACHINE)
    monkeypatch.setattr(placement, "misfit", lambda t, launch: fits.append(launch) or "")
    assert dispatch.call(entry_id="artex", entry_point_id="test") == "outcome"
    assert isinstance(dispatch.opened[0], machine_guest.MachineGuest)
    assert fits[0].need_mb == m.compute.memory_mb and fits[0].entry_name == m.name


def test_on_windows_artex_is_offered_on_a_machine_and_never_in_this_pcs_vm(monkeypatch):
    from harness.entries import registry, support
    from harness.machines import kvm_vm, placement

    m = registry.get("artex").manifest
    assert windows_vm.reason(m) == "" and "docker.io" not in kvm_vm.PACKAGES
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(placement, "any_ready", lambda: "")
    assert support.refusal(m, "api_key", "machine", "test") == ""
    assert "machine" in support.refusal(m, "api_key", "local", "test")


# On Windows ARTEX (it runs only on a machine) is installed on that machine at its first run,
# never here: its card offers no Install and counts it ready, asking to install it queues and
# fetches nothing, it is not one to uninstall here, and the installer refuses it before any
# source is fetched (Windows Defender quarantines a file of ARTEX's source).
def test_on_windows_artex_needs_no_install_on_this_pc(monkeypatch):
    from harness.entries import install, install_queue, registry, upstream
    from harness.haskap_agents import catalog_view
    from harness.ui.entries_routes import install_block

    def never(*a, **k):
        raise AssertionError("nothing of ARTEX is installed or fetched on Windows")

    for mod, name in ((upstream, "restore_from"), (upstream, "restore"),
                      (install, "_pip_venv")):
        monkeypatch.setattr(mod, name, never)
    e = registry.get("artex")
    monkeypatch.setattr(sys, "platform", "win32")
    st = install_queue.state_of(e)
    assert st["installed"] and st["on_machine"] and st["state"] == "on_machine"
    assert st["job"] is None and catalog_view.pack_installed(e)
    assert not install.removable(e)
    assert "first run" in install_block(e.manifest)["install_block"]
    code, body = install_queue.request("artex")
    assert code == 200 and body["on_machine"] and install_queue.view("artex") is None
    with pytest.raises(install.InstallError, match="installed on the machine it runs on"):
        install.install(e)
    # On Linux it is installed here as before (its launcher, shipped to its machine).
    monkeypatch.setattr(sys, "platform", "linux")
    assert not install.on_its_machine(e) and install.removable(e)


# The Catalog's Run of ARTEX on Windows goes to the saved machine and gets it installed there
# (the session's guest: vm_guest installed --install) without the local install or a fetch of
# its upstream source here, before the session and in the run inside it alike.
def test_the_catalogs_run_of_artex_on_windows_installs_nothing_here(dispatch, monkeypatch):
    from harness.entries import install, run, upstream
    from harness.entries.refusals import EntryRefused
    from harness.machines import placement

    def never(*a, **k):
        raise AssertionError("the local install or an upstream restore ran on Windows")

    for mod, name in ((install, "install"), (upstream, "restore_from"), (upstream, "restore"),
                      (run, "_restore_missing_source")):
        monkeypatch.setattr(mod, name, never)
    monkeypatch.setattr(sys, "platform", "win32")
    dispatch.target = placement.Target(remote="", project=None, machine=MACHINE)
    assert dispatch.call(entry_id="artex", entry_point_id="test") == "outcome"
    asked = dispatch.again[0]
    assert asked["_vm"] == "the session"
    there = []
    guest = SimpleNamespace(backend=object(), where="lab-box", use_keys=lambda *a: None,
                            installed=lambda entry, emit: there.append(entry.id))
    with pytest.raises(EntryRefused, match="not installed as pinned"):
        dispatch.real(**{**asked, "_vm": guest})
    assert there == ["artex"]


def test_an_incus_machine_is_refused_from_windows(dispatch):
    from harness.entries.refusals import EntryRefused
    from harness.machines import placement

    dispatch.target = placement.Target(remote="lab", project="haskap",
                                       machine={**MACHINE, "kind": "incus"})
    with pytest.raises(EntryRefused, match="runs steps in Incus"):
        dispatch.call()
    assert dispatch.opened == []


def test_a_step_that_does_not_fit_the_machine_is_refused_before_anything_is_sent(
        dispatch, monkeypatch):
    from harness.entries.refusals import EntryRefused
    from harness.machines import placement

    dispatch.target = placement.Target(remote="", project=None, machine=MACHINE)
    monkeypatch.setattr(placement, "misfit", lambda t, launch: f"{launch.entry_name} is too big")
    with pytest.raises(EntryRefused, match="too big"):
        dispatch.call()
    assert dispatch.opened == []


def test_an_unknown_machine_is_refused(dispatch):
    from harness.entries.refusals import EntryRefused

    with pytest.raises(EntryRefused):
        dispatch.call()
    assert dispatch.opened == []


def test_a_run_with_connected_accounts_gives_the_session_its_key_plan(monkeypatch):
    from harness.entries import accounts, intercept, registry, run, support

    entry = next(e for e in registry.entries().values() if getattr(e.manifest, "accounts", ())
                 and e.manifest.kind != "skill-pack")
    monkeypatch.setattr(support, "refusal", lambda *a, **k: "")
    monkeypatch.setattr(accounts, "connected", lambda a: True)
    monkeypatch.setattr(intercept, "plan", lambda *ms, **kw: intercept.KeyPlan(
        said=[{"event": "adapter_control", "control": "account_keys"}]))
    given, events = [], []

    # Stops the run once its accounts went to the session (what follows is the VM's).
    def use_keys(keys, owners):
        given.append((keys, owners))
        raise ValueError("stop here")

    vm = SimpleNamespace(backend=object(), where="the machine lab-box", use_keys=use_keys)
    with pytest.raises(Exception, match="stop here"):
        run.run_entry(entry.id, entry.manifest.entry_points[0].id, proxy_state=None,
                      proxy_port=0, provider="openrouter", workspace=Path("w"),
                      outputs_dir=Path("o"), scratch=Path("s"), inputs={},
                      connection="api_key", model="m", checker=None, broker_path="",
                      machine="lab-box", on_event=events.append, _vm=vm)
    assert given and given[0][1][1] is entry.manifest
    monkeypatch.setattr(accounts, "connected", lambda a: False)
    assert run._connected_accounts(entry.manifest, None) == []


# ---------------------------------------------------------------- accounts' keys


REAL = "123456789:AAH-real-telegram-bot-token-never-shipped"


# Returns: (a manifest with a Telegram account connected with REAL, its KeyPlan), the person's
#   accounts store standing in.
def _telegram(monkeypatch):
    from harness.entries import accounts, intercept

    saved = {"telegram": {"TELEGRAM_BOT_TOKEN": REAL, "TELEGRAM_ALLOWED_USERS": "42",
                          "_oauth_refresh": "refresh-secret-never-shipped"}}
    monkeypatch.setattr(accounts, "_read", lambda: saved)
    m = SimpleNamespace(id="bot", accounts=("telegram",), pack=None)
    keys = intercept.plan(m)
    assert keys.swaps and keys.swaps[0].value == REAL
    return m, keys


# Returns: A session on the machine whose shipping is recorded: [(destination there, {relative
#   path: bytes})] of every tree sent.
def _shipping_session(monkeypatch, t=None):
    s = vm_session.Session(transport=t or _Transport(), popen=None, guest="PY",
                           backend=_guest(_Transport()))
    shipped = []

    def ship(real, digest, dest):
        real = Path(real)
        files = ({p.relative_to(real).as_posix(): p.read_bytes() for p in real.rglob("*")
                  if p.is_file()} if real.is_dir() else {"": real.read_bytes()})
        shipped.append((dest, files))

    monkeypatch.setattr(s.m, "_agent", lambda *a, **kw: subprocess.CompletedProcess(a, 3, b"",
                                                                                    b""))
    monkeypatch.setattr(s.m, "_ship", ship)
    return s, shipped


@WINDOWS
def test_an_accounts_key_never_appears_in_what_is_shipped(tmp_path, monkeypatch):
    m, keys = _telegram(monkeypatch)
    ph = keys.swaps[0].placeholder
    s, shipped = _shipping_session(monkeypatch)
    s.use_keys(keys, [m])
    # The run's own store there: the key its placeholder, the setting as it is, nothing else.
    store = json.loads(shipped[0][1]["entry-accounts.json"])
    assert store == {"accounts": {"telegram": {"TELEGRAM_BOT_TOKEN": ph,
                                               "TELEGRAM_ALLOWED_USERS": "42"}}}
    # A place holding the key (a tool's .env its adapter wrote) goes with its placeholder.
    w = tmp_path / "w"
    (w / "sub").mkdir(parents=True)
    (w / "sub" / ".env").write_bytes(f"TELEGRAM_BOT_TOKEN={REAL}\n".encode())
    (w / "plain.txt").write_text("nothing here", encoding="utf-8")
    s.push([w])
    sent = shipped[-1][1]
    assert sent["sub/.env"] == f"TELEGRAM_BOT_TOKEN={ph}\n".encode()
    # The person's own file here is unchanged.
    assert REAL in (w / "sub" / ".env").read_text(encoding="utf-8")
    for _dest, files in shipped:
        for data in files.values():
            assert REAL.encode() not in data and b"refresh-secret" not in data


@WINDOWS
def test_the_launch_and_context_go_without_keys_and_the_way_out_through_the_gate(
        tmp_path, monkeypatch):
    from harness.runtime import winsock_unix

    monkeypatch.setattr(tunnel, "dies_with_parent", list)
    m, keys = _telegram(monkeypatch)
    ph = keys.swaps[0].placeholder
    t = _Transport()
    s, shipped = _shipping_session(monkeypatch, t)
    started = []

    # (Its input kept readable after the session closes it.)
    class Kept(io.BytesIO):
        def close(self):
            pass

    def popen(argv):
        started.append(SimpleNamespace(argv=argv, stdin=Kept()))
        p = started[-1]
        return SimpleNamespace(stdin=p.stdin, stdout=io.BytesIO(b"ready\n"),
                               stderr=io.BytesIO(), kill=lambda: None, wait=lambda timeout=0: 0)

    s.popen = popen
    s.use_keys(keys, [m])
    s.places = []
    tmp = tmp_path / "t"
    tmp.mkdir()
    relay = winsock_unix.unix_bind(str(tmp / "relay.sock"))
    try:
        request = {"op": "launch", "proxy_socket": "/tmp/relay.sock",
                   "plan": {"env": {"TELEGRAM_BOT_TOKEN": REAL, "NOTE": f"key {REAL}",
                                    "PLAIN": "x"}, "argv": ["run", REAL]}}
        s.broker(request, tmp)
        sent = json.dumps(request)
        assert REAL not in sent
        assert request["plan"]["env"]["TELEGRAM_BOT_TOKEN"] == ph
        assert request["plan"]["env"]["NOTE"] == f"key {ph}" and request["plan"]["argv"][1] == ph
        # Its way out is the run's KeyGate here, whose upstream is the run's way out.
        assert request["proxy_socket"].startswith("/tmp/hxk-")
        assert s._gate is not None and Path(s._gate.upstream) == tmp / "relay.sock"
        spec = json.loads(started[0].argv[4])
        assert [str(s._gate.path)] == [here for _there, here in spec["reverse"]]
        conf = json.loads(started[0].stdin.getvalue().splitlines()[0])
        assert conf["accounts_store"].endswith("/entry-accounts.json")
        assert conf["keys_ca"] == s.there(s._ca_dir)
        # The gate's authority goes for the jail to trust; never a key.
        assert any(dest == s.there(s._ca_dir) for dest, _f in shipped)
        for _dest, files in shipped:
            assert all(REAL.encode() not in d for d in files.values())
    finally:
        s.close()
        relay.close()
    assert s._gate.path.exists() is False


@WINDOWS
def test_what_comes_back_gets_the_persons_keys_back_where_the_guest_kept_them(
        tmp_path, monkeypatch):
    import shutil

    m, keys = _telegram(monkeypatch)
    ph = keys.swaps[0].placeholder
    s, _shipped = _shipping_session(monkeypatch)
    s.use_keys(keys, [m])
    w = tmp_path / "w"
    w.mkdir()
    (w / ".env").write_text(f"T={REAL}\n", encoding="utf-8")

    # The guest's copy: the .env as it was sent, and a file it made with the placeholder.
    def fetch(paths, into):
        got = into / "0"
        got.mkdir()
        (got / ".env").write_text(f"T={ph}\n", encoding="utf-8")
        (got / "made.txt").write_text(f"used {ph}", encoding="utf-8")

    monkeypatch.setattr(s.m, "fetch", fetch)
    s.pull([w])
    assert (w / ".env").read_text(encoding="utf-8") == f"T={REAL}\n"
    # What the guest made keeps the placeholder: the real key goes only where it already was.
    assert (w / "made.txt").read_text(encoding="utf-8") == f"used {ph}"
    shutil.rmtree(s._keys_dir, ignore_errors=True)


def test_from_windows_a_machine_is_checked_for_the_entrys_linux_build(monkeypatch):
    from harness.entries import install, registry, support
    from harness.machines import placement

    monkeypatch.setattr(support.sys, "platform", "win32")
    monkeypatch.setattr(install, "platform_key", lambda: "windows-x64")
    monkeypatch.setattr(placement, "any_ready", lambda: "")
    monkeypatch.setattr(windows_vm, "state", dict)
    monkeypatch.setattr(windows_vm, "unavailable", lambda: "")
    m = registry.get("jcode").manifest
    assert "linux-x64" in m.platforms and "windows-x64" not in m.platforms
    assert "runs only on" in support.here_refusal(m, "api_key", "local")
    assert "runs only on" not in support.here_refusal(m, "api_key", "machine")
