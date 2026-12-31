# harness/machines/setup.py
# Purpose: Sets a machine up for Haskap, both ways running the same script
#   (adapters/_shared/machines/prepare_incus.sh) as root there:
#   * an existing machine the person can SSH into: the pinned ansible-playbook (installed by
#     harness.machines.install, run as a separate program) runs
#     adapters/_shared/machines/setup_incus.yml on it, logged in by the person's own SSH agent
#     with Haskap's pinned host keys, and becoming root by that machine's own sudo;
#   * a machine the person is about to create on any cloud: a cloud-init user-data snippet they
#     paste into the cloud's own form, which runs the script on first boot and lets their SSH
#     keys (the public keys their SSH agent holds) log in as "haskap". Haskap never holds cloud
#     credentials and never calls a cloud's API.
#   Either way the script ends by writing the one-time join file harness.machines.join reads.
#   A machine without Incus (harness.machines.ssh_machine) is set up by the same Ansible run
#   (run_with) with its own playbook and script.
# Used by: harness.machines.{join,ssh_machine}, harness.ui.server, harness.cli, tests/machines.

from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
import tempfile
from pathlib import Path

from harness.machines import tunnel
from harness.machines.registry import MachineError
from harness.paths import harness_root
from harness.runtime import file_lock, toolchains

SHARED = Path("adapters") / "_shared" / "machines"
SCRIPT = SHARED / "prepare_incus.sh"
PLAYBOOK = SHARED / "setup_incus.yml"
# Where the script is put on a new machine by cloud-init.
SCRIPT_THERE = "/usr/local/lib/haskap/prepare_incus.sh"
# The user a new machine's snippet makes for the person's SSH keys.
NEW_USER = "haskap"
# How long the playbook may take (installing packages and preparing the image included).
PLAYBOOK_TIMEOUT = 1800


# Returns: The script's arguments after the join id and code: the SSH user there, then Zabbly's
#   pinned repository, key and fingerprint, the image steps start from, and NVIDIA's container
#   toolkit's pinned repository, key, fingerprint and version (config/toolchains.yaml incus:),
#   which the script uses only on a machine with an NVIDIA GPU and driver.
def script_args(owner: str) -> list[str]:
    decl = toolchains.declared().get("incus") or {}
    z = decl.get("zabbly") or {}
    nv = decl.get("nvidia_toolkit") or {}
    return [owner, str(z.get("repository") or ""), str(z.get("key") or ""),
            str(z.get("key_fingerprint") or ""), str(decl.get("image") or "images:debian/13"),
            str(nv.get("repository") or ""), str(nv.get("key") or ""),
            str(nv.get("key_fingerprint") or ""), str(nv.get("version") or "")]


# Returns: The playbook's variables for join ``join`` (its record), with its ``code``, for SSH
#   user ``owner``.
def playbook_vars(join: dict, code: str, owner: str) -> dict:
    owner_, repo, key, fpr, image, nv_repo, nv_key, nv_fpr, nv_version = script_args(owner)
    return {"haskap_script": str(harness_root() / SCRIPT), "haskap_join_id": join["id"],
            "haskap_join_code": code, "haskap_owner": owner_,
            "haskap_zabbly_repository": repo, "haskap_zabbly_key": key,
            "haskap_zabbly_fingerprint": fpr, "haskap_image": image,
            "haskap_nvidia_repository": nv_repo, "haskap_nvidia_key": nv_key,
            "haskap_nvidia_fingerprint": nv_fpr, "haskap_nvidia_version": nv_version}


# Returns: The SSH options Ansible's ssh runs with: Haskap's own (tunnel.options: its pinned host
#   keys, no other known-hosts file, the person's agent, no forwarding of the agent).
def ssh_args() -> str:
    keep = [o for o in tunnel.options() if o not in ("-F", "/dev/null")]
    return " ".join(shlex.quote(o) for o in keep)


# Returns: (argv, environment) running the pinned ansible-playbook ``playbook`` (default
#   PLAYBOOK) on machine ``m`` (its "ssh" address) with ``vars_file``; ``ask_sudo`` asks for the
#   sudo password in the terminal.
# Errors: MachineError when the pinned Ansible is not installed.
def ansible_argv(m: dict, vars_file: Path, *, ask_sudo: bool = False,
                 playbook: Path = PLAYBOOK) -> tuple[list[str], dict[str, str]]:
    from harness.machines import install

    exe = install.ansible_playbook()
    if exe is None:
        raise MachineError("Haskap's Ansible is not installed on this PC (./setup.sh install "
                           "ansible).")
    ssh = m["ssh"]
    # Its own settings only, in the run's own folder beside the variables: an empty
    # ansible.cfg (none from the current folder or home) and no collections or roles.
    work = Path(vars_file).parent
    (work / "ansible.cfg").write_text("[defaults]\n", encoding="utf-8")
    (work / "none").mkdir(exist_ok=True)
    argv = [str(exe), "-i", f"{ssh['host']},", "-u", str(ssh["user"]),
            "-e", f"ansible_port={int(ssh['port'])}", "-e", f"@{vars_file}",
            *(["--ask-become-pass"] if ask_sudo else []),
            str(harness_root() / playbook)]
    env = {**tunnel.subprocess_env(),
           # Host keys checked, nothing kept between runs.
           "ANSIBLE_CONFIG": str(work / "ansible.cfg"), "ANSIBLE_HOST_KEY_CHECKING": "True",
           "ANSIBLE_NOCOLOR": "1", "ANSIBLE_RETRY_FILES_ENABLED": "False",
           # Haskap's own SSH options in place of Ansible's (which share connections).
           "ANSIBLE_SSH_ARGS": ssh_args(),
           "ANSIBLE_SSH_RETRIES": "0", "ANSIBLE_PIPELINING": "False",
           "ANSIBLE_LOCAL_TEMP": str(work / "tmp"),
           "ANSIBLE_COLLECTIONS_PATH": str(work / "none"),
           "ANSIBLE_ROLES_PATH": str(work / "none"), "ANSIBLE_HOME": str(work / "home")}
    return argv, env


