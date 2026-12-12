# tests/entries/test_entry_uninstall.py
# Purpose: Checks uninstalling a catalog entry (Uninstall on its card and in View workflow):
#   the installer (harness.entries.install.uninstall) removes only the entry's own folder under
#   toolchains/entries/<id>/ and its data files nothing else uses, never its pinned source,
#   another entry's installation, a shared data file or a link's target, and refuses an entry
#   whose installation is not its own (a binary, a skill pack); the queue
#   (harness.entries.install_queue.uninstall) refuses while it is being installed or a running
#   run uses it (harness.ui.entries_routes.runs_using, which says which run), then its card says
#   Not installed and Install installs it again; POST /api/catalog/<id>/uninstall answers so; and
#   what View workflow says under its Risk row (entries_routes.risk_about).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every installation here is a test's own (a test toolchains folder, or the stand-in's in
# tests/support/install_standin.py): nothing installed on this computer is removed.

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import install, install_queue, registry, upstream
from harness.entries.tiers import risk_tier
from harness.runtime import toolchains
from harness.runtime.toolchain_install import InstallError
from harness.ui import entries_routes
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.support.install_standin import INSTALL_BYTES, InstallStandIn

GODOGEN = "godogen"
TIER_CODE = re.compile(r"\bR[0-3]\b")


