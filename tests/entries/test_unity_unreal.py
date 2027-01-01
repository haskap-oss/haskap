# tests/entries/test_unity_unreal.py
# Purpose: Checks the programs of the person's own a pack's runs use (manifest pack.own_programs,
#   harness.entries.own_programs: the folder named in the entry's Setup, checked to be a real
#   folder holding the program, none of Haskap's own or of the folders of secrets, bound
#   read-only at its own path, its program folders on PATH), and the two entries that use them:
#   the Unity CLI (adapters/unity_cli_adapter, non-free: Unity's Terms of Service, an html
#   extract of Unity's page; the CLI pinned by sha256; the person's editors folder; the Unity
#   sign-in folders; Game Dev Skills' unity-*), and Unreal Engine (adapters/unreal_engine_adapter,
#   non-free: Epic's EULA as the Internet Archive recorded it; nothing to install; the person's
#   engine folder with UnrealEditor-Cmd and RunUAT.sh on PATH; Game Dev Skills' unreal-*); Game
#   Dev Skills and Claude Code Game Studios using both as companions; and the real jail of a Game
#   Dev Skills run seeing a stand-in Unreal Engine read-only at its own path, its programs on
#   PATH, and a Unity editors folder and `unity`, where Game Dev Skills is installed. Unity's
#   sign-in: Haskap's `unity` runs the CLI with the kernel keyring refused (so its credential is
#   its file in the account folder); the browser sign-in, a service account, a serial and Unity
#   Personal (only on the person's yes to its terms); and, in the real sign-in sandbox, a
#   stand-in browser sign-in whose loopback callback the person's browser reaches.
# Used by: pytest (scripts/run_tests.py collects it). The acceptance of each one's terms is the
#   person's, so the tests stand it in for themselves (licence_accept.record), never write it.

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from harness.entries import (
    accounts,
    areas,
    broker,
    install,
    licence_accept,
    own_programs,
    packs,
    registry,
    upstream,
)

LINUX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason=(
    "The Unity CLI's Linux form, and the game-dev packs given it there (its Windows form: "
    "test_windows_vendor_packs.py); Unreal Engine's Windows engine is checked by the WINDOWS_ONLY "
    "tests"))
WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="an Unreal Engine for Windows")

UNITY, UNREAL = "unity-cli", "unreal-engine"
UNITY_TERMS = "https://unity.com/legal/terms-of-service"
UNREAL_TERMS = ("https://web.archive.org/web/20260301073606id_/"
                "https://www.unrealengine.com/en-US/eula/unreal")


def _e(entry_id: str) -> registry.Entry:
    e = registry.get(entry_id)
    assert e is not None, f"{entry_id} is not listed in adapters/index.yaml"
    return e


# The person's acceptance of the entries' terms (``ok``), stood in for the test alone.
@pytest.fixture
def accepted(monkeypatch):
    state = {UNITY: True, UNREAL: True}

    def set_(**ok) -> None:
        state.update({k.replace("_", "-"): v for k, v in ok.items()})

    real = licence_accept.record

    def record(e):
        held = licence_accept.holder(e)
        if held.id in state:
            return ({"sha256": held.manifest.install.accept.sha256} if state[held.id] else None)
        return real(e)

    monkeypatch.setattr(licence_accept, "record", record)
    return set_


