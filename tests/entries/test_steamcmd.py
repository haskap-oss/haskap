# tests/entries/test_steamcmd.py
# Purpose: Checks the SteamCMD entry (adapters/steamcmd_adapter, non-free: Valve's Steam
#   Subscriber Agreement): its source record is a vendor terms record of that agreement; it gives
#   Game Dev Skills' steam-publish skill from that pack's source, at R3 with plain reasons
#   (uploads, and its self-update); Valve's bootstrappers and the i386 runtime its Linux build
#   needs are pinned by sha256; its account folder is seeded once from the pinned bootstrapper,
#   user-writable and its own from then on, with steamcmd on its host's PATH through a launcher
#   and its Linux build started by the pinned i386 loader (steamcmd.sh's DEBUGGER), not on a Mac;
#   the person's sign-in is a command for their own terminal; what it updated itself to is
#   recorded after each run, outside the folder the run can write; and, where it is installed,
#   the real jail (offline) starting the pinned 32-bit steamcmd on the pinned runtime, which says
#   it is checking for an update and cannot reach Valve.
# Used by: pytest (scripts/run_tests.py collects it). The jailed check runs where SteamCMD is
#   installed (`harness entries install steamcmd`) and a sandbox can start; it never reaches
#   Valve.

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
from pathlib import Path

import pytest

from harness.entries import areas, broker, install, packs, registry, upstream
from harness.entries import vendor_signins as accounts

LOADER = "i386/usr/lib/i386-linux-gnu/ld-linux.so.2"


def _steam() -> registry.Entry:
    e = registry.get("steamcmd")
    assert e is not None, "steamcmd is not listed in adapters/index.yaml"
    return e


def test_it_is_non_free_under_the_steam_subscriber_agreement():
    e = _steam()
    m = e.manifest
    assert areas.area(m) == areas.NON_FREE and m.shelf == "games"
    assert areas.licence_line(m) == "Steam Subscriber Agreement · non-free"
    assert "Does your plan cover this work?" in areas.question(m)
    rec = upstream.read_record(e.source_dir)
    assert rec["kind"] == upstream.VENDOR_TERMS and rec["terms"]["extract"] == {
        "html_id": "ssa_body"}
    assert rec["terms"]["url"] == m.upstream.repo
    assert rec["terms"]["date"] == m.upstream.tag == "2026-09-10"
    assert m.upstream.licence_files == ("TERMS.html",)
    if not upstream.missing_source(e.source_dir):
        text = (e.source_dir / "TERMS.html").read_text()
        assert "STEAM&reg; SUBSCRIBER AGREEMENT" in text and "September 10, 2026" in text


def test_it_gives_steam_publish_at_r3_with_its_reasons():
    m = _steam().manifest
    assert m.pack.skills_from == "gamedev-skills"
    assert [(s.name, s.risk) for s in m.pack.skills] == [("steam-publish", "R3")]
    assert m.risk.tier == "R3"
    reasons = " ".join(m.risk.reasons)
    assert "updates itself" in reasons and "records the version" in reasons
    assert "set a build live" in reasons
    assert packs.problems(_steam()) == []


def test_its_bootstrappers_and_i386_runtime_are_pinned():
    m = _steam().manifest
    assert m.install.release["linux-x64"].sha256 == (
        "cebf0046bfd08cf45da6bc094ae47aa39ebf4155e5ede41373b579b8f1071e7c")
    assert m.install.release["darwin-x64"].sha256 == m.install.release["darwin-arm64"].sha256 == (
        "8ecc17c8988e5acadcc78e631c48490f76150f2dfaa6cf8d7b4b67b097bd753b")
    debs = {d.url.rsplit("/", 1)[1]: d for d in m.install.extra["linux-x64"]}
    assert set(debs) == {"libc6_2.43-2ubuntu2.7_i386.deb",
                         "libgcc-s1_16-20260322-1ubuntu1_i386.deb",
                         "zlib1g_1.3.dfsg+really1.3.1-1ubuntu3.2_i386.deb"}
    assert all(d.unpack == "deb" and d.to == "i386" and len(d.sha256) == 64
               for d in debs.values())
    # No Linux ARM build is published; the Linux build runs on its pinned loader.
    assert "linux-arm64" not in m.install.release
    acct = m.pack.account
    assert acct.seed == {"steamcmd": "steamcmd-bootstrap"}
    assert acct.env["DEBUGGER"].startswith("{install}/" + LOADER + " --library-path ")
    assert acct.home == ("Steam", ".steam") and acct.state_file == "steamcmd/config/config.vdf"