# Waits until ``check()`` is true (at most ``timeout`` seconds). Returns: its last value.
def _until(check, timeout: float = 20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = check()
        if got:
            return got
        time.sleep(0.02)
    return check()


# A checkout of two small entries (echo-agent and talk-agent, pip-venv, their sources in
# catalog_upstream/), installed into a test toolchains folder by writing what the installer
# writes (no packages are fetched), echo-agent's with a pinned data file linked from the shared
# data store. Returns: {"echo", "talk", "toolchains", "store_file", "src"}.
@pytest.fixture
def two_installed(tmp_path, monkeypatch):
    tc = tmp_path / "toolchains"
    monkeypatch.setattr(toolchains, "install_root", lambda: tc)
    co = tmp_path / "co"
    adapters = co / "adapters"
    ids = ["echo-agent", "talk-agent"]
    (adapters).mkdir(parents=True)
    (adapters / "index.yaml").write_text(yaml.safe_dump({"entries": ids}), encoding="utf-8")
    blob = b"model-bytes" * 100
    import hashlib

    sha = hashlib.sha256(blob).hexdigest()
    for i in ids:
        a = adapters / (i.replace("-", "_") + "_adapter")
        a.mkdir()
        data = _m(id=i, name=i.replace("-", " ").capitalize(),
                  source={"path": f"catalog_upstream/{i}"})
        if i == "echo-agent":
            data["install"]["data"] = [{"url": "https://example.org/m/model.bin", "sha256": sha,
                                        "size": len(blob), "unpack": "file", "to": "model.bin"}]
        (a / "manifest.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        (a / "requirements.lock").write_text("echodep==1.0 --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")
        src = co / "catalog_upstream" / i
        src.mkdir(parents=True)
        (src / "main.py").write_text("print('hi')\n", encoding="utf-8")
        upstream.write_record(src, repo=f"https://github.com/example/{i}", commit=COMMIT,
                              tag="v1", licence="MIT", imported="2026-11-13")
    found = registry.entries(co)
    store = install.data_store()
    store.mkdir(parents=True)
    kept = store / sha
    kept.write_bytes(blob)
    kept.chmod(0o444)
    for i in ids:
        dest = install.install_dir(found[i])
        (dest / "venv" / "lib").mkdir(parents=True)
        (dest / "venv" / "lib" / "dep.py").write_text("VALUE = 1\n", encoding="utf-8")
        if i == "echo-agent":
            os.link(kept, dest / "model.bin")
            # A folder unpacked without write permission (as a tar may make one).
            (dest / "ro").mkdir()
            (dest / "ro" / "f").write_text("x", encoding="utf-8")
            (dest / "ro").chmod(0o555)
        install._write_marker(found[i], dest, {})
    assert all(install.installed(found[i]) is not None for i in ids)
    return {"echo": found["echo-agent"], "talk": found["talk-agent"], "toolchains": tc,
            "store_file": kept, "src": co / "catalog_upstream" / "echo-agent"}


def test_uninstall_removes_only_the_entry_s_own_installation(two_installed):
    w = two_installed
    echo_folder = install.install_dir(w["echo"]).parent
    # Another pin of it, left from before, goes too.
    (echo_folder / "older-pin").mkdir()
    removed = install.uninstall(w["echo"])
    assert removed == echo_folder and not echo_folder.exists()
    assert install.installed(w["echo"]) is None
    # Nothing beside it: the other entry, its pinned source, nothing renamed aside left over.
    assert install.installed(w["talk"]) is not None
    assert (w["src"] / "main.py").is_file() and not upstream.missing_source(w["src"])
    # Its lock file stays (as _replace leaves it): removing it under a waiting process is unsafe.
    assert sorted(p.name for p in (w["toolchains"] / "entries").iterdir()) == [
        ".data", ".lock-echo-agent", "talk-agent"]
    # Its data file, which nothing links any more and no other entry pins, goes from the store.
    assert not w["store_file"].exists()
    # Uninstalling it again removes nothing and says so.
    assert install.uninstall(w["echo"]) is None


def test_a_data_file_another_installation_links_is_kept(two_installed):
    w = two_installed
    talk = install.install_dir(w["talk"])
    os.link(w["store_file"], talk / "model-copy.bin")
    install.uninstall(w["echo"])
    assert w["store_file"].is_file() and (talk / "model-copy.bin").is_file()


def test_a_link_in_place_of_its_folder_is_refused_and_its_target_kept(two_installed, tmp_path):
    w = two_installed
    folder = install.install_dir(w["echo"]).parent
    elsewhere = tmp_path / "elsewhere"
    folder.rename(elsewhere)
    folder.symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(InstallError, match="not where"):
        install.uninstall(w["echo"])
    assert (elsewhere / install.install_dir(w["echo"]).name / install.MARKER).is_file()


def test_its_pinned_source_is_never_removed(two_installed, monkeypatch):
    w = two_installed
    # An installation folder that is its pinned source (as a skill pack's is) is refused.
    src_parent = w["src"].parent
    monkeypatch.setattr(install, "install_dir",
                        lambda e: src_parent / "entries" / e.id / "pin")
    (src_parent / "entries").mkdir()
    (src_parent / "entries" / "echo-agent").symlink_to(w["src"], target_is_directory=True)
    with pytest.raises(InstallError):
        install.uninstall(w["echo"])
    assert (w["src"] / "main.py").is_file()


def test_uninstall_waits_for_the_entry_lock_an_install_holds(two_installed):
    # _replace holds the entry's lock while it replaces the folder; an uninstall must wait for it
    # rather than remove the folder under it.
    w = two_installed
    folder = install.install_dir(w["echo"]).parent
    done = threading.Event()
    result = {}

    def uninstall_now():
        result["removed"] = install.uninstall(w["echo"])
        done.set()

    with install._entry_lock(w["echo"]):
        t = threading.Thread(target=uninstall_now, daemon=True)
        t.start()
        assert not done.wait(0.5)
        assert folder.is_dir() and install.installed(w["echo"]) is not None
    assert done.wait(10) and result["removed"] == folder
    assert not folder.exists()
    t.join(10)


@pytest.mark.parametrize("entry_id", ["claude-code", "explain-simply"])
def test_a_binary_or_a_skill_pack_is_not_uninstalled(entry_id, tmp_path, monkeypatch):
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "toolchains")
    e = registry.get(entry_id)
    assert e is not None and not install.removable(e)
    with pytest.raises(InstallError, match="keeps no installation of its own"):
        install.uninstall(e)
    st, body = install_queue.uninstall(entry_id, [])
    assert st == 409 and "can't be uninstalled here" in body["error"], body


def test_the_queue_uninstalls_then_installs_it_again(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, placed=[GODOGEN])
    folder = s.root / GODOGEN
    beside = s.place("godot-ai")
    e = registry.get(GODOGEN)
    assert entries_routes.card(e)["installed"] and entries_routes.card(e)["removable"]
    st, body = install_queue.uninstall(GODOGEN, [])
    assert st == 200 and body["state"] == "not_installed" and body["removed"], body
    assert body["size"]["words"] == "about 2.1 GB"
    assert not folder.exists() and (beside / "part").stat().st_size == INSTALL_BYTES
    card = entries_routes.card(e)
    assert not card["installed"] and card["install"] is None
    assert card["size"]["words"] == "about 2.1 GB"
    # Install again: queued anew, installed, and uninstalled again.
    st, job = install_queue.request(GODOGEN)
    assert st == 202, job
    s.release(GODOGEN)
    assert _until(lambda: (install_queue.view(GODOGEN) or {}).get("state") == "installed")
    assert entries_routes.card(e)["installed"] and s.started == [GODOGEN]
    assert install_queue.uninstall(GODOGEN, [])[0] == 200
    assert install_queue.view(GODOGEN) is None and not entries_routes.card(e)["installed"]


def test_the_queue_refuses_while_it_is_being_installed(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, [GODOGEN])
    try:
        assert install_queue.request(GODOGEN)[0] == 202
        assert _until(lambda: install_queue.view(GODOGEN)["state"] == "installing")
        st, body = install_queue.uninstall(GODOGEN, [])
        assert st == 409 and body["error"] == ("Godogen is being installed now. Uninstall it "
                                               "once that is done."), body
    finally:
        s.release_all()
        install_queue.INSTALLS.wait(10)


# A host run of Godogen that a live process drives (a stand-in process whose command line says
# `host` and the run's id, as `harness host` does), in ``state``'s host runs folder.
# Returns: the process (the test ends it).
def _running_host_run(state, run_id: str, goal: str) -> subprocess.Popen:
    d = Path(state.host_runs_root) / run_id / "host"
    d.mkdir(parents=True)
    (d / "run.json").write_text(json.dumps({"goal": goal, "started": "2026-11-19T10:00:00Z"}), encoding="utf-8")
    (d / "workflow.json").write_text(json.dumps({"name": "catalog", "nodes": [
        {"id": "task", "type": "task"},
        {"id": "run", "type": "entry", "entry": GODOGEN, "entry_point": "make-game"}]}), encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "host", run_id])
    (d / "live.json").write_text(json.dumps({"pid": proc.pid, "since": "2026-11-19T10:00:00Z"}), encoding="utf-8")
    return proc


