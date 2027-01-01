# tests/platform/windows/test_windows_vendor_packs.py
# Purpose: The Windows form of the packs that run a vendor's own program under terms the person
#   accepts (SteamCMD, the Unity CLI, the Android SDK), checked with stand-ins (no vendor's
#   program is fetched), and the real Unity CLI where this PC has it installed. SteamCMD alone
#   is not listed for Windows (it uses no proxy setting, and a Windows run's only way out is a
#   proxy). SteamCMD's launcher copies it into ~/Steam once and runs it there; its sign-in and the
#   Unity CLI's ask their questions on the guided terminal, in the sign-in's real AppContainer;
#   the Unity CLI's launcher is built in the real build sandbox; a run finds a vendor's folders
#   under its home, as junctions into Haskap's folder for the account (broker._account_mounts),
#   AppData's among them; and a Java program's .bat start script is run without cmd.exe, told the
#   way out and the home Java needs (adapters/_shared/injail/java_bat.py).
# Used by: pytest (scripts/run_tests.py collects it). What is decided runs anywhere; the jailed
#   checks run on Windows with BusyBox and the Windows launcher installed.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from adapters._shared.injail import java_bat
from harness.entries import broker, install, packs, registry
from harness.entries import vendor_signin_session as sessions
from harness.entries import vendor_signins as accounts
from harness.runtime import toolchains

STEAM, UNITY = "steamcmd", "unity-cli"


def _why_not() -> str:
    if sys.platform != "win32":
        return "Windows programs in Windows' sandbox"
    from harness.platform.windows import windows_jail

    if toolchains.windows_launcher() is None or toolchains.busybox() is None:
        return "the Windows launcher or BusyBox is not installed here"
    return windows_jail.problem() or ""


JAILED = pytest.mark.skipif(bool(_why_not()), reason=_why_not() or "ready")


def _e(entry_id: str) -> registry.Entry:
    # (get() answers "android-sdk" with Android Skills, which runs on it.)
    e = registry.requirement(entry_id) or registry.get(entry_id)
    assert e is not None, entry_id
    return e


# Writes ``source`` as the Windows program ``exe``, on this Python.
def _program(exe: Path, source: str) -> Path:
    from harness.platform.windows import windows_launcher

    python = getattr(sys, "_base_executable", None) or sys.executable
    return windows_launcher.write_program(exe, python, source)


# The sign-in of ``entry_id`` on the guided terminal: started by the test, stopped after it.
@pytest.fixture
def signin(monkeypatch):
    sessions._SESSIONS.clear()

    def until(entry_id, done):
        end = time.monotonic() + 60
        v = sessions.view(entry_id)
        while time.monotonic() < end and not done(v):
            time.sleep(0.05)
            v = sessions.view(entry_id)
        return v

    yield until
    for s in list(sessions._SESSIONS.values()):
        sessions._stop(s, "test over")
    sessions._SESSIONS.clear()


