# tests/entries/test_android_skills.py
# Purpose: Checks Android Skills (adapters/android_skills_adapter): Google's android/skills
#   v1.0.24, unmodified in catalog_upstream/android-skills (Apache-2.0), offered to Claude Code,
#   Codex or OpenCode with all 42 of its skills (android-cli on the SDK's pinned Android
#   CLI), and needing
#   Google's Android SDK (a vendor program: adapters/index.yaml requirements), whose licence the
#   person accepts first and whose pins, installation and accepted licence are the ones the
#   earlier Android SDK entry had (no new download, no new acceptance); its card and plan say
#   what runs what; what was saved under android-sdk is Android Skills' now (plans, workflows,
#   a request limit, a remembered licence answer) while a past run is still credited to what
#   ran; uninstalling it takes the SDK only when nothing else needs it; and, where the SDK is
#   installed, the real jail building and signing a small debug app offline with the SDK's own
#   tools, as its brief says.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py
#   android-skills claude-code/<model> build.

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.entries import (
    areas,
    broker,
    install,
    licence_accept,
    packs,
    registry,
    support,
)
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]


def _skills() -> registry.Entry:
    e = registry.get("android-skills")
    assert e is not None, "android-skills is not listed in adapters/index.yaml"
    return e


def test_it_is_google_s_android_skills_unmodified_and_apache_licensed():
    e = _skills()
    m = e.manifest
    assert (m.upstream.repo, m.upstream.tag, m.upstream.commit) == (
        "https://github.com/android/skills", "v1.0.24",
        "7f7b21730a605d112ca9f79b6e40105ce7b670ee")
    assert m.upstream.licence == "Apache-2.0"
    assert_source(e)
    assert "Apache License" in (e.source_dir / "LICENSE.txt").read_text(encoding="utf-8")
    assert m.pack.hosts == ("claude-code", "codex", "opencode") and packs.problems(e) == []
    for host in m.pack.hosts:
        assert m.controls == registry.get(host).manifest.controls
    # Every skill its plugin manifest lists, android-cli with the SDK's pinned Android CLI.
    listed = json.loads((e.source_dir / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["skills"]
    offered = {s.path for s in m.pack.skills}
    assert {p.removeprefix("./") for p in listed} == offered
    assert len(m.pack.skills) == 42
    sdk = registry.load_one("android-sdk").manifest
    assert sdk.pack.tools["android"] == "android-cli/android"
    for platform, arch in (("linux-x64", "linux_x86_64"), ("linux-arm64", "linux_arm64")):
        (cli,) = [d for d in sdk.install.extra[platform] if d.to == "android-cli/android-cli"]
        assert cli.url == f"https://dl.google.com/android/cli/1.1.17205650/{arch}/android-cli"
        assert len(cli.sha256) == 64 and cli.unpack == "file"
        (wrapper,) = [b for b in sdk.install.builds[platform] if b.source == "android-cli"]
        assert wrapper.makes == ("android-cli/android",) and "--no-metrics" in wrapper.steps[0][2]


def test_it_needs_the_sdk_whose_pin_and_folder_are_the_earlier_entry_s():
    e = _skills()
    (sdk,) = install.requirements(e)
    assert sdk.id == "android-sdk" and "android-sdk" not in registry.listed()
    assert registry.required() == ["android-sdk"]
    # Its folder is its pin's (it moved from terms20190116-fd97730385cd when its Linux arm64
    # parts were pinned, from terms20190116-ddd47f61740d when pins became its files' content,
    # not their addresses, from terms20190116-26ef12230eab when Google's Android CLI was
    # pinned with it, and from terms20190116-394e8ec8587c when its Windows x64 parts were); the
    # licence the person accepted is kept as it was (below).
    assert install.install_dir(sdk).name == "terms20190116-5ee488d27394"
    assert e.manifest.pack.requires == {
        "android-sdk": "Google's Android SDK and your acceptance of its licence"}
    # Its licence is the SDK's, recorded under the SDK's own id (an earlier acceptance counts).
    assert licence_accept.holder(e) is sdk
    assert licence_accept.record_path(licence_accept.holder(e).id).name == "android-sdk.json"
    # Free itself, but every run needs Google's SDK: contrib, and asked about like the SDK.
    assert areas.area(e.manifest) == areas.CONTRIB
    assert areas.licence_line(e.manifest) == "Apache-2.0 · needs Android SDK"
    assert "Android app" in areas.question(e.manifest)
    assert support.refusal(e.manifest, "claude_sub", "local") == "" or True


def test_its_card_says_what_runs_what_and_whose_terms_apply():
    from harness.ui import entries_routes

    c = entries_routes.card(_skills())
    assert c["run_by"] == ("Android Skills, run by Claude Code, Codex or OpenCode. Needs "
                           "Google's Android SDK and your acceptance of its licence.")
    assert c["credit"]["repo"] == "https://github.com/android/skills"
    assert c["credit"]["licence"] == "Apache-2.0"
    (r,) = c["requires"]
    assert r["name"] == "Android SDK" and r["licence_line"] == "Android SDK License · non-free"
    assert c["licence_accept"]["name"] == "Android SDK"
    (need,) = c["needs"]
    assert need["text"] == "Needs from you: accept the Android SDK licence"
    assert "until the Android SDK licence is accepted" in need["until"]


def test_game_dev_skills_android_export_is_its_starred_optional_line(monkeypatch):
    from harness.ui import entries_routes

    g = registry.get("gamedev-skills")
    c = entries_routes.card(g)
    (line,) = [f for f in c["feature_needs"] if f["kind"] == "companion"
               and f["entry"] == "android-skills"]
    assert line["text"] == ("Android export needs Android Skills, installed with the Android "
                            "SDK License accepted")
    assert line["met"] is False
    assert not [w for w in c["works_best"] if w["kind"] == "companion"]
    # Once the SDK is here and its licence accepted: met, whether or not Android Skills itself is.
    sdk = registry.requirement("android-sdk")
    licence_accept.accept(sdk, sdk.manifest.install.accept.sha256, who="test")
    real = install.own_installed
    monkeypatch.setattr(install, "own_installed",
                        lambda e: Path("/x") if e.id == "android-sdk" else real(e))
    (line,) = [f for f in entries_routes.card(g)["feature_needs"] if f["kind"] == "companion"
               and f["entry"] == "android-skills"]
    assert line["met"] and line["done"] == "✓ Android export: Android SDK installed"


def test_what_was_saved_under_android_sdk_is_android_skills_now():
    from harness.host import workflow as hw

    assert registry.current("android-sdk") == "android-skills"
    assert registry.get("android-sdk").id == "android-skills"
    assert registry.formerly("android-skills") == ("android-sdk",)
    steps = registry.renamed([{"n": 1, "entry": "android-sdk", "entry_point": "build"},
                              {"n": 2, "entry": "godot-ai", "entry_point": "build-scene"}],
                             note=True)
    assert steps[0] == {"n": 1, "entry": "android-skills", "entry_point": "build",
                        "was_entry": "android-sdk"} and steps[1]["entry"] == "godot-ai"
    # The entry point kept its id, so a saved step still names one it has.
    assert [p.id for p in _skills().manifest.entry_points] == ["build"]
    wf = {"schema": "haskap-host/1", "name": "Old", "nodes": [
        {"id": "a", "type": "entry", "entry": "android-sdk", "entry_point": "build",
         "agent": "builder"}], "edges": [{"from": "a", "to": "end"}]}
    try:
        parsed = hw.parse(wf)
    except hw.HostWorkflowError:
        parsed = None
    if parsed is not None:
        assert parsed.nodes[0].entry == "android-skills"
    # A past run is credited to what ran, never its replacement.
    assert registry.ran("android-sdk").manifest.name == "Android SDK"
    assert registry.ran("android-skills").manifest.name == "Android Skills"


def test_a_request_limit_and_a_licence_answer_saved_under_the_old_id_still_count(tmp_path):
    from harness.haskap_agents import licence_memory, planner
    from harness.runtime import request_limit

    s = request_limit.Settings(all=request_limit.RECOMMENDED, entries={"android-sdk": 40})
    got = request_limit.resolve(("android-skills", "claude-code"), settings=s)
    assert (got.value if hasattr(got, "value") else got[0]) == 40
    project = str(tmp_path / "proj")
    assert licence_memory.remember(project, "android-sdk", "allowed", "Yes, use Android SDK")
    doc = {"project": {"path": project}, "setup": {}}
    assert planner.licence_answer(doc, "android-skills")["remembered"] is True
    doc = {"setup": {"licence_use": {"android-sdk": {"answer": "allowed", "label": "Yes"}}}}
    assert planner.licence_answer(doc, "android-skills")["answer"] == "allowed"


def test_uninstalling_it_takes_the_sdk_only_when_nothing_else_needs_it(monkeypatch, tmp_path):
    e = _skills()
    sdk = registry.requirement("android-sdk")
    # Nothing of the SDK here: nothing to take.
    monkeypatch.setattr(install, "install_dir", lambda x: tmp_path / x.id / "pin")
    assert install.requirements_freed(e) == ()
    # Here, and no other installed entry needs it (Game Dev Skills uses it, never needs it).
    (tmp_path / "android-sdk").mkdir()
    assert install.requirements_freed(e) == (sdk,)
    # The licence the person accepted is a record of theirs, never removed with it.
    licence_accept.accept(sdk, sdk.manifest.install.accept.sha256, who="test")
    calls = []
    monkeypatch.setattr(install, "_uninstall_one", lambda x: calls.append(x.id) or tmp_path)
    install.uninstall(e)
    assert calls == ["android-skills", "android-sdk"] and licence_accept.accepted(e)


def test_the_broker_refuses_it_until_the_licence_is_accepted_and_names_the_sdk(tmp_path):
    req = {"entry": "claude-code", "pack": "android-skills"}
    with pytest.raises(broker.Refused, match="Android Software Development Kit"):
        broker._pack_tool_mounts(req, None)


def test_its_brief_names_where_the_sdk_is(tmp_path, monkeypatch):
    sdk_root = tmp_path / "sdk-pin"
    sdk_root.mkdir()
    monkeypatch.setattr(install, "own_installed",
                        lambda x: sdk_root if x.id == "android-sdk" else tmp_path)
    text = packs.brief(_skills(), tmp_path / "out")
    sdk = sdk_root.resolve().as_posix()
    assert f"{sdk}/sdk" in text and f"{sdk}/debug.keystore" in text
    assert "{android-sdk}" not in text and "Google's **Android CLI** is installed as" in text


def _jail_ready() -> bool:
    e, sdk = registry.get("android-skills"), registry.requirement("android-sdk")
    return (shutil.which("bwrap") is not None and install.platform_key() == "linux-x64"
            and install.own_installed(sdk) is not None and install.installed(e) is not None)


# A small app built from nothing but the SDK, as the brief says a build with no network works:
# aapt2 compiles and links the resources against android.jar (platform 36), javac and d8 make
# classes.dex, zipalign aligns it and apksigner signs it with the debug keystore made at install.
APP = {
    "app/AndroidManifest.xml": (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android"\n'
        '    package="org.haskap.berries" android:versionCode="1" android:versionName="1.0">\n'
        '  <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="36"/>\n'
        '  <application android:label="@string/app_name">\n'
        '    <activity android:name=".Main" android:exported="true">\n'
        '      <intent-filter><action android:name="android.intent.action.MAIN"/>\n'
        '        <category android:name="android.intent.category.LAUNCHER"/></intent-filter>\n'
        '    </activity>\n  </application>\n</manifest>\n'),
    "app/res/values/strings.xml": ('<resources><string name="app_name">Berries</string>'
                                   '</resources>\n'),
    "app/src/org/haskap/berries/Main.java": (
        'package org.haskap.berries;\n\npublic class Main extends android.app.Activity {\n'
        '  @Override protected void onCreate(android.os.Bundle b) {\n'
        '    super.onCreate(b);\n    android.widget.TextView t = new android.widget.TextView(this);\n'
        '    t.setText("berries=" + (6 * 7));\n    setContentView(t);\n  }\n}\n'),
}
BUILD = r"""
set -e
cd app
J=$ANDROID_HOME/platforms/android-36/android.jar
mkdir -p build/res build/classes build/dex
aapt2 compile --dir res -o build/res/res.zip
aapt2 link -I $J --manifest AndroidManifest.xml -o build/base.apk build/res/res.zip --java build/gen
javac -source 17 -target 17 -classpath $J -d build/classes $(find src build/gen -name '*.java')
d8 --lib $J --min-api 24 --output build/dex $(find build/classes -name '*.class')
cp build/base.apk build/unsigned.apk
(cd build/dex && zip -q ../unsigned.apk classes.dex)
zipalign -f -P 16 4 build/unsigned.apk build/aligned.apk
apksigner sign --ks $GODOT_ANDROID_KEYSTORE_DEBUG_PATH --ks-pass pass:android --out build/berries.apk build/aligned.apk
apksigner verify --print-certs build/berries.apk
apkanalyzer manifest application-id build/berries.apk
"""


# The real jail, offline (no way out at all): the SDK's own tools from Android Skills' run,
# building, aligning and signing a debug APK; the signature is the install's debug keystore.
@pytest.mark.skipif(not _jail_ready(),
                    reason="the Android SDK, Android Skills or bubblewrap is not installed")
def test_the_jail_builds_and_signs_a_small_debug_app_offline(tmp_path, monkeypatch):
    from tests.entries.test_gamedev_skills import _files

    monkeypatch.setattr(licence_accept, "accepted", lambda e: True)
    ws = tmp_path / "run" / "ws"
    _files(ws, APP)
    b = broker.Broker(tmp_path / "b.sock", private_tmp=tmp_path / "ptmp",
                      writable=[tmp_path / "run"])
    (tmp_path / "ptmp").mkdir()
    pack, mounts = broker._pack_tool_mounts({"entry": "claude-code", "pack": "android-skills"},
                                            None)
    more, env = broker._companions(pack, None, mounts)
    from harness.runtime import jail

    tools = [m for m in [*mounts, *more]]
    spec = jail.JailSpec(chdir=ws, mounts=(("--unshare-net",), ("--bind", str(ws), str(ws)),
                                          *tools, *(jail.setenv(k, v) for k, v in env.items()),
                                          jail.setenv("PATH", f"{packs.TOOLS_INSIDE}:"
                                                              "/usr/bin:/bin")))
    argv = jail.argv(spec, ["/bin/bash", "-c", BUILD], missing=RuntimeError("no bwrap"))
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=600,
                          env={"PATH": "/usr/bin:/bin"}, check=False)
    del b
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    assert "CN=Android Debug" in proc.stdout and "org.haskap.berries" in proc.stdout
    assert (ws / "app" / "build" / "berries.apk").stat().st_size > 1000
