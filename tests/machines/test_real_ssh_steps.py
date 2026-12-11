# tests/machines/test_real_ssh_steps.py
# Purpose: A step's limits on a machine without Incus, for real: This PC's Linux VM
#   (harness.machines.kvm_vm) set up from nothing in this module's own Haskap folders, then
#   catalog entries run on it through the broker exactly as a step placed on it is
#   (harness.machines.placement.run -> kvm_vm.use -> ssh_machine.run -> harness.entries.remote:
#   the step user's bubblewrap jail, held to its memory by a systemd user scope there). Read
#   for real from the scope's cgroup there: the memory peak of a step that used memory (one that
#   held it, and one that ended at once), and the kernel's OOM kill of a step that went over its
#   limit (no failed scope left behind); and the step's time limit (it is stopped, nothing of it
#   left running there); and an entry with no limit of its own fitted against its manifest's
#   memory, not an instance's 4 GB (the VM has 4 GB). Opt-in (HASKAP_REAL_VM=1); skipped where the VM is unavailable (no
#   usable /dev/kvm, no QEMU or ISO tool), saying why. Its places are under /var/tmp (the VM's
#   disk grows there), removed with the VM when the module ends.
# Used by: pytest (scripts/run_tests.py collects it; skipped unless opted in).

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.machines import kvm_vm, registry, tunnel


def _wanted() -> str:
    if os.environ.get("HASKAP_REAL_VM") != "1":
        return "a real VM is booted only with HASKAP_REAL_VM=1"
    return kvm_vm.unavailable()


pytestmark = pytest.mark.skipif(bool(_wanted()), reason=_wanted() or "-")

# What the entry does in its jail before it ends: ``hold`` MB of memory written (so every page is
# really used), kept ``keep`` seconds, then its report written. Its tests' runner reads HOLD and
# KEEP from the model's name ("gpt-x hold=300 keep=2"), as it reads "sleep=".
HOLD = r'''
import os, time
spec = dict(p.split("=") for p in os.environ.get("HX_SPEC", "").split() if "=" in p)
mb, keep = int(spec.get("hold", "0")), float(spec.get("keep", "0"))
data = b"\x01" * (mb << 20)
time.sleep(keep)
open(os.path.join(os.environ["OUT"], "report.md"), "w").write(f"# Held\n\n{len(data) >> 20} MB\n")
'''