# Each has its Windows downloads pinned by sha256: those its vendor publishes (the Unity CLI's,
# the Android CLI's, Temurin's), and those whose vendor names a sha1 alone (Google's SDK parts)
# or nothing (Valve's bootstrapper) by the file it served, and all are listed for Windows x64:
# SteamCMD, which takes no proxy setting, with its calls carried to the way out.
def test_each_has_its_windows_downloads_pinned_and_all_are_listed():
    for eid in (UNITY, "android-sdk", "android-skills", STEAM):
        assert "windows-x64" in _e(eid).manifest.compute.platforms, eid
    assert _e(STEAM).manifest.sandbox.windows_web_calls is True
    assert "no proxy setting" in (_e(STEAM).adapter_dir / "manifest.yaml").read_text(
        encoding="utf-8")
    steam = _e(STEAM).manifest.install.release["windows-x64"]
    assert steam.url == "https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip"
    assert steam.sha256 == "7669b170dee42db8ee2273775ed7dfb2d173bdba1b849f70d2c7b379290bce13"
    win = _e(UNITY).manifest.install.release["windows-x64"]
    assert win.url == "https://public-cdn.cloud.unity3d.com/hub/prod/cli/1.1.0/unity-windows-x64.exe"
    assert win.sha256 == "7c744f5e1e2304a403f9138a75ef4367998876d806472d718de06275249bceab"
    sdk = _e("android-sdk").manifest.install
    assert sdk.release["windows-x64"].url.endswith("/commandlinetools-win-15641748_latest.zip")
    assert sdk.programs["windows-x64"] == "sdk/cmdline-tools/latest/bin/sdkmanager.bat"
    names = {d.url.rsplit("/", 1)[1]: d for d in sdk.extra["windows-x64"]}
    assert set(names) == {
        "platform-tools_r37.0.1-win.zip", "build-tools_r36_windows.zip", "platform-36_r02.zip",
        "platform-37.0_r02.zip", "android-ndk-r27c-windows.zip", "cmake-3.22.1-windows.zip",
        "android-cli.exe", "OpenJDK17U-jdk_x64_windows_hotspot_17.0.21.1_2.zip"}
    assert all(len(d.sha256) == 64 for d in names.values())
    # Laid out as on Linux: the same folders under the installation.
    linux = {d.to for d in sdk.extra["linux-x64"]}
    assert {d.to for d in names.values()} == linux - {"android-cli/android-cli"} | {
        "android-cli/android-cli.exe"}
    assert [b.makes for b in sdk.builds["windows-x64"]] == [
        ("debug.keystore",), ("android-cli/android",)]



# Its Windows program is its sdkmanager tool's .bat (the file packs.tools finds for the name
# there); a .bat that is none of its tools is refused.
def test_a_windows_program_may_be_a_tools_bat_and_nothing_else():
    import yaml

    from harness.entries import manifest

    doc = yaml.safe_load((_e("android-sdk").adapter_dir / "manifest.yaml").read_text(
        encoding="utf-8"))
    assert manifest.EntryManifest.model_validate(doc).install.programs["windows-x64"].endswith(
        "sdkmanager.bat")
    doc["install"]["programs"]["windows-x64"] = "sdk/cmdline-tools/latest/bin/other.bat"
    with pytest.raises(ValueError, match="must be one of its tools"):
        manifest.EntryManifest.model_validate(doc)

# A stand-in for Valve's steamcmd.exe: says where it runs and what it was asked; its +login asks
# for the password and the Steam Guard code and keeps its list of accounts beside itself.
STEAMCMD = r"""
import os, sys
here = os.path.dirname(os.path.abspath(sys.argv[0]))
print("stand-in in", os.path.basename(here), "asked", " ".join(sys.argv[1:]), flush=True)
users = os.path.join(here, "config", "loginusers.vdf")
if "+login" in sys.argv:
    sys.stdout.write("password: "); sys.stdout.flush()
    word = sys.stdin.readline().strip()
    sys.stdout.write("Steam Guard code: "); sys.stdout.flush()
    code = sys.stdin.readline().strip()
    if (word, code) != ("hunter2", "AB12C"):
        sys.exit("FAILED login with result code Invalid Password")
    os.makedirs(os.path.dirname(users), exist_ok=True)
    with open(users, "w") as f:
        f.write('"users" {}')
    print("Waiting for user info...OK", flush=True)
else:
    print("signed in:", os.path.isfile(users), flush=True)
sys.exit(7 if "+fail" in sys.argv else 0)
"""


# A stand-in installation of SteamCMD on Windows, with Haskap's launcher and sign-in.
@pytest.fixture
def steam(tmp_path, monkeypatch):
    from harness.entries import source_build

    inst = tmp_path / "inst"
    _program(inst / "steamcmd-bootstrap" / "steamcmd.exe", STEAMCMD)
    [build] = _e(STEAM).manifest.install.builds["windows-x64"]
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    source_build.build(_e(STEAM), build, inst, inst, scratch)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    return inst


