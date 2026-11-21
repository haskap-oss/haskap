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
    assert set(m.install.release) == {"linux-x64"} and m.compute.platforms == ("linux-x64",)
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
    assert m.pack.tools == {"Unity": "unity/Editor/Unity", "unity": "unity/Editor/Unity"}


def test_its_sign_in_is_unity_hubs_own_in_the_persons_terminal(tmp_path, monkeypatch):
    e = _entry()
    a = e.manifest.pack.account
    monkeypatch.setattr(install, "installed", lambda _e: tmp_path / "inst")
    card = accounts.card(e)
    where = accounts.folder("unity")
    assert card["name"] == "Unity account" and card["signed_in"] is False
    assert card["signin"] == f"HOME={where}/home {tmp_path}/inst/hub/usr/lib/unityhub/unityhub"
    # Signed in when Unity's licence file is there; it is never read.
    lic = tmp_path / "acct" / "home/.local/share/unity3d/Unity/licenses"
    lic.mkdir(parents=True)
    assert not accounts.signed_in(a, tmp_path / "acct")
    (lic / "UnityEntitlementLicense.xml").write_bytes(b"\x00not read")
    assert accounts.signed_in(a, tmp_path / "acct")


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