# A stand-in Unreal Engine: its editor programs and RunUAT.sh, each a small script.
def _engine(root: Path) -> Path:
    for rel in ("Engine/Binaries/Linux/UnrealEditor-Cmd", "Engine/Binaries/Linux/UnrealEditor",
                "Engine/Build/BatchFiles/RunUAT.sh"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(f"#!/bin/sh\necho stand-in {Path(rel).name} \"$@\"\n", encoding="utf-8")
        (root / rel).chmod(0o755)
    (root / "Engine" / "Saved").mkdir()
    return root


# A stand-in Unity Hub editors folder: one version's editor program.
def _editors(root: Path) -> Path:
    ed = root / "6000.3.7f1" / "Editor" / "Unity"
    ed.parent.mkdir(parents=True)
    ed.write_text("#!/bin/sh\n", encoding="utf-8")
    ed.chmod(0o755)
    return root


def _prog(entry_id: str):
    (prog,) = _e(entry_id).manifest.pack.own_programs
    return prog


def test_the_entries_are_non_free_under_their_vendors_terms():
    for eid, url, lid, line, tag in (
            (UNITY, UNITY_TERMS, "LicenseRef-Unity-Terms-of-Service",
             "Unity Terms of Service · non-free", "2026-11-16"),
            (UNREAL, UNREAL_TERMS, "LicenseRef-Unreal-Engine-EULA",
             "Unreal Engine EULA · non-free", "2026-03-01")):
        e = _e(eid)
        m = e.manifest
        assert areas.area(m) == areas.NON_FREE and m.shelf == "games"
        assert m.upstream.licence == lid and areas.licence_line(m) == line
        assert m.upstream.kind == "vendor-terms" and m.upstream.repo == url
        rec = upstream.read_record(e.source_dir)
        assert rec["kind"] == upstream.VENDOR_TERMS and rec["terms"]["url"] == url
        assert rec["terms"]["sha256"] == m.install.accept.sha256
        assert rec["terms"]["date"] == m.upstream.tag == tag
        assert m.pack.skills_from == "gamedev-skills" and packs.problems(e) == []
    assert "Does your plan cover this work?" in areas.question(_e(UNITY).manifest)
    # Unreal's EULA: its revenue terms, and no prompts to a model that trains on them.
    assert "keep what it is sent out of training" in areas.question(_e(UNREAL).manifest)
    assert _e(UNITY).manifest.upstream.licence_files == ("TERMS.txt",)
    unity_text = _e(UNITY).source_dir / "TERMS.txt"
    if unity_text.is_file():
        text = unity_text.read_text(encoding="utf-8")
        assert text.startswith("Last updated: November 16, 2026\n")
        assert "Authorized Agentic Access" in text and "(ff) Access, invoke, query" in text
    unreal_text = _e(UNREAL).source_dir / "TERMS.txt"
    if unreal_text.is_file():
        text = unreal_text.read_text(encoding="utf-8")
        assert text.startswith("This Unreal Engine End User License Agreement")
        assert "prompt-based input where the Generative AI Program trains" in text


# The HTML extract takes one element's text, a line per block, never what is around it.
def test_an_html_terms_extract_takes_one_elements_text():
    page = (b"<html><head><script>var x = '<div class=\"t\">no</div>';</script></head><body>"
            b"<div id=b>banner 123</div><div class=\"t x\"><h1>Terms</h1><p>One &amp; "
            b"<b>two</b>\n  three</p><ul><li>a<li>b</ul><div><p>inner</p></div>"
            b"<script>ignored()</script></div><footer>build 9</footer></body></html>")
    got = upstream.extract_terms(page, {"html_element": "div", "attr": "class", "value": "t"})
    assert got == b"Terms\nOne & two three\na\nb\ninner\n"
    with pytest.raises(ValueError, match="0 <div"):
        upstream.extract_terms(page, {"html_element": "div", "attr": "class", "value": "nope"})
    twice = page.replace(b"<footer>", b"<div class=t>again</div><footer>")
    with pytest.raises(ValueError, match="2 <div"):
        upstream.extract_terms(twice, {"html_element": "div", "attr": "class", "value": "t"})


def test_the_unity_cli_is_pinned_and_drives_unity_only_through_itself():
    m = _e(UNITY).manifest
    # (Windows' build is pinned too, by Unity's own sha256: tests/entries/
    # test_windows_vendor_packs.py checks its form there.)
    assert set(m.install.release) == {"linux-x64", "linux-arm64", "windows-x64"}
    assert m.compute.platforms == ("linux-x64", "linux-arm64", "windows-x64")
    x64 = m.install.release["linux-x64"]
    assert x64.url == "https://public-cdn.cloud.unity3d.com/hub/prod/cli/1.1.0/unity-linux-x64"
    assert x64.sha256 == "780c785eda7479eed2edb8d151c490bf33b540ebb08972965e8d48263bb68ab0"
    assert m.pack.tools == {"unity": "bin/unity"}
    assert m.pack.env == {"UNITY_NO_UPDATE_CHECK": "1", "DO_NOT_TRACK": "1"}
    assert {s.name for s in m.pack.skills} == {
        s.name for s in _e("gamedev-skills").manifest.pack.skills if s.name.startswith("unity-")}
    # Its editors are the person's own, never on the PATH: the agent goes through `unity`.
    prog = _prog(UNITY)
    assert prog.account == "unity-editors" and prog.field == "UNITY_EDITORS_FOLDER"
    assert prog.bin == () and prog.marks == ("*/Editor/Unity", "*/Editor/Unity.exe")
    assert not accounts.ACCOUNTS["unity-editors"].fields[0].secret
    brief = (_e(UNITY).adapter_dir / "brief.md").read_text(encoding="utf-8")
    assert "Never start the editor program yourself" in brief and "--editor-path" in brief
    acct = m.pack.account
    assert ".config/unity3d" in acct.home and ".local/share/unity3d" in acct.home
    assert acct.env["UNITY_INSECURE_STORAGE"] == "1" and not acct.required


# A stand-in for the Unity CLI: says what it was asked, what it read on its standard input, what
# the kernel answered when it asked for its keyring (add_key: ENOSYS, 38, when refused) and what
# BROWSER it was given.
STANDIN_UNITY = r"""#!/usr/bin/env python3
import ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
nr = {"x86_64": 248, "aarch64": 217}[os.uname().machine]
got = libc.syscall(nr, b"user", b"hx-unity", b"v", 1, -4)
print("unity " + " ".join(sys.argv[1:]))
print("keyring: %d %d; browser: %s" % (got, ctypes.get_errno(), os.environ.get("BROWSER", "")))
if "--secret-from-stdin" in sys.argv:
    print(sys.stdin.read())
"""


def _build(inst: Path, unity: str) -> None:
    import subprocess

    [build] = _e(UNITY).manifest.install.builds["linux-x64"]
    (inst / "unity-cli").mkdir(parents=True)
    (inst / "unity-cli" / "unity").write_text(unity, encoding="utf-8")
    subprocess.run(["sh", "-c", build.steps[0][2].replace("{install}", str(inst))],
                   cwd=inst / "unity-cli", check=True)


@LINUX_ONLY
def test_the_unity_sign_in_offers_the_browser_a_service_account_a_serial_or_personal(tmp_path):
    import subprocess

    inst = tmp_path / "inst"
    _build(inst, STANDIN_UNITY)
    assert os.access(inst / "bin" / "unity", os.X_OK) and not (inst / "bin" / "unity").is_symlink()
    # Haskap's `unity`: the CLI, its keyring refused to it (so its sign-in is its file).
    out = subprocess.run([str(inst / "bin" / "unity"), "doctor"], capture_output=True,
                         text=True, check=True).stdout
    assert "unity doctor\nkeyring: -1 38;" in out, out
    for answers, said in (
            ("1\nno\n", ("Open the sign-in link below in your browser",
                         "unity auth login --insecure-storage\nkeyring: -1 38; browser: true")),
            ("1\nyes\nyes\n", ("unity auth login --insecure-storage",
                               ("Unity Editor Software Terms: https://unity.com/legal/"
                                "editor-terms-of-service/software"),
                               "unity license activate --personal --accept-eula")),
            ("2\nkey-id\ns3cret\n", (("unity auth login --client-id key-id "
                                      "--secret-from-stdin --insecure-storage"), "s3cret")),
            ("3\nAB-CD12\n", ("unity license activate --serial AB-CD12",)),
            ("4\nno\n", ("Unity Personal was not activated.",)),
            ("4\nyes\n", ("unity license activate --personal --accept-eula",)),
            ("2\nx;rm\n", ("That is not a key ID.",)), ("5\n", ("Answer 1, 2, 3 or 4.",))):
        out = subprocess.run([str(inst / "bin" / "unity-signin")], input=answers,
                             capture_output=True, text=True, check=False).stdout
        for words in said:
            assert words in out, (answers, out)
        # Unity Personal's terms are accepted only by the person's own yes.
        assert ("--accept-eula" in out) == answers.endswith("yes\n"), (answers, out)
    # Its secret prompts are hidden in the guided terminal (they say "password").
    script = (inst / "bin" / "unity-signin").read_text(encoding="utf-8")
    assert "secret key (password)" in script and "serial (password)" in script


# A stand-in for the Unity CLI's browser sign-in, for the real sign-in sandbox: `auth login`
# listens on this computer's loopback (its callback), shows its sign-in link naming that
# callback, waits until the browser is sent back to it with a code, then writes its credential
# file where the CLI keeps it (~/.local/share/unity-keyring/credentials.json); `license
# activate` says what it was asked.
STANDIN_BROWSER = r"""#!/usr/bin/env python3
import ctypes, json, os, socket, sys, urllib.parse
libc = ctypes.CDLL(None, use_errno=True)
nr = {"x86_64": 248, "aarch64": 217}[os.uname().machine]
keyring = (libc.syscall(nr, b"user", b"hx-unity", b"v", 1, -4), ctypes.get_errno())
if sys.argv[1:3] == ["auth", "login"]:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    back = urllib.parse.quote(f"http://127.0.0.1:{port}/callback", safe="")
    print("Sign-in URL:", flush=True)
    print(f"  https://login.unity.invalid/authorize?client_id=x&redirect_uri={back}", flush=True)
    conn, _ = srv.accept()
    request = conn.recv(4096).decode()
    code = urllib.parse.parse_qs(urllib.parse.urlsplit(request.split()[1]).query)["code"][0]
    conn.sendall(b"HTTP/1.0 200 OK\r\n\r\nYou are signed in.")
    conn.close()
    store = os.path.join(os.environ["HOME"], ".local", "share", "unity-keyring")
    os.makedirs(store, exist_ok=True)
    with open(os.path.join(store, "credentials.json"), "w") as f:
        json.dump({"code": code, "keyring": keyring}, f)
    print("Signed in.", flush=True)
else:
    print("unity " + " ".join(sys.argv[1:]), flush=True)
"""


# Unity's browser sign-in, in the real sign-in sandbox through the guided terminal: its link is
# shown; the person's browser on this computer, sent back to the sandbox's loopback callback,
# reaches it (the sandbox shares this computer's network; the Unity CLI 1.1.0 itself waits on
# Unity's own channel instead, needing no callback); it is signed in, its credential its file in
# Haskap's folder for the account (its keyring refused), and Unity Personal is activated only on
# the person's yes to its terms.
@pytest.mark.skipif(not __import__("tests.entries.test_run_entry", fromlist=["_bwrap_works"])
                    ._bwrap_works(), reason="bubblewrap cannot start a sandbox here")
@LINUX_ONLY
def test_the_browser_sign_in_reaches_its_callback_from_the_sandbox(tmp_path, monkeypatch):
    import json
    import time
    import urllib.parse
    import urllib.request

    from harness.entries import vendor_signin_session as sessions
    from harness.entries import vendor_signins

    inst = tmp_path / "inst"
    _build(inst, STANDIN_BROWSER)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    e = _e(UNITY)
    sessions._SESSIONS.clear()

    def until(done):
        end = time.monotonic() + 30
        v = sessions.view(UNITY)
        while time.monotonic() < end and not done(v):
            time.sleep(0.1)
            v = sessions.view(UNITY)
        return v

    try:
        sessions.start(e, "signin")
        v = until(lambda v: "browser (1)" in v["prompt"])
        assert v["state"] == "running", v
        sessions.send(UNITY, "1")
        v = until(lambda v: v["links"])
        link = v["links"][-1]
        back = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)["redirect_uri"][0]
        assert back.startswith("http://127.0.0.1:")
        # The person's browser, sent back by Unity to the callback with a code.
        with urllib.request.urlopen(f"{back}?code=c0de", timeout=10) as r:
            assert b"signed in" in r.read()
        v = until(lambda v: "Personal too" in v["prompt"])
        sessions.send(UNITY, "yes")
        v = until(lambda v: "accept those terms" in v["prompt"])
        assert "https://unity.com/legal/editor-terms-of-service/software" in "\n".join(v["lines"])
        sessions.send(UNITY, "yes")
        v = until(lambda v: v["state"] != "running")
        assert v["state"] == "ended" and v["signed_in"] is True, v
        assert "unity license activate --personal --accept-eula" in "\n".join(v["lines"])
        store = vendor_signins.folder(UNITY) / "home" / ".local" / "share" / "unity-keyring"
        saved = json.loads((store / "credentials.json").read_text(encoding="utf-8"))
        assert saved["code"] == "c0de" and saved["keyring"] == [-1, 38]
    finally:
        for s in list(sessions._SESSIONS.values()):
            sessions._stop(s, "test over")
        sessions._SESSIONS.clear()


