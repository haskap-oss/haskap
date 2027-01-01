# tests/machines/test_machines.py
# Purpose: The machines layer offline: the pinned Incus client and Ansible are declared; the
#   one-time join codes (spent once, expiring, checked in constant time); the SSH tunnel's argv
#   (pinned host keys, the person's agent, no private key, no forwarding of the agent, no port
#   opened there); the Incus calls a step's instance is made with (no network device,
#   unprivileged, its limits, a GPU only when asked for and present, its user); the rendered
#   playbook run and the cloud-init snippet; adding a machine with its trust token (the server's
#   fingerprint checked from the token, the token and the join code each used once); outputs
#   pulled back and checked against their fingerprints; and the contract's two compute options.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import remote
from harness.machines import incus, join, placement, registry, setup, tunnel
from harness.runtime import toolchains

# Setting a machine up and reaching it: Haskap's Incus client is pinned for Linux alone
# (config/toolchains.yaml; on Windows Haskap refuses it, saying so), and Ansible runs no playbook
# from a Windows computer.
LINUX_CLIENT = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the Incus client is pinned for Linux alone (Windows is refused it, plainly) and "
           "Ansible runs no playbook from Windows")


@pytest.fixture(autouse=True)
def _own_settings(tmp_path, monkeypatch):
    import harness.paths

    conf = tmp_path / "settings"
    conf.mkdir()
    monkeypatch.setattr(harness.paths, "config_dir", lambda: conf)
    monkeypatch.setattr(incus, "local_socket", lambda: None)
    return conf


def _machine(**kw) -> dict:
    return {"id": "m-0123456789", "remote": "m-0123456789", "label": "Lab box",
            "project": "haskap", "port": 40111, "tunnels": "/var/lib/haskap/tunnels",
            "ssh": {"user": "ray", "host": "lab.example.org", "port": 2222}, "state": "ready",
            "facts": {"cpus": 16, "memory_mb": 64000, "gpu": {"present": True,
                                                              "name": "NVIDIA"}}, **kw}


def _token(fp: str = "ab" * 32) -> str:
    return base64.b64encode(json.dumps({
        "client_name": "haskap-j-1", "fingerprint": fp, "addresses": ["127.0.0.1:8443"],
        "secret": "s3cret", "expires_at": "2026-11-25T00:00:00Z"}).encode()).decode()


# ---------------------------------------------------------------- pins


def test_incus_and_ansible_are_pinned_by_hash():
    d = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "toolchains.yaml")
                       .read_text(encoding="utf-8"))
    inc = d["incus"]
    assert inc["version"] == "7.0.2" and inc["licence"] == "Apache-2.0"
    assert len(inc["sha256"]) == 64 and inc["size"] > 1_000_000
    assert inc["url"].endswith("/v7.0.2/bin.linux.incus.x86_64")
    assert inc["aarch64"]["url"].endswith("bin.linux.incus.aarch64")
    assert inc["zabbly"]["key_fingerprint"] == "4EFC590696CB15B87C73A3AD82CC8797C838DCFD"
    ans = d["ansible"]
    assert ans["licence"] == "GPL-3.0-or-later" and ans["python"].startswith("3.13.")
    lock = (Path(__file__).resolve().parents[2] / ans["requirements"]).read_text(encoding="utf-8")
    pkgs = [ln for ln in lock.splitlines() if ln and not ln.startswith((" ", "#"))]
    assert pkgs and all("==" in p for p in pkgs) and "ansible-core==2.22.0 \\" in pkgs
    # Every package is pinned by at least one sha256.
    assert lock.count("--hash=sha256:") >= len(pkgs)
    from harness.entries import upstream

    root = Path(__file__).resolve().parents[2]
    for name, tag in (("incus", "v7.0.2"), ("ansible-core", "v2.22.0")):
        rec = upstream.read_record(root / upstream.SYSTEM / name)
        assert rec["tag"] == tag


@LINUX_CLIENT
def test_the_client_is_installed_only_when_its_sha256_is_the_pin(tmp_path, monkeypatch):
    from harness.machines import install
    from harness.runtime.toolchain_install import InstallError

    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "tc")
    decl = incus.decl()
    good = b"x" * 10

    def opener(body):
        return lambda url, timeout=0: io.BytesIO(body)

    monkeypatch.setattr(incus, "decl", lambda: {**decl, "size": len(good),
                                                "sha256": hashlib.sha256(good).hexdigest()})
    with pytest.raises(InstallError, match="not the pinned Incus client"):
        install.install_incus(opener=opener(b"y" * 10))
    assert incus.client() is None
    assert "installed at" in install.install_incus(opener=opener(good))
    assert incus.client() is not None and incus.client().read_bytes() == good


