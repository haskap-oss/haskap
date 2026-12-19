# tests/entries/test_licence_accept.py
# Purpose: Checks the licence an entry asks the person to accept before it is installed
#   (harness.entries.licence_accept, manifest install.accept; the Android SDK's): its text read
#   from the entry's pinned source and checked against the pinned sha256; Accept recording who,
#   when and the hash, privately in the entry's state; an install refused until then; a licence
#   that changed asked again; the entry's Setup showing it before and after it is installed; and
#   the Setup's Accept route taking only the text it showed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
import os
import stat
from types import SimpleNamespace

import pytest

from harness.entries import install, licence_accept, manifest, setup

TEXT = "Terms and Conditions\n\nThis is the SDK License Agreement.\n"
SHA = hashlib.sha256(TEXT.encode()).hexdigest()


def _entry(tmp_path, sha: str = SHA, text: str = TEXT, eid: str = "demo-sdk"):
    src = tmp_path / "nonfree_upstream" / eid
    src.mkdir(parents=True, exist_ok=True)
    # As its pinned bytes (text mode would end its lines with CRLF on Windows).
    (src / "TERMS.txt").write_bytes(text.encode())
    acc = manifest.Acceptance(title="Demo SDK License Agreement", file="TERMS.txt", sha256=sha)
    # (What an entry's Setup reads of its manifest before it is installed: its entry points,
    # for its services, its accounts and its home; it has none of them.)
    m = SimpleNamespace(id=eid, name="Demo SDK", install=SimpleNamespace(accept=acc),
                        nonfree_parts={}, entry_points=(), accounts=(),
                        sandbox=SimpleNamespace(home=None))
    return SimpleNamespace(id=eid, manifest=m, source_dir=src)


def test_nothing_is_accepted_until_the_person_accepts_the_pinned_text(tmp_path):
    e = _entry(tmp_path)
    assert licence_accept.text(e) == TEXT
    assert not licence_accept.accepted(e)
    with pytest.raises(licence_accept.NotAccepted, match="only once you accept Demo SDK"):
        licence_accept.require(e)
    st = licence_accept.status(e)
    assert st["accepted"] is False and st["changed"] is False and st["text"] == TEXT
    assert st["sha256"] == SHA and st["title"] == "Demo SDK License Agreement"


def test_accepting_records_who_when_and_the_hash_privately(tmp_path):
    e = _entry(tmp_path)
    with pytest.raises(licence_accept.NotAccepted, match="not the licence text pinned now"):
        licence_accept.accept(e, "0" * 64)
    assert not licence_accept.accepted(e)
    doc = licence_accept.accept(e, SHA, who="ray")
    assert licence_accept.accepted(e)
    licence_accept.require(e)
    path = licence_accept.record_path(e.id)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == doc and saved["sha256"] == SHA and saved["accepted_by"] == "ray"
    assert saved["accepted_at"].endswith("+00:00")
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    st = licence_accept.status(e)
    assert st["accepted"] and st["accepted_by"] == "ray" and st["accepted_at"] == saved["accepted_at"]
    # Without a name given, the account Haskap runs as.
    assert licence_accept.accept(e, SHA)["accepted_by"]


def test_a_changed_licence_is_asked_again(tmp_path):
    e = _entry(tmp_path, eid="changing-sdk")
    licence_accept.accept(e, SHA, who="ray")
    new_text = TEXT + "\n2. More terms.\n"
    e2 = _entry(tmp_path, sha=hashlib.sha256(new_text.encode()).hexdigest(), text=new_text,
                eid="changing-sdk")
    assert not licence_accept.accepted(e2)
    st = licence_accept.status(e2)
    assert st["changed"] is True and st["accepted"] is False and st["accepted_by"] == ""
    with pytest.raises(licence_accept.NotAccepted, match="again: it changed"):
        licence_accept.require(e2)


