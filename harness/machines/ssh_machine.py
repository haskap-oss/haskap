# harness/machines/ssh_machine.py
# Purpose: A machine reached by SSH alone, without Incus (its record's kind "ssh"): each step
#   runs there in the same bubblewrap sandbox as on this PC, built by the same code
#   (harness.entries.remote), as an unprivileged user of its own (STEPS_USER), its memory and
#   process limit a systemd user scope there. Adding one:
#   * its host keys are pinned from the person's own known-hosts file (as for any machine:
#     harness.machines.tunnel; never trusted on first use, never unchecked);
#   * a first look over SSH as the person's user refuses a container (its PID 1 not systemd:
#     what RunPod pods, Vast.ai and Modal give) before anything is installed;
#   * the pinned Ansible runs adapters/_shared/machines/setup_ssh.yml there (prepare_ssh.sh as
#     root by the machine's own sudo): bubblewrap and what a step's sandbox needs, STEPS_USER
#     (no password, no sudo, no group but its own) whom the person's SSH agent keys log in as
#     (kept by root in KEYS_DIR, named by an sshd drop-in, never in the user's own home),
#     and its systemd manager kept running (loginctl enable-linger);
#   * then the probe, logged in as STEPS_USER: the machine's facts, and harness.entries.remote's
#     probe (bubblewrap starts a sandbox there, a memory scope can be set): a machine where
#     bubblewrap cannot start one (user namespaces refused, as in most containers) or no scope
#     can be set is refused with why, and nothing is kept but what the setup made there.
#   A new machine can also be made from a cloud-init snippet (cloud_init: the same script, run
#   on first boot) and then added by its address (add(..., prepared=True)). A measurement runs
#   there too, in the same sandbox (harness.compute.ssh_remote). A paused step is held where it
#   is, not snapshotted (SNAPSHOT_NOTE says why).
#   Container-style rentals (RunPod pods, Vast.ai, Modal and the like) are not supported: they
#   give a Docker container, with no systemd and usually no user namespaces, and Haskap never
#   loosens the sandbox to run a step without one.
#   Each command there and each session's tunnels home are the system's ssh with Haskap's options
#   (harness.machines.tunnel: the pinned keys, the person's agent, no forwarding of it); the
#   sockets a step's sandbox needs are SSH reverse forwards of Unix sockets to this PC.
# Used by: harness.machines.{join,placement}, harness.machines.cli, harness.ui.machines_routes,
#   tests/machines.

from __future__ import annotations

import base64
import json
import shlex
import subprocess
import time
import uuid

from harness.entries import remote
from harness.machines import registry, setup, tunnel
from harness.machines.registry import MachineError
from harness.runtime import no_core
from harness.runtime.language import kept
from harness.ui.words import N_, known_saying, saying

KIND = "ssh"
# The unprivileged user steps run as there (made by prepare_ssh.sh).
STEPS_USER = "haskap-steps"
SCRIPT = setup.SHARED / "prepare_ssh.sh"
# Where prepare_ssh.sh keeps the person's keys for STEPS_USER (root's, outside its home), and
# the sshd drop-in that names them as its only authorized keys.
KEYS_DIR = "/etc/ssh/haskap"
SSHD_DROP_IN = "/etc/ssh/sshd_config.d/40-haskap.conf"
PLAYBOOK = setup.SHARED / "setup_ssh.yml"
# What `harness machines add` is given for this kind (said in a sudo-password refusal).
FLAG = " --without-incus"
# Said wherever a container-style rental comes up.
RENTALS = N_("Container-style GPU rentals (RunPod pods, Vast.ai, Modal and the like) give a "
             "Docker container, not a machine: no systemd, and usually no user namespaces for "
             "bubblewrap, so Haskap cannot keep a step in its sandbox there and does not support "
             "them. Rent a VM or a bare-metal machine instead (Lambda, Hetzner, a cloud's GPU VM).")