@JAILED
def test_steams_sign_in_asks_on_the_guided_terminal(steam, signin):
    e = _e(STEAM)
    sessions.start(e, "signin")
    v = signin(STEAM, lambda v: "account name" in v["prompt"])
    assert v["state"] == "running" and not v["secret"], v
    sessions.send(STEAM, "gabe_n")
    v = signin(STEAM, lambda v: v["secret"])
    assert v["prompt"].lower().startswith("password"), v
    # It runs from ~/Steam, never from its read-only installation.
    assert "stand-in in Steam asked +login gabe_n +quit" in "\n".join(v["lines"]), v
    sessions.send(STEAM, "hunter2")
    signin(STEAM, lambda v: "Guard" in v["prompt"])
    sessions.send(STEAM, "AB12C")
    v = signin(STEAM, lambda v: v["state"] != "running")
    assert v["state"] == "ended" and v["signed_in"] is True, v
    assert "hunter2" not in json.dumps(v)
    # The sign-in is what updates it: its launcher's word about that is not shown there.
    assert "not been updated" not in "\n".join(v["lines"]), v
    home = accounts.folder(STEAM) / "home"
    assert (home / "Steam" / "steamcmd.exe").is_file()
    assert accounts.card(e)["signed_in"] is True
    # An account name is letters, digits and _: nothing else reaches SteamCMD's command line.
    sessions.start(e, "signin")
    signin(STEAM, lambda v: "account name" in v["prompt"])
    sessions.send(STEAM, "x;rm -rf ~")
    v = signin(STEAM, lambda v: v["state"] != "running")
    assert "letters, digits and _ only" in "\n".join(v["lines"]), v


# Until SteamCMD has updated itself to its 64-bit build (steamclient64.dll beside it), its
# launcher says the sign-in updates it, and runs it all the same; once updated it says nothing.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' launcher")
def test_the_launcher_says_when_steamcmd_is_not_updated(steam, tmp_path):
    env = {"HOME": str(tmp_path / "h"), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
           "PATH": os.path.dirname(sys.executable)}

    # SteamCMD's launcher run in BusyBox's sh as a run does, its output and error together.
    def launch():
        return subprocess.run(
            [str(toolchains.busybox()), "sh", str(steam / "bin" / "steamcmd"), "+quit"],
            check=False, env=env, capture_output=True, text=True, timeout=120)

    first = launch()
    assert "has not been updated yet" in first.stderr, first
    assert "stand-in in Steam asked +quit" in first.stdout, first
    (tmp_path / "h" / "Steam" / "steamclient64.dll").write_bytes(b"")
    again = launch()
    assert again.stderr == "" and "asked +quit" in again.stdout, again


