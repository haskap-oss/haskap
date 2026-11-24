# tests/entries/test_android_sdk.py
# Purpose: Checks Google's Android SDK (adapters/android_sdk_adapter, non-free: Google's Android
#   SDK licence agreement), a vendor program Android Skills needs (adapters/index.yaml
#   requirements, no card of its own since 2026-11): its source record is a vendor terms record of the agreement's text,
#   pinned by the hash its install asks the person to accept; its parts are Google's files by
#   sha256, laid out as sdkmanager lays them out, with JDK 17 and a debug keystore
#   made at install; Android Skills runs only once its licence is accepted; Game Dev Skills is
#   given its tools and Godot's export settings once it is installed and accepted, and runs as before
#   without it; and, where both are installed, the real jail exporting a tiny Godot project to a
#   debug APK signed with the keystore made at install.
# Used by: pytest (scripts/run_tests.py collects it). The jailed export runs where Game Dev
#   Skills and the Android SDK are installed (the person accepts Google's licence in Android
#   Skills' Setup first) and a sandbox can start.

from __future__ import annotations

import shutil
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


def _sdk() -> registry.Entry:
    e = registry.requirement("android-sdk")
    assert e is not None, "android-sdk is not among adapters/index.yaml's requirements"
    return e


def test_it_is_non_free_under_google_s_terms_pinned_as_a_vendor_terms_record():
    e = _sdk()
    m = e.manifest
    assert areas.area(m) == areas.NON_FREE and "android-sdk" not in registry.listed()
    assert areas.licence_line(m) == "Android SDK License · non-free"
    assert "Android app" in areas.question(m)
    rec = upstream.read_record(e.source_dir)
    assert rec["kind"] == upstream.VENDOR_TERMS and m.upstream.kind == "vendor-terms"
    assert rec["terms"]["extract"] == {"xml_element": "license", "id": "android-sdk-license"}
    assert rec["terms"]["url"] == "https://dl.google.com/android/repository/repository2-3.xml"
    # What its install asks the person to accept is exactly the pinned terms' text.
    assert m.install.accept.file == rec["terms"]["file"] == "TERMS.txt"
    assert m.install.accept.sha256 == rec["terms"]["sha256"]
    assert m.install.accept.title == "Android Software Development Kit License Agreement"
    assert m.upstream.tag == rec["terms"]["date"] == "2019-01-16"


def test_its_parts_are_google_s_files_laid_out_as_sdkmanager_does():
    m = _sdk().manifest
    ours = [m.install.release["linux-x64"], *m.install.extra["linux-x64"]]
    google = [d for d in ours if d.url.startswith("https://dl.google.com/android/repository/")]
    assert {d.url.rsplit("/", 1)[1] for d in google} == {
        "commandlinetools-linux-15641748_latest.zip", "platform-tools_r37.0.1-linux.zip",
        "build-tools_r36_linux.zip", "platform-36_r02.zip", "platform-37.0_r02.zip",
        "android-ndk-r27c-linux.zip", "cmake-3.22.1-linux.zip"}
    assert all(len(d.sha256) == 64 and d.size > 0 for d in ours)
    where = {d.url.rsplit("/", 1)[1]: (d.to, d.strip) for d in ours}
    assert where["commandlinetools-linux-15641748_latest.zip"] == ("sdk/cmdline-tools/latest", 1)
    assert where["build-tools_r36_linux.zip"] == ("sdk/build-tools/36.0.0", 1)
    assert where["android-ndk-r27c-linux.zip"] == ("sdk/ndk/27.2.12479018", 1)
    assert where["platform-36_r02.zip"] == ("sdk/platforms", 0)
    assert where["OpenJDK17U-jdk_x64_linux_hotspot_17.0.21.1_2.tar.gz"] == ("jdk", 1)
    assert set(m.install.release) == {"linux-x64"} and m.platforms == ("linux-x64",)
    # The debug keystore, made with the JDK's keytool when it is installed.
    (keystore,) = m.install.builds["linux-x64"]
    assert keystore.makes == ("debug.keystore",) and keystore.steps[0][0] == "keytool"
    assert "androiddebugkey" in keystore.steps[0]
    env = m.pack.env
    assert env["ANDROID_HOME"] == "{install}/sdk" and env["JAVA_HOME"] == "{install}/jdk"
    # All three: Godot refuses an export with only some of them.
    assert env["GODOT_ANDROID_KEYSTORE_DEBUG_PATH"] == "{install}/debug.keystore"
    assert env["GODOT_ANDROID_KEYSTORE_DEBUG_USER"] == "androiddebugkey"
    assert env["GODOT_ANDROID_KEYSTORE_DEBUG_PASSWORD"] == "android"
    assert m.risk.tier == "R2" and packs.problems(_sdk()) == []