def test_ansible_is_installed_with_hashes_on_its_pinned_python(tmp_path):
    from harness.machines import install

    calls = install.ansible_calls(Path("/uv"), "3.13.16", tmp_path / "env", Path("/lock.txt"))
    assert calls[0][:4] == [str(Path("/uv")), "venv", "--python", "cpython@3.13.16"]
    assert "--require-hashes" in calls[1] and ":all:" in calls[1] and "--no-deps" in calls[1]


# ---------------------------------------------------------------- join codes


def test_a_join_code_is_spent_once_and_only_by_its_code():
    j, code = registry.new_join("new", "Lab box")
    assert "code" not in j and j["code_sha256"] == hashlib.sha256(code.encode()).hexdigest()
    with pytest.raises(registry.MachineError, match="another join code"):
        registry.spend_join(j["id"], code + "x")
    registry.check_join(j["id"], code)          # checking spends nothing
    registry.spend_join(j["id"], code)
    with pytest.raises(registry.MachineError):
        registry.spend_join(j["id"], code)
    assert registry.joins() == []


def test_a_join_code_expires():
    j, code = registry.new_join("existing", now=1000.0)
    with pytest.raises(registry.MachineError, match="expired"):
        registry.spend_join(j["id"], code, now=1000.0 + registry.JOIN_TTL + 1)


def test_the_registry_file_is_the_owners_alone(_own_settings):
    registry.add(_machine())
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (registry.path().stat().st_mode & 0o777) == 0o600
    assert "s3cret" not in registry.path().read_text(encoding="utf-8")



# A machine added again at the same SSH address (set up again, as Haskap asks when its image is
# out of date, or added as the other kind) replaces its record, and its old Incus remote is
# removed from Haskap's client: two records under one name made the name name neither (found
# setting a real Debian 13 machine up again, 2026-12-02). Another address is another machine.
def test_a_machine_added_again_at_its_address_replaces_its_record(monkeypatch):
    removed: list[tuple] = []
    monkeypatch.setattr(incus, "run", lambda *a, **kw: removed.append(a))
    registry.add(_machine())
    registry.add(_machine(id="m-1111111111", remote="m-1111111111",
                          ssh={"user": "ray", "host": "LAB.example.org", "port": 2222}))
    assert [m["id"] for m in registry.load()] == ["m-1111111111"]
    assert removed == [("remote", "remove", "m-0123456789")]
    # The same machine added without Incus replaces it too; its own record has no remote.
    registry.add(_machine(id="m-2222222222", kind="ssh", remote="",
                          ssh={"user": "haskap-steps", "host": "lab.example.org", "port": 2222}))
    assert [m["id"] for m in registry.load()] == ["m-2222222222"]
    registry.add(_machine(id="m-3333333333", remote="m-3333333333",
                          ssh={"user": "ray", "host": "lab.example.org", "port": 22}))
    assert {m["id"] for m in registry.load()} == {"m-2222222222", "m-3333333333"}

# ---------------------------------------------------------------- the SSH tunnel


def test_the_tunnel_pins_keys_uses_the_agent_and_opens_no_port_there(monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/user/1000/agent.sock")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-never")
    m = _machine()
    argv = tunnel.argv(m, local=((40111, incus.REMOTE_API),),
                       reverse=(("/var/lib/haskap/tunnels/hx-1-0.sock", "/run/here.sock"),))
    opts = " ".join(argv)
    # (On Windows its own OpenSSH, "none" for no file, the known-hosts path quoted.)
    windows = sys.platform == "win32"
    null = "none" if windows else "/dev/null"
    hosts = f'"{tunnel.known_hosts().as_posix()}"' if windows else str(tunnel.known_hosts())
    assert argv[:3] == [tunnel.ssh_program(), "-F", null]
    for o in ("BatchMode=yes", "StrictHostKeyChecking=yes", f"GlobalKnownHostsFile={null}",
              "UpdateHostKeys=no", "ForwardAgent=no", "PasswordAuthentication=no",
              f"UserKnownHostsFile={hosts}", "ExitOnForwardFailure=yes"):
        assert o in opts
    assert "-i" not in argv and "IdentityAgent=none" not in opts
    # The API is reached on the machine's own loopback, from this PC's loopback.
    assert ["-L", "127.0.0.1:40111:127.0.0.1:8443"] == argv[argv.index("-L"):argv.index("-L") + 2]
    assert "-R" in argv and argv[-2:] == ["--", "lab.example.org"]
    assert argv[argv.index("-p") + 1] == "2222" and argv[argv.index("-l") + 1] == "ray"
    env = tunnel.subprocess_env()
    assert env["SSH_AUTH_SOCK"] == "/run/user/1000/agent.sock" and "OPENAI_API_KEY" not in env