# A run's jail: ``argv`` with the mounts and environment the broker gives for ``pack``'s account
# and tools, a home of the run's own.
def _run_jail(tmp_path, pack, root, line: str, names: tuple[str, ...], extra_env=None):
    from harness.platform.windows import windows_jail
    from harness.runtime import jail

    home, work = tmp_path / "run" / "home", tmp_path / "run" / "w"
    home.mkdir(parents=True, exist_ok=True)
    work.mkdir(exist_ok=True)
    account = pack.manifest.pack.account
    more, env = broker._account_mounts(pack.id, account, home) if account else ([], {})
    links = [("--symlink", str(dict(packs.tools(pack)[1])[n]), f"{packs.TOOLS_INSIDE}/{n}")
             for n in names]
    tools = broker._windows_tool_programs(pack, [("--ro-bind", str(root), str(root)), *links],
                                          tmp_path / "ptmp")
    sh = toolchains.busybox()
    layout = jail.JailSpec(chdir=work, mounts=(
        jail.rw(home), jail.rw(work), jail.ro(sh.parent), *more, *tools))
    made = windows_jail.build(layout, [str(sh), "sh", "-c", line + "\nexit $?"],
                              python=sys.executable)
    env = {**env, "HOME": str(home), **(extra_env or {}),
           "PATH": os.pathsep.join(broker._tools_path(tools))}
    r, w = os.pipe()
    try:
        os.write(w, json.dumps(made.rewrite_env(env)).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return home, proc.communicate(timeout=300)[0].decode("utf-8", "replace")
    finally:
        os.close(r)
        made.close()


# A run's own SteamCMD, by its name on PATH: from ~/Steam, its project's own but for the account's
# login token in it, so it is signed in there, and it exits as SteamCMD does.
@JAILED
def test_a_run_finds_steam_in_its_home(steam, tmp_path):
    kept = accounts.ensure(STEAM) / "home" / "Steam" / "config"
    kept.mkdir(parents=True)
    (kept / "loginusers.vdf").write_text('"users" {}', encoding="utf-8")
    home, out = _run_jail(tmp_path, _e(STEAM), steam, "steamcmd +run_app_build a.vdf +fail; "
                          'echo "exit=$?"; echo new > "$HOME/Steam/made"', ("steamcmd",))
    assert "stand-in in Steam asked +run_app_build a.vdf +fail" in out, out
    assert "signed in: True" in out and "exit=7" in out, out
    steams = accounts.programs_home(STEAM, _e(STEAM).manifest.pack.account) / "Steam"
    assert (steams / "made").read_text(encoding="utf-8").strip() == "new"
    assert (home / "Steam").is_junction()
    # The run's home is removed without what the junction leads to.
    shutil.rmtree(home)
    assert (kept / "loginusers.vdf").is_file()


# Something of the run's own in the way is never replaced, and an earlier run's junction is.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' junctions")
def test_a_vendors_folder_never_replaces_the_runs_own(tmp_path):
    kept, at = tmp_path / "kept", tmp_path / "home" / "AppData" / "Roaming" / "UnityHub"
    kept.mkdir()
    at.mkdir(parents=True)
    accounts.link_home(kept, at)
    accounts.link_home(kept, at)
    assert at.is_junction() and os.path.realpath(at) == os.path.realpath(kept)
    other = tmp_path / "other"
    other.mkdir()
    accounts.link_home(other, at)
    assert os.path.realpath(at) == os.path.realpath(other) and kept.is_dir()
    mine = tmp_path / "home" / "Steam"
    mine.mkdir()
    (mine / "x").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="already in this run's home"):
        accounts.link_home(kept, mine)
    assert (mine / "x").is_file()


# A stand-in for the Unity CLI: says what it was asked and reads a secret it is given; its
# `auth login` writes its credential file where its Linux build does.
UNITY_CLI = r"""
import os, sys
asked = sys.argv[1:]
print("unity", " ".join(asked), flush=True)
if "--secret-from-stdin" in asked:
    print("given a secret of", len(sys.stdin.read()), "characters", flush=True)
if asked[:2] == ["auth", "login"]:
    print("Open https://login.unity.invalid/authorize?client_id=x to sign in", flush=True)
    store = os.path.join(os.environ["HOME"], ".local", "share", "unity-keyring")
    os.makedirs(store, exist_ok=True)
    with open(os.path.join(store, "credentials.json"), "w") as f:
        f.write("{}")
    store = os.path.join(os.environ["LOCALAPPDATA"], "Unity")
    os.makedirs(store, exist_ok=True)
    open(os.path.join(store, "signed-in"), "w").close()
if asked[:1] == ["where"]:
    for name in ("APPDATA", "LOCALAPPDATA"):
        print(name, sorted(os.listdir(os.environ[name])), flush=True)
"""


# The Unity CLI's Windows installation, its launcher and sign-in built in the real build sandbox
# as an install builds them, around the stand-in.
@pytest.fixture
def unity(tmp_path, monkeypatch):
    from harness.entries import source_build

    inst = tmp_path / "inst"
    _program(inst / "unity-cli" / "unity.exe", UNITY_CLI)
    [build] = _e(UNITY).manifest.install.builds["windows-x64"]
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    source_build.build(_e(UNITY), build, inst, inst, scratch)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    return inst


