# tests/entries/test_steamcmd.py
# Purpose: Checks the SteamCMD entry (adapters/steamcmd_adapter, non-free: Valve's Steam
#   Subscriber Agreement, accepted in its Setup before it is installed): its source record is a
#   vendor terms record of that agreement's text (as Open Terms Archive recorded Valve's page);
#   it gives Game Dev Skills' steam-publish skill from that pack's source, at R3 with plain
#   reasons (uploads, and its self-update); Valve's
#   bootstrapper is pinned by sha256 (its 32-bit build on the computer's own 32-bit C library),
#   with Haskap's launcher and sign-in written at install; its
#   Steam folder (~/Steam and ~/.steam) is kept in Haskap's folder for it and bound read-write in
#   its host's jail, steamcmd on its PATH from its installation; its sign-in asks the account
#   name and leaves the password and Steam Guard code to SteamCMD's own prompts; Game Dev Skills
#   and Claude Code Game Studios use it as a companion; and, where it is installed, the real
#   jail starting the pinned 32-bit steamcmd from ~/Steam (offline: it
#   says it is checking for an update and cannot reach Valve; live, with
#   HASKAP_LIVE_PROVIDER_TESTS=1: `steamcmd +quit` updates itself from Valve through the run's
#   way out and exits 0).
# Used by: pytest (scripts/run_tests.py collects it). The jailed checks run where SteamCMD is
#   installed (`harness entries install steamcmd`, once its agreement is accepted) and a sandbox
#   can start; the acceptance is the person's, so the tests stand it in for themselves
#   (licence_accept.record), never write it. Nothing here signs in to Steam or uploads.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import (
    areas,
    broker,
    install,
    licence_accept,
    packs,
    registry,
    upstream,
)
from harness.entries import vendor_signins as accounts

ID = "steamcmd"
TERMS_URL = ("https://raw.githubusercontent.com/OpenTermsArchive/contrib-versions/"
             "70b40b5ea16f152a30f852587da7a5057a2fd2ab/Steam/Terms%20of%20Service.md")

# Its Linux form (Valve's 32-bit bootstrapper on the computer's own 32-bit C library): its
# sign-in script, its launch and what it gives a pack's host there. Its Windows form is checked
# by tests/platform/windows/test_windows_vendor_packs.py.
LINUX_ONLY = pytest.mark.skipif(sys.platform == "win32",
                                reason="SteamCMD's Linux form (its Windows form: "
                                       "test_windows_vendor_packs.py)")


def _e(entry_id: str = ID) -> registry.Entry:
    e = registry.get(entry_id)
    assert e is not None, f"{entry_id} is not listed in adapters/index.yaml"
    return e


# The person's acceptance of the Steam Subscriber Agreement, as its Setup records it (``ok``),
# or none: stood in for this test alone, never written.
@pytest.fixture
def accepted(monkeypatch):
    def set_(ok: bool = True) -> None:
        sha = _e().manifest.install.accept.sha256
        real = licence_accept.record
        monkeypatch.setattr(licence_accept, "record", lambda e: (
            ({"sha256": sha} if ok else None) if licence_accept.holder(e).id == ID
            else real(e)))
    set_()
    return set_


def test_it_is_non_free_under_the_steam_subscriber_agreement():
    e = _e()
    m = e.manifest
    assert areas.area(m) == areas.NON_FREE and m.shelf == "games"
    assert areas.licence_line(m) == "Steam Subscriber Agreement · non-free"
    assert "Does your plan cover this work?" in areas.question(m)
    assert m.upstream.kind == "vendor-terms"
    assert m.upstream.repo == TERMS_URL
    rec = upstream.read_record(e.source_dir)
    assert rec["kind"] == upstream.VENDOR_TERMS and rec["terms"]["extract"] == {"whole": True}
    assert rec["terms"]["url"] == TERMS_URL
    assert rec["terms"]["date"] == m.upstream.tag == "2026-09-10"
    assert rec["terms"]["sha256"] == m.install.accept.sha256
    assert m.upstream.licence_files == ("TERMS.txt",) and m.install.accept.file == "TERMS.txt"
    if not upstream.missing_source(e.source_dir):
        text = (e.source_dir / "TERMS.txt").read_text(encoding="utf-8")
        assert text.startswith("### STEAM® SUBSCRIBER AGREEMENT")
        assert "last updated on September 10, 2026" in text


