# harness/machines/join.py
# Purpose: Adding a machine to Haskap and keeping it: its host keys pinned from the person's own
#   known-hosts file, set up (an existing machine by the Ansible playbook; a new one by its
#   cloud-init snippet), then joined with its one-time codes: Haskap reads the join file the
#   setup wrote (over SSH), checks Haskap's own join code in it, opens the tunnel to the
#   machine's Incus, checks the server it reaches is the one the Incus trust token names (its
#   certificate fingerprint), and adds it as a remote with that token, which Incus spends; then
#   the join file is removed and Haskap's join code is spent. Also: checking a machine now (its
#   Incus answers through the tunnel; its CPUs, memory, GPU, architecture and disk, and what
#   Haskap's project there allows: harness.machines.inventory), removing it, and this PC.
#   A machine reached by SSH alone (no Incus) is added by harness.machines.ssh_machine; its
#   check and removal are that module's too.
# Used by: harness.ui.server (Settings, Machines), harness.cli (`harness machines`),
#   tests/machines.

from __future__ import annotations

import json
import os
import shlex
import time

from harness.machines import incus, inventory, registry, setup, tunnel
from harness.machines.registry import MachineError
from harness.runtime.language import kept
from harness.ui.words import saying


# Returns: The join file's path on the machine for join ``jid``.
def join_file(jid: str) -> str:
    return f"/var/lib/haskap/join-{jid}.json"


# Returns: The machine record being added (not saved yet) for an SSH address.
def _draft(label: str, user: str, host: str, port: int) -> dict:
    user, host, port = registry.check_address(user, host, port)
    return {"label": (label or host).strip()[:60], "kind": "remote",
            "ssh": {"user": user, "host": host, "port": port}}


# Adds an existing machine: pins its host keys, runs the playbook there, then joins it.
# Returns: The machine's record.
# Errors: MachineError with the reason in plain words (nothing is kept then but the pinned keys,
#   which are removed again).
def add_existing(label: str, user: str, host: str, port: int = 22, *, ask_sudo: bool = False,
                 theirs=None, playbook=setup.run_playbook, ssh_run=tunnel.run, **kw) -> dict:
    draft = _draft(label, user, host, port)
    ssh = draft["ssh"]
    tunnel.pin(ssh["host"], ssh["port"], tunnel.their_keys(ssh["host"], ssh["port"], theirs))
    join, code = registry.new_join("existing", draft["label"])
    try:
        # A container (RunPod pods, Vast.ai, Modal) has no systemd for Incus: refused with why
        # before anything is installed there.
        from harness.machines import ssh_machine

        look = ssh_machine.read_look(getattr(ssh_run(draft, ssh_machine.LOOK), "stdout", ""))
        if look and ssh_machine.container_refusal(look):
            raise MachineError(ssh_machine.container_refusal(look))
        playbook(draft, join, code, ask_sudo=ask_sudo)
        return finish(join["id"], label=draft["label"], user=ssh["user"], host=ssh["host"],
                      port=ssh["port"], code=code, ssh_run=ssh_run, **kw)
    except Exception:
        registry.drop_join(join["id"])
        if not any(m.get("ssh") == ssh for m in registry.load()):
            tunnel.unpin(ssh["host"], ssh["port"])
        raise


# Starts adding a machine the person is about to create on a cloud.
# Returns: {"join": the join's id, "user-data": the cloud-init snippet (holding the join code,
#   shown once), "user": the user name their SSH keys log in as}.
# Errors: MachineError when their SSH agent holds no key.
def start_new(label: str = "", *, keys: list[str] | None = None) -> dict:
    keys = setup.agent_keys() if keys is None else keys
    join, code = registry.new_join("new", label)
    try:
        text = setup.cloud_init(join, code, keys)
    except MachineError:
        registry.drop_join(join["id"])
        raise
    return {"join": join["id"], "user-data": text, "user": setup.NEW_USER,
            "expires": join["expires"]}


