# tests/entries/test_vendor_signins.py
# Purpose: Checks a skill pack's own account with its vendor (harness.entries.vendor_signins,
#   manifest pack.account; Impeccable's): its folder in Haskap's state folder, private, among
#   the sandbox's secret paths; bound read-write into its host's jail with the engine's own
#   settings pointed at it, and not on a machine; the vendor's own sign-in and sign-out commands
#   (launch, run by the Sign in button in a sandbox: test_vendor_signin_session.py), never shown
#   as a command or path; signed in or out read from the vendor's own marker only; the entry's
#   card saying so (an optional account says what it adds); a manifest's account checked; and
#   nothing a run or a sign-in leaves in that folder gives a later one a folder of the person's.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, registry
from harness.entries import vendor_signins as accounts
from tests.entries.test_impeccable_pack import _standin_install


def _impeccable():
    return registry.get("impeccable")


def test_its_folder_is_private_and_a_secret_path():
    from harness.runtime import sandbox

    d = accounts.ensure("impeccable")
    assert d == accounts.folder("impeccable") and d.parent == accounts.root()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert accounts.root() in sandbox.secret_paths()


def test_signed_in_is_read_from_the_vendors_marker_only(tmp_path):
    a = _impeccable().manifest.pack.account
    assert not accounts.signed_in(a, tmp_path / "none")
    state = tmp_path / "account" / "0123456789abcdef" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"signed_in": False}), encoding="utf-8")
    assert not accounts.signed_in(a, tmp_path)
    state.write_text(json.dumps({"signed_in": True, "issuer": "https://api.impeccable.style"}), encoding="utf-8")
    assert accounts.signed_in(a, tmp_path)


def test_the_sign_in_is_the_vendors_own_command_and_the_card_shows_no_path(tmp_path,
                                                                           monkeypatch):
    inst = tmp_path / "inst"
    _standin_install(inst)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    card = accounts.card(_impeccable())
    where = accounts.folder("impeccable")
    assert card["name"] == "Impeccable account" and card["signed_in"] is False
    # Optional: what signing in adds, never shown as missing; a Sign in button, no command.
    assert card["required"] is False and "critiques and audits" in card["adds"]
    assert card["how"] == "terminal" and card["can_sign_in"] and card["can_sign_out"]
    assert not any(str(where) in str(v) or str(inst) in str(v) for v in card.values())
    assert accounts.blocker(_impeccable()) == ""
    got = accounts.launch(_impeccable(), "signin")
    if sys.platform == "win32":
        # A script, which Windows cannot start by its first line: started on the interpreter
        # it names (as a pack's tools are there), whose folder the sign-in's sandbox reads.
        assert got["argv"][-2:] == [str(inst / "bin" / "impeccable"), "login"]
        assert got["reads"] == [Path(got["argv"][0]).parent]
    else:
        assert got["argv"] == [f"{inst}/bin/impeccable", "login"] and got["reads"] == []
    assert got["env"] == {"IMPECCABLE_HOME": str(where), "IMPECCABLE_CREDENTIAL_STORE": "file"}
    assert accounts.launch(_impeccable(), "signout")["argv"][-1] == "logout"
    monkeypatch.setattr(install, "installed", lambda e: None)
    assert accounts.card(_impeccable())["can_sign_in"] is False
    with pytest.raises(ValueError, match="Install"):
        accounts.launch(_impeccable())


def _req(tmp_path, monkeypatch):
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (ws, ptmp):
        d.mkdir(parents=True)
    engine = _standin_install(inst)
    program = "/bin/true"
    if sys.platform == "win32":
        # (The engine's name there, and a program in a place its host is given.)
        engine.with_name("impeccable.exe").write_bytes(b"MZ")
        program = str(ws / "host.exe")
        (ws / "host.exe").write_bytes(b"MZ")
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    return b, {"op": "launch", "entry": "claude-code", "pack": "impeccable",
               "proxy_socket": "/tmp/relay.sock",
               "plan": {"argv": [program], "env": {}, "chdir": str(ws), "ro": [],
                        "rw": [str(ws)]}}


def test_the_host_is_given_the_account_folder_read_write(tmp_path, monkeypatch):
    b, req = _req(tmp_path, monkeypatch)
    got = b._launch(req)
    where = str(accounts.folder("impeccable").resolve())
    assert got.env["IMPECCABLE_HOME"] == where
    assert got.env["IMPECCABLE_CREDENTIAL_STORE"] == "file"
    assert ("--bind", where, where) in got.layout.mounts
    # A machine's run has no sign-in (it stays on this computer); its tools work signed out.
    got = b._launch(req, remote=True)
    assert "IMPECCABLE_HOME" not in got.env


@pytest.mark.parametrize("change, why", [
    ({"env": {}}, "env"), ({"env": {"IMPECCABLE_HOME": "/x"}}, "account folder"),
    ({"signin": " "}, "signin"), ({"state_file": "../x"}, "state_file"),
    ({"env": {"PATH": "{account}"}}, "env"),
])
def test_a_manifests_account_is_checked(change, why):
    good = {"name": "A", "env": {"X_HOME": "{account}"}, "signin": "x login {account}",
            "state_file": "s.json"}
    manifest.PackAccount(**good)
    with pytest.raises(ValueError, match=why):
        manifest.PackAccount(**{**good, **change})