# A stand-in for the Unity CLI whose `license activate --serial` writes the serial-based licence
# file where the Unity Licensing Client keeps it on Linux (~/.local/share/unity3d/Unity/
# Unity_lic.ulf, Unity's documented path), with no sign-in (no credentials.json).
STANDIN_SERIAL = r"""#!/usr/bin/env python3
import os, sys
if sys.argv[1:4] == ["license", "activate", "--serial"]:
    lic = os.path.join(os.environ["HOME"], ".local", "share", "unity3d", "Unity")
    os.makedirs(lic, exist_ok=True)
    with open(os.path.join(lic, "Unity_lic.ulf"), "w") as f:
        f.write("<root><License><SerialMasked Value=\"XX\"/></License></root>")
    print("License activated.", flush=True)
else:
    print("unity " + " ".join(sys.argv[1:]), flush=True)
"""


# A serial activated alone, in the real sign-in sandbox: the Unity Licensing Client's licence
# file in Haskap's folder for the account is a sign-in too (state_also), with no Unity sign-in;
# before it, nothing there is not.
@pytest.mark.skipif(not __import__("tests.entries.test_run_entry", fromlist=["_bwrap_works"])
                    ._bwrap_works(), reason="bubblewrap cannot start a sandbox here")
@LINUX_ONLY
def test_a_serial_activated_alone_is_signed_in(tmp_path, monkeypatch):
    import time

    from harness.entries import vendor_signin_session as sessions
    from harness.entries import vendor_signins

    inst = tmp_path / "inst"
    _build(inst, STANDIN_SERIAL)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    e = _e(UNITY)
    acct = e.manifest.pack.account
    assert "home/.local/share/unity3d/Unity/Unity_lic.ulf" in acct.state_also
    assert ".local/share/unity3d" in acct.home
    sessions._SESSIONS.clear()

    def until(done):
        end = time.monotonic() + 30
        v = sessions.view(UNITY)
        while time.monotonic() < end and not done(v):
            time.sleep(0.1)
            v = sessions.view(UNITY)
        return v

    try:
        folder = vendor_signins.folder(UNITY)
        assert not vendor_signins.signed_in(acct, folder)
        sessions.start(e, "signin")
        v = until(lambda v: "browser (1)" in v["prompt"])
        sessions.send(UNITY, "3")
        v = until(lambda v: "serial" in v["prompt"].lower())
        sessions.send(UNITY, "AB-CD12")
        v = until(lambda v: v["state"] != "running")
        assert v["state"] == "ended" and v["signed_in"] is True, v
        home = folder / "home"
        assert (home / ".local/share/unity3d/Unity/Unity_lic.ulf").is_file()
        assert not (home / ".local/share/unity-keyring/credentials.json").exists()
        assert vendor_signins.signed_in(acct, folder)
    finally:
        for s in list(sessions._SESSIONS.values()):
            sessions._stop(s, "test over")
        sessions._SESSIONS.clear()