@JAILED
def test_unitys_sign_in_is_built_and_asks_on_the_guided_terminal(unity, signin):
    e = _e(UNITY)
    sessions.start(e, "signin")
    v = signin(UNITY, lambda v: "browser (1)" in v["prompt"])
    assert v["state"] == "running", v
    sessions.send(UNITY, "1")
    v = signin(UNITY, lambda v: "Personal too" in v["prompt"])
    assert v["links"][-1].startswith("https://login.unity.invalid/authorize"), v
    assert "unity auth login --insecure-storage" in "\n".join(v["lines"])
    sessions.send(UNITY, "yes")
    v = signin(UNITY, lambda v: "accept those terms" in v["prompt"])
    # Unity Personal's terms are accepted only by the person's own yes.
    assert "--accept-eula" not in "\n".join(v["lines"])
    sessions.send(UNITY, "no")
    v = signin(UNITY, lambda v: v["state"] != "running")
    assert v["signed_in"] is True and "--accept-eula" not in "\n".join(v["lines"]), v
    # What it keeps in AppData is given to each project's runs, not in the container's.
    given = accounts.programs_home(UNITY, e.manifest.pack.account, "lab-1")
    assert (given / "AppData/Local/Unity/signed-in").is_file()
    # A service account's secret goes to the CLI's own standard input.
    sessions.start(e, "signin")
    signin(UNITY, lambda v: "browser (1)" in v["prompt"])
    sessions.send(UNITY, "2")
    signin(UNITY, lambda v: "key ID" in v["prompt"])
    sessions.send(UNITY, "key-id")
    v = signin(UNITY, lambda v: v["secret"])
    sessions.send(UNITY, "s3cret")
    v = signin(UNITY, lambda v: v["state"] != "running")
    said = "\n".join(v["lines"])
    assert "unity auth login --client-id key-id --secret-from-stdin --insecure-storage" in said, v
    assert "given a secret of 6 characters" in said and "s3cret" not in json.dumps(v), v


# The Unity CLI's run: `unity` by its name, its own folders in the AppData of the run's home.
@JAILED
def test_a_run_finds_unitys_folders_in_its_appdata(unity, tmp_path):
    home, out = _run_jail(tmp_path, _e(UNITY), unity, "unity where", ("unity",))
    assert "APPDATA ['UnityHub']" in out, out
    # (Packages: the folder Windows gives the sandbox itself there.)
    assert "LOCALAPPDATA ['Packages', 'Unity', 'unity-keyring']" in out, out
    assert (home / "AppData" / "Roaming" / "UnityHub").is_junction()



# Unity's own unity.exe where it is installed (fetched only once Unity's terms were accepted):
# `unity` by its name in a run's real jail, through Haskap's launcher, says its version and
# help and shows the skill it ships, with its own switches (no update notice, no usage reports).
@JAILED
def test_the_installed_unity_cli_runs_in_a_runs_jail(tmp_path):
    e = _e(UNITY)
    root = install.installed(e)
    if root is None:
        pytest.skip("the Unity CLI is not installed on this PC")
    home, out = _run_jail(
        tmp_path, e, root, 'unity --version; echo "exit=$?"; unity --help; unity skill show',
        ("unity",), dict(e.manifest.pack.env))
    assert "1.1.0" in out and "exit=0" in out, out
    assert "Usage: unity [options] [command]" in out, out
    assert "# Unity CLI" in out, out
    assert (home / "AppData" / "Roaming" / "UnityHub").is_junction()

def test_unitys_folders_are_where_each_platform_keeps_them(monkeypatch):
    acct = _e(UNITY).manifest.pack.account
    home = Path("C:/h") if sys.platform == "win32" else Path("/h")
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    assert accounts.homes_of(acct) == acct.home and accounts.home_env(acct, home) == {}
    monkeypatch.setattr(install, "platform_key", lambda: "windows-x64")
    assert "AppData/Roaming/UnityHub" in accounts.homes_of(acct)
    assert accounts.home_env(acct, home) == {
        "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local")}
    assert accounts.homes_of(_e(STEAM).manifest.pack.account) == ("Steam", ".steam")
    assert "home/AppData/Local/unity-keyring/credentials.json" in acct.state_also