def test_android_skills_runs_only_once_its_licence_is_accepted(tmp_path, monkeypatch):
    req = {"entry": "claude-code", "pack": "android-skills"}
    assert not licence_accept.accepted(_sdk())
    with pytest.raises(broker.Refused, match="only once you accept Android Software"):
        broker._pack_tool_mounts(req, None)
    sdk = _sdk()
    licence_accept.accept(sdk, sdk.manifest.install.accept.sha256, who="test")
    inst = tmp_path / "sdk-install"
    _standin(inst)
    monkeypatch.setattr(install, "own_installed",
                        lambda e: inst if e.id == "android-sdk" else tmp_path / "skills")
    (tmp_path / "skills" / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "skills" / "venv" / "bin" / "python3").write_text("")
    pack, mounts = broker._pack_tool_mounts(req, None)
    more, env = broker._companions(pack, None, mounts)
    assert pack.id == "android-skills"
    assert any(m[0] == "--symlink" and m[2].endswith("/sdkmanager") for m in more)
    assert env["ANDROID_HOME"] == f"{inst.resolve()}/sdk"


# A stand-in of the Android SDK's installation: each of its tools a small file.
def _standin(root: Path) -> None:
    m = _sdk().manifest
    for rel in m.pack.tools.values():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("#!/bin/sh\n")
        (root / rel).chmod(0o755)
    (root / "debug.keystore").write_bytes(b"ks")


def test_game_dev_skills_uses_it_only_once_installed_and_accepted(tmp_path, monkeypatch):
    gamedev = registry.get("gamedev-skills")
    # Through Android Skills, which brings the SDK (its card is where it is installed).
    assert gamedev.manifest.pack.companions == ("android-skills",)
    # Never needed: Game Dev Skills stays in main.
    assert areas.area(gamedev.manifest) == areas.MAIN
    taken = [("--symlink", "/x/java", f"{packs.TOOLS_INSIDE}/java")]
    assert broker._companions(gamedev, None, taken) == ([], {})
    inst = tmp_path / "sdk-install"
    _standin(inst)
    real = install.own_installed
    monkeypatch.setattr(install, "own_installed",
                        lambda e: inst if e.id == "android-sdk" else real(e))
    # Installed but its licence not accepted here: still left out.
    assert broker._companions(gamedev, None, taken) == ([], {})
    sdk = _sdk()
    licence_accept.accept(sdk, sdk.manifest.install.accept.sha256, who="test")
    mounts, env = broker._companions(gamedev, None, taken)
    root = inst.resolve()
    assert ("--ro-bind", str(root), str(root)) in mounts
    links = {m[2].rsplit("/", 1)[1]: m[1] for m in mounts if m[0] == "--symlink"}
    # Its tools, but never one of the pack's own names (Game Dev Skills' Java 25 stays `java`).
    assert {"sdkmanager", "adb", "apksigner", "keytool"} <= set(links) and "java" not in links
    assert links["apksigner"] == str(root / "sdk/build-tools/36.0.0/apksigner")
    assert env["ANDROID_HOME"] == f"{root}/sdk" and env["JAVA_HOME"] == f"{root}/jdk"
    assert env["GODOT_ANDROID_KEYSTORE_DEBUG_PATH"] == f"{root}/debug.keystore"