@LINUX_ONLY
def test_an_own_program_folder_is_checked(tmp_path, monkeypatch):
    prog = _prog(UNREAL)
    eng = _engine(tmp_path / "UE")
    assert own_programs.checked(prog, eng) == eng
    assert own_programs.checked(prog, str(eng) + "/") == eng
    for bad, why in (("relative/UE", "full path"), (f"{eng}/../UE", "plain path"),
                     ("/usr", "system or home"), (str(Path.home()), "system or home"),
                     (str(tmp_path / "missing"), "no folder")):
        with pytest.raises(own_programs.Refused, match=why):
            own_programs.checked(prog, bad)
    link = tmp_path / "link"
    link.symlink_to(eng)
    with pytest.raises(own_programs.Refused, match="link"):
        own_programs.checked(prog, link)
    (tmp_path / "plain").write_text("x", encoding="utf-8")
    with pytest.raises(own_programs.Refused, match="not a folder"):
        own_programs.checked(prog, tmp_path / "plain")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(own_programs.Refused, match="does not hold it"):
        own_programs.checked(prog, empty)
    # Haskap's own places and the folders of secrets, and the folders holding them.
    from harness import paths

    inside = paths.state_dir() / "UE"
    _engine(inside)
    with pytest.raises(own_programs.Refused, match="Haskap's own or private"):
        own_programs.checked(prog, inside.resolve())
    monkeypatch.setattr(own_programs, "_guarded", lambda: [tmp_path / "UE" / "Engine" / "keys"])
    with pytest.raises(own_programs.Refused, match="Haskap's own or private"):
        own_programs.checked(prog, eng)


