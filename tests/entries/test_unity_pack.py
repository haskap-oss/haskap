# tests/entries/test_unity_pack.py
# Purpose: Checks the Unity entry: the Unity editor (6000.3.29f1) with its build support for every
#   platform, in the non-free area (Unity's terms, on the person's own Unity account; its source
#   record in nonfree_upstream/unity; labelled "non-free"; asked about before a plan uses it),
#   never a shelf of its own; Game Dev Skills' nine unity-* skills given from that pack's pinned
#   source (pack.skills_from), which no longer carries them; every download pinned by sha256;
#   the person's licence kept in Haskap's folder for the entry, its sign-in Unity Hub's own,
#   given as words for the person's terminal, and the editor's licence folders bound at their
#   places in its host's jail home; signed in read only from whether Unity's licence file is
#   there.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

import pytest

from harness.entries import areas, broker, install, packs, registry, shelves
from harness.entries import vendor_signins as accounts
from harness.haskap_agents import planner


def _entry() -> registry.Entry:
    e = registry.get("unity")
    assert e is not None, "unity is not listed in adapters/index.yaml"
    return e


def test_it_is_non_free_kept_apart_labelled_and_asked_about():
    e = _entry()
    m = e.manifest
    assert m.upstream.licence == "LicenseRef-Unity-Terms"
    assert areas.area(m) == areas.NON_FREE
    assert areas.licence_line(m) == "Unity Terms · non-free"
    assert e.source_dir.parent.name == "nonfree_upstream"
    q, why = planner.licence_question("unity")
    assert why == "" and q["entry"] == "unity" and "your plan" in q["question"]
    assert "Unity Personal" in areas.terms(m.upstream.licence)[0]
    # With the games, never a shelf of its own.
    assert m.shelf == registry.get("gamedev-skills").manifest.shelf == "games"
    assert shelves.problem(m.shelf, m.group) == ""


def test_it_gives_game_dev_skills_unity_skills_from_that_packs_source():
    e = _entry()
    gd = registry.get("gamedev-skills")
    assert e.manifest.pack.skills_from == "gamedev-skills"
    got = packs.skills(e)
    assert [n for n, _ in got] == [
        "unity-csharp-scripting", "unity-scriptableobjects", "unity-physics", "unity-animation",
        "unity-input-system", "unity-navmesh", "unity-tilemap-2d", "unity-build-pipeline",
        "unity-build-size"]
    for _n, folder in got:
        assert gd.source_dir.resolve() in folder.parents
    # Game Dev Skills (main) does not carry them.
    assert not [s for s in gd.manifest.pack.skills if s.name.startswith("unity-")]
    assert areas.area(gd.manifest) == areas.MAIN


def test_every_download_is_pinned_and_the_build_support_is_complete():
    m = _entry().manifest
    assert set(m.install.release) == {"linux-x64", "darwin-arm64", "darwin-x64"}
    assert m.compute.platforms == ("linux-x64",)
    assert m.install.release["linux-x64"].url.endswith("/Unity-6000.3.29f1.tar.xz")
    downloads = [m.install.release["linux-x64"], *m.install.extra["linux-x64"]]
    assert all(d.url.startswith("https://") and len(d.sha256) == 64 and d.size for d in downloads)
    names = " ".join(d.url.rsplit("/", 1)[1] for d in downloads)
    for part in ("Linux-IL2CPP", "Linux-Server", "WebGL", "iOS", "VisionOS", "Windows-Mono",
                 "Windows-Server", "Mac-Mono", "Mac-Server", "Android", "jdk17",
                 "android-ndk-r27c", "build-tools_r36", "platform-tools", "commandlinetools",
                 "UnityHubSetup-4.0.1"):
        assert part in names, part
    pkgs = [d for d in downloads if d.unpack == "pkg"]
    assert len(pkgs) == 5
    assert m.pack.platform_tools["linux-x64"] == {"Unity": "unity/Editor/Unity",
                                                  "unity": "unity/Editor/Unity"}
    assert m.install.program == "unity/Editor/Unity"