def test_it_is_installed_only_once_the_agreement_is_accepted(accepted):
    accepted(False)
    with pytest.raises(licence_accept.NotAccepted, match="Steam Subscriber Agreement"):
        licence_accept.require(_e())
    accepted(True)
    licence_accept.require(_e())


def test_it_gives_steam_publish_at_r3_with_its_reasons():
    m = _e().manifest
    assert m.pack.skills_from == "gamedev-skills"
    assert [(s.name, s.path, s.risk) for s in m.pack.skills] == [
        ("steam-publish", "skills/workflows/steam-publish", "R3")]
    assert m.risk.tier == "R3"
    reasons = " ".join(m.risk.reasons)
    assert "updates itself" in reasons and "set a build live" in reasons
    assert "Steam Subscriber Agreement" in reasons
    assert packs.problems(_e()) == []


def test_its_bootstrapper_runtime_and_launcher_are_pinned():
    m = _e().manifest
    # (Its Windows bootstrapper is pinned and offered too: test_windows_vendor_packs.py.)
    assert set(m.install.release) == {"linux-x64", "windows-x64"}
    assert m.compute.platforms == ("linux-x64", "windows-x64")
    assert m.install.release["linux-x64"].sha256 == (
        "cebf0046bfd08cf45da6bc094ae47aa39ebf4155e5ede41373b579b8f1071e7c")
    # Its 32-bit build runs on the computer's own 32-bit C library, as Valve's instructions say
    # (a loader started by steamcmd.sh's DEBUGGER stops its updater from installing updates).
    assert not m.install.extra
    assert any("32-bit C library" in n and "lib32gcc-s1" in n for n in m.notices)
    [build] = m.install.builds["linux-x64"]
    script = build.steps[0][2]
    assert build.makes == ("bin/steamcmd", "bin/steam-signin")
    # Valve's steamcmd.sh runs from ~/Steam, seeded once, unchanged.
    assert 'root="$HOME/Steam"' in script and 'exec "$root/steamcmd.sh" "$@"' in script
    assert "DEBUGGER" not in script and "[ ! -e /lib/ld-linux.so.2 ]" in script
    assert m.pack.tools == {"steamcmd": "bin/steamcmd"} and m.install.program == "bin/steamcmd"


def test_its_steam_folder_and_sign_in(tmp_path, monkeypatch):
    acct = _e().manifest.pack.account
    assert acct.home == ("Steam", ".steam") and not acct.required and acct.adds
    assert acct.state_file == "home/Steam/config/loginusers.vdf" and acct.state_key == ""
    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    where = accounts.folder(ID)
    card = accounts.card(_e())
    assert card["name"] == "Steam account" and card["vendor"] == "Steam"
    assert card["signed_in"] is False and card["how"] == "terminal"
    assert accounts.blocker(_e()) == ""   # optional: its build scripts are checked signed out
    got = accounts.launch(_e(), "signin")
    # Haskap's sign-in asks the account name; SteamCMD's own +login asks the rest.
    assert got["argv"] == [f"{inst}/bin/steam-signin"]
    assert accounts.launch(_e(), "signout")["argv"] == [f"{inst}/bin/steamcmd", "+logout",
                                                          "+quit"]
    # Its home in the sign-in's sandbox is the sign-in's own, with the ~/Steam/config runs get.
    from harness.entries import vendor_signin_session

    if shutil.which("bwrap"):
        argv, _env, _scrub = vendor_signin_session.jailed(_e())
        assert "HOME" in argv and argv[argv.index("HOME") + 1] == str(accounts.signin_home(ID))
        k = argv.index(f"{where}/home/Steam/config")
        assert argv[k - 1] == "--bind" and argv[k + 1] == f"{accounts.signin_home(ID)}/Steam/config"
        assert f"{where}/home/Steam" not in argv and str(where) not in argv
    (where / "home" / "Steam" / "config").mkdir(parents=True, exist_ok=True)
    (where / "home" / "Steam" / "config" / "loginusers.vdf").write_text('"users" {}\n', encoding="utf-8")
    assert accounts.card(_e())["signed_in"] is True