def test_uninstall_is_refused_while_a_run_uses_it_saying_which(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, placed=[GODOGEN])
    state = SimpleNamespace(host_runs_root=tmp_path / "host-runs", roots=[])
    sent = []
    handler = SimpleNamespace(state=state, _json=lambda st, body: sent.append((st, body)))
    proc = _running_host_run(state, "hr-platformer", "Make a platformer")
    # A run that ended (no live process) does not hold it.
    ended = Path(state.host_runs_root) / "hr-old" / "host"
    ended.mkdir(parents=True)
    (ended / "workflow.json").write_text(json.dumps({"nodes": [{"type": "entry",
                                                                "entry": GODOGEN}]}), encoding="utf-8")
    try:
        using = entries_routes.runs_using(state, GODOGEN)
        assert using == [{"run_id": "hr-platformer", "title": "Make a platformer"}], using
        assert entries_routes.runs_using(state, "godot-ai") == []
        assert entries_routes.post(handler, f"/api/catalog/{GODOGEN}/uninstall", {})
        st, body = sent[-1]
        assert st == 409 and body["error"] == (
            "Godogen can't be uninstalled while the run “Make a platformer” uses it. "
            "Uninstall it once that run ends."), body
        assert (s.root / GODOGEN / "pin" / "part").is_file()
    finally:
        proc.kill()
        proc.wait()
    assert entries_routes.runs_using(state, GODOGEN) == []
    assert entries_routes.post(handler, f"/api/catalog/{GODOGEN}/uninstall", {})
    assert sent[-1][0] == 200 and sent[-1][1]["state"] == "not_installed", sent[-1]
    assert not (s.root / GODOGEN).exists()
    # The run's records stay.
    assert (Path(state.host_runs_root) / "hr-platformer" / "host" / "workflow.json").is_file()
    assert entries_routes.post(handler, "/api/catalog/no-such-entry/uninstall", {})
    assert sent[-1][0] == 404


def test_what_view_workflow_says_under_its_risk_word():
    said = {}
    for i, e in registry.entries().items():
        m = e.manifest
        text = entries_routes.risk_about(risk_tier(m), m.risk.reasons)
        said[i] = text
        assert text and not TIER_CODE.search(text), (i, text)
        assert not re.search(r"\(|\)|network\.\w|pack\.\w", text), (i, text)
        assert len(re.findall(r"[.!?](?:\s|$)", text)) <= 3, (i, text)
        assert not text.startswith(("Low", "Medium", "High", "Very high")), (i, text)
    # Its tier's words, then its own reasons (adapters/claude_code_adapter/manifest.yaml).
    assert said["claude-code"] == (
        "It works only in its sandbox on your files. Works in its sandbox on a copy of your "
        "project: every command it runs is checked first, and what it changes reaches your "
        "project only when you approve it. Its web searches and page reads go through Haskap's "
        "search and fetch, each recorded; its model requests go through Haskap's proxy.")
    assert said["gascity"] == (
        "It can change things outside its sandbox that you can undo. Several agents change a "
        "copy of the working copy at once; only their merged change is written back, and every "
        "command they run passes Haskap's check.")
    assert said["godogen"].startswith("It can change things outside its sandbox that you can "
                                      "undo. Its host runs Godot")
    assert "crates.io, npm and NuGet, whose" in said["godogen"]
