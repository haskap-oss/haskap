# tests/machines/test_ssh_machine.py
# Purpose: A machine reached by SSH alone, without Incus (harness.machines.ssh_machine), offline
#   with fakes: its transport is the system's ssh with Haskap's options (pinned host keys, the
#   person's agent, reverse forwards of the sandbox's sockets home); adding one pins its host
#   keys from the person's known-hosts file, refuses a container before anything is installed,
#   runs its own playbook and script (bubblewrap, a user of its own, lingering), probes it as
#   that user, and refuses (keeping nothing) a machine where bubblewrap cannot start a sandbox or
#   no memory limit can be set; its check, its removal, a step placed on it (no Incus call at
#   all), its fit (no instance overhead), the CLI and the page's route; and the container-style
#   rentals said to be unsupported. One check runs the first look and the sandbox probe for real
#   in this test's own container, the container-style case itself.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import remote
from harness.machines import incus, join, placement, registry, ssh_machine, tunnel

ROOT = Path(__file__).resolve().parents[2]
GOOD_PROBE = {"bwrap": "/usr/bin/bwrap", "bwrap_works": True, "scope": True,
              "system_python": True, "tar_filter": True, "platform": "linux-x86_64"}
MACHINE_LOOK = "systemd=yes\npid1=systemd\n"
FACTS = json.dumps({"cpus": 8, "memory_mb": 32000, "gpu": "", "gpu_memory_mb": 0,
                    "arch": "x86_64", "disk_free_mb": 90000, "os": "Debian GNU/Linux 13"})


@pytest.fixture(autouse=True)
def _own_settings(tmp_path, monkeypatch):
    import harness.paths

    conf = tmp_path / "settings"
    conf.mkdir()
    monkeypatch.setattr(harness.paths, "config_dir", lambda: conf)
    monkeypatch.setattr(incus, "local_socket", lambda: None)
    return conf


def _theirs(tmp_path: Path, monkeypatch) -> Path:
    # (The person's own known-hosts file is read by ssh-keygen: tests/machines/test_machines.py
    # checks that; here its answer stands in, so no ssh-keygen is needed.)
    line = "[box.example.org]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHaskapTestKey"
    monkeypatch.setattr(tunnel, "their_keys", lambda host, port, theirs=None: [line])
    return tmp_path / "kh"


def _ssh_run(look: str = MACHINE_LOOK, seen: list | None = None):
    def run(m, command):
        if seen is not None:
            seen.append((m["ssh"]["user"], command))
        out = look if command == ssh_machine.LOOK else FACTS if command == join.FACTS else ""
        return subprocess.CompletedProcess(command, 0, stdout=out, stderr="")
    return run


def _record(**kw) -> dict:
    return {"id": "m-55aa55aa55", "kind": "ssh", "label": "Bare box", "owner": "ray",
            "ssh": {"user": ssh_machine.STEPS_USER, "host": "box.example.org", "port": 2222},
            "state": "ready", "facts": {"cpus": 8, "memory_mb": 32000,
                                        "gpu": {"present": False, "name": "none"}}, **kw}


# ---------------------------------------------------------------- the container-style case


def test_a_container_is_refused_by_name_and_the_rentals_are_said_unsupported():
    look = ssh_machine.read_look("pid1=bash\ncontainer=docker\n")
    why = ssh_machine.container_refusal(look)
    assert "first process is bash (a docker container)" in why
    for name in ("RunPod", "Vast.ai", "Modal", "no systemd", "user namespaces"):
        assert name in why, name
    assert ssh_machine.container_refusal(ssh_machine.read_look(MACHINE_LOOK)) == ""
    # Nothing read at all is not a machine Haskap can trust to be one.
    assert ssh_machine.container_refusal({}) != ""


def test_a_machine_whose_bubblewrap_cannot_start_a_sandbox_is_refused_with_why():
    probe = {**GOOD_PROBE, "bwrap_works": False,
             "bwrap_problem": "bubblewrap cannot start a sandbox here: bwrap: No permission to "
                              "create new namespace, likely because the kernel does not allow "
                              "non-privileged user namespaces"}
    why = ssh_machine.problem(ssh_machine.read_look(MACHINE_LOOK), probe)
    assert why.startswith("Bubblewrap cannot start a sandbox on that machine (bwrap: No "
                          "permission to create new namespace")
    assert "user namespaces" in why and "does not change those settings" in why
    assert "RunPod" in why
    no_scope = {**GOOD_PROBE, "scope": False, "scope_problem": "Failed to connect to bus"}
    why = ssh_machine.problem(ssh_machine.read_look(MACHINE_LOOK), no_scope)
    assert "memory limit (Failed to connect to bus)" in why
    assert ssh_machine.problem(ssh_machine.read_look(MACHINE_LOOK), GOOD_PROBE) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no /bin/sh to read itself with")