# The first look, over SSH: whether systemd booted it (its /run/systemd/system, sd_booted's
# test), the name of PID 1, and what says it is a container (Docker's and Podman's marker
# files, systemd's own note of one).
LOOK = ("[ -d /run/systemd/system ] && echo systemd=yes; "
        "printf 'pid1=%s\\n' \"$(cat /proc/1/comm 2>/dev/null)\"; "
        "[ -e /.dockerenv ] && echo container=docker; "
        "[ -e /run/.containerenv ] && echo container=podman; "
        "[ -r /run/systemd/container ] && printf 'container=%s\\n' \"$(cat /run/systemd/container)\"; "
        "true")


# Returns: Whether machine record ``m`` is one reached by SSH alone.
def is_ssh(m: dict | None) -> bool:
    return bool(m) and m.get("kind") == KIND


# Returns: What LOOK printed, as {"systemd": "yes" when it booted it, "pid1", "container"}.
def read_look(text: str) -> dict:
    out: dict = {}
    for ln in (text or "").splitlines():
        k, sep, v = ln.strip().partition("=")
        if sep and k in ("systemd", "pid1", "container") and k not in out:
            out[k] = v.strip()[:40]
    return out


# Returns: Why a machine whose first look is ``look`` is a container Haskap cannot use ("" when
#   systemd booted it): its English, keeping its saying (language.kept) for the page.
def container_refusal(look: dict) -> str:
    pid1 = look.get("pid1") or ""
    if look.get("systemd") == "yes":
        return ""
    if look.get("container"):
        return kept(saying("That machine runs no systemd: its first process is {pid1} (a {kind} "
                           "container), so it is a container, not a machine of its own: neither "
                           "Incus nor a step's memory limit (a systemd scope) can work there. "
                           "{rentals}", pid1=pid1 or "unknown", kind=look["container"],
                           rentals=known_saying(RENTALS)))
    return kept(saying("That machine runs no systemd: its first process is {pid1}, so it is a "
                       "container, not a machine of its own: neither Incus nor a step's memory "
                       "limit (a systemd scope) can work there. {rentals}",
                       pid1=pid1 or "unknown", rentals=known_saying(RENTALS)))


# Returns: Why the machine cannot take steps, from its first look ``look`` and remote's probe
#   ``probe`` ("" when it can), in plain words: its English, keeping its saying (language.kept).
def problem(look: dict, probe: dict) -> str:
    why = container_refusal(look)
    if why:
        return why
    if not probe.get("bwrap"):
        return kept(saying("That machine has no bubblewrap (bwrap) for Haskap's user; set it up "
                           "again."))
    if not probe.get("bwrap_works"):
        said = str(probe.get("bwrap_problem") or "").removeprefix(
            "bubblewrap cannot start a sandbox here: ")[:200]
        if said:
            return kept(saying("Bubblewrap cannot start a sandbox on that machine ({said}): its "
                               "kernel or its security settings refuse the user namespaces the "
                               "sandbox needs, as most containers do. Haskap does not run steps "
                               "outside its sandbox and does not change those settings. {rentals}",
                               said=said, rentals=known_saying(RENTALS)))
        return kept(saying("Bubblewrap cannot start a sandbox on that machine: its kernel or its "
                           "security settings refuse the user namespaces the sandbox needs, as "
                           "most containers do. Haskap does not run steps outside its sandbox and "
                           "does not change those settings. {rentals}",
                           rentals=known_saying(RENTALS)))
    if not probe.get("scope"):
        if probe.get("scope_problem"):
            return kept(saying("That machine's systemd user manager cannot hold a step to a "
                               "memory limit ({why}); set it up again (it keeps Haskap's user's "
                               "manager running).", why=str(probe["scope_problem"])))
        return kept(saying("That machine's systemd user manager cannot hold a step to a memory "
                           "limit; set it up again (it keeps Haskap's user's manager running)."))
    if not probe.get("system_python"):
        return kept(saying("That machine has no /usr/bin/python3 (the sandbox's way out runs on "
                           "it)."))
    if not probe.get("tar_filter"):
        return kept(saying("That machine's python3 is too old to unpack archives safely."))
    return ""


