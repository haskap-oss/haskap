# tests/entries/test_install_queue.py
# Purpose: Checks installing catalog entries after setup: each entry's size in words from the
#   measured estimates (config/entry-sizes.json, with the day it was measured; unknown said so);
#   the Catalog's install queue (harness.entries.install_queue): one install at a time in the
#   order asked, its phase and percent, an error in plain words that Try again queues anew, and no
#   install without room on this computer (refused with the numbers); the installer's own progress
#   (install.reporting); a skill pack whose source is not fetched is not installed; and
#   `./setup.sh install entry:<id>` / `entries:popular` (what a default setup installs) /
#   `entries:all`, which keep what is installed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import time

import pytest

from harness.entries import install, install_queue, registry, sizes, upstream
from tests.support.install_standin import InstallStandIn

GODOGEN, TYPST = "godogen", "typst"


# Waits until ``check()`` is true (at most ``timeout`` seconds). Returns: its last value.
def _until(check, timeout: float = 20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = check()
        if got:
            return got
        time.sleep(0.02)
    return check()


def test_sizes_are_said_as_a_person_reads_them():
    assert sizes.words(2_134_000_000) == "about 2.1 GB"
    assert sizes.words(340_200_000) == "about 340 MB"
    assert sizes.words(12_000) == "under 1 MB"
    assert sizes.words(None) == ""
    assert sizes.amount(1_240_000_000) == "1.24 GB"


def test_the_checkout_s_estimates_cover_every_entry_with_the_day_measured():
    d = json.loads(sizes.DATA.read_text(encoding="utf-8"))
    assert d["measured"] and d["entries"]
    listed = set(registry.entries())
    assert listed <= set(d["entries"]), listed - set(d["entries"])
    for i, row in d["entries"].items():
        # Every card says a size, so every entry is measured before it ships
        # (scripts/entry_sizes.py).
        assert row["bytes"] and row["basis"] in ("measured", "earlier-pin") and row["measured"], i
    # (godogen with its pinned tools and Tripo CLI: measured. Its generators' weights are further
    # downloads its page asks about, install.optional_data.)
    assert sizes.estimate("godogen")["words"] == "about 3.9 GB"


# An entry whose appliance a machine's own Docker runs (ARTEX): what its images take there is beside
# its size, never in it, so this computer is not asked for room it does not need.
def test_an_appliance_s_images_are_sized_on_its_machine_apart():
    rows = json.loads(sizes.DATA.read_text())["entries"]
    for e in registry.entries().values():
        assert bool(e.manifest.sandbox.appliance) == bool(rows[e.id].get("machine")), e.id
    got = sizes.estimate("artex")
    assert got["words"] == "about 23 MB" and got["machine_words"] == "about 9.5 GB"
    assert got["bytes"] == rows["artex"]["bytes"] < got["machine_bytes"]
    assert "machine_words" not in sizes.estimate("godogen")


def test_an_unknown_size_says_why(tmp_path, monkeypatch):
    InstallStandIn(monkeypatch, tmp_path, [], sizes_of={"zaproxy": {
        "bytes": None, "basis": "unknown", "why": "Its lockfile pins hashes, not sizes."}})
    got = sizes.estimate("zaproxy")
    assert got["bytes"] is None and not got["known"] and got["words"] == ""
    assert got["why"] == "Its lockfile pins hashes, not sizes."


def test_one_install_at_a_time_in_order_with_its_progress(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, [GODOGEN, TYPST])
    st, first = install_queue.request(GODOGEN)
    assert st == 202 and first["state"] in ("queued", "installing")
    assert first["size"] == "about 2.1 GB"
    # The queue's own thread takes the first one; until it has, the first is still next (1) and
    # the second is after it (2).
    assert _until(lambda: install_queue.view(GODOGEN)["state"] == "installing")
    st, second = install_queue.request(TYPST)
    assert st == 202 and second["state"] == "queued" and second["position"] == 1
    # Asking again for one under way queues nothing new.
    assert install_queue.request(GODOGEN)[0] == 200
    going = _until(lambda: (v := install_queue.view(GODOGEN)) and v["percent"] == 40 and v)
    assert going["state"] == "installing" and going["phase"] == "Installing its Python packages"
    assert install_queue.view(TYPST)["state"] == "queued"
    assert install_queue.view(TYPST)["phase"] == "Waiting for the install before it"
    assert s.started == [GODOGEN]
    s.release(GODOGEN)
    assert _until(lambda: install_queue.view(GODOGEN)["state"] == "installed")
    assert _until(lambda: s.started == [GODOGEN, TYPST])
    s.release(TYPST)
    assert install_queue.INSTALLS.wait(20)
    assert install_queue.view(TYPST)["state"] == "installed"
    e = registry.get(GODOGEN)
    assert install_queue.state_of(e)["installed"] is True
    # Installed: there is nothing to queue.
    assert install_queue.request(GODOGEN) == (200, {"entry": GODOGEN, "name": "Godogen",
                                                   "state": "installed"})


def test_a_failure_is_said_in_plain_words_and_try_again_queues_it_anew(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, [GODOGEN])
    install_queue.request(GODOGEN)
    _until(lambda: s.started)
    s.fail(GODOGEN, "refused: https://example.org/godot.zip could not be downloaded: timed out")
    assert _until(lambda: install_queue.view(GODOGEN)["state"] == "failed")
    v = install_queue.view(GODOGEN)
    assert v["error"] == ("Godogen could not be installed: https://example.org/godot.zip could "
                          "not be downloaded: timed out.")
    assert install_queue.state_of(registry.get(GODOGEN))["state"] == "failed"
    st, _again = install_queue.request(GODOGEN)
    assert st == 202
    assert install_queue.INSTALLS.wait(20)
    assert install_queue.view(GODOGEN)["state"] == "installed" and s.started == [GODOGEN] * 2


def test_no_install_without_room_said_with_the_numbers(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, [GODOGEN], free=1_200_000_000)
    st, body = install_queue.request(GODOGEN)
    assert st == 409 and not s.started and install_queue.view(GODOGEN) is None
    assert body["error"] == ("Not enough free disk space to install Godogen (about 2.1 GB): it "
                             "needs 3.70 GB free (its size, room to unpack, and 1 GB to spare), "
                             "and this computer has 1.20 GB free. Free some space, then try "
                             "again.")


def test_the_room_check_counts_the_installs_waiting_first(tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, [GODOGEN, TYPST], free=5_000_000_000)
    assert install_queue.request(GODOGEN)[0] == 202
    st, body = install_queue.request(TYPST)
    assert st == 409 and "with the 1 entry waiting before it" in body["error"]
    s.release_all()
    assert install_queue.INSTALLS.wait(20)


def test_the_installer_says_its_phase_and_a_download_s_bytes(tmp_path, monkeypatch):
    # A pip-venv installation, its methods replaced so nothing is downloaded or run.
    e = registry.get("bandit")
    monkeypatch.setattr(install, "installed", lambda entry: None)
    monkeypatch.setattr(registry.Entry, "source_refusal", lambda self: "")
    # Its pinned source is taken as fetched, so a checkout without it fetches nothing.
    monkeypatch.setattr(upstream, "missing_source", lambda root: False)
    monkeypatch.setattr(install, "METHODS", {**install.METHODS, "pip-venv": lambda entry, **kw:
                                             (install._say("", 50, 100), "made")[1]})
    told = []
    with install.reporting(lambda *a: told.append(a)):
        assert install.install(e).startswith("made")
    assert ("Installing its Python packages", 0, 0) in told and ("", 50, 100) in told
    # Outside reporting, nothing is told and nothing fails.
    install._say("Building it")


def test_a_skill_pack_whose_source_is_not_fetched_is_not_installed(tmp_path):
    e = registry.get("superpowers")
    folder = tmp_path / "superpowers"
    folder.mkdir()
    from harness.entries import upstream

    (folder / upstream.RECORD).write_text("{}", encoding="utf-8")
    fake = registry.Entry(manifest=e.manifest, adapter_dir=e.adapter_dir, source_dir=folder)
    assert install.installed(fake) is None
    (folder / "SKILL.md").write_text("# a skill\n", encoding="utf-8")
    assert install.installed(fake) == folder


# ----------------------------------------------------------------- ./setup.sh install entry:<id>

def _setup(*names, capsys):
    from harness import setup_cli

    args = type("A", (), {"names": list(names), "wait": 0})()
    status = setup_cli.cmd_install(args)
    return status, capsys.readouterr().out


def test_setup_installs_one_entry_and_keeps_an_installed_one(tmp_path, monkeypatch, capsys):
    s = InstallStandIn(monkeypatch, tmp_path, [GODOGEN])
    s.release(GODOGEN)
    status, out = _setup("entry:godogen", "entry:typst", capsys=capsys)
    assert status == 0 and s.started == [GODOGEN], out
    assert "Godogen (about 2.1 GB) ..." in out and "Godogen installed (stand-in)" in out
    assert "Typst: installed as pinned" in out


def test_setup_installs_every_entry_not_installed_yet(tmp_path, monkeypatch, capsys):
    s = InstallStandIn(monkeypatch, tmp_path, [GODOGEN, TYPST])
    s.release_all()
    status, out = _setup("entries:all", capsys=capsys)
    assert status == 0 and sorted(s.started) == sorted([GODOGEN, TYPST]), out
    kept = len(registry.entries()) - 2
    assert f"Installing 2 catalog entries not installed yet (about 4.2 GB in all; {kept} " \
           "already installed are kept):" in out
    assert "Installed 2 of 2." in out


def test_setup_refuses_an_entry_without_room_and_an_unknown_one(tmp_path, monkeypatch, capsys):
    s = InstallStandIn(monkeypatch, tmp_path, [GODOGEN], free=10 << 20)
    status, out = _setup("entry:godogen", "entry:no-such", capsys=capsys)
    assert status == 1 and not s.started
    assert "Not enough free disk space to install Godogen" in out
    assert "no-such: there is no such catalog entry" in out


def test_setup_names_are_checked(capsys):
    from harness import setup_cli

    assert setup_cli._install_name("entry:godogen") == "entry:godogen"
    assert setup_cli._install_name("entries:all") == "entries:all"
    assert setup_cli._install_name("chrome") == "chrome"
    import argparse

    with pytest.raises(argparse.ArgumentTypeError, match="entry:<id>"):
        setup_cli._install_name("entry:")


def test_setup_says_which_entries_it_installs_and_how_to_add_the_others(tmp_path, monkeypatch):
    from harness import setup_cli, setup_sizes

    InstallStandIn(monkeypatch, tmp_path, [GODOGEN])
    said = setup_cli.entries_note()
    listed = registry.entries()
    n, popular = len(listed), len(setup_sizes.popular(listed))
    assert said.startswith(f"Catalog entries: {n - 1} of {n} installed. Setup installs {popular} "
                           "of them (hand-picked across the catalog's shelves, with those "
                           "Haskap's own agents need)")
    assert "./setup.sh install entry:<id>" in said and "entries:all for every one (about 58" in said
    said = setup_cli.entries_note(required_only=True)
    assert "With --required-only setup installs none of them (./setup.sh install " \
           f"entries:popular installs {popular}, hand-picked across the catalog's shelves, with " \
           "those Haskap's own agents need)" in said


# `entries:popular` (what a default ./setup.sh installs) installs only the popular entries not
# installed yet, says how many and their total size first, counts each as it starts, and keeps
# the ones already installed.
def test_setup_installs_the_popular_entries_and_keeps_installed_ones(tmp_path, monkeypatch,
                                                                     capsys):
    from harness import setup_sizes
    from harness.entries import upstream

    # No pinned source is missing: none is fetched for an agent's skill.
    monkeypatch.setattr(upstream, "missing_source", lambda root: False)
    listed = registry.entries()
    popular = setup_sizes.popular(listed)
    unpopular = next(i for i in listed if i not in popular)
    missing = [popular[0], popular[1], unpopular]
    s = InstallStandIn(monkeypatch, tmp_path, missing)
    s.release_all()
    status, out = _setup("entries:popular", capsys=capsys)
    assert status == 0 and s.started == popular[:2], out
    kept = len(popular) - 2
    assert "Installing 2 of the catalog entries setup installs by default and those Haskap's own " \
           "agents need, " \
           f"not installed yet (about 4.2 GB in all; {kept} already installed are kept; the others install from the Catalog):" in out
    first = listed[popular[0]].manifest.name
    assert f"  1 of 2: {first} (about 2.1 GB) ..." in out and "Installed 2 of 2." in out
    assert unpopular not in s.started


def test_a_crash_outside_the_installer_fails_the_job_and_the_next_one_still_installs(
        tmp_path, monkeypatch):
    s = InstallStandIn(monkeypatch, tmp_path, [GODOGEN, TYPST], free=50_000_000_000)
    real = sizes.room_problem
    calls = []

    # The room check fails once on its own (a disk that cannot be read), before the installer.
    def flaky(ids, names, ahead=None):
        # Only the worker's check passes no ``ahead``.
        if ahead is None and not calls:
            calls.append(ids)
            raise OSError("disk unreadable")
        return real(ids, names, ahead=ahead or ())

    monkeypatch.setattr(sizes, "room_problem", flaky)
    assert install_queue.request(GODOGEN)[0] == 202
    assert install_queue.request(TYPST)[0] == 202
    # Godogen's own turn: the check raises. It must end failed, not stay installing.
    assert _until(lambda: install_queue.view(GODOGEN)["state"] == "failed")
    s.release_all()
    assert _until(lambda: install_queue.view(TYPST)["state"] == "installed")
