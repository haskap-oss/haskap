# tests/machines/test_packs_in_the_vm.py
# Purpose: A run in this computer's Linux VM whose parts must be made there (harness.machines
#   .vm_session, vm_guest, harness.entries.run), checked on Linux with the guest's commands run in
#   this process: a skill pack is installed in the guest with its host, its brief, working copy and
#   optional data the guest's own; a licence accepted here holds there; an orchestrator's agent is
#   installed there when it is first asked for; and the run's accounts go as placeholders before
#   anything of the run does.
# Used by: pytest.

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import (
    install,
    licence_accept,
    optional_terms,
    packs,
    registry,
    run,
)
from harness.entries.refusals import EntryRefused
from harness.machines import local_vm, vm_guest, vm_session
from tests.support.pretend_system import entry, pretend


# A session whose guest is this process: vm_guest's commands run here, nothing shipped (what would
# be is in ``sent`` and ``back``).
class _Here(vm_session.Session):
    def __init__(self, monkeypatch, capsys):
        super().__init__(transport=object(), guest="PY")
        self.mp, self.capsys = monkeypatch, capsys
        self.asked, self.sent, self.back = [], [], []

    def _guest(self, *args, input=None, timeout=0):
        self.asked.append(args)
        self.mp.setattr(sys, "stdin", io.StringIO((input or b"").decode()))
        self.capsys.readouterr()
        assert vm_guest.main(list(args)) == 0
        return json.loads(self.capsys.readouterr().out.strip().splitlines()[-1])

    def push(self, paths):
        self.sent += [Path(p) for p in paths]

    def pull(self, paths):
        self.back += [Path(p) for p in paths]


@pytest.fixture
def here(monkeypatch, capsys, tmp_path):
    from harness import paths

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    return _Here(monkeypatch, capsys)


# The guest makes a pack's brief, working copy and checkout, and says what its later environments
# did; the brief names the guest's folders, and the working copy is brought back.
def test_a_packs_brief_working_copy_and_checkout_are_the_guests(here, monkeypatch, tmp_path):
    pack = registry.get("rust-anything")
    point, scratch = pack.manifest.entry_points[0], tmp_path / "s"
    made = []
    monkeypatch.setattr(packs, "skills", lambda p: made.append("skills") or ())
    monkeypatch.setattr(packs, "tools", lambda p: (Path("/guest/install"), ()))
    monkeypatch.setattr(packs, "prepare_workdir", lambda p, s: Path(s) / "copy")
    monkeypatch.setattr(packs, "brief", lambda p, o, w, pt: f"{pt.id}: {w} to {o}")
    monkeypatch.setattr(packs, "prepare_checkout", lambda p: made.append("checkout"))
    monkeypatch.setattr(run, "_pack_later_environments", lambda p, emit, machine="": emit(
        {"control": "environment"}))
    events = []
    brief, workdir = here.pack(pack, point, outputs_dir=tmp_path / "o", scratch=scratch,
                               checkout=True, said=events.append)
    assert brief == f"{point.id}: {scratch}/copy to {tmp_path}/o" and workdir == scratch / "copy"
    assert made == ["skills", "checkout"] and events == [{"control": "environment"}]
    assert here.sent == [scratch] and here.back == [scratch]
    # On a saved machine its checkout is not made, as none is from Linux.
    here.pack(pack, point, outputs_dir=tmp_path / "o", scratch=scratch, checkout=False)
    assert made == ["skills", "checkout", "skills"]
    # What the pack says stops the run in its own words.
    def refuse(p):
        raise ValueError("its tools are not there")

    monkeypatch.setattr(packs, "tools", refuse)
    with pytest.raises(ValueError, match="its tools are not there"):
        here.pack(pack, point, outputs_dir=tmp_path / "o", scratch=scratch, checkout=True)


