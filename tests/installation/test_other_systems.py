# tests/installation/test_other_systems.py
# Purpose: The record of the pin an entry's Mac and Windows parts were made for (a manifest's
#   upstream.other_systems) and the command that keeps it (scripts/other_systems.py): what it
#   writes, what it says waits, what an import says, what a manifest refuses, that an older
#   program of its own is accepted there, and that a person's own upgrade is not called older.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import shutil
from dataclasses import replace

import pytest

from harness.entries import install, local_pins, manifest, registry
from scripts import other_systems


# Returns: Entry ``entry_id`` with its manifest in a copy of its adapter's folder, read again.
def _copy(tmp_path, entry_id: str = "gstack"):
    e = registry.load_one(entry_id)
    path = tmp_path / "manifest.yaml"
    if not path.exists():
        shutil.copy(e.adapter_dir / "manifest.yaml", path)
    return replace(e, adapter_dir=tmp_path, manifest=manifest.load(path))


# Moves the pin in the copy's manifest, as whoever takes a new release does.
def _move(tmp_path, entry) -> None:
    path = tmp_path / "manifest.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace(
        f"commit: {entry.manifest.upstream.commit}", "commit: " + "a" * 40), encoding="utf-8")


# A moved pin leaves the other systems behind until the command records them: one system at a
# time, then all of them, which is one value again. Nothing else in the file changes.
def test_the_command_records_what_was_looked_at(tmp_path):
    e = _copy(tmp_path)
    old, own = e.manifest.upstream.short_pin, other_systems.platforms(e.manifest)
    assert not any(e.manifest.behind_on(p) for p in own)
    _move(tmp_path, e)
    before = (tmp_path / "manifest.yaml").read_text(encoding="utf-8")
    e = _copy(tmp_path)
    assert all(e.manifest.behind_on(p) for p in own) and not e.manifest.behind_on("linux-x64")
    lines = other_systems.waiting({"gstack": e}, {})
    assert len(lines) == len(own) and all(old in x and "a" * 12 in x for x in lines)
    macs = other_systems.checked(e, ("macos",))
    assert macs == [p for p in own if p.startswith("darwin-")]
    m = _copy(tmp_path).manifest
    assert [p for p in own if m.behind_on(p)] == [p for p in own if p.startswith("windows-")]
    other_systems.checked(_copy(tmp_path))
    e = _copy(tmp_path)
    assert e.manifest.upstream.other_systems == "a" * 12
    assert (tmp_path / "manifest.yaml").read_text(encoding="utf-8") == before.replace(
        f'other_systems: "{old}"', f'other_systems: "{"a" * 12}"')
    with pytest.raises(ValueError, match="no build for beos"):
        other_systems.checked(e, ("beos",))


# A manifest that says nothing yet is given its line after its pin.
def test_a_manifest_without_the_line_is_given_it():
    text = "id: x\nupstream:\n  repo: r\n  commit: c\n  tag: v1\n  licence: MIT\nsource:\n  tag: no\n"
    assert other_systems.recorded(text, "c") == text.replace(
        "  tag: v1\n", '  tag: v1\n  other_systems: "c"\n')


# Importing a new pin says which systems' parts were made for the old one, and nothing when none
# were or the entry has no parts there.
def test_an_import_says_which_systems_need_looking_at(capsys):
    m = registry.load_one("gstack").manifest
    said = other_systems.moved(m, "a" * 12)
    assert all(p in said for p in other_systems.platforms(m)) and "checked gstack" in said
    assert other_systems.moved(m, m.upstream.short_pin) == ""
    from scripts import upstream_import

    upstream_import._other_systems("gstack", "a" * 12)
    assert said in capsys.readouterr().out
    upstream_import._other_systems("not-an-entry", "a" * 12)
    assert capsys.readouterr().out == ""


# Haskap's own tools older on a platform are listed by the version their block gives.
def test_an_older_tool_is_listed():
    decl = {"tool": {"version": "2", "darwin-arm64": {"version": "1"}, "win32-x64": {"url": "u"}}}
    assert other_systems.waiting({}, decl) == ["darwin-arm64: the tool tool is 1 there, 2 elsewhere"]


def test_a_record_names_only_macs_and_windows():
    up = registry.load_one("gstack").manifest.upstream.model_dump()
    with pytest.raises(ValueError, match="linux-x64"):
        manifest.Upstream.model_validate({**up, "other_systems": {"linux-x64": "a"}})
    assert manifest.Upstream.model_validate({**up, "other_systems": {"windows-x64": "a"}})


# Claude Code moved on Linux with an older build left for Macs: that build is the one its parts
# there were made for, so it runs there, while any other version is refused as before.
def test_an_older_program_runs_where_its_parts_were_made_for_it(monkeypatch):
    e = registry.load_one("claude-code")
    now = e.manifest.upstream.tag
    moved = replace(e, manifest=e.manifest.model_copy(update={
        "upstream": e.manifest.upstream.model_copy(update={"tag": "9.9.9", "other_systems": now})}))
    assert install.declared_version("claude-code") == now
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    assert moved.source_refusal() == "" and e.source_refusal() == ""
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    assert "9.9.9 is the version" in moved.source_refusal()


# A person's own upgrade carries the record along: what was up to date stays so, what was behind
# the shipped pin stays behind.
def test_a_persons_own_upgrade_is_not_called_older(monkeypatch):
    from harness.entries import upstream

    monkeypatch.setattr(upstream, "refusal", lambda src, commit: "")
    e = registry.load_one("gstack")
    rec = {"commit": "b" * 40, "tag": "v9"}
    assert local_pins._with(e, rec).manifest.upstream.other_systems == "b" * 12
    pin = e.manifest.upstream.short_pin
    mixed = replace(e, manifest=e.manifest.model_copy(update={
        "upstream": e.manifest.upstream.model_copy(
            update={"other_systems": {"darwin-arm64": pin, "windows-x64": "old"}})}))
    assert local_pins._with(mixed, rec).manifest.upstream.other_systems == {
        "darwin-arm64": "b" * 12, "windows-x64": "old"}
