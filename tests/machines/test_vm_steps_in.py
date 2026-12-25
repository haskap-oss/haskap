# tests/machines/test_vm_steps_in.py
# Purpose: What a run does on a Mac or Windows PC for an entry that has a build there, checked on
#   Linux with a pretended system and VM (harness.entries.run._in_linux_vm): with parts older than
#   its pin, or a native sandbox that fails, it runs in the Linux VM where that is set up and can
#   take it; what the VM cannot take, or cannot start or install, runs here with a plain notice,
#   and is refused only when nothing could hold it. Also what is then offered to install.
# Used by: pytest.

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from harness.entries import install, install_queue, registry, run, support
from harness.entries.refusals import EntryRefused
from harness.machines import vm_session
from tests.support.pretend_system import entry, pretend

SYSTEMS = ("darwin-arm64", "windows-x64")


# Has the catalog's ``entry_id`` be one whose Mac and Windows parts were made for an older pin.
def _older(monkeypatch, entry_id: str):
    from dataclasses import replace

    e = entry(entry_id)
    e = replace(e, manifest=e.manifest.model_copy(update={
        "upstream": e.manifest.upstream.model_copy(update={"other_systems": "0" * 12})}))
    real = registry.get
    monkeypatch.setattr(registry, "get",
                        lambda i, base=None: e if i == entry_id else real(i, base))
    return e


# Asks for a run of ``entry_id``: what the VM is asked to do stands in ``vm`` (its session's calls,
# or an error it raises); the run itself is only noted. Returns: (what came back, its events, the
# session's calls).
def _ask(monkeypatch, entry_id: str, *, opens=None, installs=None, **more):
    calls, events = [], []

    def installed(e, said=None):
        calls.append(("installed", e.id))
        if installs:
            raise installs

    @contextlib.contextmanager
    def session():
        if opens:
            raise opens
        yield SimpleNamespace(installed=installed,
                              pack_installed=lambda p, said=None: calls.append(("pack", p.id)))

    monkeypatch.setattr(vm_session, "open_session", session)
    monkeypatch.setattr(run, "run_entry", lambda **asked: calls.append("ran") or asked["_vm"])
    e = registry.get(entry_id)
    got = run._in_linux_vm({"entry_id": entry_id, "entry_point_id": e.manifest.entry_points[0].id,
                            "connection": "api_key", "model": "anthropic/m", "base": None,
                            "on_event": events.append, **more})
    return got, [(x["control"], x["reason"]) for x in events], calls


@pytest.mark.parametrize("system", SYSTEMS)
def test_an_older_entry_runs_in_the_vm(monkeypatch, system):
    pretend(monkeypatch, system)
    assert _ask(monkeypatch, "ruff") == (None, [], [])
    e = _older(monkeypatch, "ruff")
    got, events, calls = _ask(monkeypatch, "ruff")
    assert got is not None and calls == [("installed", "ruff"), "ran"]
    assert events[0][0] == "linux_vm" and "has not been checked on" in events[0][1]
    assert "Linux VM" in events[0][1] and len(events) == 1
    # Nothing of it is asked for on this computer when it is not installed here yet.
    monkeypatch.setattr(install, "installed", lambda _e: None)
    assert install.ready_in_linux_vm(e) and not install.removable(e)
    assert install_queue.state_of(e)["state"] == "in_vm"
    # Installed here before, it can still be removed.
    monkeypatch.setattr(install, "installed", lambda _e: object())
    assert not install.ready_in_linux_vm(e) and install.removable(e)
    assert install_queue.state_of(e)["state"] == "installed"


# Without the VM, with one that does not start or cannot install it, and for what only this
# computer gives, it runs here and says that its version has not been checked.
@pytest.mark.parametrize("system", SYSTEMS)
@pytest.mark.parametrize("case", ["no VM", "does not start", "does not install", "a team",
                                  "a second connection"])
def test_an_older_entry_still_runs_here(monkeypatch, system, case):
    state = pretend(monkeypatch, system)
    _older(monkeypatch, "ruff")
    state["ready"] = case != "no VM"
    refused = vm_session.VmRefused("no room")
    got, events, calls = _ask(
        monkeypatch, "ruff", opens=refused if case == "does not start" else None,
        installs=refused if case == "does not install" else None,
        **({"team": object()} if case == "a team" else {}),
        **({"second": ("p", "m")} if case == "a second connection" else {}))
    assert got is None and "ran" not in calls
    assert events[-1][0] == "unchecked_version" and "still runs here" in events[-1][1]
    assert ("set up the Linux VM" in events[-1][1]) == (case == "no VM")
    assert any("no room" in why for _c, why in events) == case.startswith("does not")


# A pack whose host is older goes there with it, installed there first.
def test_a_pack_goes_with_its_older_host(monkeypatch):
    from harness.entries import packs

    pretend(monkeypatch, "windows-x64")
    host = _older(monkeypatch, "opencode")
    monkeypatch.setattr(packs, "choose_host", lambda *a, **k: host)
    pack = next(e.id for e in registry.entries().values() if e.manifest.kind == "skill-pack"
                and vm_session.local_vm.holds(e.manifest) and "windows-x64" in e.manifest.platforms
                and not vm_session.wanted(e.manifest))
    got, events, calls = _ask(monkeypatch, pack)
    assert got is not None and calls == [("pack", pack), ("installed", "opencode"), "ran"]
    assert host.manifest.name in events[0][1]


# The native sandbox failed its checks: the VM runs it whoever asks, and when that VM cannot start
# there is nothing left to run it on, which is said with the VM's own reason.
@pytest.mark.parametrize("system", SYSTEMS)
def test_a_failed_native_sandbox_runs_it_in_the_vm(monkeypatch, system):
    state = pretend(monkeypatch, system)
    for name in ("mac_readiness", "windows_readiness"):
        monkeypatch.setattr(support, name, lambda: "runs only behind a sandbox that failed")
    got, events, calls = _ask(monkeypatch, "ruff")
    assert got is not None and calls == ["ran"]
    assert "a sandbox that failed: it runs in" in events[0][1]
    with pytest.raises(EntryRefused, match="no room"):
        _ask(monkeypatch, "ruff", opens=vm_session.VmRefused("no room"))
    # Without the VM the run goes on to its own refusal.
    state["ready"] = False
    assert _ask(monkeypatch, "ruff")[0] is None
    assert "a sandbox that failed" in support.here_refusal(entry("ruff").manifest, "api_key")