RUNNER = r'''
from pathlib import Path
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "echo_agent.py")),
                          env={"OUT": str(ctx.outputs_dir), "HOME": str(ctx.scratch),
                               "HX_SPEC": ctx.model},
                          chdir=ctx.workspace, ro=(ctx.entry.source_dir,),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


# This PC's Linux VM, set up once for the module in its own Haskap folders (the pinned image
# taken from the real-VM tests' cache when it is there), removed when the module ends.
@pytest.fixture(scope="module")
def linux_vm():
    import harness.paths

    work = Path(tempfile.mkdtemp(prefix="hx-ssh-steps-", dir="/var/tmp"))
    conf, data = work / "settings", work / "data"
    conf.mkdir()
    data.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(harness.paths, "config_dir", lambda: conf)
        mp.setattr(harness.paths, "data_dir", lambda: data)
        try:
            cache = Path(os.environ.get("HASKAP_REAL_VM_CACHE") or "/var/tmp/haskap-test-vm")
            cached = cache / Path(kvm_vm.pin()["url"]).name
            if cached.is_file():
                base = kvm_vm.home() / "base.qcow2"
                shutil.copyfile(cached, base)
                os.chmod(base, 0o400)
            kvm_vm.save_settings({"memory_mb": 4096, "cpus": 2})
            st = kvm_vm.set_up()
            assert st["state"] == "running", st
            m = registry.get(kvm_vm.ID)
            assert m["state"] == "ready", m.get("detail")
            yield m
        finally:
            kvm_vm.stop(grace=5.0)
            kvm_vm.remove()
            shutil.rmtree(work, ignore_errors=True)


# Returns: A command's output on the VM, stripped.
def _out(command: str) -> str:
    return tunnel.run(kvm_vm.record(), command, timeout=120).stdout.strip()


# Runs the HOLD entry on the VM as a step placed there: its manifest's memory ``memory_mb``
# (held to it by a scope there, with a process limit: compute.max_tasks, as an orchestrator's
# manifest declares; ``limited`` False for an entry with no limit of its own, which runs
# unscoped there as here), the model's name ``spec`` (what it holds and for how long),
# ``timeout_s`` its time limit when given, on machine ``machine`` (default: This PC's Linux VM).
# Returns: (its outcome, its events).
def _step(tmp_path, monkeypatch, *, memory_mb: int, spec: str, timeout_s: int | None = None,
          machine: str = kvm_vm.ID, limited: bool = True):
    from tests.entries import test_remote_entry as tre

    monkeypatch.setattr(tre, "RUNNER", RUNNER)
    compute = {"local": True, "machine": True, "memory_mb": memory_mb,
               **({"max_tasks": 64} if limited else {})}
    w, close = tre._world(tmp_path, monkeypatch, script=HOLD, hook=False, compute=compute)
    events: list = []
    try:
        outcome = tre._run(w, machine=machine, model=spec, on_event=events.append,
                           **({"timeout_s": timeout_s} if timeout_s else {}))
    finally:
        close()
    return outcome, events


def _memory(events: list) -> dict:
    used = [e for e in events if e.get("control") == "memory_used"]
    assert len(used) == 1, events
    return used[0]


def _left() -> dict:
    return {"failed": _out("systemctl --user list-units --failed --plain --no-legend "
                           "'haskap-*' | wc -l"),
            "scopes": _out("systemctl --user list-units --plain --no-legend "
                           "'haskap-entry-*' | wc -l"),
            "python": _out("pgrep -u haskap-steps -f '[e]cho_agent.py' | wc -l")}


# An entry with no limit of its own (its manifest's 2 GB by default) is placed on the VM of
# 4 GB (its guest has 3.8 GB): fitted against its manifest, not an instance's 4 GB (it was
# refused before, 2026-12-10); no scope, so no memory reading.
def test_a_step_without_a_limit_of_its_own_fits_the_vm(linux_vm, tmp_path, monkeypatch):
    outcome, events = _step(tmp_path, monkeypatch, memory_mb=2048, spec="gpt-x hold=50 keep=0",
                            limited=False)
    assert outcome.status == "completed", outcome
    assert not [e for e in events if e.get("control") == "memory_used"], events


def test_a_steps_memory_peak_is_read_from_its_scope_there(linux_vm, tmp_path, monkeypatch):
    outcome, events = _step(tmp_path, monkeypatch, memory_mb=512, spec="gpt-x hold=300 keep=2")
    assert outcome.status == "completed", outcome
    used = _memory(events)
    print("held 300 MB for 2 s:", used)
    assert used["limit_mb"] == 512 and not used["exceeded"]
    assert 300 <= used["peak_mb"] < 512, used
    assert _left() == {"failed": "0", "scopes": "0", "python": "0"}


def test_the_peak_of_a_step_that_ends_at_once_is_read_there(linux_vm, tmp_path, monkeypatch):
    outcome, events = _step(tmp_path, monkeypatch, memory_mb=512, spec="gpt-x hold=300 keep=0")
    assert outcome.status == "completed", outcome
    used = _memory(events)
    print("held 300 MB, ended at once:", used)
    assert 300 <= used["peak_mb"] < 512, used


def test_a_step_over_its_memory_is_ended_by_the_kernel_there(linux_vm, tmp_path, monkeypatch):
    outcome, events = _step(tmp_path, monkeypatch, memory_mb=256, spec="gpt-x hold=700 keep=0")
    used = _memory(events)
    print("asked 700 MB in 256:", used, outcome.status, outcome.detail)
    assert used["exceeded"] and used["limit_mb"] == 256, used
    assert outcome.status == "failed"
    assert "more than its memory limit of 256 MB" in outcome.detail, outcome
    # No failed scope is left in the step user's manager there.
    assert _left() == {"failed": "0", "scopes": "0", "python": "0"}


def test_a_step_is_stopped_at_its_time_limit_there(linux_vm, tmp_path, monkeypatch):
    outcome, _events = _step(tmp_path, monkeypatch, memory_mb=256, spec="gpt-x hold=10 keep=300",
                             timeout_s=15)
    print("time limit 15 s:", outcome.status, outcome.detail)
    assert outcome.status == "stopped", outcome
    assert "stopped at its time limit (15 s)" in outcome.detail
    assert _left() == {"failed": "0", "scopes": "0", "python": "0"}