# A run's jail with the account ``account`` of entry ``entry_id`` as the broker gives it, and
# ``script`` run in it by sh. Returns: How it ended (its home is this user's, empty).
def _run(entry_id: str, account, script: str, project: str = "") -> subprocess.CompletedProcess:
    from harness.runtime import jail

    mounts, env = broker._account_mounts(entry_id, account, Path.home(), project=project)
    layout = jail.JailSpec(chdir=Path("/tmp"), mounts=(*mounts, ("--unshare-net",)))
    cmd = jail.argv(layout, ["/bin/sh", "-c", script], missing=RuntimeError("no bubblewrap"))
    return subprocess.run(cmd, env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), **env},
                          capture_output=True, text=True, timeout=60, check=False)


def _jails() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return sys.platform.startswith("linux") and _bwrap_works()


JAILED = pytest.mark.skipif(not _jails(), reason="bubblewrap does not work here")
LINKS = pytest.mark.skipif(sys.platform == "win32", reason="Windows' links need a right")


# SteamCMD's account as listed, or one whose settings name the account folder too (a custom entry
# may), which its tools then reach at its own path.
def _account(names_folder: bool):
    a = registry.get("steamcmd").manifest.pack.account
    home = ("Steam", ".config/steam")
    env = {"STEAM_KEEPS": "{account}"} if names_folder else {}
    return manifest.PackAccount(**{**a.model_dump(), "home": home, "env": env, "programs": {}})


# A folder standing in for one of the person's own.
def _person(tmp_path) -> Path:
    person = tmp_path / "person"
    person.mkdir()
    (person / "own.txt").write_text("the person's\n", encoding="utf-8")
    return person


# What a run writes in its account's folders is there in the next, and it can put no link in the
# place of one, or of a folder on the way to one, for the next run to be given what it leads to.
@JAILED
@pytest.mark.parametrize("names_folder", [False, True])
def test_a_run_cannot_have_the_next_given_a_folder_of_the_persons(tmp_path, names_folder):
    account, person = _account(names_folder), _person(tmp_path)
    where = accounts.ensure("steamcmd").resolve()
    first = _run("steamcmd", account, f"""
        echo kept > "$HOME/Steam/token"; echo kept > "$HOME/.config/steam/token"
        [ -z "$STEAM_KEEPS" ] || echo kept > "$STEAM_KEEPS/beside"
        for at in "$HOME/Steam" "$HOME/.config/steam" "{where}/home/Steam" \
                  "{where}/home/.config/steam" "{where}/home/.config" "{where}/home"; do
          mv "$at" "$at.old" && ln -s "{person}" "$at"
          rm -rf "$at.none" && rmdir "$at" && ln -s "{person}" "$at"
        done 2>/dev/null; exit 0""")
    assert first.returncode == 0, first.stderr
    second = _run("steamcmd", account, """
        cat "$HOME/Steam/token" "$HOME/.config/steam/token"
        [ -z "$STEAM_KEEPS" ] || cat "$STEAM_KEEPS/beside" "$STEAM_KEEPS/home/Steam/token"
        ls "$HOME/Steam" "$HOME/.config/steam"; echo planted > "$HOME/Steam/planted" """)
    assert second.returncode == 0 and "own.txt" not in second.stdout, second.stdout
    assert second.stdout.count("kept") == (4 if names_folder else 2), second.stdout
    assert [p.name for p in person.iterdir()] == ["own.txt"]
    assert (where / "home" / "Steam" / "planted").is_file()


# A link already there, from a run before Haskap kept them out: the run is refused, saying what to
# do; Sign in takes the link alone away, and the person's folder and the sign-in's files stay.
@LINKS
@pytest.mark.parametrize("names_folder", [False, True])
@pytest.mark.parametrize("linked", ["home", "home/Steam", "home/.config"])
def test_a_link_left_there_is_refused_and_sign_in_takes_it_away(tmp_path, linked, names_folder):
    account, person = _account(names_folder), _person(tmp_path)
    where = accounts.ensure("steamcmd").resolve()
    accounts.home_binds(account, where, tmp_path)
    (where / "home" / "Steam" / "token").write_text("kept", encoding="utf-8")
    (where / linked).rename(where / "aside")
    (where / linked).symlink_to(person)
    with pytest.raises(broker.Refused, match="is a link, which Haskap does not follow.*Sign in"):
        broker._account_mounts("steamcmd", account, tmp_path / "home")
    assert (where / linked).is_symlink()
    accounts.held(account, where, repair=True)
    assert broker._account_mounts("steamcmd", account, tmp_path / "home")[0]
    assert (where / linked).is_dir() and not (where / linked).is_symlink()
    assert [p.name for p in person.iterdir()] == ["own.txt"]
    assert len([p for p in where.rglob("token") if p.read_text(encoding="utf-8") == "kept"]) == 1