def test_this_tests_own_container_is_read_for_real_as_the_container_style_case():
    p = subprocess.run(["/bin/sh", "-c", ssh_machine.LOOK], capture_output=True, text=True,
                       check=True)
    look = ssh_machine.read_look(p.stdout)
    assert "pid1" in look
    booted = os.path.isdir("/run/systemd/system")
    assert (look.get("systemd") == "yes") == booted
    if not booted:
        # No systemd here, as on RunPod, Vast.ai or Modal: refused whatever bwrap can do.
        probe = remote.Machine(remote.LocalTransport()).probe()
        why = ssh_machine.problem(look, probe)
        assert "runs no systemd" in why and "Modal" in why


# ---------------------------------------------------------------- the transport


def test_the_transport_is_haskaps_ssh_with_pinned_keys_and_reverse_forwards(monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/user/1000/agent.sock")
    monkeypatch.setattr(tunnel.shutil, "which", lambda *a, **k: "/usr/bin/ssh")
    t = ssh_machine.SSHTransport(_record())
    argv = t.session_argv("python3 -I -c run", [("/home/haskap-steps/r/way.sock",
                                                 "/run/here/way.sock")])
    ssh = argv[argv.index("ssh"):]
    opts = " ".join(ssh)
    for o in ("BatchMode=yes", "StrictHostKeyChecking=yes", "GlobalKnownHostsFile=/dev/null",
              f"UserKnownHostsFile={tunnel.known_hosts()}", "ForwardAgent=no",
              "StreamLocalBindUnlink=yes", "ExitOnForwardFailure=yes"):
        assert o in opts, o
    assert "-i" not in ssh and "-L" not in ssh
    assert ssh[ssh.index("-R") + 1] == "/home/haskap-steps/r/way.sock:/run/here/way.sock"
    assert ssh[ssh.index("-l") + 1] == ssh_machine.STEPS_USER
    assert ssh[-3:-1] == ["--", "box.example.org"]
    assert "[ -S /home/haskap-steps/r/way.sock ]" in ssh[-1]
    assert ssh[-1].endswith("; python3 -I -c run")
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0, stdout=b"{}", stderr=b"")

    monkeypatch.setattr(ssh_machine.subprocess, "run", fake_run)
    t.run("true", stdin=b"x")
    assert seen["argv"][-1] == "true" and seen["input"] == b"x"
    assert seen["env"]["SSH_AUTH_SOCK"] == "/run/user/1000/agent.sock"


# ---------------------------------------------------------------- setting it up


def test_its_playbook_runs_its_own_script_with_the_persons_keys(tmp_path, monkeypatch):
    from harness.machines import install

    monkeypatch.setattr(install, "ansible_playbook", lambda: Path("/tc/ansible-playbook"))
    keys = ["ssh-ed25519 AAAAC3Nza you@laptop", "ecdsa-sha2-nistp256 AAAAE2 you@phone"]
    seen = {}

    def runner(argv, **kw):
        at = next(a for a in argv if a.startswith("@"))[1:]
        seen.update(argv=argv, vars=json.loads(Path(at).read_text(encoding="utf-8")), env=kw["env"])
        return subprocess.CompletedProcess(argv, 0, stdout="ok: Haskap's user is ready",
                                           stderr="")

    admin = {"ssh": {"user": "ray", "host": "box.example.org", "port": 2222}}
    ssh_machine.run_setup(admin, keys, runner=runner)
    assert Path(seen["argv"][-1]).as_posix().endswith("adapters/_shared/machines/setup_ssh.yml")
    assert seen["argv"][seen["argv"].index("-u") + 1] == "ray"
    v = seen["vars"]
    assert Path(v["haskap_script"]).as_posix().endswith("adapters/_shared/machines/prepare_ssh.sh")
    assert v["haskap_steps_user"] == "haskap-steps"
    assert base64.b64decode(v["haskap_keys"]).decode().splitlines() == keys
    assert "StrictHostKeyChecking=yes" in seen["env"]["ANSIBLE_SSH_ARGS"]

    def asks(argv, **kw):
        return subprocess.CompletedProcess(argv, 2, stdout="fatal: Missing sudo password",
                                           stderr="")

    with pytest.raises(registry.MachineError,
                       match="--port 2222 --without-incus --ask-sudo-password"):
        ssh_machine.run_setup(admin, keys, runner=asks)