# harness.entries.remote's transport to a machine reached by SSH alone: each command one ssh
# command there; a session one ssh with a reverse forward of each socket home, its command
# started once each forward's end is there.
class SSHTransport:

    def __init__(self, m: dict) -> None:
        self.m = m

    def run(self, command: str, *, stdin=None, stdout=None,
            timeout: float = remote.COMMAND_TIMEOUT) -> subprocess.CompletedProcess:
        kw = {"input": stdin} if isinstance(stdin, bytes) or stdin is None else {"stdin": stdin}
        outs = {"capture_output": True} if stdout is None else {"stdout": stdout,
                                                                "stderr": subprocess.PIPE}
        return subprocess.run(tunnel.dies_with_parent(tunnel.argv(self.m, command=command)),
                              **outs, timeout=timeout, env=tunnel.subprocess_env(), check=False,
                              **kw)

    # Returns: The argv of a session running ``command`` there with ``forwards`` (socket there,
    #   socket here) as reverse tunnels, the command waiting for each end first.
    def session_argv(self, command: str, forwards: list[tuple[str, str]]) -> list[str]:
        tests = " && ".join(f"[ -S {shlex.quote(there)} ]" for there, _ in forwards) or "true"
        wrapped = (f"i=0; until {tests}; do i=$((i+1)); [ $i -gt 200 ] && exit 7; sleep 0.1; "
                   f"done; {command}")
        return tunnel.dies_with_parent(tunnel.argv(self.m, reverse=tuple(forwards),
                                                   command=wrapped))

    def session(self, command: str, forwards: list[tuple[str, str]]) -> subprocess.Popen:
        return subprocess.Popen(self.session_argv(command, forwards), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=tunnel.subprocess_env(),
                                preexec_fn=no_core.off)  # noqa: PLW1509 - see no_core


# Where a new machine's snippet puts the script (cloud-init's write_files, root's alone).
SCRIPT_THERE = "/usr/local/lib/haskap/prepare_ssh.sh"


# Returns: The cloud-init user-data for a new machine reached by SSH alone, made as the setup
#   the playbook does: the same prepare_ssh.sh, written to SCRIPT_THERE (0700, root) and run as
#   root on first boot with STEPS_USER and the person's public ``keys`` (what the script keeps
#   in KEYS_DIR, root's, never in the user's home). The keys are public; the snippet holds no
#   secret and no join code (the machine is added by its address once it is up, its host keys
#   pinned from the person's own login: add(..., prepared=True)), so it can be used again.
#   Nothing else is changed there.
# Errors: MachineError when no key is given (the person would have no way in).
def cloud_init(label: str, keys: list[str]) -> str:
    import yaml

    from harness.paths import harness_root

    if not keys:
        raise MachineError("Your SSH agent holds no key, so the new machine would let no one in. "
                           "Add your key to it (ssh-add), then make the snippet again.")
    script = (harness_root() / SCRIPT).read_bytes()
    keys_b64 = base64.b64encode("".join(f"{k}\n" for k in keys).encode()).decode()
    doc = {
        "write_files": [{"path": SCRIPT_THERE, "permissions": "0700", "owner": "root:root",
                         "encoding": "b64",
                         "content": base64.b64encode(script).decode("ascii")}],
        "runcmd": [["/bin/sh", SCRIPT_THERE, STEPS_USER, keys_b64]],
    }
    head = ("#cloud-config\n"
            f"# Made by Haskap for a new machine{' (' + label + ')' if label else ''}, "
            "without Incus.\n"
            "# Paste it into your cloud's user-data field when you create the machine (Debian or\n"
            "# Ubuntu, booted by systemd: a VM or a bare-metal machine, not a container). On its\n"
            "# first boot it installs bubblewrap and what a step's sandbox needs, makes the\n"
            f"# unprivileged user {STEPS_USER}, and lets your SSH keys log in as it. Nothing\n"
            "# else is changed. It holds only your public keys.\n")
    return head + yaml.safe_dump(doc, sort_keys=False, width=100000)


