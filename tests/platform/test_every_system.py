# tests/platform/test_every_system.py
# Purpose: That every catalog entry has an answer on every system Haskap runs on, checked on Linux:
#   on a Mac (Apple silicon and Intel) and on Windows (x64 and ARM64) each entry runs natively,
#   runs in that computer's Linux VM, or is refused with a reason a person understands. So
#   adding an entry or moving its pin on Linux cannot leave another system without one: a moved
#   pin (upstream.other_systems left as it was) steps aside into the VM or is said, and so does a
#   native sandbox that stopped working.
# Used by: pytest.
#
# Nothing here counts entries: each is held to the rule its own manifest gives it.

from __future__ import annotations

import pytest
import yaml

from harness.entries import install, packs, registry, support
from harness.machines import local_vm, vm_session
from harness.paths import harness_root
from harness.runtime import toolchains
from harness.ui import entries_routes
from tests.support.pretend_system import SYSTEMS, manifests, pretend

# The systems with a Linux VM of Haskap's own for what they cannot hold.
WITH_VM = tuple(s for s in SYSTEMS if not s.startswith("linux-"))


# Returns: Why ``m`` cannot run here on each connection its adapter serves, "" for one it can.
def _whys(m) -> list[str]:
    conns = [c for c in support.CONNECTIONS if not support.adapter_refusal(m, c, "local")]
    return [support.here_refusal(m, c, "local") for c in conns]


# Returns: Whether ``m`` runs only on a machine the person adds (ARTEX).
def _machine_only(m) -> bool:
    return not m.compute.local


@pytest.mark.parametrize("system", WITH_VM)
def test_every_entry_runs_natively_in_the_vm_or_says_why_not(monkeypatch, system):
    pretend(monkeypatch, system)
    linux = "linux-" + system.split("-")[1]
    wrong = {}
    for i, m in manifests().items():
        if _machine_only(m):
            why = support.compute_refusal(m, "local")
            if "runs on a machine you add" not in why or vm_session.wanted(m):
                wrong[i] = why
            continue
        whys, in_vm = _whys(m), bool(vm_session.wanted(m))
        if in_vm and not local_vm.holds(m):
            wrong[i] = "goes to a VM that has no build of it"
        elif in_vm or system in m.platforms:
            # (An entry on a plan of its own may be refused on that one connection; one this
            # system cannot hold natively, and without a Linux build for the VM's processor, says
            # what it needs.)
            if "" not in whys and (local_vm.holds(m) or not all(m.name in w for w in whys)):
                wrong[i] = whys
        elif linux in m.platforms and m.compute.gpu != "required":
            wrong[i] = f"has a {linux} build, and is refused: {whys[:1]}"
        elif not whys or not all(m.name in w and "runs only on" in w for w in whys):
            wrong[i] = whys
    assert not wrong


# Before the VM is set up, each entry it would run says so and how to set it up, and its card's
# Install is off with the same reason; once it is set up, an entry without a build for this
# computer has nothing to install here and counts as ready.
@pytest.mark.parametrize("system", WITH_VM)
def test_an_entry_the_vm_runs_says_how_to_set_it_up(monkeypatch, system):
    state = pretend(monkeypatch, system, vm=False)
    listed = manifests()
    waiting = {i: m for i, m in listed.items() if vm_session.wanted(m)}
    for i, m in waiting.items():
        assert all("Linux VM" in w and "Set up the Linux VM" in w for w in _whys(m)), i
    only = {i: m for i, m in waiting.items() if system not in m.platforms}
    for i, m in only.items():
        assert install.only_in_linux_vm(m) and not install.ready_in_linux_vm(m), i
        assert "Set up the Linux VM first" in entries_routes.install_block(m)["install_block"], i
    state["ready"] = True
    for i, m in only.items():
        assert install.ready_in_linux_vm(m), i
        assert "first run" in entries_routes.install_block(m)["install_block"], i
    # Linux needs none of it.
    pretend(monkeypatch, "linux-x64")
    assert not any(install.only_in_linux_vm(m) for m in listed.values())


# A skill pack the VM runs needs one of its hosts there: one whose Linux build for the VM's
# processor is the catalog's too.
@pytest.mark.parametrize("system", WITH_VM)
def test_a_pack_the_vm_runs_has_a_host_there(monkeypatch, system):
    pretend(monkeypatch, system)
    listed = manifests()
    for i, m in listed.items():
        if m.kind == "skill-pack" and vm_session.wanted(m):
            hosts = [h.id for h in packs.hosts(m)]
            assert any(local_vm.holds(listed[h]) for h in hosts), (i, hosts)