# A licence the person accepted on their computer is accepted in the guest too, for exactly the
# text the entry pins, and never one they did not accept.
def test_an_accepted_licence_holds_in_the_guest(here, monkeypatch, tmp_path):
    e = next(e for e in registry.entries().values() if e.manifest.install.accept is not None)
    accepted = {"sha256": e.manifest.install.accept.sha256, "title": "t"}
    assert not licence_accept.accepted(e)
    here._accept(e)
    assert here.asked == []
    # (This process is the person's computer and the guest: the record the person's is read here,
    # the guest's written below.)
    monkeypatch.setattr(licence_accept, "accepted", lambda _e: True)
    monkeypatch.setattr(licence_accept, "record", lambda _e: accepted)
    here._accept(e)
    monkeypatch.undo()
    kept = json.loads((tmp_path / "state" / licence_accept.FOLDER / f"{e.id}.json").read_text())
    assert kept == accepted
    assert licence_accept.carry(e, {"sha256": "0" * 64}) is False
    assert licence_accept.carry(registry.get("jcode"), accepted) is False


# Its optional data: the VM's platform's, fetched in the VM once the person said yes on their own
# computer; never one for a GPU, nor one downloaded with their own account.
def test_optional_data_is_fetched_in_the_guest(monkeypatch, tmp_path):
    from harness import paths

    pretend(monkeypatch, "windows-x64")
    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(install, "nvidia_here", lambda: True)
    monkeypatch.setattr(install, "fetch_optional", lambda *a: pytest.fail("fetched on this PC"))
    pack, asked, events = entry("rust-anything"), [], []
    vm = SimpleNamespace(optional=lambda p, name="": asked.append(name) or (frozenset(), ""))
    checker = SimpleNamespace(run_dir=None)
    run._pack_first_use(pack, checker, events.append, "", vm)
    swift = [ev for ev in events if ev["set"].startswith("swift")]
    assert [ev["set"] for ev in swift] == ["swift-x64"] and swift[0]["fetched"] is False
    assert not any(asked)
    # Its Setup on Windows offers what the VM would fetch, and a yes there is taken.
    offered = [o["set"] for o in optional_terms.status(pack, run.FIRST_USE_ASK_BYTES)]
    assert "swift-x64" in offered and "swift-arm64" not in offered
    optional_terms.decide(pack, "swift-x64", "on")
    run._pack_first_use(pack, checker, events.append, "", vm)
    assert "swift-x64" in asked and events[-1]["fetched"] is True
    gated = SimpleNamespace(**{**dict(pack.manifest.install.optional_data["swift-x64"]),
                               "account": "huggingface"})
    other = SimpleNamespace(id="p", manifest=SimpleNamespace(
        name="P", install=SimpleNamespace(optional_data={"g": gated}), pack=None,
        compute=SimpleNamespace(gpu="none"), sandbox=SimpleNamespace(needs=())))
    asked.clear()
    run._pack_first_use(other, checker, events.append, "", vm)
    assert "never goes to its Linux VM" in events[-1]["reason"] and not any(asked)


# In a guest an orchestrator's agent is installed when its adapter first asks for it; anywhere else
# an agent that is not installed stays so.
def test_an_orchestrators_agent_is_installed_in_the_guest_when_asked_for(monkeypatch):
    done = []
    e = registry.get("claude-code")
    monkeypatch.setattr(install, "installed", lambda _e: Path("/there") if done else None)
    monkeypatch.setattr(install, "install", lambda _e: done.append(_e.id))
    monkeypatch.setattr(install, "_AT_NEED", [False])
    assert install.for_agent(e) is None and done == []
    install.install_at_need()
    assert install.for_agent(e) == Path("/there") and done == ["claude-code"]