# A stand-in of its installation: the bootstrapper's files and the loader (never run here).
def _standin(inst: Path, loader: bool = True) -> None:
    boot = inst / "steamcmd-bootstrap"
    (boot / "linux32").mkdir(parents=True, exist_ok=True)
    (boot / "steamcmd.sh").write_text("#!/usr/bin/env bash\necho bootstrap\n")
    (boot / "linux32" / "steamcmd").write_bytes(b"\x7fELF stand-in")
    for p in (boot / "steamcmd.sh", boot / "linux32" / "steamcmd"):
        p.chmod(0o555)
    boot.chmod(0o555)
    if loader:
        (inst / LOADER).parent.mkdir(parents=True, exist_ok=True)
        (inst / LOADER).write_bytes(b"\x7fELF loader")


def test_its_folder_is_seeded_once_and_writable(tmp_path):
    acct = _steam().manifest.pack.account
    inst, where = tmp_path / "inst", tmp_path / "account"
    _standin(inst)
    where.mkdir()
    assert accounts.seed(acct, where, inst) == [where / "steamcmd"]
    sh = where / "steamcmd" / "steamcmd.sh"
    assert sh.read_text().endswith("echo bootstrap\n")
    assert os.access(where / "steamcmd", os.W_OK) and stat.S_IMODE(sh.stat().st_mode) & 0o200
    # From then on it is SteamCMD's own: an updated file is never replaced by the bootstrapper.
    sh.write_text("#!/usr/bin/env bash\necho updated\n")
    assert accounts.seed(acct, where, inst) == []
    assert sh.read_text().endswith("echo updated\n")
    (inst / "steamcmd-bootstrap").chmod(0o755)


def test_its_settings_name_the_pinned_loader_and_not_on_a_mac(tmp_path):
    acct = _steam().manifest.pack.account
    inst, where = tmp_path / "inst", tmp_path / "account"
    _standin(inst)
    got = accounts.env(acct, where, inst)["DEBUGGER"]
    assert got == (f"{inst}/{LOADER} --library-path {where}/steamcmd/linux32:"
                   f"{inst}/i386/usr/lib/i386-linux-gnu")
    # A Mac's installation has no such loader: steamcmd.sh runs its program itself.
    mac = tmp_path / "mac"
    _standin(mac, loader=False)
    assert "DEBUGGER" not in accounts.env(acct, where, mac)
    assert "DEBUGGER" not in accounts.env(acct, where, None)
    (inst / "steamcmd-bootstrap").chmod(0o755)
    (mac / "steamcmd-bootstrap").chmod(0o755)


def test_the_sign_in_asks_the_account_name_and_is_required(tmp_path, monkeypatch):
    inst = tmp_path / "inst"
    _standin(inst)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    card = accounts.card(_steam())
    where = accounts.folder("steamcmd")
    assert card["name"] == "Steam account" and card["signed_in"] is False
    assert card["required"] is True and card["how"] == "terminal"
    assert card["asks"] == "Your Steam account name"
    assert accounts.blocker(_steam()) == "Sign in to Steam first."
    got = accounts.launch(_steam(), "signin", "gabe_n")
    assert got["env"]["DEBUGGER"].startswith(f"{inst}/{LOADER} --library-path ")
    assert got["env"]["HOME"] == f"{where}/home"
    # The answer is one argument of SteamCMD's own +login, never parsed as more.
    assert got["argv"] == [f"{where}/steamcmd/steamcmd.sh", "+login", "gabe_n", "+quit"]
    for bad in ("", "a b", "x;rm -rf ~", "$(id)"):
        with pytest.raises(ValueError, match="Steam account name"):
            accounts.launch(_steam(), "signin", bad)
    # The card seeds its folder, so the sign-in works before the first run.
    assert (where / "steamcmd" / "steamcmd.sh").is_file()
    (where / "steamcmd" / "config").mkdir()
    (where / "steamcmd" / "config" / "config.vdf").write_text('"InstallConfigStore" {}\n')
    assert accounts.card(_steam())["signed_in"] is True
    assert accounts.blocker(_steam()) == ""
    (inst / "steamcmd-bootstrap").chmod(0o755)