def test_host_keys_are_pinned_from_the_persons_own_known_hosts(tmp_path):
    theirs = tmp_path / "known_hosts"
    with pytest.raises(registry.MachineError, match="Log in to it once"):
        tunnel.their_keys("lab.example.org", 2222, theirs)
    key = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f",
                          str(tmp_path / "k")], check=True)
    del key
    pub = (tmp_path / "k.pub").read_text(encoding="utf-8").split()
    theirs.write_text(f"[lab.example.org]:2222 {pub[0]} {pub[1]}\n", encoding="utf-8")
    lines = tunnel.their_keys("lab.example.org", 2222, theirs)
    tunnel.pin("lab.example.org", 2222, lines)
    assert f"[lab.example.org]:2222 {pub[0]} {pub[1]}" in tunnel.known_hosts().read_text(encoding="utf-8")
    tunnel.unpin("lab.example.org", 2222)
    assert "lab.example.org" not in tunnel.known_hosts().read_text(encoding="utf-8")


def test_a_refused_connection_says_why_in_plain_words():
    assert "not the one Haskap pinned" in tunnel.reason("Host key verification failed.")
    assert "refused your SSH key" in tunnel.reason("Permission denied (publickey).")


# ---------------------------------------------------------------- the instance


def test_a_steps_instance_has_no_network_its_limits_and_its_user():
    t = placement.Target(remote="m-1", project="haskap", machine=_machine(), gpu=True)
    inst = placement.Instance(t, "hx-abc")
    calls = inst.create_calls(memory_mb=2048, cpus=4, tasks_max=100, gpu=True)
    create = calls[0]
    assert create[:3] == ["create", "m-1:haskap-base", "m-1:hx-abc"]
    assert "--project" in create and "haskap" in create
    joined = " ".join(create)
    assert f"limits.memory={2048 + placement.OVERHEAD_MB}MiB" in joined
    assert "limits.cpu=4" in joined and "limits.processes=164" in joined
    assert "security.nesting=true" in joined and "security.privileged=false" in joined
    assert "nic" not in joined and "--network" not in joined and "disk" not in joined
    assert calls[1][:6] == ["config", "device", "add", "m-1:hx-abc", "gpu0", "gpu"]
    assert calls[-1][:2] == ["start", "m-1:hx-abc"]
    assert not any("gpu" in c for c in inst.create_calls(memory_mb=512, gpu=False)[1:-1])
    ex = inst.exec_args("echo hi")
    assert ex[ex.index("--user") + 1] == "1000" and "--force-noninteractive" in ex
    assert ex[-3:] == ["/bin/sh", "-c", "echo hi"]
    proxy = inst.proxy_call("way0", "/home/haskap/r/proxy.sock",
                            "/var/lib/haskap/tunnels/hx-abc-0.sock")
    assert "bind=instance" in proxy and "mode=0600" in proxy and "uid=1000" in proxy


def test_on_a_remote_machine_the_ways_home_are_reverse_tunnels():
    t = placement.Target(remote="m-1", project="haskap", machine=_machine())
    tr = placement.IncusTransport(placement.Instance(t, "hx-abc"))
    ends = tr.machine_ends([("/r/p.sock", "/here/p.sock"), ("/r/k.sock", "/here/k.sock")])
    assert ends == ["/var/lib/haskap/tunnels/hx-abc-0.sock",
                    "/var/lib/haskap/tunnels/hx-abc-1.sock"]
    here = placement.IncusTransport(placement.Instance(
        placement.Target(remote="this-pc", project=None), "hx-abc"))
    assert here.machine_ends([("/r/p.sock", "/here/p.sock")]) == ["/here/p.sock"]


def test_a_gpu_step_is_refused_on_a_machine_without_one(monkeypatch):
    registry.add(_machine(id="m-2222222222", remote="m-2222222222",
                          facts={"gpu": {"present": False}}))
    launch = SimpleNamespace(gpu="required", entry_name="Trainer", memory_mb=0, tasks_max=0)
    with pytest.raises(remote.RemoteRefused, match="needs a GPU"):
        placement.run("m-2222222222", launch, lambda e: None, iter(()))


# The step's "exited" goes out only once its instance is deleted: the run ends on it (and the
# broker that called this with it), which cut the delete short and left every step's instance
# on the machine (found on a real Incus, 2026-12-02). A paused-and-stopped resumable step's
# instance is still kept, and its "exited" still sent.
@pytest.mark.parametrize("resumable", [False, True])
def test_a_steps_instance_is_deleted_before_it_says_it_exited(monkeypatch, resumable):
    t = placement.Target(remote="m-1", project="haskap", machine=_machine())
    order: list[str] = []
    monkeypatch.setattr(placement, "target", lambda name: t)
    monkeypatch.setattr(placement, "misfit", lambda t, launch: "")
    monkeypatch.setattr(placement, "open_api", lambda t: None)
    monkeypatch.setattr(placement, "ensure_local_image", lambda t, call: None)
    monkeypatch.setattr(placement, "_wait_ready", lambda inst, call: None)

    def fake_run(m, launch, send, ops, on_start=None):
        send({"event": "started"})
        list(ops)
        send({"event": "exited", "returncode": 0, "stopped": resumable})

    monkeypatch.setattr(remote, "run", fake_run)

    def call(args, input=None, timeout=None):
        order.append(args[0] if args[0] != "snapshot" else "snapshot")
        return subprocess.CompletedProcess(args, 0, "", "")

    launch = SimpleNamespace(gpu="none", entry_name="Scanner", memory_mb=0, tasks_max=0)
    placement.run("m-1", launch, lambda e: order.append(e["event"]),
                  iter(["pause"] if resumable else []), resumable=resumable, call=call)
    assert order[-1] == "exited", order
    if resumable:
        assert "delete" not in order and "snapshot" in order
    else:
        assert order.index("delete") < order.index("exited"), order