# A run of a skill pack without a Windows build, on Windows with the VM set up: its accounts go
# first, then the pack and its host are installed in the guest, and nothing of either is asked of
# this PC.
def test_a_pack_without_a_windows_build_runs_whole_in_the_vm(monkeypatch, tmp_path):
    pretend(monkeypatch, "windows-x64")
    monkeypatch.setattr(registry, "get", lambda i, base=None: entry_of[i])
    entry_of = {i: entry_ for i, entry_ in
                ((i, _with_manifest(i)) for i in ("rust-anything", "claude-code", "codex"))}
    monkeypatch.setattr(packs, "hosts", lambda m, base=None: [entry_of["claude-code"]])
    for name in ("skills", "tools", "prepare_workdir", "brief", "prepare_checkout"):
        monkeypatch.setattr(packs, name, lambda *a, _n=name, **k: pytest.fail(f"{_n} on this PC"))
    monkeypatch.setattr(run, "_restore_missing_source", lambda e: pytest.fail("fetched here"))
    monkeypatch.setattr(run, "_keys_to", lambda vm, m, pack, emit: did.append(
        ("keys", m.id, pack.id if pack else "")))
    did = []

    # What the session is asked, in order; its host's install ends the test.
    class Vm:
        backend = None

        def pack_installed(self, pack, said=None):
            did.append(("pack installed", pack.id))

        def optional(self, pack, name=""):
            return frozenset(), ""

        def pack(self, pack, point, *, outputs_dir, scratch, checkout, said=None, project="", kept=None, here=None):
            did.append(("pack made", checkout))
            return "Port it.", None

        def installed(self, e, said=None):
            did.append(("installed", e.id))
            raise ValueError("stop here")

    task = tmp_path / "task.md"
    task.write_text("Port sum() to Rust.", encoding="utf-8")
    assert vm_session.wanted(entry_of["rust-anything"].manifest) == "runs only on Linux"
    with pytest.raises(EntryRefused, match="stop here"):
        run.run_entry("rust-anything", entry_of["rust-anything"].manifest.entry_points[0].id,
                      proxy_state=None, proxy_port=0, provider="anthropic",
                      workspace=tmp_path / "w", outputs_dir=tmp_path / "o",
                      scratch=tmp_path / "s", inputs={"task": task}, connection="api_key",
                      model="anthropic/m", checker=None, broker_path="", _vm=Vm())
    assert did == [("keys", "claude-code", "rust-anything"), ("pack installed", "rust-anything"),
                   ("pack made", True), ("installed", "claude-code")]
    briefed = (tmp_path / "s" / "pack-task.md").read_text(encoding="utf-8")
    assert briefed.startswith("Port it.") and "Port sum() to Rust." in briefed


# Returns: Entry ``i`` as the pretended system reads it, whatever registry.get is made to answer.
def _with_manifest(i: str):
    from dataclasses import replace

    from harness.entries import manifest as manifest_mod

    e = registry.entries()[i]
    return replace(e, manifest=manifest_mod.load(e.adapter_dir / "manifest.yaml"))


# The guest gives a pack's host the guest's own copy of its skills, never the paths of the computer
# the run belongs to.
def test_the_skills_in_the_guest_are_its_own(monkeypatch, tmp_path):
    monkeypatch.setattr(packs, "skills", lambda p: (("one", Path("/guest") / p.id),))
    monkeypatch.setattr(install, "installed", lambda e: tmp_path)
    data = {"entry": "claude-code", "entry_point": "change", "workspace": "w", "outputs_dir": "o",
            "scratch": "s", "connection": "api_key", "model": "m", "proxy_port": 1,
            "pack": "rust-anything", "skills": []}
    assert vm_guest.context_from(data).skills == (("one", Path("/guest/rust-anything")),)
    # Skills from the working copy were sent there and keep their place.
    data.update(pack="", skills=[["mine", "/w/skills/mine"]])
    assert vm_guest.context_from(data).skills == (("mine", Path("/w/skills/mine")),)


def test_the_vms_platform_is_linux_on_this_computers_processor(monkeypatch):
    for system, want in (("darwin-arm64", "linux-arm64"), ("windows-x64", "linux-x64")):
        pretend(monkeypatch, system)
        assert local_vm.guest_platform() == want
        assert vm_session.run_platform(entry("jcode").manifest) == want