# ---- A Java program's .bat start script (the Android SDK's tools, a project's gradlew.bat) ----

# What Gradle's start script template writes for a program (its setting of JAVA_HOME and its
# error branches shortened); ``command`` is its one last command.
START = r"""@rem Licensed under the Apache License, Version 2.0
@if "%DEBUG%"=="" @echo off
if "%OS%"=="Windows_NT" setlocal
set DIRNAME=%~dp0
if "%DIRNAME%"=="" set DIRNAME=.
set APP_BASE_NAME=%~n0
set APP_HOME=%DIRNAME%UP
for %%i in ("%APP_HOME%") do set APP_HOME=%%~fi
set DEFAULT_JVM_OPTS="-Xmx64m" "-Dtoolsdir=%~dp0.."
if defined JAVA_HOME goto findJavaFromJavaHome
set JAVA_EXE=java.exe
:findJavaFromJavaHome
set JAVA_HOME=%JAVA_HOME:"=%
set JAVA_EXE=%JAVA_HOME%/bin/java.exe
if exist "%JAVA_EXE%" goto execute
:execute
set CLASSPATH=%APP_HOME%\lib\tool-classpath.jar
COMMAND
:end
"""
SDKMANAGER = START.replace("UP", "..").replace("COMMAND", (
    '"%JAVA_EXE%" %DEFAULT_JVM_OPTS% %JAVA_OPTS% %SDKMANAGER_OPTS%  -classpath "%CLASSPATH%" '
    "com.example.SdkManagerCli %*"))
GRADLEW = START.replace("UP", "").replace("COMMAND", (
    '"%JAVA_EXE%" %DEFAULT_JVM_OPTS% %JAVA_OPTS% %GRADLE_OPTS% '
    '"-Dorg.gradle.appname=%APP_BASE_NAME%" -classpath "" -jar '
    '"%APP_HOME%\\gradle\\wrapper\\gradle-wrapper.jar" %*'))


def test_a_java_start_script_says_what_it_starts():
    bat = r"C:\a b\sdk\bin\sdkmanager.bat"
    assert java_bat.gradle_command(SDKMANAGER, bat, {"JAVA_OPTS": "-Dx=1 -Dy=2"}) == [
        "-Xmx64m", r"-Dtoolsdir=C:\a b\sdk\bin\..", "-Dx=1", "-Dy=2", "-classpath",
        r"C:\a b\sdk\lib\tool-classpath.jar", "com.example.SdkManagerCli"]
    assert java_bat.gradle_command(GRADLEW, r"C:\app\gradlew.bat", {})[2:] == [
        "-Dorg.gradle.appname=gradlew", "-classpath", "", "-jar",
        r"C:\app\gradle\wrapper\gradle-wrapper.jar"]
    # Another script is not guessed at.
    assert java_bat.gradle_command("@echo off\r\npython tool.py %*\r\n", bat, {}) is None


def test_java_is_told_the_way_out_and_its_home():
    got = java_bat.tool_options({"USERPROFILE": r"C:\run\a home", "JAVA_TOOL_OPTIONS": "-Dz=1",
                                 "HTTPS_PROXY": "http://127.0.0.1:8443"})
    assert got == (r'-Dz=1 "-Duser.home=C:\run\a home" -Dhttps.proxyHost=127.0.0.1 '
                   "-Dhttps.proxyPort=8443")
    assert java_bat.tool_options({}) == ""


# A stand-in for java.exe: the words it was started with, and what every Java is told.
JAVA = r"""
import os, sys
print("java", sys.argv[1:], flush=True)
print("told", os.environ.get("JAVA_TOOL_OPTIONS"), flush=True)
sys.exit(3)
"""