def test_this_pc_without_incus_says_what_to_do():
    with pytest.raises(registry.MachineError, match=r"Run \./setup\.sh again: it installs Incus"):
        placement.target("this-pc")
    assert "has no Incus" in placement.any_ready()


# ---------------------------------------------------------------- outputs come back checked


def _packed(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, dict]:
    src = tmp_path / "src"
    for name, data in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_bytes(data)
    tar_path = tmp_path / "back.tar"
    with tarfile.open(tar_path, "w") as tar:
        tar.add(src, arcname="0")
    prints = {"sha256": hashlib.sha256(tar_path.read_bytes()).hexdigest(),
              "files": {f"0/{n}": hashlib.sha256(d).hexdigest() for n, d in files.items()}}
    return tar_path, prints


def test_pulled_outputs_are_kept_only_when_every_fingerprint_matches(tmp_path):
    tar_path, prints = _packed(tmp_path, {"report.md": b"# ok\n", "pkg/a.py": b"x = 1\n"})
    into = tmp_path / "into"
    into.mkdir()
    placement.check_pulled(tar_path, prints, into)
    assert (into / "0" / "pkg" / "a.py").read_bytes() == b"x = 1\n"


@pytest.mark.parametrize("how", ["archive", "file", "extra"])
def test_pulled_outputs_that_changed_are_refused_whole(tmp_path, how):
    tar_path, prints = _packed(tmp_path, {"report.md": b"# ok\n"})
    if how == "archive":
        prints["sha256"] = "0" * 64
    elif how == "file":
        prints["files"]["0/report.md"] = "0" * 64
    else:
        prints["files"]["0/missing.md"] = "0" * 64
    into = tmp_path / "into"
    into.mkdir()
    with pytest.raises(remote.RemoteRefused, match="none of it was put back"):
        placement.check_pulled(tar_path, prints, into)
    assert list(into.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32",
                    reason="remote_agent.py runs on the machine, a Linux instance (it limits itself "
                           "with resource), never on this computer")
def test_the_instance_fingerprints_what_it_packs(tmp_path):
    from harness.entries import remote_agent

    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "f.txt").write_text("hello", encoding="utf-8")
    out = subprocess.run([".venv/bin/python", "-I", str(Path(remote_agent.__file__)), "packto",
                          str(tmp_path / "b.tar"), str(tmp_path / "w")], capture_output=True,
                         text=True, cwd=Path(__file__).resolve().parents[2], check=True)
    prints = json.loads(out.stdout)
    assert prints["sha256"] == hashlib.sha256((tmp_path / "b.tar").read_bytes()).hexdigest()
    assert prints["files"] == {"0/f.txt": hashlib.sha256(b"hello").hexdigest()}


# ---------------------------------------------------------------- setting a machine up


@LINUX_CLIENT
def test_the_playbook_runs_the_shared_script_with_haskaps_ssh_options(tmp_path, monkeypatch):
    from harness.machines import install

    monkeypatch.setattr(install, "ansible_playbook", lambda: Path("/tc/ansible-playbook"))
    j, code = registry.new_join("existing", "Lab box")
    m = {"ssh": {"user": "ray", "host": "lab.example.org", "port": 2222}}
    v = setup.playbook_vars(j, code, "ray")
    assert v["haskap_script"].endswith("adapters/_shared/machines/prepare_incus.sh")
    assert v["haskap_join_code"] == code and v["haskap_owner"] == "ray"
    assert v["haskap_zabbly_fingerprint"] == "4EFC590696CB15B87C73A3AD82CC8797C838DCFD"
    argv, env = setup.ansible_argv(m, tmp_path / "vars.json")
    assert argv[0] == "/tc/ansible-playbook" and argv[argv.index("-i") + 1] == "lab.example.org,"
    assert "-e" in argv and f"@{tmp_path / 'vars.json'}" in argv and "ansible_port=2222" in argv
    assert argv[-1].endswith("adapters/_shared/machines/setup_incus.yml")
    assert env["ANSIBLE_CONFIG"] == str(tmp_path / "ansible.cfg")
    assert (tmp_path / "ansible.cfg").read_text(encoding="utf-8") == "[defaults]\n"
    assert env["ANSIBLE_HOST_KEY_CHECKING"] == "True"
    assert "StrictHostKeyChecking=yes" in env["ANSIBLE_SSH_ARGS"]
    assert str(tunnel.known_hosts()) in env["ANSIBLE_SSH_ARGS"]
    book = yaml.safe_load((Path(__file__).resolve().parents[2]
                           / setup.PLAYBOOK).read_text(encoding="utf-8"))
    assert "ansible.builtin.raw" in book[0]["tasks"][0]
    task = book[0]["tasks"][1]
    assert book[0]["become"] is True and book[0]["gather_facts"] is False
    assert "ansible.builtin.script" in task and task["no_log"] is True