# Starts adding a machine the person is about to create.
# Returns: {"user-data": the snippet, "user": STEPS_USER}.
# Errors: MachineError when their SSH agent holds no key.
def start_new(label: str = "", *, keys: list[str] | None = None) -> dict:
    keys = setup.agent_keys() if keys is None else keys
    return {"user-data": cloud_init((label or "").strip()[:60], keys), "user": STEPS_USER}


# Returns: The playbook's variables for STEPS_USER and the person's public ``keys``.
def playbook_vars(keys: list[str]) -> dict:
    from harness.paths import harness_root

    return {"haskap_script": str(harness_root() / SCRIPT), "haskap_steps_user": STEPS_USER,
            "haskap_keys": base64.b64encode("".join(f"{k}\n" for k in keys).encode()).decode()}


# Sets machine ``admin`` (the person's own SSH address there) up with the playbook.
# Returns: Ansible's last lines.
# Errors: MachineError as setup.run_with's.
def run_setup(admin: dict, keys: list[str], *, ask_sudo: bool = False,
              runner=subprocess.run) -> str:
    return setup.run_with(admin, playbook_vars(keys), PLAYBOOK, ask_sudo=ask_sudo,
                          runner=runner, again=FLAG)


def _probe(m: dict) -> dict:
    return remote.Machine(SSHTransport(m)).probe()


# Reads machine ``m`` now, logged in as STEPS_USER: its first look, its facts and remote's
# probe.
# Returns: (state "ready" or "unreachable", detail in plain words (its English, keeping its
#   saying when it has one: language.kept, or the MachineError's), facts).
def read(m: dict, *, ssh_run=tunnel.run, prober=None) -> tuple[str, str, dict]:
    from harness.machines import inventory, join

    facts = dict(m.get("facts") or {})
    try:
        look = read_look(ssh_run(m, LOOK).stdout)
        p = ssh_run(m, join.FACTS)
        if p.returncode == 0:
            facts = inventory.merge(facts, None,
                                    join._facts(json.loads(p.stdout.strip().splitlines()[-1])))
        probe = {} if container_refusal(look) else (prober or _probe)(m)
    except (MachineError, remote.RemoteRefused, ValueError, IndexError) as exc:
        say = getattr(exc, "say", None)
        return "unreachable", kept(say) if isinstance(say, dict) else str(exc), facts
    facts["sandbox"] = {"bwrap": bool(probe.get("bwrap_works")),
                        "memory_limit": bool(probe.get("scope"))}
    why = problem(look, probe)
    if why:
        return "unreachable", why, facts
    return "ready", kept(saying("Ready. Steps and measurements run here in Haskap's bubblewrap "
                                "sandbox, without Incus. A paused step is held where it is, not "
                                "snapshotted (there is no instance to snapshot).")), facts


def _drop_keys(host: str, port: int) -> None:
    if not any((o.get("ssh") or {}).get("host") == host
               and int((o.get("ssh") or {}).get("port") or 0) == int(port)
               for o in registry.load()):
        tunnel.unpin(host, port)