@LINUX_ONLY
def test_its_sign_in_script_asks_only_the_account_name(tmp_path):
    [build] = _e().manifest.install.builds["linux-x64"]
    inst = tmp_path / "inst"
    (inst / "steamcmd-bootstrap").mkdir(parents=True)
    subprocess.run(["sh", "-c", build.steps[0][2].replace("{install}", str(inst))], check=True)
    # A stand-in for the launcher: what it was given.
    (inst / "bin" / "steamcmd").write_text('#!/bin/sh\necho "steamcmd $*"\n', encoding="utf-8")
    for name, said in (("gabe_n", "steamcmd +login gabe_n +quit"),
                       ("x;rm -rf ~", "letters, digits and _ only"), ("", "letters, digits")):
        out = subprocess.run([str(inst / "bin" / "steam-signin")], input=name + "\n",
                             capture_output=True, text=True, check=False).stdout
        assert out.startswith("Your Steam account name: ") and said in out, out


def _launch(tmp_path: Path, req_extra: dict, argv: list[str]):
    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (run / "home").mkdir(exist_ok=True)
    ptmp.mkdir(exist_ok=True)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": ID, **req_extra,
           "plan": {"argv": argv, "env": {"HOME": str(run / "home"), "TMPDIR": str(run / "home")},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    return b, b.command(req), run


@LINUX_ONLY
def test_its_host_runs_steamcmd_from_its_installation_with_its_steam_folder(
        tmp_path, monkeypatch, accepted):
    if install.installed(registry.get("claude-code")) is None:
        pytest.skip("the pinned Claude Code is not installed here")
    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    (inst / "bin" / "steamcmd").write_text("#!/bin/sh\n", encoding="utf-8")
    (inst / "bin" / "steamcmd").chmod(0o755)
    real = install.installed
    monkeypatch.setattr(install, "installed", lambda e: inst if e.id == ID else real(e))
    _b, (cmd, _env, _tok), run = _launch(tmp_path, {"no_way_out": True}, ["/bin/true"])
    where = accounts.folder(ID).resolve()
    # Steam's own folders under the jail's home are kept in the account folder, which the jail is
    # not given itself: nothing in it could put a link in the place of one of them.
    assert str(where) not in cmd
    # Its programs are those of the runs on its project (here none), its login token every run's.
    mine = accounts.root().resolve() / f"{ID}.projects" / "no-project" / "home"
    for kept, rel in ((mine, "Steam"), (mine, ".steam"), (where / "home", "Steam/config")):
        j = cmd.index(str(kept / rel))
        assert cmd[j - 1] == "--bind" and cmd[j + 1] == str(run / "home" / rel)
    assert str(where / "home" / "Steam") not in cmd
    k = cmd.index(f"{packs.TOOLS_INSIDE}/steamcmd")
    assert cmd[k - 2] == "--symlink" and cmd[k - 1] == str((inst / "bin" / "steamcmd").resolve())
    accepted(False)
    with pytest.raises(broker.Refused, match="Steam Subscriber Agreement"):
        _launch(tmp_path, {"no_way_out": True}, ["/bin/true"])


@LINUX_ONLY
def test_game_dev_skills_and_game_studios_use_it_where_it_is_installed(tmp_path, monkeypatch,
                                                                       accepted):
    gds, ccgs = _e("gamedev-skills").manifest, _e("claude-code-game-studios").manifest
    assert "steamcmd" in gds.pack.companions and "steamcmd" in ccgs.pack.companions
    assert gds.pack.companion_uses["steamcmd"] and ccgs.pack.companion_uses["steamcmd"]
    assert [s.risk for s in gds.pack.skills if s.name == "steam-publish"] == ["R3"]
    assert ccgs.network.web == "public"
    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    (inst / "bin" / "steamcmd").write_text("#!/bin/sh\n", encoding="utf-8")
    (inst / "bin" / "steamcmd").chmod(0o755)
    monkeypatch.setattr(install, "installed", lambda e: inst if e.id == ID else None)
    pack = _e("claude-code-game-studios")
    mounts, _env = broker._companions(pack, None, [])
    assert ("--symlink", str((inst / "bin" / "steamcmd").resolve()),
            f"{packs.TOOLS_INSIDE}/steamcmd") in mounts
    # Not accepted (or not installed): left out, so the pack runs as it does without it.
    accepted(False)
    assert not any(m[-1] == f"{packs.TOOLS_INSIDE}/steamcmd"
                   for m in broker._companions(pack, None, [])[0])


# A companion's own account (SteamCMD's Steam folder) is given in the pack's run as in its own:
# ~/Steam and ~/.steam read-write, its project's own but for the login token in them, only where it is installed
# and accepted, and never on a machine (no home given).
@LINUX_ONLY
def test_a_companion_run_is_given_its_steam_folder(tmp_path, monkeypatch, accepted):
    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    (inst / "bin" / "steamcmd").write_text("#!/bin/sh\n", encoding="utf-8")
    (inst / "bin" / "steamcmd").chmod(0o755)
    monkeypatch.setattr(install, "installed", lambda e: inst if e.id == ID else None)
    home = tmp_path / "home"
    where = accounts.folder(ID).resolve()
    mine = accounts.root().resolve() / f"{ID}.projects" / "lab-1" / "home"
    for pid in ("gamedev-skills", "claude-code-game-studios"):
        mounts, _env = broker._companions(_e(pid), None, [], home=home, project="lab-1")
        assert not any(str(where) in m for m in mounts)
        for kept, rel in ((mine, "Steam"), (mine, ".steam"), (where / "home", "Steam/config")):
            assert ("--bind", str(kept / rel), str(home / rel)) in mounts
        # No home (a machine's run): its tools, signed out.
        mounts, _env = broker._companions(_e(pid), None, [])
        assert not any(m[0] == "--bind" for m in mounts)
    accepted(False)
    mounts, _env = broker._companions(_e("gamedev-skills"), None, [], home=home)
    assert not any(str(where) in m for m in mounts)
    accepted(True)
    monkeypatch.setattr(install, "installed", lambda e: None)
    mounts, _env = broker._companions(_e("gamedev-skills"), None, [], home=home)
    assert not any(str(where) in m for m in mounts)


def _gamedev_jail_ready() -> bool:
    from tests.entries.test_gamedev_skills import _jail_ready as ready

    return ready()


# The real jail of a Game Dev Skills run (its host Claude Code, a virtual display), SteamCMD a
# companion (a stand-in installation, accepted): the Steam folder Haskap keeps for SteamCMD is
# ~/Steam (and ~/.steam) in it, and `steamcmd` is on its PATH.
@pytest.mark.skipif(not _gamedev_jail_ready(),
                    reason="Game Dev Skills, a display or bubblewrap is not installed")
def test_a_game_dev_skills_jail_sees_steamcmds_steam_folder(tmp_path, monkeypatch, accepted):
    from tests.entries.test_gamedev_skills import _jailed

    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    (inst / "bin" / "steamcmd").write_text("#!/bin/sh\necho stand-in steamcmd\n", encoding="utf-8")
    (inst / "bin" / "steamcmd").chmod(0o755)
    real = install.installed
    monkeypatch.setattr(install, "installed", lambda e: inst if e.id == ID else real(e))
    marker = accounts.ensure(ID) / "home" / "Steam" / "config"
    marker.mkdir(parents=True, exist_ok=True)
    (marker / "loginusers.vdf").write_text('"users" {}\n', encoding="utf-8")
    proc = _jailed(tmp_path, 'cat "$HOME/Steam/config/loginusers.vdf"; steamcmd;'
                             ' test -d "$HOME/.steam" && echo dot-steam', timeout=120)
    out = proc.stdout + proc.stderr
    assert '"users" {}' in out and "stand-in steamcmd" in out and "dot-steam" in out, out[-3000:]


def _jail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get(ID)
    return (e is not None and install.platform_key() == "linux-x64"
            and Path("/lib/ld-linux.so.2").exists()
            and install.installed(e) is not None and _bwrap_works())


def _run_jailed(tmp_path: Path, gate=None) -> tuple[subprocess.CompletedProcess, str]:
    from harness.runtime.run_env import subprocess_env

    # The way out's socket as the run sees it, in its private /tmp.
    extra = ({"no_way_out": True} if gate is None else
             {"proxy_socket": "/tmp/" + str(Path(gate.path).relative_to(tmp_path / "ptmp"))})
    _b, (cmd, env, tok), _run = _launch(
        tmp_path, extra, ["/bin/sh", "-c", "timeout 240 steamcmd +quit; echo exit=$?"])
    proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                          capture_output=True, text=True, timeout=400, check=False)
    return proc, proc.stdout + proc.stderr