def test_a_sudo_password_is_never_taken_by_the_page(tmp_path, monkeypatch):
    from harness.machines import install

    monkeypatch.setattr(install, "ansible_playbook", lambda: Path("/tc/ansible-playbook"))
    j, code = registry.new_join("existing")
    m = {"ssh": {"user": "ray", "host": "lab.example.org", "port": 22}}

    def runner(argv, **kw):
        assert json.loads(Path(argv[argv.index(next(a for a in argv if a.startswith("@")))]
                               [1:]).read_text(encoding="utf-8"))["haskap_join_code"] == code
        return subprocess.CompletedProcess(argv, 2, stdout="fatal: Missing sudo password",
                                           stderr="")

    with pytest.raises(registry.MachineError, match="--ask-sudo-password"):
        setup.run_playbook(m, j, code, runner=runner)


def test_the_cloud_init_snippet_installs_incus_on_first_boot_and_lets_your_keys_in():
    j, code = registry.new_join("new", "Cloud box")
    keys = ["ssh-ed25519 AAAAC3Nza you@laptop"]
    text = setup.cloud_init(j, code, keys)
    assert text.startswith("#cloud-config\n")
    doc = yaml.safe_load(text)
    user = doc["users"][1]
    assert user["name"] == "haskap" and user["ssh_authorized_keys"] == keys
    assert user["lock_passwd"] is True and "sudo" not in user
    f = doc["write_files"][0]
    script = (Path(__file__).resolve().parents[2] / setup.SCRIPT).read_bytes()
    assert base64.b64decode(f["content"]) == script and f["permissions"] == "0700"
    run = doc["runcmd"][0]
    assert run[:4] == ["/bin/sh", setup.SCRIPT_THERE, j["id"], code] and run[4] == "haskap"
    # No cloud credential, no provider API: only what the machine runs itself.
    assert "api" not in text.lower().replace("apt", "")
    with pytest.raises(registry.MachineError, match="ssh-add"):
        setup.cloud_init(j, code, [])


def test_the_setup_script_is_sound_shell_and_restricts_the_project():
    s = (Path(__file__).resolve().parents[2] / setup.SCRIPT).read_text(encoding="utf-8")
    subprocess.run(["sh", "-n", str(Path(__file__).resolve().parents[2] / setup.SCRIPT)],
                   check=True)
    for must in ("core.https_address 127.0.0.1:8443", "restricted=true",
                 "restricted.devices.nic=block", "restricted.containers.privilege=unprivileged",
                 "--projects haskap --restricted", "install -d -m 0700",
                 'got" != "$ZFPR'):
        assert must in s, must


# ---------------------------------------------------------------- adding a machine


def _join_file(jid: str, code: str, fp: str = "ab" * 32) -> str:
    return json.dumps({"join": jid, "code": code, "token": _token(fp), "cpus": 8,
                       "memory_mb": 32000, "gpu": "", "os": "Debian GNU/Linux 13",
                       "incus": "6.0.4", "tunnels": "/var/lib/haskap/tunnels"})


class _Opened:
    closed = False

    def close(self):
        self.closed = True


def test_finishing_a_join_checks_the_server_by_its_token_and_spends_both_once(tmp_path):
    j, code = registry.new_join("existing", "Lab box")
    theirs = tmp_path / "kh"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "k")],
                   check=True)
    pub = (tmp_path / "k.pub").read_text(encoding="utf-8").split()
    theirs.write_text(f"lab.example.org {pub[0]} {pub[1]}\n", encoding="utf-8")
    ran: list[str] = []
    asked: list[tuple[list[str], str | None]] = []
    opened = _Opened()

    def ssh_run(m, command):
        ran.append(command)
        if command.startswith("cat "):
            return subprocess.CompletedProcess(command, 0, stdout=_join_file(j["id"], code))
        return subprocess.CompletedProcess(command, 0, stdout="")

    def call(args, input=None):
        asked.append((args, input))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    m = join.finish(j["id"], user="ray", host="lab.example.org", port=22, code=None,
                    theirs=theirs, call=call, ssh_run=ssh_run, opener=lambda r: opened)
    (args, stdin), *reads = asked
    assert args[:2] == ["remote", "add"] and args[3] == f"https://127.0.0.1:{m['port']}"
    # Then its resources and Haskap's share of them are read through the same client.
    assert reads and all(a[0] == "query" and a[1].startswith(m["remote"] + ":/1.0")
                         for a, _ in reads)
    assert args[args.index("--token") + 1] == _token() and "--project" in args
    # The server's certificate is accepted only when it is the token's.
    assert stdin == "ab" * 32 + "\n"
    assert opened.closed and any(c.startswith("rm -f -- ") for c in ran)
    assert m["facts"]["cpus"] == 8 and m["state"] == "ready" and m["label"] == "Lab box"
    assert "token" not in json.dumps(registry.load()) and "s3cret" not in json.dumps(
        registry.load())
    with pytest.raises(registry.MachineError):
        join.finish(j["id"], user="ray", host="lab.example.org", theirs=theirs, call=call,
                    ssh_run=ssh_run, opener=lambda r: opened)