def test_a_text_that_is_not_the_pinned_one_cannot_be_accepted(tmp_path):
    e = _entry(tmp_path, eid="edited-sdk")
    (e.source_dir / "TERMS.txt").write_bytes((TEXT + "edited\n").encode())
    st = licence_accept.status(e)
    assert st["text"] == "" and "not the pinned text" in st["problem"]
    with pytest.raises(licence_accept.NotAccepted):
        licence_accept.accept(e, SHA)
    (e.source_dir / "TERMS.txt").unlink()
    assert "not here yet" in licence_accept.status(e)["problem"]


def test_an_install_is_refused_until_it_is_accepted(tmp_path, monkeypatch):
    e = _entry(tmp_path, eid="install-sdk")
    e.source_refusal = lambda: ""
    e.manifest.pack = None
    calls = []
    monkeypatch.setattr(install, "_restore_skills_source", lambda entry: calls.append(entry))
    with pytest.raises(install.InstallError, match="only once you accept"):
        install.install(e)
    assert calls == []


def test_its_setup_shows_the_licence_before_it_is_installed(tmp_path, monkeypatch):
    e = _entry(tmp_path, eid="setup-sdk")
    monkeypatch.setattr(setup, "_installed", lambda entry: False)
    s = setup.setup_of(e)
    assert s["installed"] is False and s["licence"]["text"] == TEXT
    # (Beside it, what every entry's Setup shows before it is installed: here no accounts, no
    # services and no home of its own.)
    assert s == {"installed": False, "licence": s["licence"], "accounts": [], "services": [],
                 "home": False}
    got = setup.accept_licence(e, SHA)
    assert got["accepted"] is True
    assert setup.setup_of(e)["licence"]["accepted"] is True


class _Handler:
    state = None

    def __init__(self):
        self.out = None

    def _json(self, status, doc):
        self.out = (status, doc)


# Android Skills' Setup, before it is installed: the Android SDK's licence (the vendor program it
# needs) and Accept, through the routes its page uses, also under the id it replaced; the catalog
# card says it asks for one.
def test_the_setup_routes_serve_the_licence_before_it_is_installed(monkeypatch):
    from harness.entries import registry
    from harness.ui import entries_routes
    from harness.ui import entry_setup_routes as r

    e = registry.get("android-skills")
    monkeypatch.setattr(setup, "_installed", lambda entry: False)
    h = _Handler()
    assert r.get(h, "/api/entries/android-sdk/setup", {}) and h.out[0] == 200
    assert r.get(h, "/api/entries/android-skills/setup", {}) and h.out[0] == 200
    lic = h.out[1]["setup"]["licence"]
    assert lic["accepted"] is False and "Android Software Development Kit" in lic["text"]
    assert entries_routes._licence_accept_of(e) == {
        "title": "Android Software Development Kit License Agreement", "accepted": False,
        "name": "Android SDK"}
    # Another entry that asks none has its Setup before it is installed too (every entry's is
    # read, installed or not), but no licence of it can be accepted there.
    assert r.get(h, "/api/entries/codeql/setup", {}) and h.out[0] == 200
    assert r.post(h, "/api/entries/codeql/licence/accept", {"sha256": "0" * 64})
    assert h.out[0] == 404
    assert r.post(h, "/api/entries/android-sdk/licence/accept", {"sha256": "0" * 64})
    assert h.out[0] == 400 and "not the licence text" in h.out[1]["error"]
    assert r.post(h, "/api/entries/android-skills/licence/accept", {"sha256": lic["sha256"]})
    assert h.out[0] == 200 and h.out[1]["licence"]["accepted"] is True
    assert entries_routes._licence_accept_of(e)["accepted"] is True


def test_a_manifest_s_acceptance_is_a_file_of_its_source_and_a_hash():
    with pytest.raises(ValueError):
        manifest.Acceptance(title="X", file="../TERMS.txt", sha256=SHA)
    with pytest.raises(ValueError):
        manifest.Acceptance(title="X", file="TERMS.txt", sha256="abc")
    with pytest.raises(ValueError):
        manifest.Acceptance(title=" ", file="TERMS.txt", sha256=SHA)
