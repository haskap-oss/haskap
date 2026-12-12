# tests/machines/test_gpu_machines.py
# Purpose: A rented NVIDIA machine's GPU reaching a step's container, offline: the container
#   toolkit's pin (apt repository, signing-key fingerprint, version) and its way into the setup
#   script's arguments; the setup script's NVIDIA block run with fake programs (a host without an
#   NVIDIA GPU is left as it was; with one the key is checked by its fingerprint before apt
#   trusts it and the packages are installed at the pinned version); the join file and the
#   facts command saying whether the toolkit is there; and nvidia.runtime=true plus the NVIDIA
#   card put on the instances that ask for a GPU, only on such a machine.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from harness.machines import join, placement, setup

ROOT = Path(__file__).resolve().parents[2]
FPR = "C95B321B61E88C1809C4F759DDCAE044F796ECB0"
# The machine's own setup block, run by a POSIX shell with this computer's paths in it: a Linux
# machine's. On Windows a shell there (Git's) reads the paths' backslashes as escapes and the
# block writes beside the checkout, so it is not run.
_LINUX_SHELL = pytest.mark.skipif(sys.platform == "win32", reason="runs a Linux machine's setup "
                                  "block in a POSIX shell with this computer's paths")


def _nv() -> dict:
    return yaml.safe_load((ROOT / "config" / "toolchains.yaml").read_text(encoding="utf-8"))["incus"][
        "nvidia_toolkit"]


def _machine(**facts) -> dict:
    return {"id": "m-1", "remote": "m-1", "project": "haskap",
            "facts": {"gpu": {"present": True, "name": "NVIDIA A10"}, **facts}}


# ---------------------------------------------------------------- the pin


def test_the_container_toolkit_is_pinned_and_given_to_the_setup_script():
    nv = _nv()
    assert nv["key_fingerprint"] == FPR and nv["version"] and nv["licence"] == "Apache-2.0"
    assert nv["repository"].startswith("https://") and nv["key"].startswith("https://")
    args = setup.script_args("ray")
    assert args[5:] == [nv["repository"], nv["key"], nv["key_fingerprint"], nv["version"]]
    v = setup.playbook_vars({"id": "j-ab"}, "code", "ray")
    assert v["haskap_nvidia_fingerprint"] == FPR and v["haskap_nvidia_version"] == nv["version"]
    book = (ROOT / setup.PLAYBOOK).read_text(encoding="utf-8")
    for name in ("repository", "key", "fingerprint", "version"):
        assert f"haskap_nvidia_{name} | quote" in book


# ---------------------------------------------------------------- the script's NVIDIA block


# Returns: The script's one_key_fpr function (what both key checks read a key file with).
def _key_check() -> str:
    s = (ROOT / setup.SCRIPT).read_text(encoding="utf-8")
    start = s.index("one_key_fpr() {\n")
    return s[start:s.index("\n}\n", start) + 3]


def _block() -> str:
    s = (ROOT / setup.SCRIPT).read_text(encoding="utf-8")
    start = s.index("nvidia_runtime=false\n")
    end = s.index('\nif [ -z "$(incus storage list')
    return _key_check() + s[start:end]


def _run_block(tmp_path: Path, *, gpu: bool, key_fpr: str = FPR, args: bool = True,
               listing: str = ""):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "log"
    fake = {
        # Present only on a host with an NVIDIA GPU and driver.
        "nvidia-smi": "exit 0" if gpu else "exit 9",
        "curl": 'while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done; '
                f'echo "curl $out" >> {log}; echo key > "$out"',
        "gpg": f"printf %s {shlex.quote(listing)}" if listing else
               f'echo "pub:-:255:22:AB12:1700000000:::-:::scESC::::::23::0:"; '
               f'echo "fpr:::::::::{key_fpr}:"',
        "apt-get": f'echo "apt-get $*" >> {log}',
        "dpkg": "echo amd64",
        "nvidia-ctk": "exit 0",
    }
    for name, body in fake.items():
        p = bin_ / name
        p.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    etc = tmp_path / "etc"
    (etc / "sources.list.d").mkdir(parents=True)
    code = _block().replace("/etc/apt/", f"{etc}/").replace("/proc/driver/nvidia/version",
                                                            str(tmp_path / "no-proc"))
    nv = _nv()
    q = shlex.quote
    pre = (f"NVREPO={q(nv['repository'])}; NVKEY={q(nv['key'])}; NVFPR={q(nv['key_fingerprint'])}; "
           f"NVVER={q(nv['version'])}\n" if args else 'NVREPO=""; NVKEY=""; NVFPR=""; NVVER=""\n')
    # (/bin and /usr/bin stay on PATH for the shell's own tools; the fakes come first.)
    p = subprocess.run(["sh", "-c", pre + code + '\necho "nvidia_runtime=$nvidia_runtime"'],
                       capture_output=True, text=True, check=False,
                       env={"PATH": f"{bin_}:/usr/bin:/bin"})
    return p, (log.read_text(encoding="utf-8") if log.exists() else ""), etc


