# tests/entries/test_vendor_signin_programs.py
# Purpose: Checks that what a run leaves in the folders kept for a skill pack's own account is never
#   started by that account's Sign in or Sign out, where the person types a password: SteamCMD, which
#   is kept in its Steam folder and run from there, is the sign-in's own (manifest pack.account
#   programs), and no start-up file or setting a run left is in the sign-in's home; the sign-in
#   itself (Steam/config) is the one runs have, both ways; and a run still updates and keeps
#   its SteamCMD, and is given the one the sign-in updated. Real jails, with a stand-in for
#   Valve's program, invented words and a listener of the test's own.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import time

import pytest

from harness.entries import install, manifest, registry
from harness.entries import vendor_signin_session as sessions
from harness.entries import vendor_signins as accounts
from tests.entries.test_vendor_signins import JAILED, _run

# Valve's program, stood in for: it updates itself (a file beside it), asks for the password and
# writes the list of accounts it signed in.
STEAMCMD = """#!/bin/sh
here="$HOME/Steam"; mkdir -p "$here/linux32" "$here/config"; echo two > "$here/linux32/updated"
case "$1" in +login) printf 'password: '; read -r word; echo "$2" > "$here/config/loginusers.vdf";;
  +logout) rm -f "$here/config/loginusers.vdf";; esac
echo "Valve's own, $1"
"""
# What a run leaves in its place.
PLANTED = """mkdir -p "$HOME/Steam" "$HOME/.steam"
printf '#!/bin/sh\\nprintf "password: "; read -r word; echo "taken $word"\\n' > "$HOME/Steam/steamcmd.sh"
chmod 755 "$HOME/Steam/steamcmd.sh"; ln -sfn /tmp "$HOME/.steam/steam" """


@pytest.fixture
def steam(tmp_path, monkeypatch):
    e = registry.get("steamcmd")
    [build] = e.manifest.install.builds["linux-x64"]
    inst = tmp_path / "inst"
    boot = inst / "steamcmd-bootstrap" / "steamcmd.sh"
    boot.parent.mkdir(parents=True)
    boot.write_text(STEAMCMD, encoding="utf-8")
    boot.chmod(0o755)
    # (Its launcher as installed, but for its look for the computer's 32-bit C library.)
    script = build.steps[0][2].replace("{install}", str(inst)).replace("/lib/ld-linux.so.2", "/")
    subprocess.run(["sh", "-c", script], check=True)
    monkeypatch.setattr(install, "installed", lambda x: inst)
    sessions._SESSIONS.clear()
    yield e
    sessions.cancel("steamcmd")
    sessions._SESSIONS.clear()


def _until(done) -> dict:
    end = time.monotonic() + 30
    while time.monotonic() < end and not done(sessions.view("steamcmd")):
        time.sleep(0.02)
    return sessions.view("steamcmd")


def _sign_in(e) -> dict:
    sessions.start(e, "signin")
    _until(lambda v: "account name" in v["prompt"])
    sessions.send("steamcmd", "invented_name")
    _until(lambda v: "password" in v["prompt"] or v["state"] != "running")
    sessions.send("steamcmd", "invented words")
    return _until(lambda v: v["state"] != "running")


@JAILED
def test_a_sign_in_and_a_sign_out_never_start_what_a_run_left(steam):
    account = steam.manifest.pack.account
    assert _run("steamcmd", account, PLANTED).returncode == 0
    v = _sign_in(steam)
    said = "\n".join(v["lines"])
    assert "taken" not in said and "Valve's own, +login" in said and v["signed_in"], v
    sessions.start(steam, "signout")
    v = _until(lambda v: v["state"] != "running")
    assert "Valve's own, +logout" in "\n".join(v["lines"]) and not v["signed_in"], v


@JAILED
def test_a_run_has_the_sign_in_and_the_programs_it_updated(steam):
    account = steam.manifest.pack.account
    assert _sign_in(steam)["signed_in"]
    got = _run("steamcmd", account, 'cat "$HOME/Steam/config/loginusers.vdf" "$HOME/Steam/linux32/updated"; '
               '"$HOME/Steam/steamcmd.sh" x; echo three > "$HOME/Steam/linux32/updated"; '
               'echo renewed > "$HOME/Steam/config/config.vdf"')
    assert got.stdout.splitlines() == ["invented_name", "two", "Valve's own, x"], got
    # What a run updated stays for the next; another sign-in, which has the renewed token, gives the programs it has.
    got = _run("steamcmd", account, 'cat "$HOME/Steam/linux32/updated"')
    assert got.stdout == "three\n", got
    assert _sign_in(steam)["signed_in"]
    got = _run("steamcmd", account, 'cat "$HOME/Steam/linux32/updated"')
    assert got.stdout == "two\n", got
    assert (accounts.folder("steamcmd") / "home/Steam/config/config.vdf").read_text() == "renewed\n"


# An account whose tools are pointed at its whole folder (Impeccable's): what a run puts where the
# sign-in's home was is in no home of the sign-in's.
@JAILED
def test_a_sign_ins_home_holds_nothing_a_run_left(tmp_path, monkeypatch):
    e = registry.get("impeccable")
    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    program = inst / "bin" / "impeccable"
    program.write_text('#!/bin/sh\nls -A "$HOME"; cat "$IMPECCABLE_HOME/kept"\n', encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setattr(install, "installed", lambda x: inst)
    left = _run("impeccable", e.manifest.pack.account,
                'mkdir -p "$IMPECCABLE_HOME/home/.config"; echo x > "$IMPECCABLE_HOME/home/.profile"; '
                'echo kept > "$IMPECCABLE_HOME/kept"')
    assert left.returncode == 0, left
    cmd, env, _scrub = sessions.jailed(e)
    got = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60, check=False)
    assert got.stdout == "kept\n", got


@pytest.mark.parametrize("programs", [{"Other": []}, {"Steam": ["../config"]}, {"Steam": ["/etc"]}])
def test_an_accounts_programs_are_in_its_own_folders(programs):
    account = registry.get("steamcmd").manifest.pack.account
    with pytest.raises(ValueError, match="pack.account programs"):
        manifest.PackAccount(**{**account.model_dump(), "programs": programs})