# Adds an existing machine reached by SSH alone: pins its host keys, refuses a container, sets
# it up with the playbook as ``owner`` (who has sudo there), probes it as STEPS_USER, then saves
# it.
# Returns: The machine's record.
# Errors: MachineError with the reason in plain words (the pinned keys are removed again then).
#
# ``prepared``: a machine made from cloud_init's snippet, already set up by its first boot: no
# ``owner`` and no sudo (give ""), nothing is installed from here; its host keys are pinned the
# same way and it is probed as STEPS_USER.
def add(label: str, owner: str, host: str, port: int = 22, *, ask_sudo: bool = False,
        theirs=None, keys: list[str] | None = None, playbook=run_setup, ssh_run=tunnel.run,
        prober=None, prepared: bool = False) -> dict:
    owner, host, port = registry.check_address(STEPS_USER if prepared else owner, host, port)
    admin = {"ssh": {"user": owner, "host": host, "port": port}}
    tunnel.pin(host, port, tunnel.their_keys(host, port, theirs))
    try:
        if prepared:
            owner = ""
        else:
            why = container_refusal(read_look(ssh_run(admin, LOOK).stdout))
            if why:
                raise MachineError(why)
            keys = setup.agent_keys() if keys is None else keys
            if not keys:
                raise MachineError("Your SSH agent holds no key, so Haskap's user on that "
                                   "machine would let no one in. Add your key to it "
                                   "(ssh-add), then add the machine again.")
            playbook(admin, keys, ask_sudo=ask_sudo)
        record = {"id": "m-" + uuid.uuid4().hex[:10], "kind": KIND,
                  "label": (label or host).strip()[:60],
                  "ssh": {"user": STEPS_USER, "host": host, "port": port}, "owner": owner}
        state, detail, facts = read(record, ssh_run=ssh_run, prober=prober)
        if state != "ready":
            if prepared:
                raise MachineError("{why} (A new machine takes a few minutes to finish its first "
                                   "boot: try again soon.)", why=detail)
            raise MachineError(detail)
        return registry.add({**record, "state": state, **registry.detail(detail), "facts": facts,
                             "checked": time.time()})
    except Exception:
        _drop_keys(host, port)
        raise


# Checks machine ``m`` (its record) now.
# Returns: Its record as saved after the check.
def check(m: dict, *, ssh_run=tunnel.run, prober=None) -> dict:
    state, detail, facts = read(m, ssh_run=ssh_run, prober=prober)

    def change(r: dict) -> None:
        r.update(state=state, **registry.detail(detail), facts=facts, checked=time.time())

    return registry.update(m["id"], change)


# Removes machine ``m``: its record and its pinned host keys.
# Returns: A line for the person: its English, keeping its saying (language.kept).
def remove(m: dict) -> str:
    registry.remove(m["id"])
    ssh = m.get("ssh") or {}
    if ssh:
        _drop_keys(str(ssh["host"]), int(ssh["port"]))
    return kept(saying("{name} was removed. Haskap's user there stays until you remove it: sudo "
                       "loginctl disable-linger {user}, then sudo userdel -r {user}, then sudo rm "
                       "{keys}/{user} {drop_in}.", name=m.get("label") or m["id"], user=STEPS_USER,
                       keys=KEYS_DIR, drop_in=SSHD_DROP_IN))


# What a paused step there is given instead of the instance snapshot Incus keeps. Incus
# snapshots an instance's disk, and a machine reached by SSH alone has no instance: a step's
# sandbox there keeps nothing between runs but the places the run is given, and those come back
# to this PC whenever it ends (stopped included), which is what a resume starts from. A snapshot
# of the step's processes would need CRIU (checkpoint/restore), which needs broad privileges
# (CAP_SYS_ADMIN, ptrace and /proc writes) that the sandbox never gives, so Haskap does not
# run it there; copying the step's places is not a process snapshot and is not offered as one.
SNAPSHOT_NOTE = ("This machine has no Incus instance to snapshot, so a paused step is held "
                 "where it is (its processes stopped) and not snapshotted. What it wrote comes "
                 "back to this PC when it ends, stopped included; its processes' memory is not "
                 "saved (that would need CRIU, which Haskap does not run in the sandbox).")


# Runs ``launch`` on machine ``m`` in its bubblewrap sandbox there (harness.entries.remote.run:
# the same jail, the same way out, the same checks; its limits a systemd user scope there).
# ``transport`` stands in for SSH in tests. A ``resumable`` step that was paused has SNAPSHOT_NOTE
# as the "snapshot" of its "exited" event, so its outcome says why no snapshot was kept.
def run(m: dict, launch, send, ops, on_start=None, *, transport=None,
        resumable: bool = False) -> None:
    paused: list[str] = []

    def controls():
        for op in ops:
            if op == "pause":
                paused.append(op)
            yield op

    def tell(event: dict) -> None:
        if resumable and paused and event.get("event") == "exited":
            event = {**event, "snapshot": SNAPSHOT_NOTE}
        send(event)

    remote.run(remote.Machine(transport or SSHTransport(m)), launch, tell, controls(),
               on_start)