def test_its_script_is_sound_shell_and_weakens_nothing():
    path = ROOT / ssh_machine.SCRIPT
    subprocess.run(["sh", "-n", str(path)], check=True)
    s = path.read_text(encoding="utf-8")
    # (nftables and iproute2: a jail's own network, harness.runtime.netjail's nft and ip, which
    # DuckDB's UI step lacked on a real machine.)
    for must in ("[ ! -d /run/systemd/system ]", "bubblewrap", "dbus-user-session", "nftables",
                 "iproute2", "useradd -m -U", "passwd -l", "loginctl enable-linger", "AuthorizedKeysFile",
                 "in none but its own", "exit 6"):
        assert must in s, must
    # No sysctl, no AppArmor change, no setuid bubblewrap, no sudo for the user.
    code = "\n".join(ln for ln in s.splitlines() if not ln.lstrip().startswith("#"))
    for never in ("sysctl", "apparmor", "chmod u+s", "sudoers"):
        assert never not in code, never
    # The one weakening is opt-in and only there: with --appliances (APPLIANCES set) the user is
    # added to the docker group, so an entry whose appliance runs on the machine's own Docker can
    # reach it. It never happens otherwise.
    assert 'if [ -n "$APPLIANCES" ]' in code and "usermod -aG docker" in code
    assert "usermod" not in code.split('if [ -n "$APPLIANCES" ]')[0]
    assert os.access(path, os.X_OK)
    book = yaml.safe_load((ROOT / ssh_machine.PLAYBOOK).read_text(encoding="utf-8"))
    assert book[0]["become"] is True and book[0]["gather_facts"] is False
    assert "ansible.builtin.raw" in book[0]["tasks"][0]
    assert "ansible.builtin.script" in book[0]["tasks"][1]
    # The playbook passes --appliances through to the script as its fourth argument.
    assert "haskap_appliances" in book[0]["tasks"][1]["ansible.builtin.script"]["cmd"]


def test_appliances_passes_the_flag_through_to_the_script():
    # With --appliances the playbook var and the cloud-init snippet carry "1" to prepare_ssh.sh
    # (which then adds the user to the docker group); off, they do not.
    keys = ["ssh-ed25519 AAAA you"]
    assert ssh_machine.playbook_vars(keys, appliances=True)["haskap_appliances"] == "1"
    assert ssh_machine.playbook_vars(keys)["haskap_appliances"] == ""
    run_on = yaml.safe_load(ssh_machine.cloud_init("box", keys, appliances=True))["runcmd"][0]
    run_off = yaml.safe_load(ssh_machine.cloud_init("box", keys))["runcmd"][0]
    assert run_on[-1] == "1" and len(run_on) == len(run_off) + 1 and run_off[-1] != "1"


# The person's keys are root's, outside the user's home (which the user, and so its steps, can
# change): root never writes, follows or changes the ownership of anything there (a link
# ~/.ssh/authorized_keys.new -> /etc/shadow, or ~/.ssh -> /etc, planted by a step, would
# otherwise be written through on the next setup), and sshd reads the user's keys only from
# the file root keeps, by a drop-in it checks before telling sshd.
def test_its_script_keeps_the_keys_out_of_the_users_home():
    s = (ROOT / ssh_machine.SCRIPT).read_text(encoding="utf-8")
    code = "\n".join(ln for ln in s.splitlines() if not ln.lstrip().startswith("#"))
    assert "$home" not in code and ".ssh/" not in code.replace("/etc/ssh/", "")
    assert "runuser" not in code and "chown \"$STEPS" not in code
    for must in ("keys_dir=/etc/ssh/haskap", "drop_in=/etc/ssh/sshd_config.d/",
                 "Match User %s", "AuthorizedKeysFile %s/%%u", '"$sshd" -t',
                 '-T -C "user=$STEPS,$probe"', '-T -C "user=root,$probe")" != "$before"',
                 'rm -f "$drop_in"', "chown root:root", "try-reload-or-restart"):
        assert must in code, must