@_LINUX_SHELL
def test_a_host_without_an_nvidia_gpu_is_left_as_it_was(tmp_path):
    p, log, etc = _run_block(tmp_path, gpu=False)
    assert p.returncode == 0 and "nvidia_runtime=false" in p.stdout
    assert log == "" and not list(etc.rglob("*.sources")) and not list(etc.rglob("*.asc*"))


@_LINUX_SHELL
def test_an_nvidia_host_gets_the_toolkit_at_the_pinned_version_after_its_key_is_checked(tmp_path):
    p, log, etc = _run_block(tmp_path, gpu=True)
    assert p.returncode == 0, p.stderr
    assert "nvidia_runtime=true" in p.stdout
    nv = _nv()
    src = (etc / "sources.list.d" / "nvidia-container-toolkit.sources").read_text(encoding="utf-8")
    # Its flat repository's folder for this machine's architecture, named by apt's $(ARCH).
    assert f"URIs: {nv['repository'].replace('$(ARCH)', 'amd64')}\n" in src and "Suites: /" in src
    assert "Architectures: amd64" in src
    assert f"Signed-By: {etc}/keyrings/nvidia-container-toolkit.asc" in src
    assert (etc / "keyrings" / "nvidia-container-toolkit.asc").exists()
    install = [ln for ln in log.splitlines() if "install" in ln][-1]
    v = nv["version"]
    for pkg in ("nvidia-container-toolkit", "nvidia-container-toolkit-base",
                "libnvidia-container-tools", "libnvidia-container1"):
        assert f"{pkg}={v}" in install


@_LINUX_SHELL
def test_a_key_that_is_not_the_pinned_one_installs_nothing(tmp_path):
    p, log, etc = _run_block(tmp_path, gpu=True, key_fpr="0" * 40)
    assert p.returncode == 6 and "not the pinned one" in p.stderr
    assert not any("install" in ln for ln in log.splitlines())
    assert not list(etc.rglob("*.sources")) and not list(etc.rglob("*.asc*"))


# apt trusts every key in a Signed-By file: a second key beside the pinned one (the pinned one
# first, as a check of the first key alone passed it) installs nothing either.
@_LINUX_SHELL
def test_a_key_file_with_another_key_beside_the_pinned_one_installs_nothing(tmp_path):
    listing = (f"pub:-:255:22:AB12:1700000000:::-:::scESC::::::23::0:\nfpr:::::::::{FPR}:\n"
               "uid:-::::1700000000::H::NVIDIA::::::::::0:\n"
               "pub:-:255:22:CD34:1700000000:::-:::scESC::::::23::0:\n"
               f"fpr:::::::::{'E' * 40}:\n")
    p, log, etc = _run_block(tmp_path, gpu=True, listing=listing)
    assert p.returncode == 6 and "not the pinned one alone" in p.stderr
    assert not any("install" in ln for ln in log.splitlines())
    assert not list(etc.rglob("*.sources")) and not list(etc.rglob("*.asc*"))


# Read with the real gpg: one key (its subkey's fingerprint not counted) gives its fingerprint;
# two keys in one file, or none, give nothing. Zabbly's key is read the same way.
@_LINUX_SHELL
def test_the_key_check_reads_one_key_alone(tmp_path):
    import os
    import shutil

    if not shutil.which("gpg"):
        pytest.skip("no gpg")
    home = tmp_path / "gnupg"
    home.mkdir(mode=0o700)
    env = {**os.environ, "GNUPGHOME": str(home)}

    def gpg(*a):
        return subprocess.run(["gpg", "--batch", "--quiet", *a], env=env, check=True,
                              capture_output=True).stdout

    fprs = []
    for who in ("one@example.org", "two@example.org"):
        gpg("--passphrase", "", "--quick-gen-key", who, "ed25519", "sign", "never")
        out = gpg("--with-colons", "--list-keys", who).decode()
        fprs.append(next(ln.split(":")[9] for ln in out.splitlines() if ln.startswith("fpr:")))
    gpg("--passphrase", "", "--quick-add-key", fprs[0], "cv25519", "encr", "never")
    (tmp_path / "one.asc").write_bytes(gpg("--armor", "--export", fprs[0]))
    (tmp_path / "two.asc").write_bytes(gpg("--armor", "--export", *fprs))
    (tmp_path / "none.asc").write_text("", encoding="utf-8")

    def check(name):
        return subprocess.run(["sh", "-c", _key_check() + f'one_key_fpr "{tmp_path / name}"'],
                              capture_output=True, text=True, env=env, check=False).stdout.strip()

    assert check("one.asc") == fprs[0]
    assert check("two.asc") == "" and check("none.asc") == ""
    s = (ROOT / setup.SCRIPT).read_text(encoding="utf-8")
    assert 'got="$(one_key_fpr /etc/apt/keyrings/zabbly.asc.new)"' in s
    assert 'got="$(one_key_fpr /etc/apt/keyrings/nvidia-container-toolkit.asc.new)"' in s
    assert "exit}" not in s.replace(" ", "")