def _jail_ready() -> bool:
    from harness.runtime import display

    g, s = registry.get("gamedev-skills"), registry.requirement("android-sdk")
    return (g is not None and s is not None and shutil.which("bwrap") is not None
            and install.platform_key() == "linux-x64" and install.installed(g) is not None
            and install.installed(s) is not None and display.server() is not None)


# A tiny Godot project with an Android preset: a debug APK for arm64, Godot's own template APK
# (no Gradle build), signed with the debug keystore its settings name.
ANDROID_GAME = {
    "game/project.godot": ('config_version=5\n\n[application]\n\nconfig/name="Berries"\n'
                           'run/main_scene="res://main.tscn"\n'
                           'config/features=PackedStringArray("4.7")\n\n[rendering]\n\n'
                           'renderer/rendering_method="gl_compatibility"\n'
                           'renderer/rendering_method.mobile="gl_compatibility"\n'
                           'textures/vram_compression/import_etc2_astc=true\n'),
    "game/main.gd": 'extends Node\n\nfunc _ready() -> void:\n\tprint("berries=%d" % (6 * 7))\n',
    "game/main.tscn": ('[gd_scene load_steps=2 format=3]\n\n'
                       '[ext_resource type="Script" path="res://main.gd" id="1"]\n\n'
                       '[node name="Main" type="Node"]\nscript = ExtResource("1")\n'),
    "game/export_presets.cfg": ('[preset.0]\n\nname="Android"\nplatform="Android"\n'
                                'runnable=true\nexport_filter="all_resources"\n'
                                'export_path="build/berries.apk"\n\n[preset.0.options]\n\n'
                                'gradle_build/use_gradle_build=false\n'
                                'architectures/arm64-v8a=true\narchitectures/armeabi-v7a=false\n'
                                'architectures/x86=false\narchitectures/x86_64=false\n'
                                'package/unique_name="org.haskap.berries"\n'
                                'package/name="Berries"\nversion/code=1\n'
                                'version/name="1.0"\n'),
}


# The real jail, offline: Godot (Game Dev Skills) imports the project and exports a debug APK
# with the Android SDK's settings (ANDROID_HOME, JAVA_HOME, its debug keystore), and the SDK's
# apksigner verifies it is signed by that keystore's androiddebugkey.
@pytest.mark.skipif(not _jail_ready(),
                    reason="gamedev-skills, android-sdk, Xvfb or bubblewrap is not installed")
def test_the_jail_exports_a_tiny_godot_project_to_a_signed_debug_apk(tmp_path, monkeypatch):
    from tests.entries.test_gamedev_skills import _files, _jailed

    # Installed means the person accepted Google's licence (its install is refused before);
    # this test's own state folder is empty, so it is taken as accepted here.
    monkeypatch.setattr(licence_accept, "accepted", lambda e: True)
    inst = install.installed(registry.get("gamedev-skills")).resolve()
    _files(tmp_path / "run" / "ws", ANDROID_GAME)
    proc = _jailed(tmp_path, (
        "set -e; echo ANDROID_HOME=$ANDROID_HOME; cd game; "
        "mkdir -p ~/.local/share/godot/export_templates build; "
        f"ln -sfn {inst}/templates ~/.local/share/godot/export_templates/4.7.2.stable; "
        "timeout 300 godot --headless --path . --import; "
        "timeout 600 godot --headless --path . --export-debug Android build/berries.apk; "
        "apksigner verify --print-certs build/berries.apk"), timeout=1500)
    assert proc.returncode == 0, (proc.stdout[-4000:], proc.stderr[-4000:])
    assert "ANDROID_HOME=/" in proc.stdout
    assert "CN=Android Debug" in proc.stdout, proc.stdout[-2000:]
    assert (tmp_path / "run" / "ws" / "game" / "build" / "berries.apk").stat().st_size > 1 << 20