def _save(account_id: str, values: dict, monkeypatch) -> None:
    real = accounts._read
    monkeypatch.setattr(accounts, "_read", lambda: {**real(), account_id: values})


@LINUX_ONLY
def test_the_broker_gives_a_companions_own_programs(tmp_path, monkeypatch, accepted):
    eng = _engine(tmp_path / "UE")
    eds = _editors(tmp_path / "Hub" / "Editor")
    _save("unreal-engine-folder", {"UNREAL_ENGINE_FOLDER": str(eng)}, monkeypatch)
    real_read = accounts._read
    monkeypatch.setattr(accounts, "_read", lambda: {
        **real_read(), "unity-editors": {"UNITY_EDITORS_FOLDER": str(eds)}})
    inst = tmp_path / "unity-inst"
    (inst / "bin").mkdir(parents=True)
    (inst / "bin" / "unity").write_text("#!/bin/sh\n", encoding="utf-8")
    (inst / "bin" / "unity").chmod(0o755)
    real = install.installed
    monkeypatch.setattr(install, "installed", lambda e: inst if e.id == UNITY else (
        e.source_dir if e.id == UNREAL else real(e)))
    home = tmp_path / "home"
    for pid in ("gamedev-skills", "claude-code-game-studios"):
        path: list[str] = []
        mounts, env = broker._companions(_e(pid), None, [], home=home, path=path)
        assert ("--ro-bind", str(eng), str(eng)) in mounts
        assert ("--bind", str(eng / "Engine/Saved"), str(eng / "Engine/Saved")) in mounts
        assert ("--ro-bind", str(eds), str(eds)) in mounts
        assert env["UNREAL_ENGINE_FOLDER"] == str(eng) and env["UNITY_EDITORS_FOLDER"] == str(eds)
        assert path == [str(eng / "Engine/Binaries/Linux"), str(eng / "Engine/Build/BatchFiles")]
        assert ("--symlink", str((inst / "bin" / "unity").resolve()),
                f"{packs.TOOLS_INSIDE}/unity") in mounts
        # Unity's folders, those of the runs on its project (here none), with the person's licence
        # from Haskap's folder for the Unity CLI in them.
        from harness.entries import vendor_signins

        top = vendor_signins.root().resolve()
        for kept, rel in ((f"{UNITY}.projects/no-project", ".config/unity3d"),
                          (UNITY, ".local/share/unity3d/Unity")):
            assert ("--bind", str(top / kept / "home" / rel), str(home / rel)) in mounts
        # On a machine (no home): neither the person's programs nor their sign-in.
        mounts, env = broker._companions(_e(pid), None, [])
        assert not any(str(eng) in m or str(eds) in m for m in mounts)
    # Its terms not accepted: left out.
    accepted(unreal_engine=False, unity_cli=False)
    mounts, env = broker._companions(_e("gamedev-skills"), None, [], home=home, path=[])
    assert not any(str(eng) in m or str(eds) in m for m in mounts) and not env
    # A folder that fails its checks stops the run, saying why.
    accepted(unreal_engine=True)
    _save("unreal-engine-folder", {"UNREAL_ENGINE_FOLDER": str(tmp_path)}, monkeypatch)
    with pytest.raises(broker.Refused, match="does not hold it"):
        broker._companions(_e("gamedev-skills"), None, [], home=home, path=[])