# ---------------------------------------------------------------- adding it


def test_adding_one_pins_its_keys_sets_it_up_and_probes_it_as_haskaps_user(tmp_path,
                                                                             monkeypatch):
    theirs = _theirs(tmp_path, monkeypatch)
    seen, setups = [], []

    def playbook(admin, keys, ask_sudo=False, appliances=False):
        # Its host keys are pinned before the playbook's first login.
        assert "[box.example.org]:2222" in tunnel.known_hosts().read_text(encoding="utf-8")
        setups.append((admin["ssh"]["user"], keys))

    m = ssh_machine.add("Bare box", "ray", "box.example.org", 2222, theirs=theirs,
                        keys=["ssh-ed25519 AAAA you"], playbook=playbook,
                        ssh_run=_ssh_run(seen=seen), prober=lambda r: dict(GOOD_PROBE))
    assert setups == [("ray", ["ssh-ed25519 AAAA you"])]
    assert m["kind"] == "ssh" and m["owner"] == "ray" and m["state"] == "ready"
    assert m["ssh"] == {"user": "haskap-steps", "host": "box.example.org", "port": 2222}
    assert "remote" not in m and "port" not in m
    assert m["facts"]["cpus"] == 8 and m["facts"]["sandbox"] == {"bwrap": True,
                                                                 "memory_limit": True}
    assert "without Incus" in m["detail"]
    # The first look as the person, before setting up; then everything as Haskap's user.
    assert seen[0] == ("ray", ssh_machine.LOOK)
    assert {u for u, _ in seen[1:]} == {"haskap-steps"}
    assert registry.get("Bare box")["id"] == m["id"]


@pytest.mark.parametrize("look, probe, said", [
    ("pid1=sleep\ncontainer=docker\n", None, "a docker container"),
    (MACHINE_LOOK, {**GOOD_PROBE, "bwrap_works": False,
                    "bwrap_problem": "bwrap: setting up uid map: Permission denied"},
     "setting up uid map"),
    (MACHINE_LOOK, {**GOOD_PROBE, "scope": False}, "memory limit"),
])
def test_a_machine_that_cannot_keep_a_step_in_its_sandbox_is_refused_and_nothing_kept(
        tmp_path, monkeypatch, look, probe, said):
    theirs = _theirs(tmp_path, monkeypatch)
    ran = []
    with pytest.raises(registry.MachineError, match=said):
        ssh_machine.add("Pod", "root", "box.example.org", 2222, theirs=theirs,
                        keys=["ssh-ed25519 AAAA you"],
                        playbook=lambda *a, **k: ran.append(1), ssh_run=_ssh_run(look),
                        prober=lambda r: dict(probe or GOOD_PROBE))
    # A container is refused before anything is installed there.
    assert ran == ([] if probe is None else [1])
    assert registry.load() == []
    assert "box.example.org" not in tunnel.known_hosts().read_text(encoding="utf-8")


def test_adding_one_with_no_saved_host_key_or_no_agent_key_says_what_to_do(tmp_path,
                                                                            monkeypatch):
    # Never trusted on first use: a machine the person has not logged in to is not added.
    with pytest.raises(registry.MachineError, match="Log in to it once"):
        ssh_machine.add("", "ray", "box.example.org", 2222, theirs=tmp_path / "none",
                        keys=["ssh-ed25519 AAAA"], playbook=lambda *a, **k: None,
                        ssh_run=_ssh_run())
    theirs = _theirs(tmp_path, monkeypatch)
    with pytest.raises(registry.MachineError, match="ssh-add"):
        ssh_machine.add("", "ray", "box.example.org", 2222, theirs=theirs, keys=[],
                        playbook=lambda *a, **k: None, ssh_run=_ssh_run())


def test_an_incus_machine_that_is_a_container_is_refused_before_its_setup(tmp_path,
                                                                           monkeypatch):
    ran = []
    theirs = _theirs(tmp_path, monkeypatch)
    with pytest.raises(registry.MachineError, match="RunPod"):
        join.add_existing("Pod", "root", "box.example.org", 2222, theirs=theirs,
                          playbook=lambda *a, **k: ran.append(1),
                          ssh_run=_ssh_run("pid1=python3\n"))
    assert ran == [] and registry.joins() == []
    assert "box.example.org" not in tunnel.known_hosts().read_text(encoding="utf-8")