# Every entry with a build for a Mac or Windows says which pin its parts there were made for, and
# a program Haskap pins for it that is older there than on Linux is not called up to date.
def test_every_entry_says_what_its_other_parts_were_made_for():
    raw = yaml.safe_load((harness_root() / toolchains.DECLARED).read_text(encoding="utf-8"))
    tags = {"windows-x64": "win32-x64", "windows-arm64": "win32-arm64"}
    missing, unsaid = [], []
    for i in registry.listed():
        m = registry.load_one(i).manifest
        decl = raw.get(install._DECLARED.get(getattr(m.install, "toolchain", ""), "")) or {}
        for p in m.platforms:
            if p.startswith("linux-"):
                continue
            if not m.made_for(p):
                missing.append((i, p))
            here = toolchains.resolve(decl, tags.get(p, p)).get("version")
            if str(here) != str(decl.get("version")) and not m.behind_on(p):
                unsaid.append((i, p, here))
    assert not missing, ("upstream.other_systems does not say the pin their parts there were made "
                         "for (scripts/other_systems.py checked ID)")
    assert not unsaid, "config/toolchains.yaml pins an older program there, and their record hides it"


# Returns: The manifests, each with its Mac and Windows parts made for an older pin.
def _older() -> dict:
    return {i: m.model_copy(update={"upstream": m.upstream.model_copy(
        update={"other_systems": "0" * 12})}) for i, m in manifests().items()}


# A pin moved on Linux alone: with the VM set up an entry it can hold runs there, and any other
# still runs here as before with a plain notice; without the VM each runs here with that notice,
# which names the VM where it would help. None is refused for its age.
@pytest.mark.parametrize("system", WITH_VM)
def test_an_older_part_steps_aside_or_says_so(monkeypatch, system):
    state = pretend(monkeypatch, system)
    now, wrong = manifests(), {}
    for i, m in _older().items():
        # (Whether it runs natively is asked again without the VM: on Windows a pack whose skills
        # run containers goes to the VM only once that is set up.)
        state["ready"] = True
        better, there = vm_session.prefers(m), entries_routes.unchecked_notice(m)
        if system not in m.platforms or vm_session.wanted(m):
            if better or there:
                wrong[i] = "has no native parts to step aside"
        else:
            if bool(better) != local_vm.holds(m):
                wrong[i] = f"in the VM: {better!r}"
            if better and ("has not been checked on" not in better or vm_session.run_platform(m)
                           != local_vm.guest_platform() or "" not in _whys(m)):
                wrong[i] = better
            if len(there) != 1 or ("so it runs in" in there[0]) != local_vm.holds(m):
                wrong[i] = there
        state["ready"] = False
        if system not in m.platforms or vm_session.wanted(m):
            continue
        here = entries_routes.unchecked_notice(m)
        if vm_session.prefers(m) or [w == "" for w in _whys(m)] != [w == "" for w in _whys(now[i])]:
            wrong[i] = "does not run here without the VM"
        if len(here) != 1 or "still runs here" not in here[0] or (
                "set up the Linux VM" in here[0]) != local_vm.holds(m):
            wrong[i] = here
    assert not wrong


# This computer's own sandbox fails its checks (after a system update, say): what the VM can hold
# runs there once it is set up, on every connection but a plan's own sign-in, which never leaves
# this computer; the rest says why not.
@pytest.mark.parametrize("system", WITH_VM)
def test_a_native_sandbox_that_fails_leaves_the_vm(monkeypatch, system):
    state = pretend(monkeypatch, system)
    for name in ("mac_readiness", "windows_readiness"):
        monkeypatch.setattr(support, name, lambda: "runs only behind a sandbox that failed")
    wrong = {}
    for i, m in manifests().items():
        state["ready"] = True
        if system not in m.platforms or vm_session.wanted(m):
            continue
        if (vm_session.prefers(m) != "") != local_vm.holds(m) or (
                local_vm.holds(m) and "" not in _whys(m)):
            wrong[i] = _whys(m)
        if vm_session.prefers(m, "claude_sub") and m.models is not None and \
                m.models.connections.get("claude_sub") == "native":
            wrong[i] = "would take the plan's sign-in to the VM"
        state["ready"] = False
        if vm_session.prefers(m) or "" in _whys(m):
            wrong[i] = "runs though nothing can hold it"
    assert not wrong


# On Linux on ARM64 there is no such VM: an entry without a build for it says what it runs on.
def test_linux_on_arm_says_what_an_entry_without_a_build_runs_on(monkeypatch):
    pretend(monkeypatch, "linux-arm64")
    for i, m in manifests().items():
        if "linux-arm64" not in m.platforms and not _machine_only(m):
            whys = _whys(m)
            assert whys and all("runs only on" in w for w in whys), (i, whys)


# An entry that requires a GPU is never sent to the VM, which has none, and one that runs only on a
# machine the person adds stays there.
@pytest.mark.parametrize("system", WITH_VM)
def test_the_vm_is_not_offered_what_it_cannot_hold(monkeypatch, system):
    pretend(monkeypatch, system)
    m = next(m for m in manifests().values() if vm_session.wanted(m))
    gpu = m.model_copy(update={"compute": m.compute.model_copy(update={"gpu": "required"})})
    assert vm_session.wanted(m) and not vm_session.wanted(gpu)
    assert not local_vm.holds(registry.get("artex").manifest)