# Finishes adding a machine whose setup wrote the join file for join ``jid``: reads it over
# SSH, checks its join code (``code`` when the caller has it, else the one there is checked
# against Haskap's record), adds its Incus through the tunnel with its trust token, removes the
# join file, spends the join code and saves the machine.
# Returns: The machine's record.
# Errors: MachineError naming what is not right yet (still setting up included).
def finish(jid: str, *, label: str = "", user: str, host: str, port: int = 22,
           code: str | None = None, theirs=None, call=None, ssh_run=tunnel.run,
           opener=None) -> dict:
    draft = _draft(label, user, host, port)
    ssh = draft["ssh"]
    pending = {j["id"]: j for j in registry.joins()}
    if jid not in pending:
        raise MachineError("No machine is waiting to join with that code; add it again.")
    if not label and pending[jid].get("label"):
        draft["label"] = pending[jid]["label"]
    if code is None:
        # A new machine: its host keys are pinned now, from the person's own login to it.
        tunnel.pin(ssh["host"], ssh["port"],
                   tunnel.their_keys(ssh["host"], ssh["port"], theirs))
    p = ssh_run(draft, f"cat {shlex.quote(join_file(jid))}")
    if p.returncode != 0:
        raise MachineError("The machine has not finished setting up yet (its join file is not "
                           "there). A new machine can take several minutes; try again soon.")
    try:
        data = json.loads(p.stdout)
        token = incus.read_token(str(data.get("token") or ""))
    except (ValueError, AttributeError):
        raise MachineError("The machine's join file is not readable; set it up again.") \
            from None
    there = str(data.get("code") or "")
    if code is not None and there != code:
        raise MachineError("The machine answered with another join code.")
    registry.check_join(jid, there)
    record = {**draft, "remote": "m-" + os.urandom(5).hex(), "project": incus.PROJECT,
              "port": registry.free_port(), "tunnels": str(data.get("tunnels") or ""),
              "facts": _facts(data), "state": "ready", "checked": time.time(),
              **registry.detail(kept(saying("Ready.")))}
    record["id"] = record["remote"]
    run = call or (lambda args, input=None: incus.run(*args, input=input))
    opened = (opener or _open)(record)
    try:
        run(["remote", "add", record["remote"], f"https://127.0.0.1:{record['port']}",
             "--token", token_text(data), "--project", incus.PROJECT,
             "--auth-type", "tls"], input=token["fingerprint"] + "\n")
        # What it has for Haskap's steps, read now through Haskap's own client: its
        # architecture, CPUs, memory, GPUs and disk, and the project's limits.
        record["facts"] = inventory.merge(record["facts"], inventory.read(record, call=run))
    except incus.IncusError as exc:
        raise MachineError("The machine's Incus did not accept Haskap: {why}",
                           why=str(exc)) from None
    finally:
        opened.close()
    ssh_run(draft, f"rm -f -- {shlex.quote(join_file(jid))}")
    registry.spend_join(jid, there)
    return registry.add(record)


def _open(record: dict):
    return tunnel.Tunnel(record, port=int(record["port"]), there=incus.REMOTE_API).open()


# Returns: The trust token's text in a join file.
def token_text(data: dict) -> str:
    return str(data.get("token") or "").strip()


# Returns: The facts the page shows from a join file or a check (CPUs, memory, GPU with its
#   memory when the machine says, architecture, free disk, system).
def _facts(data: dict) -> dict:
    def num(k):
        try:
            return int(data.get(k))
        except (TypeError, ValueError):
            return None

    gpu = str(data.get("gpu") or "")
    out = {"cpus": num("cpus"), "memory_mb": num("memory_mb"),
           "gpu": {"present": bool(gpu), "name": gpu or "none",
                   **({"memory_mb": num("gpu_memory_mb")} if num("gpu_memory_mb") else {})},
           "os": str(data.get("os") or "")[:80], "incus": str(data.get("incus") or "")[:40]}
    # Whether Incus can put the NVIDIA driver in a container there (the setup installed NVIDIA's
    # container toolkit: nvidia-ctk is on the machine).
    if isinstance(data.get("nvidia_runtime"), bool):
        out["nvidia_runtime"] = data["nvidia_runtime"]
    arch = str(data.get("arch") or "")
    if arch:
        out["arch"] = inventory.short_arch(arch)[:20]
        out["platform"] = inventory.platform_of(arch)
    if num("disk_free_mb") is not None:
        out["disk_free_mb"] = num("disk_free_mb")
    return {k: v for k, v in out.items() if v not in (None, "") or k in ("cpus", "memory_mb")}


# The facts command run over SSH by a check: CPUs, memory, GPU (its name and memory from
# nvidia-smi when there is one; whether NVIDIA's container toolkit is there), architecture, the disk free where Incus keeps its instances,
# system.
FACTS = ("nr=false; command -v nvidia-ctk >/dev/null 2>&1 && nr=true; "
         "g=''; gm=0; if command -v nvidia-smi >/dev/null 2>&1; then "
         "l=$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits "
         "2>/dev/null | head -n 1); if [ -n \"$l\" ]; then "
         "g=$(printf %s \"${l%,*}\" | tr -d '\"\\\\'); "
         "gm=$(printf %s \"${l##*,}\" | tr -dc 0-9); fi; fi; "
         "if [ -z \"$g\" ]; then if [ -e /dev/nvidia0 ]; then g=NVIDIA; "
         "elif [ -e /dev/dri/renderD128 ]; then g=DRI; fi; fi; "
         "d=$(df -Pm /var/lib/incus 2>/dev/null | awk 'NR==2 {print $4}'); "
         "[ -n \"$d\" ] || d=$(df -Pm / | awk 'NR==2 {print $4}'); "
         "printf '{\"cpus\": %s, \"memory_mb\": %s, \"gpu\": \"%s\", "
         "\"gpu_memory_mb\": %s, \"arch\": \"%s\", \"disk_free_mb\": %s, "
         "\"os\": \"%s\", \"nvidia_runtime\": %s}\\n' "
         "\"$(nproc)\" \"$(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo)\" "
         "\"$g\" \"${gm:-0}\" \"$(uname -m)\" \"${d:-0}\" "
         "\"$(. /etc/os-release && echo \"$PRETTY_NAME\")\" \"$nr\"")