# ---------------------------------------------------------------- keeping it


def test_its_check_and_removal_use_no_incus(monkeypatch):
    tunnel.pin("box.example.org", 2222, ["[box.example.org]:2222 ssh-ed25519 AAAA"])
    registry.add(_record(state="unreachable"))
    monkeypatch.setattr(ssh_machine, "_probe", lambda m: dict(GOOD_PROBE))
    never = lambda *a, **k: pytest.fail("no Incus call for a machine without Incus")
    got = join.check("m-55aa55aa55", call=never, ssh_run=_ssh_run(), opener=never)
    assert got["state"] == "ready" and got["facts"]["memory_mb"] == 32000
    monkeypatch.setattr(ssh_machine, "_probe",
                        lambda m: {**GOOD_PROBE, "bwrap_works": False, "bwrap_problem": "x"})
    got = join.check("m-55aa55aa55", ssh_run=_ssh_run())
    assert got["state"] == "unreachable" and "user namespaces" in got["detail"]
    said = join.remove("m-55aa55aa55", call=never)
    assert "userdel -r haskap-steps" in said and registry.load() == []
    assert "box.example.org" not in tunnel.known_hosts().read_text(encoding="utf-8")


def test_a_step_placed_on_it_runs_in_its_sandbox_with_no_instance(monkeypatch):
    registry.add(_record())
    got = {}

    def fake_run(m, launch, send, ops, on_start=None):
        got.update(transport=m.t, launch=launch)

    monkeypatch.setattr(remote, "run", fake_run)
    never = lambda *a, **k: pytest.fail("no Incus call for a machine without Incus")
    launch = SimpleNamespace(entry_name="probe", gpu="none", memory_mb=1024, tasks_max=0)
    placed = placement.run("m-55aa55aa55", launch, lambda e: None, iter(()), call=never)
    assert placed.instance is None and placed.target.ssh_only
    assert isinstance(got["transport"], ssh_machine.SSHTransport)
    assert got["transport"].m["ssh"]["user"] == "haskap-steps"
    assert placement.problem("m-55aa55aa55") == ""
    # Its memory is the step's own: no instance's overhead.
    fit = placement.fit({"entry": "x", "memory_mb": 32000, "gpu": "none", "platforms": ()},
                        registry.get("m-55aa55aa55"))
    assert fit.ok, fit.reasons


def test_the_cli_and_the_page_add_one_without_incus(monkeypatch, capsys):
    import argparse

    from harness.machines import cli
    from harness.ui import machines_routes

    asked = []

    def fake_add(label, user, host, port=22, ask_sudo=False, prepared=False, appliances=False):
        asked.append((label, user, host, port, ask_sudo))
        return registry.add(_record(label=label or host))

    monkeypatch.setattr(ssh_machine, "add", fake_add)
    p = argparse.ArgumentParser()
    cli.add_parser(p.add_subparsers())
    args = p.parse_args(["machines", "add", "ray@box.example.org", "--port", "2222",
                         "--without-incus"])
    assert args.func(args) == 0
    assert asked == [("", "ray", "box.example.org", 2222, False)]
    assert args.func(p.parse_args(["machines", "list"])) == 0
    assert "without Incus" in capsys.readouterr().out
    registry.remove("m-55aa55aa55")
    got = machines_routes.action(None, "", "add-ssh", {"label": "Lab", "user": "ray",
                                                        "host": "box.example.org",
                                                        "port": 22})
    assert got["ok"] and got["machine"]["machine_kind"] == "ssh"
    assert got["machine"]["capabilities"] == ["bubblewrap"]
    js = (ROOT / "harness/ui/page/machines.js").read_text(encoding="utf-8")
    assert "'add-ssh'" in js and "RunPod pods, Vast.ai, Modal" in js


# ---------------------------------------------------------------- a new machine's snippet


