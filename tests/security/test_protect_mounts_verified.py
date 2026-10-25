# tests/security/test_protect_mounts_verified.py
# Purpose: Checks that the protection helper reports a protected input as protected only
#   when the mount table shows it so after its mounts: mounts that landed elsewhere (a
#   folder swapped for a link between the check and the mount) are an error; and that
#   it finds and protects every other place that shows the same file
#   (harness.runtime.protect_mounts.protect).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The race itself cannot be timed reliably here, so mount(2) is replaced by no-ops (the
# mounts went somewhere else) and the mount table by what the kernel would then show.
# tests/security/test_protected_inputs_fs.py runs the helper for real in a sandbox.

from __future__ import annotations

import os

import pytest

from harness.runtime import protect_mounts as pm


# Provides a workspace holding data/input.csv under an allowed place, with mount(2) and the
# read-only change replaced by no-ops; returns (allowed, workspace, target); function scope.
@pytest.fixture
def world(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "input.csv").write_text("a,b\n")
    monkeypatch.setattr(pm, "_bind", lambda path, *, recursive: None)
    monkeypatch.setattr(pm, "_read_only", lambda path, *, recursive: None)
    monkeypatch.setattr(pm, "_mount_rows", list)
    target = os.path.realpath(ws / "data" / "input.csv")
    return str(tmp_path), str(ws), target


# Mounts that are not at the checked places in the mount table: an error, and the input
# is not reported as protected.
def test_mounts_that_landed_elsewhere_are_an_error(world, monkeypatch):
    allowed, ws, _target = world
    monkeypatch.setattr(pm, "_mounted_now", lambda: {"/elsewhere/input.csv": "ro"})
    out = pm.protect([[ws, "data/input.csv"]], [allowed], set())
    assert out.get("error"), out
    assert out["protected"] == []


# A writable mount at the target is an error too; mounts where they were made, the target
# read-only, report it as protected.
def test_only_a_read_only_mount_at_the_checked_place_counts(world, monkeypatch):
    allowed, ws, target = world
    folder = os.path.dirname(target)
    monkeypatch.setattr(pm, "_mounted_now", lambda: {folder: "rw", target: "rw,nosuid"})
    assert pm.protect([[ws, "data/input.csv"]], [allowed], set()).get("error")
    monkeypatch.setattr(pm, "_mounted_now", lambda: {folder: "rw", target: "ro,nosuid"})
    out = pm.protect([[ws, "data/input.csv"]], [allowed], set())
    assert not out.get("error") and out["protected"] == [[ws, "data/input.csv", target]]


# The same file shown at a second place (a mount of the same filesystem whose shown folder
# holds the workspace): found by device and inode, and made read-only from its own mount
# point, its folders included; a place where a mount over part of the way shows another
# file is not taken for it. (A hard link stands in for the second mount here.)
def test_every_other_place_that_shows_the_file_is_made_read_only(world, monkeypatch):
    allowed, ws, target = world
    other = os.path.join(allowed, "other")
    os.makedirs(os.path.join(other, "data"))
    os.link(target, os.path.join(other, "data", "input.csv"))
    elsewhere = os.path.join(allowed, "elsewhere")
    os.makedirs(os.path.join(elsewhere, "data"))
    with open(os.path.join(elsewhere, "data", "input.csv"), "w") as f:
        f.write("another file\n")
    rows = [(ws, "8:1", "/host/ws", "rw"), (other, "8:1", "/host/ws", "rw"),
            (elsewhere, "8:1", "/host/ws", "rw"), (os.path.dirname(target), "8:1", "/host/ws/data", "rw"),
            (target, "8:1", "/host/ws/data/input.csv", "ro")]
    monkeypatch.setattr(pm, "_mount_rows", lambda: rows)
    bound: list[str] = []
    monkeypatch.setattr(pm, "_bind", lambda path, *, recursive: bound.append(path))
    alias = os.path.join(other, "data", "input.csv")
    table = {p: "rw" for p in (ws, other, elsewhere, os.path.dirname(target),
                               os.path.dirname(alias))}
    monkeypatch.setattr(pm, "_mounted_now", lambda: {**table, target: "ro", alias: "ro"})
    out = pm.protect([[ws, "data/input.csv"]], [allowed], {ws, other, elsewhere})
    assert not out.get("error"), out
    assert out["protected"] == [[ws, "data/input.csv", target]]
    assert alias in bound and os.path.dirname(alias) in bound, bound
    assert not any(p.startswith(elsewhere) for p in bound), bound
    assert [alias, ws] in out["owners"] and [os.path.dirname(alias), ws] in out["owners"], out
    # Not read-only there after its mounts: an error, never reported as protected.
    monkeypatch.setattr(pm, "_mounted_now", lambda: {**table, target: "ro", alias: "rw"})
    out = pm.protect([[ws, "data/input.csv"]], [allowed], {ws, other, elsewhere})
    assert out.get("error") and out["protected"] == [], out