def test_a_join_file_with_another_code_is_refused(tmp_path):
    j, code = registry.new_join("existing")

    def ssh_run(m, command):
        return subprocess.CompletedProcess(command, 0, stdout=_join_file(j["id"], "forged"))

    with pytest.raises(registry.MachineError, match="another join code"):
        join.finish(j["id"], user="ray", host="lab.example.org", code=code,
                    call=lambda *a, **k: None, ssh_run=ssh_run, opener=lambda r: _Opened())
    assert registry.joins() and registry.load() == []


def test_a_machine_still_setting_up_says_so():
    j, code = registry.new_join("existing")

    def ssh_run(m, command):
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="No such file")

    with pytest.raises(registry.MachineError, match="not finished setting up"):
        join.finish(j["id"], user="ray", host="lab.example.org", code=code,
                    ssh_run=ssh_run, opener=lambda r: _Opened())


def test_adding_an_existing_machine_runs_the_playbook_then_joins(tmp_path, monkeypatch):
    theirs = tmp_path / "kh"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "k")],
                   check=True)
    pub = (tmp_path / "k.pub").read_text(encoding="utf-8").split()
    theirs.write_text(f"[lab.example.org]:2222 {pub[0]} {pub[1]}\n", encoding="utf-8")
    seen = {}

    def playbook(draft, j, code, ask_sudo=False):
        seen.update(join=j["id"], code=code)

    def ssh_run(m, command):
        out = _join_file(seen["join"], seen["code"]) if command.startswith("cat ") else ""
        return subprocess.CompletedProcess(command, 0, stdout=out)

    m = join.add_existing("Lab box", "ray", "lab.example.org", 2222, theirs=theirs,
                          playbook=playbook, call=lambda a, input=None: None, ssh_run=ssh_run,
                          opener=lambda r: _Opened())
    assert m["ssh"] == {"user": "ray", "host": "lab.example.org", "port": 2222}
    assert "[lab.example.org]:2222" in tunnel.known_hosts().read_text(encoding="utf-8")
    assert registry.joins() == []


def test_removing_a_machine_forgets_its_remote_and_its_keys():
    tunnel.pin("lab.example.org", 2222, ["[lab.example.org]:2222 ssh-ed25519 AAAA"])
    registry.add(_machine())
    asked = []
    said = join.remove("m-0123456789", call=lambda a, input=None: asked.append(a))
    assert asked == [["remote", "remove", "m-0123456789"]]
    assert registry.load() == [] and "lab.example.org" not in tunnel.known_hosts().read_text(encoding="utf-8")
    assert "incus config trust remove" in said


# ---------------------------------------------------------------- the contract's compute options


def test_compute_options_are_this_pc_and_a_machine():
    from harness.entries import support

    assert support.COMPUTE == ("local", "machine")
    assert support.AVAILABLE_COMPUTE == frozenset({"local", "machine"})


def test_a_steps_machine_modifier_places_only_that_step():
    from harness.host import graph

    run = SimpleNamespace(machine="", modifiers=[
        {"kind": "machine", "step": "train", "settings": {"machine": "m-0123456789"}}])
    assert graph.machine_of(run, SimpleNamespace(id="train", machine=None)) == "m-0123456789"
    assert graph.machine_of(run, SimpleNamespace(id="report", machine=None)) == ""
    run.modifiers = [{"kind": "machine", "step": "train", "settings": {"machine": "local"}}]
    run.machine = "m-0123456789"
    assert graph.machine_of(run, SimpleNamespace(id="train", machine=None)) == ""