def test_the_cloud_init_snippet_runs_the_same_script_as_the_playbook_and_lets_your_keys_in():
    keys = ["ssh-ed25519 AAAAC3Nza you@laptop", "ssh-rsa BBBB other"]
    text = ssh_machine.cloud_init("Cloud box", keys)
    assert text.startswith("#cloud-config\n") and "Cloud box" in text.splitlines()[1]
    doc = yaml.safe_load(text)
    # The script is the one the playbook runs, written root-only and run as root on first boot.
    f = doc["write_files"][0]
    script = (ROOT / ssh_machine.SCRIPT).read_bytes()
    assert base64.b64decode(f["content"]) == script
    assert f["path"] == ssh_machine.SCRIPT_THERE and f["permissions"] == "0700"
    assert f["owner"] == "root:root"
    run = doc["runcmd"][0]
    assert run[:3] == ["/bin/sh", ssh_machine.SCRIPT_THERE, "haskap-steps"]
    # The keys go to the script exactly as the playbook gives them (base64, one per line); the
    # script keeps them root-owned under /etc/ssh/haskap, never in a user's home.
    assert run[3] == ssh_machine.playbook_vars(keys)["haskap_keys"]
    assert base64.b64decode(run[3]).decode().splitlines() == keys
    assert b"/etc/ssh/haskap" in script and len(run) == 4
    # Nothing else is changed: no user made by cloud-init (no ssh_authorized_keys in a home),
    # no password, no sudo rule, no join code, no credential.
    assert set(doc) == {"write_files", "runcmd"}
    assert "ssh_authorized_keys" not in text and "sudo" not in text
    assert "join" not in text.lower()
    with pytest.raises(registry.MachineError, match="ssh-add"):
        ssh_machine.cloud_init("", [])


def test_a_new_machines_snippet_is_made_from_the_agents_keys_and_adds_no_join(monkeypatch):
    from harness.machines import setup

    monkeypatch.setattr(setup, "agent_keys", lambda: ["ssh-ed25519 AAAA me"])
    got = ssh_machine.start_new("  Lab  ")
    assert got["user"] == "haskap-steps" and "(Lab)" in got["user-data"]
    assert registry.joins() == []
    monkeypatch.setattr(setup, "agent_keys", list)
    with pytest.raises(registry.MachineError, match="ssh-add"):
        ssh_machine.start_new()


def test_a_machine_made_from_the_snippet_is_added_by_address_with_nothing_installed(
        tmp_path, monkeypatch):
    theirs = _theirs(tmp_path, monkeypatch)
    seen = []

    def never(*a, **k):
        pytest.fail("a prepared machine is not set up from here")

    m = ssh_machine.add("New box", "", "box.example.org", 2222, theirs=theirs,
                        playbook=never, ssh_run=_ssh_run(seen=seen),
                        prober=lambda r: dict(GOOD_PROBE), prepared=True)
    assert m["kind"] == "ssh" and m["owner"] == "" and m["state"] == "ready"
    assert m["ssh"] == {"user": "haskap-steps", "host": "box.example.org", "port": 2222}
    # Its host keys pinned from the person's own login; only Haskap's user ever logs in.
    assert "[box.example.org]:2222" in tunnel.known_hosts().read_text(encoding="utf-8")
    assert {u for u, _ in seen} == {"haskap-steps"}


def test_a_machine_still_on_its_first_boot_says_to_try_again_and_keeps_nothing(
        tmp_path, monkeypatch):
    theirs = _theirs(tmp_path, monkeypatch)

    def refused(m, command):
        raise registry.MachineError("Permission denied (publickey)")

    with pytest.raises(registry.MachineError, match="Permission denied"):
        ssh_machine.add("", "", "box.example.org", 2222, theirs=theirs, ssh_run=refused,
                        prepared=True)
    assert registry.load() == []
    assert "box.example.org" not in tunnel.known_hosts().read_text(encoding="utf-8")
    with pytest.raises(registry.MachineError, match="first boot"):
        ssh_machine.add("", "", "box.example.org", 2222, theirs=theirs,
                        ssh_run=_ssh_run("pid1=bash\n"), prepared=True)