# On a machine: the person's own programs as they saved them (the machine's folders at those
# paths, found and checked there by its agent: tests/entries/test_remote_entry.py), never this
# computer's, their variables and PATH as here.
@LINUX_ONLY
def test_a_machines_run_is_given_the_own_programs_folders_there(tmp_path, monkeypatch,
                                                                 accepted):
    eng, eds = tmp_path / "elsewhere" / "UE", tmp_path / "elsewhere" / "Editor"
    real_read = accounts._read
    monkeypatch.setattr(accounts, "_read", lambda: {
        **real_read(), "unreal-engine-folder": {"UNREAL_ENGINE_FOLDER": str(eng)},
        "unity-editors": {"UNITY_EDITORS_FOLDER": str(eds)}})
    inst = tmp_path / "unity-inst"
    (inst / "bin").mkdir(parents=True)
    (inst / "bin" / "unity").write_text("#!/bin/sh\n", encoding="utf-8")
    (inst / "bin" / "unity").chmod(0o755)
    real = install.installed
    monkeypatch.setattr(install, "installed", lambda e: inst if e.id == UNITY else (
        e.source_dir if e.id == UNREAL else real(e)))
    there: list[dict] = []
    path: list[str] = []
    mounts, env = broker._companions(_e("gamedev-skills"), None, [], path=path,
                                     machine_own=there)
    # Not here (the folders are not on this computer): nothing bound here, nothing shipped.
    assert not any(str(eng) in m or str(eds) in m for m in mounts)
    by = {p["field"]: p for p in there}
    assert by["UNREAL_ENGINE_FOLDER"]["path"] == str(eng)
    assert by["UNREAL_ENGINE_FOLDER"]["marks"] == list(_prog(UNREAL).marks)
    assert by["UNREAL_ENGINE_FOLDER"]["writes"] == list(_prog(UNREAL).writes)
    assert by["UNITY_EDITORS_FOLDER"]["path"] == str(eds)
    assert env["UNREAL_ENGINE_FOLDER"] == str(eng) and env["UNITY_EDITORS_FOLDER"] == str(eds)
    # (Each folder its programs may be in, whatever system the machine runs.)
    assert path == [f"{eng}/Engine/Binaries/Linux", f"{eng}/Engine/Binaries/Win64",
                    f"{eng}/Engine/Build/BatchFiles"]
    # A saved path that is not a full plain one is refused here, before anything is sent.
    monkeypatch.setattr(accounts, "_read", lambda: {
        **real_read(), "unreal-engine-folder": {"UNREAL_ENGINE_FOLDER": "UE/../x"}})
    with pytest.raises(broker.Refused, match="full plain path"):
        broker._companions(_e("gamedev-skills"), None, [], path=[], machine_own=[])
    # Both entries run on machines (test_contract: every entry on every compute).
    assert _e(UNREAL).manifest.compute.machine and _e(UNITY).manifest.compute.machine