def test_this_pcs_image_is_built_once_on_first_use_without_network_after(tmp_path):
    t = placement.Target(remote="this-pc", project=None)
    asked: list[list[str]] = []
    have = {"image": False, "pin": ""}

    def call(args, input=None, timeout=None):
        asked.append(list(args))
        if args[:2] == ["image", "info"] and not have["image"]:
            raise incus.IncusError("not found")
        if args[:2] == ["image", "get-property"]:
            if not have["pin"]:
                raise incus.IncusError("Property not found")
            return subprocess.CompletedProcess(args, 0, have["pin"] + "\n", "")
        if args[0] == "publish":
            have["image"] = True
            have["pin"] = args[-1].split("=", 1)[1]
        out = "pool1,dir,,CREATED\n" if args[:2] == ["storage", "list"] else ""
        return subprocess.CompletedProcess(args, 0, out, "")

    placement.ensure_local_image(t, call)
    kinds = [a[0] for a in asked]
    assert kinds == ["storage", "image", "launch", "exec", "stop", "publish", "delete"]
    assert asked[2][1] == "images:debian/13" and "--user" not in asked[3]
    assert asked[5][asked[5].index("--alias") + 1] == "haskap-base"
    # The image keeps the pin of what it holds (PREPARE's content).
    assert asked[5][-1] == f"user.haskap.prepare={placement.PREPARE_PIN}"
    assert "sudo" not in json.dumps(asked)
    asked.clear()
    placement.ensure_local_image(t, call)
    assert [a[:2] for a in asked] == [["image", "info"], ["image", "get-property"]]  # built once
    # Its steps' instances there have no profile (so no network device), only a root disk.
    create = placement.Instance(t, "hx-1").create_calls(memory_mb=512)[0]
    assert create[create.index("--storage") + 1] == "pool1" and "--no-profiles" in create
    # A machine's image is its setup script's: nothing is built there, its pin only read.
    asked.clear()
    placement.ensure_local_image(placement.Target(remote="m-1", project="haskap",
                                                  machine=_machine()), call)
    assert asked == [["image", "get-property", "m-1:haskap-base", "user.haskap.prepare",
                      "--project", "haskap"]]


# An image made before PREPARE changed (an already built haskap-base without git): on this PC
# it is made again at its next use, said in the log, and the older image deleted once the new
# one has its alias; on a machine it is refused with why until the machine is set up again,
# whose script stores the same pin as this PC's.
def test_an_image_made_before_prepare_changed_is_made_again(tmp_path, caplog):
    import logging
    import re

    t = placement.Target(remote="this-pc", project=None, pool="pool1")
    asked: list[list[str]] = []
    pins = {"this-pc:haskap-base": "", "m-1:haskap-base": "0123456789abcdef"}

    def call(args, input=None, timeout=None):
        asked.append(list(args))
        if args[:2] == ["image", "info"]:
            return subprocess.CompletedProcess(args, 0, "Fingerprint: f00d\nSize: 1MiB\n", "")
        if args[:2] == ["image", "get-property"]:
            if not pins.get(args[2]):
                raise incus.IncusError("Property not found")
            return subprocess.CompletedProcess(args, 0, pins[args[2]] + "\n", "")
        if args[0] == "publish":
            pins["this-pc:haskap-base"] = args[-1].split("=", 1)[1]
        return subprocess.CompletedProcess(args, 0, "", "")

    with caplog.at_level(logging.WARNING, logger="harness.machines.placement"):
        placement.ensure_local_image(t, call)
    kinds = [a[0] if a[0] != "image" else " ".join(a[:2]) for a in asked]
    assert kinds == ["image info", "image get-property", "launch", "exec", "stop", "publish",
                     "delete", "image delete"], kinds
    assert "--reuse" in asked[5] and asked[-1][2] == "this-pc:f00d"
    assert "made again" in caplog.text and "git" in caplog.text
    assert pins["this-pc:haskap-base"] == placement.PREPARE_PIN
    asked.clear()
    placement.ensure_local_image(t, call)
    assert [a[0] for a in asked] == ["image", "image"]       # now current: nothing built
    # A machine's: refused with why, nothing made there.
    m = placement.Target(remote="m-1", project="haskap", machine=_machine())
    with pytest.raises(remote.RemoteRefused, match="Lab box.*set the machine up again"):
        placement.ensure_local_image(m, call)
    pins["m-1:haskap-base"] = ""
    with pytest.raises(remote.RemoteRefused, match="older Haskap setup"):
        placement.ensure_local_image(m, call)
    pins["m-1:haskap-base"] = placement.PREPARE_PIN
    placement.ensure_local_image(m, call)
    # The machine's script pins the same, and installs what PREPARE installs.
    script = (Path(__file__).resolve().parents[2] / "adapters/_shared/machines/"
              "prepare_incus.sh").read_text(encoding="utf-8")
    assert re.search(r'^PREPARE_PIN="([0-9a-f]{16})"$', script, re.MULTILINE).group(1) \
        == placement.PREPARE_PIN
    pkgs = re.search(r"--no-install-recommends (.*?) &&", placement.PREPARE).group(1).split()
    there = re.search(r"--no-install-recommends ([^&]*?)\s*&&", script.replace("\\\n", " "))
    assert there and there.group(1).split() == pkgs
    assert 'user.haskap.prepare="$PREPARE_PIN"' in script