# On a Mac: the editor and its twelve modules as Unity Hub installs them for each Mac, every
# download pinned (Unity's md5 checked when pinned), Unity Hub from its updater's zip and the NDK
# from Google's zip (no disk image), the editor's program in Unity.app.
@pytest.mark.parametrize("plat", ["darwin-arm64", "darwin-x64"])
def test_a_macs_editor_and_modules_are_pinned_where_unity_hub_puts_them(plat):
    m = _entry().manifest
    editor = m.install.release[plat]
    assert editor.unpack == "pkg" and editor.to == "unity" and editor.strip == 1
    assert ("MacEditorInstallerArm64" if plat == "darwin-arm64" else "MacEditorInstaller/") \
        in editor.url
    extra = m.install.extra[plat]
    assert all(d.url.startswith("https://") and len(d.sha256) == 64 and d.size
               for d in (editor, *extra))
    assert not [d for d in (editor, *extra) if d.url.endswith(".dmg")]
    modules = {d.url.rsplit("/", 1)[1].split("-Support")[0].removeprefix("UnitySetup-"): d.to
               for d in extra if d.unpack == "pkg"}
    assert set(modules) == {"Linux-IL2CPP", "Linux-Mono", "Linux-Server", "Mac-IL2CPP",
                            "Mac-Server", "Windows-Mono", "Windows-Server", "WebGL", "iOS",
                            "AppleTV", "VisionOS", "Android"}
    assert modules["iOS"] == "unity/PlaybackEngines"
    assert modules["Mac-IL2CPP"] == "unity/Unity.app/Contents/PlaybackEngines/MacStandaloneSupport"
    names = " ".join(d.url for d in extra)
    for part in ("jdk17.0.21-9", "android-ndk-r27c-darwin.zip", "cmake-3.22.1-darwin.zip",
                 "build-tools_r36_macosx.zip", "platform-tools_r3", "commandlinetools-mac",
                 "platform-37.0_r02", "UnityHubSetup-4.0.1-"):
        assert part in names, part
    assert m.install.programs[plat] == "unity/Unity.app/Contents/MacOS/Unity"
    assert m.pack.platform_tools[plat]["Unity"] == "unity/Unity.app/Contents/MacOS/Unity"
    assert "Library/Unity" in m.pack.account.home


def test_the_program_is_each_platforms_own(monkeypatch, tmp_path):
    e = _entry()
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    assert install.program(e, tmp_path) == tmp_path / "unity/Unity.app/Contents/MacOS/Unity"
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    assert install.program(e, tmp_path) == tmp_path / "unity/Editor/Unity"


def test_its_sign_in_is_unity_hubs_own_window_and_is_required(tmp_path, monkeypatch):
    e = _entry()
    a = e.manifest.pack.account
    monkeypatch.setattr(install, "installed", lambda _e: tmp_path / "inst")
    card = accounts.card(e)
    where = accounts.folder("unity")
    assert card["name"] == "Unity account" and card["signed_in"] is False
    assert card["required"] is True and card["how"] == "window"
    assert accounts.blocker(e) == "Sign in to Unity first."
    got = accounts.launch(e, "signin")
    assert got["argv"] == [f"{tmp_path}/inst/hub/usr/lib/unityhub/unityhub"]
    assert got["env"]["HOME"] == f"{where}/home"
    # Signed in when Unity's named-user licence is where Unity 6 keeps it on Linux
    # (~/.config/unity3d/Unity/licenses/, its activation FAQ); it is never read. A file of the
    # same name in the old place is not taken for it.
    old = tmp_path / "acct" / "home/.local/share/unity3d/Unity/licenses"
    old.mkdir(parents=True)
    (old / "UnityEntitlementLicense.xml").write_bytes(b"\x00stand-in")
    assert not accounts.signed_in(a, tmp_path / "acct")
    lic = tmp_path / "acct" / "home/.config/unity3d/Unity/licenses"
    lic.mkdir(parents=True)
    assert not accounts.signed_in(a, tmp_path / "acct")
    (lic / "UnityEntitlementLicense.xml").write_bytes(b"\x00not read")
    assert accounts.signed_in(a, tmp_path / "acct")
    # The folder it is in is the one bound at ~/.config/unity3d in its host's jail.
    assert ".config/unity3d" in a.home


def test_the_editors_licence_folders_are_bound_in_its_hosts_jail_home(tmp_path, monkeypatch):
    inst, ws, ptmp, home = (tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp",
                            tmp_path / "run" / "home")
    for d in (ws, ptmp, home, inst / "unity/Editor"):
        d.mkdir(parents=True)
    (inst / "unity/Editor/Unity").write_text("")
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda _e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda _p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "claude-code", "pack": "unity",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {"HOME": str(home)}, "chdir": str(ws),
                    "ro": [], "rw": [str(tmp_path / "run")]}}
    from tests.entries.test_gamedev_skills import _Screen

    cmd, _env, _tok = b.command(req, display=_Screen())
    where = accounts.folder("unity").resolve()
    binds = [cmd[i + 1:i + 3] for i in range(len(cmd) - 2) if cmd[i] == "--bind"]
    for rel in (".local/share/unity3d", ".config/unity3d"):
        assert [str(where / "home" / rel), str(home / rel)] in binds, rel
        assert Path(where / "home" / rel).is_dir()
    # Unity Hub's own folder (its sign-in) is never bound into the jail.
    assert not any("UnityHub" in a for pair in binds for a in pair)