def test_the_cli_and_the_page_make_a_snippet_and_add_a_prepared_machine(monkeypatch, capsys):
    import argparse

    from harness.machines import cli, setup
    from harness.ui import machines_routes

    monkeypatch.setattr(setup, "agent_keys", lambda: ["ssh-ed25519 AAAA me"])
    p = argparse.ArgumentParser()
    cli.add_parser(p.add_subparsers())
    args = p.parse_args(["machines", "new", "--without-incus", "--name", "Cloud"])
    assert args.func(args) == 0
    out = capsys.readouterr()
    assert yaml.safe_load(out.out)["runcmd"][0][2] == "haskap-steps"
    assert "--prepared" in out.err and registry.joins() == []
    asked = []

    def fake_add(label, user, host, port=22, ask_sudo=False, prepared=False, appliances=False):
        asked.append((label, user, host, port, prepared))
        return registry.add(_record(label=label or host))

    monkeypatch.setattr(ssh_machine, "add", fake_add)
    args = p.parse_args(["machines", "add", "haskap-steps@box.example.org", "--without-incus",
                         "--prepared"])
    assert args.func(args) == 0
    assert asked == [("", "haskap-steps", "box.example.org", 22, True)]
    registry.remove("m-55aa55aa55")
    got = machines_routes.action(None, "", "new-ssh", {"label": "Lab"})
    assert got["ok"] and got["user"] == "haskap-steps"
    assert yaml.safe_load(got["user-data"])["runcmd"][0][1] == ssh_machine.SCRIPT_THERE
    got = machines_routes.action(None, "", "add-prepared", {"label": "Lab", "host":
                                                             "box.example.org", "port": 22})
    assert got["ok"] and got["machine"]["machine_kind"] == "ssh"
    assert asked[-1] == ("Lab", "", "box.example.org", 22, True)
    js = (ROOT / "harness/ui/page/machines.js").read_text(encoding="utf-8")
    assert "'new-ssh'" in js and "'add-prepared'" in js and "Lighter sandbox, without Incus" in js


# ---------------------------------------------------------------- a paused step


def _run_step(monkeypatch, ops, *, resumable):
    got = []

    def fake_run(m, launch, send, ops_, on_start=None):
        for _ in ops_:
            pass
        send({"event": "started"})
        send({"event": "exited", "returncode": -1, "stopped": True})

    monkeypatch.setattr(remote, "run", fake_run)
    ssh_machine.run(_record(), SimpleNamespace(), got.append, iter(ops),
                    transport=object(), resumable=resumable)
    return got


def test_a_paused_step_says_why_it_has_no_snapshot_there(monkeypatch):
    got = _run_step(monkeypatch, ["pause", "stop"], resumable=True)
    exited = got[-1]
    assert exited["snapshot"] == ssh_machine.SNAPSHOT_NOTE and exited["stopped"] is True
    for word in ("no Incus instance", "CRIU", "what it wrote comes back to this PC"):
        assert word.lower() in exited["snapshot"].lower(), word
    assert "snapshot" not in got[0]
    # Not paused, or not resumable: nothing said (no snapshot was ever asked for).
    assert "snapshot" not in _run_step(monkeypatch, ["stop"], resumable=True)[-1]
    assert "snapshot" not in _run_step(monkeypatch, ["pause"], resumable=False)[-1]


# The machine's agent reads a step's scope as it ends: the cgroup is often gone by then (an OOM
# kill makes systemd stop the scope at once), so systemd's own record of a scope that did not end
# well is read (its result "oom-kill" and memory peak) and then cleared (reset-failed); a scope
# that ended well is gone from systemd and only the samples count. Found on a real machine
# without Incus (2026-12-10): an OOM kill was recorded as not exceeded, its peak as 0, and a
# failed unit stayed there. tests/machines/test_real_ssh_steps.py runs it for real.
@pytest.mark.parametrize("show, oom, peak_mb, reset", [
    ("Result=oom-kill\nMemoryPeak=268435456\n", True, 256, True),
    ("Result=signal\nMemoryPeak=104857600\n", False, 100, True),
    ("Result=success\nMemoryPeak=[not set]\n", False, 0, False),
    ("", False, 0, False),
])
def test_the_agent_reads_what_systemd_kept_of_a_scope_that_ended(monkeypatch, show, oom,
                                                                  peak_mb, reset):
    from harness.entries import remote_agent

    calls = []

    def ctl(self, *args):
        calls.append(args)
        return show if args[0] == "show" and "Result" in args else ""

    monkeypatch.setattr(remote_agent._Watch, "_ctl", ctl)
    got = remote_agent._Watch("haskap-entry-remote-1-2", 256).ended()
    assert got == {"limit_mb": 256, "peak_mb": peak_mb, "oom": oom,
                   "unit": "haskap-entry-remote-1-2"}
    assert (("reset-failed", "haskap-entry-remote-1-2.scope") in calls) is reset