def _gamedev_jail_ready() -> bool:
    from tests.entries.test_gamedev_skills import _jail_ready as ready

    return ready()


# The real jail of a Game Dev Skills run: a stand-in Unreal Engine read-only at its own path,
# its programs on PATH and its Saved folder writable, and a Unity editors folder with `unity`.
@pytest.mark.skipif(not _gamedev_jail_ready(),
                    reason="Game Dev Skills, a display or bubblewrap is not installed")
def test_a_game_dev_skills_jail_sees_the_persons_own_engines(tmp_path, monkeypatch, accepted):
    from tests.entries.test_gamedev_skills import _jailed

    eng = _engine(tmp_path / "UE")
    eds = _editors(tmp_path / "Hub" / "Editor")
    real_read = accounts._read
    monkeypatch.setattr(accounts, "_read", lambda: {
        **real_read(), "unreal-engine-folder": {"UNREAL_ENGINE_FOLDER": str(eng)},
        "unity-editors": {"UNITY_EDITORS_FOLDER": str(eds)}})
    inst = tmp_path / "unity-inst"
    (inst / "bin").mkdir(parents=True)
    (inst / "bin" / "unity").write_text("#!/bin/sh\necho stand-in unity \"$@\"\n", encoding="utf-8")
    (inst / "bin" / "unity").chmod(0o755)
    real = install.installed
    monkeypatch.setattr(install, "installed", lambda e: inst if e.id == UNITY else (
        e.source_dir if e.id == UNREAL else real(e)))
    script = ('UnrealEditor-Cmd -run=DataValidation; RunUAT.sh BuildCookRun; '
              'touch "$UNREAL_ENGINE_FOLDER/Engine/x" 2>/dev/null || echo engine-read-only; '
              'touch "$UNREAL_ENGINE_FOLDER/Engine/Saved/log" && echo saved-writable; '
              'test -x "$UNITY_EDITORS_FOLDER/6000.3.7f1/Editor/Unity" && echo editor-there; '
              'unity build --editor-path "$UNITY_EDITORS_FOLDER/6000.3.7f1/Editor/Unity"; '
              'command -v Unity || echo no-raw-editor')
    proc = _jailed(tmp_path, script, timeout=120)
    out = proc.stdout + proc.stderr
    for said in ("stand-in UnrealEditor-Cmd -run=DataValidation", "stand-in RunUAT.sh BuildCookRun",
                 "engine-read-only", "saved-writable", "editor-there",
                 f"stand-in unity build --editor-path {eds}/6000.3.7f1/Editor/Unity",
                 "no-raw-editor"):
        assert said in out, out[-3000:]


# A stand-in Unreal Engine for Windows: its editor programs (Windows' cmd.exe under their
# names, a real program to start) and RunUAT.bat, which echoes what it is asked.
def _win_engine(root: Path) -> Path:
    win64 = root / "Engine" / "Binaries" / "Win64"
    win64.mkdir(parents=True)
    cmd = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe"
    for name in ("UnrealEditor-Cmd.exe", "UnrealEditor.exe"):
        shutil.copy2(cmd, win64 / name)
    bat = root / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat"
    bat.parent.mkdir(parents=True)
    bat.write_text("@echo stand-in RunUAT.bat %*\r\n", encoding="utf-8")
    (root / "Engine" / "Saved").mkdir()
    return root