def test_what_it_updated_to_is_recorded_after_each_run_outside_its_folder(tmp_path):
    acct = _steam().manifest.pack.account
    where = accounts.ensure("steamcmd")
    pkg = where / "steamcmd" / "package"
    pkg.mkdir(parents=True)
    (pkg / "steam_cmd_linux.manifest").write_text(
        '"steam_cmd_linux"\n{\n\t"version"\t\t"1763604473"\n}\n')
    (where / "steamcmd" / "linux32").mkdir()
    (where / "steamcmd" / "linux32" / "steamcmd").write_bytes(b"\x7fELF updated")
    first = broker._self_update_record({"pack": "steamcmd"}, None)
    assert first["version"] == "1763604473" and first["changed"] is True
    assert set(first["files"]) == {"steamcmd/package/steam_cmd_linux.manifest",
                                   "steamcmd/linux32/steamcmd"}
    assert broker._self_update_record({"pack": "steamcmd"}, None)["changed"] is False
    (pkg / "steam_cmd_linux.manifest").write_text(
        '"steam_cmd_linux"\n{\n\t"version"\t\t"1770000000"\n}\n')
    assert accounts.record_update("steamcmd", acct, where)["changed"] is True
    rows = accounts.updates("steamcmd")
    assert [r["version"] for r in rows] == ["1763604473", "1763604473", "1770000000"]
    path = accounts.updates_path("steamcmd")
    assert where not in path.parents and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert broker._self_update_record({"pack": "gamedev-skills"}, None) is None
    assert broker._self_update_record({}, None) is None


def test_its_host_runs_steamcmd_by_name_in_its_own_folder(tmp_path, monkeypatch):
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (ws, ptmp):
        d.mkdir(parents=True)
    _standin(inst)
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "claude-code", "pack": "steamcmd",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {"HOME": str(tmp_path / "run" / "home")},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    cmd, env, _tok = b.command(req)
    where = accounts.folder("steamcmd").resolve()
    i = cmd.index(str(where))
    assert cmd[i - 1] == "--bind" and cmd[i + 1] == str(where)
    assert env["DEBUGGER"].startswith(f"{inst.resolve()}/{LOADER} ")
    tools = f"{packs.TOOLS_INSIDE}/steamcmd"
    j = cmd.index(tools)
    assert cmd[j - 2] == "--symlink" and cmd[j - 1] == str(where / ".haskap-bin" / "steamcmd")
    launcher = (where / ".haskap-bin" / "steamcmd").read_text()
    assert f"exec {where}/steamcmd/steamcmd.sh" in launcher
    # Its installation (the loader and runtime) is read-only in the jail.
    k = cmd.index(str(inst.resolve()))
    assert cmd[k - 1] == "--ro-bind"
    # Steam's own folders under the jail's home are kept in the account folder.
    assert str(where / "home" / "Steam") in cmd and str(where / "home" / ".steam") in cmd
    (inst / "steamcmd-bootstrap").chmod(0o755)


def _jail_ready() -> bool:
    e = registry.get("steamcmd")
    return (e is not None and shutil.which("bwrap") is not None
            and install.platform_key() == "linux-x64" and install.installed(e) is not None)


# The real jail, offline (no way out): the pinned 32-bit steamcmd starts on the pinned i386
# runtime from its seeded folder, through steamcmd.sh and its launcher, says it is checking for
# an update, and fails only because it cannot reach Valve.
@pytest.mark.skipif(not _jail_ready(), reason="steamcmd or bubblewrap is not installed")
def test_the_jail_starts_the_32_bit_steamcmd_on_the_pinned_runtime(tmp_path):
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    (run / "home").mkdir()
    ptmp.mkdir()
    relay = socket.socket(socket.AF_UNIX)
    relay.bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "steamcmd", "no_way_out": True,
           "plan": {"argv": ["/bin/sh", "-c", "timeout 120 steamcmd +quit; echo exit=$?"],
                    "env": {"HOME": str(run / "home"), "TMPDIR": str(run / "home")},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    cmd, env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=300, check=False)
    finally:
        relay.close()
    out = proc.stdout + proc.stderr
    # It ran (not "No such file or directory" for /lib/ld-linux.so.2, nor a missing library).
    assert "error while loading shared libraries" not in out, out[-3000:]
    assert "Steam" in out and "update" in out.lower(), out[-3000:]
    seeded = accounts.folder("steamcmd") / "steamcmd" / "linux32" / "steamcmd"
    assert seeded.is_file()
    print(json.dumps({"tail": out[-1500:]}))