# The distributions' Incus 6.0 LTS (Debian 13, Ubuntu 24.04: the package the script installs
# there) has no `incus image copy --reuse`: the image is copied into the haskap project and its
# alias moved to it, and what an attempt that stopped part way left (its build instance and
# build image) is removed first, so the script can be run again (found on a real Debian 13).
def test_the_machine_script_works_with_incus_6_0_and_runs_again_after_a_failure():
    script = (Path(__file__).resolve().parents[2] / "adapters/_shared/machines/"
              "prepare_incus.sh").read_text(encoding="utf-8")
    copy = next(ln for ln in script.splitlines() if "incus image copy" in ln)
    assert "--reuse" not in copy and "--alias" not in copy and "--target-project haskap" in copy
    assert "incus image alias create haskap-base \"$new\" --project haskap" in script
    build = script.index('b="hx-base-')
    assert script.index("incus image delete haskap-base-build 2>/dev/null || true") < build
    assert script.index("grep '^hx-base-'") < build


# A playbook that fails says why in the failed task's own words (its script's last line of
# error output), not Ansible's recap line, which names no reason.
@pytest.mark.parametrize("result, said", [
    ({"changed": True, "msg": "non-zero return code", "rc": 1,
      "stderr_lines": ["+ incus image copy x", "Error: unknown flag: --reuse"],
      "stdout_lines": ["Setting up git"]}, "Error: unknown flag: --reuse"),
    ({"changed": False, "msg": "Could not find the requested service incus"},
     "Could not find the requested service incus"),
    ({"msg": "non-zero return code", "stdout_lines": ["no user ray on this machine"]},
     "no user ray on this machine"),
])
def test_a_failed_setup_says_the_failed_tasks_own_reason(monkeypatch, result, said):
    from harness.machines import install

    monkeypatch.setattr(install, "ansible_playbook", lambda: Path("/tc/ansible-playbook"))
    j, code = registry.new_join("existing")
    m = {"ssh": {"user": "ray", "host": "lab.example.org", "port": 22}}
    out = ("TASK [Set Incus up]\n"
           f"fatal: [lab.example.org]: FAILED! => {json.dumps(result)}\n\nPLAY RECAP\n"
           "lab.example.org : ok=1 changed=0 unreachable=0 failed=1 skipped=0\n")

    def runner(argv, **kw):
        return subprocess.CompletedProcess(argv, 2, stdout=out, stderr="")

    with pytest.raises(registry.MachineError) as e:
        setup.run_playbook(m, j, code, runner=runner)
    assert str(e.value) == f"Setting the machine up failed: {said}"


# What an instance brings back is held to the same: a folder on the way to a place the jail
# binds read-only that came back as a link is refused before anything is removed (removing
# a/b through the link a -> a2 would follow it).
def test_pulled_outputs_with_a_link_on_the_way_to_a_covered_place_are_refused(tmp_path):
    src = tmp_path / "src"
    (src / "a2" / "b").mkdir(parents=True)
    (src / "a2" / "b" / "keep.txt").write_bytes(b"x")
    os.symlink("a2", src / "a")
    tar_path = tmp_path / "back.tar"
    with tarfile.open(tar_path, "w") as tar:
        tar.add(src, arcname="0")
    prints = {"sha256": hashlib.sha256(tar_path.read_bytes()).hexdigest(),
              "files": {"0/a2/b/keep.txt": hashlib.sha256(b"x").hexdigest()}}

    class _T:
        def run(self, *_a, **_k):
            return subprocess.CompletedProcess([], 0, (json.dumps(prints) + "\n").encode(), b"")

    m = placement.IncusMachine(_T(), root="/nowhere",
                               pull=lambda _there, dest: shutil.copy(tar_path, dest))
    into = tmp_path / "into"
    into.mkdir()
    with pytest.raises(remote.RemoteRefused, match="came back as a link"):
        m.fetch(["/nowhere/a"], into, {0: ["a/b"]})
    assert list(into.iterdir()) == []


def test_ansible_install_keeps_uv_cache_out_of_the_persons_cache(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pytest

    from harness.machines import install
    from harness.runtime.toolchain_install import InstallError

    seen = {}

    def runner(argv, **kw):
        seen.update(kw["env"])
        return SimpleNamespace(returncode=1, stderr="error: failed")

    monkeypatch.setattr(install, "ansible_playbook", lambda: None)
    monkeypatch.setattr(install.toolchains, "pinned_uv", lambda: Path("/uv"))
    monkeypatch.setattr(install, "_lock", lambda: (tmp_path / "lock.txt", "d"))
    monkeypatch.setattr(install, "ansible_decl", lambda: {"version": "1", "python": "3.13.16"})
    monkeypatch.setattr(install, "ansible_home", lambda: tmp_path / "ansible")
    with pytest.raises(InstallError):
        install.install_ansible(runner=runner)
    assert seen["UV_CACHE_DIR"].startswith(str(tmp_path))
    assert seen["UV_CACHE_DIR"].endswith("uv-cache")