@_LINUX_SHELL
def test_an_nvidia_host_with_no_pinned_toolkit_is_left_alone_and_says_so(tmp_path):
    p, log, _etc = _run_block(tmp_path, gpu=True, args=False)
    assert p.returncode == 0 and "nvidia_runtime=false" in p.stdout
    assert "no pinned container toolkit" in p.stderr and log == ""


def test_the_script_says_in_the_join_file_whether_the_toolkit_is_there():
    s = (ROOT / setup.SCRIPT).read_text(encoding="utf-8")
    subprocess.run(["sh", "-n", str(ROOT / setup.SCRIPT)], check=True)
    assert '"nvidia_runtime": %s' in s and '"$gpu" "$nvidia_runtime"' in s


# ---------------------------------------------------------------- facts


def test_the_toolkits_presence_is_a_fact_from_the_join_file_and_from_a_check():
    assert join._facts({"cpus": 2, "memory_mb": 1, "nvidia_runtime": True})["nvidia_runtime"] \
        is True
    assert join._facts({"cpus": 2, "memory_mb": 1, "nvidia_runtime": False}
                       )["nvidia_runtime"] is False
    assert "nvidia_runtime" not in join._facts({"cpus": 2, "memory_mb": 1})
    assert "command -v nvidia-ctk" in join.FACTS and "nvidia_runtime" in join.FACTS


@_LINUX_SHELL
def test_the_facts_command_reports_the_toolkit_only_when_nvidia_ctk_is_there(tmp_path):
    ctk = tmp_path / "nvidia-ctk"
    ctk.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    ctk.chmod(0o755)
    for path, want in ((f"{tmp_path}:/usr/bin:/bin", True), ("/usr/bin:/bin", False)):
        out = subprocess.run(["sh", "-c", join.FACTS], capture_output=True, text=True,
                             check=False, env={"PATH": path})
        assert out.returncode == 0, out.stderr
        assert json.loads(out.stdout.strip().splitlines()[-1])["nvidia_runtime"] is want


# ---------------------------------------------------------------- the instance


def _target(m: dict) -> placement.Target:
    return placement.Target(remote="m-1", project="haskap", machine=m,
                            gpu=bool(m["facts"]["gpu"]["present"]),
                            nvidia=bool(m["facts"]["gpu"]["present"]
                                        and m["facts"].get("nvidia_runtime") is True))


def test_a_gpu_step_on_a_machine_with_the_toolkit_gets_the_runtime_and_the_nvidia_card():
    inst = placement.Instance(_target(_machine(nvidia_runtime=True)), "hx-abc")
    calls = inst.create_calls(memory_mb=1024, gpu=True)
    assert "nvidia.runtime=true" in calls[0]
    assert calls[1] == ["config", "device", "add", "m-1:hx-abc", "gpu0", "gpu", "--project",
                        "haskap", "vendorid=10de"]


def test_other_instances_are_made_as_before():
    with_toolkit = placement.Instance(_target(_machine(nvidia_runtime=True)), "hx-abc")
    no_gpu_asked = with_toolkit.create_calls(memory_mb=1024, gpu=False)
    assert "nvidia.runtime=true" not in " ".join(no_gpu_asked[0]) and len(no_gpu_asked) == 2
    # An NVIDIA machine set up before the toolkit was installed, or one with another GPU.
    for m in (_machine(), _machine(nvidia_runtime=False),
              {"facts": {"gpu": {"present": True, "name": "DRI"}}}):
        calls = placement.Instance(_target(m), "hx-abc").create_calls(memory_mb=1024, gpu=True)
        assert "nvidia.runtime=true" not in calls[0]
        assert calls[1][-1] == "haskap" and calls[1][5] == "gpu"
    # A virtual machine takes no container runtime.
    vm = with_toolkit.create_calls(memory_mb=1024, gpu=True, vm=True)
    assert "nvidia.runtime=true" not in vm[0]


def test_a_target_reads_the_toolkit_from_the_machines_facts(monkeypatch):
    from harness.machines import registry

    monkeypatch.setattr(registry, "get", lambda name: _machine(nvidia_runtime=True))
    assert placement.target("m-1").nvidia is True
    monkeypatch.setattr(registry, "get", lambda name: _machine())
    assert placement.target("m-1").nvidia is False
    monkeypatch.setattr(registry, "get", lambda name: {
        "remote": "m-1", "facts": {"gpu": {"present": False}, "nvidia_runtime": True}})
    assert placement.target("m-1").nvidia is False


@pytest.mark.parametrize("name", ["this-pc"])
def test_this_pc_never_gets_the_runtime(name, monkeypatch):
    from harness.machines import incus

    monkeypatch.setattr(incus, "local_socket", lambda: "/run/x")
    monkeypatch.setattr(placement, "_local_gpu", lambda: True)
    assert placement.target(name).nvidia is False