# The Android SDK's tools by their names in a run's real jail: its .bat files' own Java commands,
# with no cmd.exe, and its `android` with Google's usage reports off.
@JAILED
def test_the_android_sdks_tools_run_by_name_without_cmd(tmp_path, monkeypatch):
    e = _e("android-sdk")
    root = tmp_path / "inst"
    tools = e.manifest.pack.tools
    for rel in tools.values():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
    for name in ("sdkmanager", "avdmanager", "apkanalyzer"):
        (root / (tools[name] + ".bat")).write_text(SDKMANAGER, encoding="utf-8")
    for name in ("apksigner", "d8"):
        (root / (tools[name] + ".bat")).write_text("@echo off\n", encoding="utf-8")
        jar = (root / tools[name]).parent / "lib" / f"{name}.jar"
        jar.parent.mkdir(exist_ok=True)
        jar.write_bytes(b"PK")
    for name in ("adb", "zipalign", "aapt2", "java", "javac", "keytool", "jarsigner"):
        _program(root / (tools[name] + ".exe"), JAVA)
    _program(root / "android-cli" / "android-cli.exe", JAVA)
    from harness.entries import source_build

    # (Its `android`, written by its install's own build, in the real build sandbox.)
    build = e.manifest.install.builds["windows-x64"][1]
    (tmp_path / "scratch").mkdir()
    source_build.build(e, build, root, root, tmp_path / "scratch")
    monkeypatch.setattr(install, "installed", lambda _e: root)
    home, out = _run_jail(
        tmp_path, e, root, 'sdkmanager --list "a b"; echo "exit=$?"; apksigner verify x.apk; '
        "d8 y.jar; android create app", ("sdkmanager", "apksigner", "d8", "android"),
        {"JAVA_HOME": str(root / "jdk"), "HTTPS_PROXY": "http://127.0.0.1:9"})
    lines = out.splitlines()
    assert "java" in lines[0] and "com.example.SdkManagerCli" in lines[0], out
    assert lines[0].rstrip("]").endswith("'--list', 'a b'"), out
    assert "-Dhttps.proxyPort=9" in lines[1] and str(home) in lines[1], out
    assert "exit=3" in out, out
    assert "'com.android.apksigner.ApkSignerTool', 'verify', 'x.apk'" in out, out
    assert "'com.android.tools.r8.D8', 'y.jar'" in out, out
    assert "java ['--no-metrics', 'create', 'app']" in out, out



# Google's own SDK where it is installed (fetched only once its licence was accepted): its tools
# by their names in a run's real jail, offline. Its Java programs' .bat start scripts run on the
# pinned JDK without cmd.exe, its .exe programs as they are, and the debug keystore its install
# made is read by the JDK's keytool.
@JAILED
def test_the_installed_android_sdk_runs_in_a_runs_jail(tmp_path):
    e = _e("android-sdk")
    root = install.own_installed(e)
    if root is None:
        pytest.skip("the Android SDK is not installed on this PC")
    env = {k: v.replace("{install}", str(root)) for k, v in e.manifest.pack.env.items()}
    _home, out = _run_jail(
        tmp_path, e, root, 'sdkmanager --version; echo "sdk=$?"; adb version; java -version; '
        'aapt2 version; d8 --version; keytool -list -keystore "$GODOT_ANDROID_KEYSTORE_DEBUG_PATH" '
        '-storepass android; echo "keys=$?"',
        ("sdkmanager", "adb", "java", "aapt2", "d8", "keytool"),
        {**env, "JAVA_HOME": str(root / "jdk")})
    assert "sdk=0" in out and "Android Debug Bridge version" in out, out
    assert 'openjdk version "17.0.21"' in out and "Android Asset Packaging Tool" in out, out
    assert "androiddebugkey" in out and "keys=0" in out, out

# The brief names the program a project's own gradlew.bat is run with, on Windows alone.
def test_android_skills_brief_says_how_gradle_runs_there():
    text = (_e("android-skills").adapter_dir / "brief.md").read_text(encoding="utf-8")
    assert "{java_bat}" in packs.platform_sections(text, True)
    assert "{java_bat}" not in packs.platform_sections(text, False)