# The real jail, offline (no way out): the pinned 32-bit steamcmd starts on the computer's
# 32-bit C library from ~/Steam (seeded from the pinned bootstrapper into the account folder) through
# Haskap's launcher and Valve's own steamcmd.sh, says it is checking for an update, and fails
# only because it cannot reach Valve.
@pytest.mark.skipif(not _jail_ready(), reason="steamcmd or bubblewrap is not installed")
def test_the_jail_starts_the_32_bit_steamcmd(tmp_path, accepted):
    _proc, out = _run_jailed(tmp_path)
    assert "error while loading shared libraries" not in out, out[-3000:]
    assert "No such file" not in out, out[-3000:]
    assert "Steam" in out and "update" in out.lower() and "exit=254" in out, out[-3000:]
    seeded = accounts.folder(ID) / "home" / "Steam"
    assert (seeded / "steamcmd.sh").is_file() and (seeded / "linux32" / "steamcmd").is_file()
    print(json.dumps({"tail": out[-1500:]}))


# Live, the real jail and its real way out: `steamcmd +quit` updates itself from Valve's
# servers into ~/Steam and exits 0, every connection through the run's public-web way out.
@pytest.mark.skipif(os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") != "1",
                    reason="reaches Valve's servers (HASKAP_LIVE_PROVIDER_TESTS=1)")
@pytest.mark.skipif(not _jail_ready(), reason="steamcmd or bubblewrap is not installed")
def test_steamcmd_updates_itself_and_quits_through_the_way_out(tmp_path, monkeypatch, accepted):
    from harness import paths
    from harness.entries import way_out

    monkeypatch.setattr(paths, "local_only", lambda: False)
    (tmp_path / "ptmp").mkdir()
    gate = way_out.HostsGate((), web=True, web_limit=500, local=False, parent=tmp_path / "ptmp",
                             record=tmp_path / way_out.RECORD, entry_id=ID)
    try:
        _proc, out = _run_jailed(tmp_path, gate)
    finally:
        gate.close()
    assert "exit=0" in out, out[-3000:]
    assert "Update complete, launching" in out, out[-3000:]
    assert "Steam Console Client (c) Valve Corporation" in out and "Loading Steam API" in out
    steam = accounts.folder(ID) / "home" / "Steam"
    assert (steam / "package").is_dir() and any((steam / "package").glob("*.manifest"))
    rows = way_out.rows(tmp_path)
    assert rows and all(r["allowed"] for r in rows if r["target"].endswith(":443"))
    print(json.dumps({"tail": out[-2000:], "hosts": sorted({r["target"] for r in rows})[:20]}))