# Checks machine ``mid`` now: its facts over SSH, then its Incus through the tunnel.
# Returns: Its record as saved after the check (state "ready" or "unreachable", with why: its
#   English, and its saying for the page, registry.detail).
def check(mid: str, *, call=None, ssh_run=tunnel.run, opener=None) -> dict:
    m = registry.get(mid)
    if m.get("vm") == "kvm":
        # This PC's Linux VM: started for the check, then read as one reached by SSH alone.
        from harness.machines import kvm_vm

        return kvm_vm.check(ssh_run=ssh_run)
    if m.get("kind") == "ssh":
        # Reached by SSH alone: its facts and its sandbox's probe, no Incus.
        from harness.machines import ssh_machine

        return ssh_machine.check(m, ssh_run=ssh_run)
    run = call or (lambda args, input=None: incus.run(*args, input=input))
    state, detail, facts = "ready", kept(saying("Ready.")), m.get("facts") or {}
    try:
        told = None
        p = ssh_run(m, FACTS)
        if p.returncode == 0:
            told = _facts(json.loads(p.stdout.strip().splitlines()[-1]))
            facts = inventory.merge(facts, None, told)
        opened = (opener or _open)(m)
        try:
            run(["query", f"{m['remote']}:/1.0", "--project", m.get("project") or incus.PROJECT])
            # Its resources and Haskap's share of them, read again through Haskap's client.
            facts = inventory.merge(facts, inventory.read(m, call=run), told)
        finally:
            opened.close()
    except (MachineError, incus.IncusError, ValueError, IndexError) as exc:
        state, detail = "unreachable", exc

    def change(r: dict) -> None:
        r.update(state=state, **registry.detail(detail), facts=facts, checked=time.time())

    return registry.update(m["id"], change)


# Removes machine ``mid``: its Incus remote from Haskap's client, its pinned host keys and its
# record. Haskap's certificate stays trusted there until the owner removes it on the machine.
# Returns: A line for the person: its English, keeping its saying (language.kept) for the
#   Machines page, which says it in the person's language.
def remove(mid: str, *, call=None) -> str:
    m = registry.get(mid)
    if m.get("vm") == "kvm":
        from harness.machines import kvm_vm

        return kvm_vm.remove()
    if m.get("kind") == "ssh":
        from harness.machines import ssh_machine

        return ssh_machine.remove(m)
    run = call or (lambda args, input=None: incus.run(*args, input=input))
    try:
        run(["remote", "remove", m["remote"]])
    except incus.IncusError:
        pass
    registry.remove(m["id"])
    ssh = m.get("ssh") or {}
    if ssh and not any(o.get("ssh") == ssh for o in registry.load()):
        tunnel.unpin(ssh["host"], int(ssh["port"]))
    return kept(saying("{name} was removed. Its Incus still trusts Haskap's certificate until "
                       "you remove it there: incus config trust list, then incus config trust "
                       "remove with its fingerprint.", name=m.get("label") or m["id"]))


# ---------------------------------------------------------------- this PC


# Returns: This PC as the Machines page shows it: ready when it has an Incus this user can
#   reach (added to Haskap's client as "this-pc" the first time), else why not and what to do
#   (its "detail": its English, keeping its saying for the Machines page: language.kept).
def this_pc(*, call=None) -> dict:
    from harness.compute import resources

    base = resources.local_resource()
    sock = incus.local_socket()
    out = {**base, "id": registry.LOCAL_ID, "label": "This PC", "kind": "local",
           "incus": bool(sock)}
    if sock is None:
        out["detail"] = kept(saying("Steps run here in Haskap's own sandbox. To run them in "
                                    "Incus instances here too, run ./setup.sh again: it installs "
                                    "Incus and sets it up for you, asking for your password "
                                    "once."))
        return out
    run = call or (lambda args, input=None: incus.run(*args, input=input))
    try:
        names = run(["remote", "list", "--format", "csv"]).stdout
        if not any(ln.split(",")[0].split(" ")[0] == incus.LOCAL_REMOTE
                   for ln in names.splitlines()):
            run(["remote", "add", incus.LOCAL_REMOTE, f"unix://{sock}"])
        out["detail"] = kept(saying("Ready. Steps can run here in Incus instances too."))
    except incus.IncusError as exc:
        out["detail"] = kept(saying("Incus is installed here, and Haskap could not use it: {why}",
                                    why=str(exc)))
    return out