# On Windows: the Launcher's or a source build's engine folder (Engine/Binaries/Win64), written
# as Explorer copies it too; never a drive's root, Windows, Program Files or the Users folder.
@WINDOWS_ONLY
def test_a_windows_engine_folder_is_checked(tmp_path):
    prog = _prog(UNREAL)
    eng = _win_engine(tmp_path / "UE")
    assert own_programs.checked(prog, eng) == eng
    assert own_programs.checked(prog, str(eng) + "\\") == eng
    assert own_programs.checked(prog, str(eng).replace("\\", "/")) == eng
    for bad, why in (("UE", "full path"), (rf"{eng}\..\UE", "plain path"),
                     ("C:\\", "system or home"),
                     (os.environ.get("SystemRoot", r"C:\Windows"), "system or home"),
                     (os.environ.get("ProgramFiles", r"C:\Program Files"), "system or home"),
                     (str(Path.home().parent), "system or home"),
                     (str(Path.home()), "system or home"),
                     (str(tmp_path / "missing"), "no folder")):
        with pytest.raises(own_programs.Refused, match=why):
            own_programs.checked(prog, bad)
    linux = _engine(tmp_path / "LinuxUE")
    assert own_programs.checked(prog, linux) == linux
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(own_programs.Refused, match="does not hold it"):
        own_programs.checked(prog, empty)


# Its folders for the jail on Windows: the engine read-only, its Saved folder writable, and
# Engine/Binaries/Win64 and Engine/Build/BatchFiles (the folders that are there) on PATH.
@WINDOWS_ONLY
def test_a_windows_engine_is_given_with_its_win64_programs(tmp_path, monkeypatch):
    eng = _win_engine(tmp_path / "UE")
    _save("unreal-engine-folder", {"UNREAL_ENGINE_FOLDER": str(eng)}, monkeypatch)
    mounts, env, path = own_programs.mounts(_e(UNREAL))
    assert mounts == [("--ro-bind", str(eng), str(eng)),
                      ("--bind", str(eng / "Engine/Saved"), str(eng / "Engine/Saved"))]
    assert env == {"UNREAL_ENGINE_FOLDER": str(eng)}
    assert path == [str(eng / "Engine/Binaries/Win64"), str(eng / "Engine/Build/BatchFiles")]


UNREAL_CLIENT = r"""
import os, shutil, subprocess
eng = os.environ["UNREAL_ENGINE_FOLDER"]
ed = shutil.which("UnrealEditor-Cmd")
print("editor-on-path" if ed and os.path.dirname(ed).lower() ==
      os.path.join(eng, "Engine", "Binaries", "Win64").lower() else f"editor {ed}")
print(subprocess.run([ed, "/d", "/c", "echo stand-in UnrealEditor-Cmd -run=DataValidation"],
                     capture_output=True, text=True, check=False).stdout.strip())
print(subprocess.run(["cmd.exe", "/d", "/c", "RunUAT.bat BuildCookRun"],
                     capture_output=True, text=True, check=False).stdout.strip())
try:
    open(os.path.join(eng, "Engine", "x"), "w").close()
    print("engine-writable")
except OSError:
    print("engine-read-only")
with open(os.path.join(eng, "Engine", "Saved", "log"), "w") as f:
    f.write("x")
print("saved-writable")
"""


def _win_jail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return sys.platform == "win32" and _bwrap_works()


# The real Windows jail of an Unreal Engine run: the person's engine (a stand-in) read-only at
# its own path, UnrealEditor-Cmd.exe found on PATH and started, RunUAT.bat run through cmd.exe,
# and only its Saved folder writable.
@pytest.mark.skipif(not _win_jail_ready(), reason="the Windows sandbox is not available here")
def test_an_unreal_run_on_windows_uses_the_persons_engine_in_the_jail(tmp_path, monkeypatch,
                                                                     accepted):
    import subprocess

    from harness.runtime import winsock_unix
    from harness.runtime.run_env import subprocess_env

    eng = _win_engine(tmp_path / "UE")
    _save("unreal-engine-folder", {"UNREAL_ENGINE_FOLDER": str(eng)}, monkeypatch)
    real = install.installed
    monkeypatch.setattr(install, "installed",
                        lambda e: e.source_dir if e.id == UNREAL else real(e))
    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ws / "client.py").write_text(UNREAL_CLIENT, encoding="utf-8")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": UNREAL, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py")],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws)},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    cmd, env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=600, check=False)
    finally:
        relay.close()
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out[-3000:]
    for said in ("editor-on-path", "stand-in UnrealEditor-Cmd -run=DataValidation",
                 "stand-in RunUAT.bat BuildCookRun", "engine-read-only", "saved-writable"):
        assert said in out, out[-3000:]
    assert not (eng / "Engine" / "x").exists()
    assert (eng / "Engine" / "Saved" / "log").read_text(encoding="utf-8") == "x"