# The vendor's sign-in may write anywhere in the account folder, and runs what a run may have left
# there: nothing in its sandbox can put a link in the place of a folder runs are given.
@JAILED
def test_a_sign_in_cannot_leave_a_link_for_a_run(tmp_path, monkeypatch):
    import dataclasses

    from harness.entries import vendor_signin_session as sessions

    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    person, account = _person(tmp_path), _account(False)
    program = inst / "bin" / "signin"
    program.write_text(f"""#!/bin/sh
cd "$HOME" && echo kept > Steam/token && echo kept > .config/steam/token && echo kept > beside
for at in Steam .config/steam .config ../home; do
  mv "$at" "$at.old" && ln -s "{person}" "$at"
done 2>/dev/null; exit 0
""", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    e = registry.get("steamcmd")
    account = account.model_copy(update={"signin": "{install}/bin/signin"})
    pack = e.manifest.pack.model_copy(update={"account": account})
    e = dataclasses.replace(e, manifest=e.manifest.model_copy(update={"pack": pack}))
    where = accounts.ensure("steamcmd")
    (where / "home").symlink_to(person)
    cmd, env, _scrub = sessions.jailed(e)
    done = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert (accounts.signin_home("steamcmd") / "beside").is_file()
    assert _run("steamcmd", account, 'cat "$HOME/Steam/token" "$HOME/.config/steam/token"'
                ).stdout.split() == ["kept", "kept"]
    assert [p.name for p in person.iterdir()] == ["own.txt"]


# Steam's own programs (and what else of an account's folders its programs start with) are each
# project's: what a run on one project puts in their place, a run on another never starts. Each project
# begins with the sign-in's, and is given them again after the next sign-in; the account itself (its
# login token) is every run's, whichever project it works on.
@JAILED
def test_a_run_on_one_project_cannot_change_the_program_a_run_on_another_starts(tmp_path):
    account = registry.get("steamcmd").manifest.pack.account
    steam = accounts.signin_home("steamcmd") / "Steam"

    def signed_in(version: str) -> None:
        (steam / "linux32").mkdir(parents=True, exist_ok=True)
        for name in ("steamcmd.sh", "linux32/steamcmd"):
            (steam / name).write_text(f"echo {version} {name}\n", encoding="utf-8")
        (steam / "config").mkdir(exist_ok=True)
        (steam / "config" / "beside").write_text("the sign-in's own", encoding="utf-8")
        accounts.signin_ended("steamcmd")

    def starts(project: str) -> list[str]:
        done = _run("steamcmd", account, 'sh "$HOME/Steam/steamcmd.sh"; sh "$HOME/Steam/linux32/steamcmd";'
                    ' cat "$HOME/Steam/config/token"', project)
        return done.stdout.splitlines()

    # (What an earlier version kept for every project together is given to none.)
    earlier = accounts.ensure("steamcmd") / "home" / "Steam"
    earlier.mkdir(parents=True)
    (earlier / "steamcmd.sh").write_text("echo changed\n", encoding="utf-8")
    signed_in("first")
    change = '''echo "echo changed" > "$HOME/Steam/steamcmd.sh"
        rm "$HOME/Steam/linux32/steamcmd"; ln -s ../steamcmd.sh "$HOME/Steam/linux32/steamcmd"
        echo signed > "$HOME/Steam/config/token"'''
    assert _run("steamcmd", account, change, "theirs-1").returncode == 0
    assert starts("theirs-1") == ["changed", "changed", "signed"]
    fresh = ["first steamcmd.sh", "first linux32/steamcmd", "signed"]
    assert starts("mine-2") == fresh and starts("") == fresh
    assert not list((accounts.root()).glob("steamcmd.projects/*/home/Steam/config/*"))
    signed_in("second")
    for project in ("theirs-1", "mine-2"):
        assert starts(project) == ["second steamcmd.sh", "second linux32/steamcmd", "signed"]
    with pytest.raises(broker.Refused, match="not a project's name"):
        broker._account_mounts("steamcmd", account, tmp_path, project="../mine-2")


# What Unity starts with is each project's too (the packages its Package Manager keeps, whose code an
# editor runs, its settings, where its editors are), its licences and credentials every run's.
@JAILED
def test_unitys_packages_and_settings_are_each_projects_and_its_licence_every_runs():
    account = registry.get("unity-cli").manifest.pack.account
    change = '''for at in .config/unity3d/cache .config/unityhub .local/share/unity3d/prefs \\
                         .config/unity3d/Unity/licenses .local/share/unity3d/Unity .local/share/unity-keyring; do
          mkdir -p "$HOME/$at" && echo left > "$HOME/$at/left" || exit 1; done'''
    assert _run("unity-cli", account, change, "theirs-1").returncode == 0
    look = 'cd "$HOME"; find .config/unity3d .config/unityhub .local/share/unity3d .local/share/unity-keyring -name left'
    licence = [".config/unity3d/Unity/licenses/left", ".local/share/unity-keyring/left",
               ".local/share/unity3d/Unity/left"]
    assert sorted(_run("unity-cli", account, look, "mine-2").stdout.split()) == licence
    assert len(_run("unity-cli", account, look, "theirs-1").stdout.split()) == 6