# Sets up existing machine ``m`` for join ``join`` (its record and ``code``) with the playbook.
# Returns: Ansible's last lines (what it did), for the person.
# Errors: MachineError with the reason in plain words: the machine's sudo wants a password (run
#   it in a terminal), it could not be reached, or the script failed there.
def run_playbook(m: dict, join: dict, code: str, *, ask_sudo: bool = False,
                 runner=subprocess.run) -> str:
    return run_with(m, playbook_vars(join, code, str(m["ssh"]["user"])), PLAYBOOK,
                    ask_sudo=ask_sudo, runner=runner)


# Runs ``playbook`` on machine ``m`` with ``variables`` (in a 0600 file of the run's own folder,
# removed after); ``again`` is what the terminal command for a sudo password adds to say which
# kind of machine it is (`harness machines add ... --without-incus`).
# Returns: Ansible's last lines (what it did), for the person.
# Errors: MachineError as run_playbook's.
def run_with(m: dict, variables: dict, playbook: Path, *, ask_sudo: bool = False,
             runner=subprocess.run, again: str = "") -> str:
    with tempfile.TemporaryDirectory(prefix="haskap-setup-") as d:
        vars_file = Path(d) / "vars.json"
        fd = os.open(vars_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | file_lock.BINARY, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(variables, fh)
        argv, env = ansible_argv(m, vars_file, ask_sudo=ask_sudo, playbook=playbook)
        p = runner(argv, env=env, timeout=PLAYBOOK_TIMEOUT, check=False,
                   **({} if ask_sudo else {"capture_output": True, "text": True,
                                           "stdin": subprocess.DEVNULL}))
    out = (getattr(p, "stdout", "") or "") + (getattr(p, "stderr", "") or "")
    if p.returncode == 0:
        return "\n".join(out.strip().splitlines()[-6:])
    if "password is required" in out or "Missing sudo password" in out:
        raise MachineError(
            "That machine's sudo asks for a password, which Haskap does not take. Run this in a "
            f"terminal on this PC: harness machines add {m['ssh']['user']}@{m['ssh']['host']} "
            f"--port {m['ssh']['port']}{again} --ask-sudo-password")
    if "UNREACHABLE" in out:
        raise MachineError("Ansible could not reach the machine: "
                           + tunnel.reason(out))
    raise MachineError(f"Setting the machine up failed: {failure(out)[:300]}")


# Returns: The non-empty lines of a task result's ``key`` (stderr_lines, stdout_lines).
def _lines(result: dict, key: str) -> list[str]:
    return [str(x).strip() for x in (result.get(key) or []) if str(x).strip()]


# Returns: Why Ansible's run in ``out`` failed, in its own words: the failed task's last line
#   of error output (a script's stderr, as "Error: unknown flag: --reuse"), else its message,
#   else the last line Ansible printed (its recap, which names no reason).
def failure(out: str) -> str:
    for ln in out.splitlines():
        _, sep, result = ln.partition("FAILED! => ")
        if not sep:
            continue
        try:
            r = json.loads(result)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        msg = str(r.get("msg") or "").strip()
        said = (_lines(r, "stderr_lines")
                or ([msg] if msg and msg != "non-zero return code" else [])
                or _lines(r, "stdout_lines") or [msg])
        if said[-1]:
            return said[-1]
    last = [ln for ln in out.strip().splitlines() if ln.strip()][-1:]
    return last[0] if last else "no reason given"


# Returns: The public keys the person's SSH agent holds (none when it has none or is not
#   running): what lets them log in to a new machine as NEW_USER.
def agent_keys() -> list[str]:
    try:
        p = subprocess.run(["ssh-add", "-L"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                           env=tunnel.subprocess_env(), check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if p.returncode != 0:
        return []
    return [ln.strip() for ln in p.stdout.splitlines()
            if ln.strip().startswith(("ssh-", "ecdsa-", "sk-"))]


# Returns: The cloud-init user-data for a new machine that joins with ``join`` (its record) and
#   ``code``: the person's ``keys`` may log in as NEW_USER (no password, no sudo), the script is
#   written there and run on first boot, and nothing else is changed.
# Errors: MachineError when no key is given (the person would have no way in).
def cloud_init(join: dict, code: str, keys: list[str]) -> str:
    import yaml

    if not keys:
        raise MachineError("Your SSH agent holds no key, so the new machine would let no one in. "
                           "Add your key to it (ssh-add), then make the snippet again.")
    script = (harness_root() / SCRIPT).read_bytes()
    doc = {
        "users": ["default", {"name": NEW_USER, "shell": "/bin/bash", "lock_passwd": True,
                              "ssh_authorized_keys": list(keys)}],
        "write_files": [{"path": SCRIPT_THERE, "permissions": "0700", "owner": "root:root",
                         "encoding": "b64",
                         "content": base64.b64encode(script).decode("ascii")}],
        "runcmd": [["/bin/sh", SCRIPT_THERE, join["id"], code, *script_args(NEW_USER)]],
    }
    head = ("#cloud-config\n"
            f"# Made by Haskap for a new machine{' (' + join['label'] + ')' if join.get('label') else ''}.\n"
            "# Paste it into your cloud's user-data field when you create the machine. On its\n"
            "# first boot it installs Incus and prepares it for Haskap; then your SSH keys log\n"
            f"# in as {NEW_USER}. Its join code works once, within 7 days.\n")
    return head + yaml.safe_dump(doc, sort_keys=False, width=1000)
