# tests/native_runtime/test_windows_chrome.py
# Purpose: Google Chrome for the browser roles on Windows: the Authenticode check
#   (harness.runtime.windows_signature) on real signed and tampered programs; finding and
#   verifying an installed Chrome (toolchain_install.resolve_chrome_app), the person's before the
#   pinned one (tests/installation/test_windows_chrome_pin.py) with the signature faked; the Machines
#   page's capabilities and hints and setup's Chrome component on win32; the browser tool's
#   confinement (confine.command chrome=True); and, on a Windows PC whose sandbox passes its
#   checks and which has a Chrome that passes its own, that Chrome loading a local page in
#   Haskap's Windows sandbox and nothing outside it.
# Used by: pytest (scripts/run_tests.py collects it). The fakes run anywhere; the real
#   signatures, the jail and the live Chrome only on Windows.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.runtime import toolchain_install as ti
from harness.runtime import toolchains, windows_signature

ROOT = Path(__file__).resolve().parents[2]
BROWSER = yaml.safe_load((ROOT / "config/toolchains.yaml").read_text(encoding="utf-8"))["browser"]
on_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own signature check")
GOOGLE = windows_signature.Signer("Google LLC", "Google LLC")
MICROSOFT = windows_signature.Signer("Microsoft Corporation", "Microsoft Corporation")
VERSION = "159.0.8154.112"
DECL = {"version": "159.0.8154.113", "url": "https://dl.google.com/release2/chrome/x/installer.exe",
        "sha256": "0" * 64, "size": 1000, "signer": "Google LLC",
        "also_signed_by": ["Microsoft Corporation"], "binary": "Chrome-bin/chrome.exe"}


# ---------------------------------------------------------------- Windows' own signature check


# Checks that Python's own signed program verifies with its publisher's name, and that one byte
#   changed in a copy makes Windows refuse it.
@on_windows
def test_a_signed_program_names_its_signer_and_a_changed_copy_is_refused(tmp_path):
    exe = Path(getattr(sys, "_base_executable", "") or sys.executable)
    got = windows_signature.signer(exe)
    assert got.organization == "Python Software Foundation"
    with pytest.raises(windows_signature.SignatureError, match="not Google LLC"):
        windows_signature.require(exe, "Google LLC")
    copy = tmp_path / "python.exe"
    data = bytearray(exe.read_bytes())
    data[len(data) // 3] ^= 0xFF
    copy.write_bytes(bytes(data))
    with pytest.raises(windows_signature.SignatureError, match="does not accept"):
        windows_signature.signer(copy)


# Checks that a file with no signature, a missing file and no pinned signer are refused, and
#   that the version resource of Python's program is read.
@on_windows
def test_unsigned_and_missing_files_are_refused(tmp_path):
    plain = tmp_path / "plain.exe"
    plain.write_bytes(b"MZ" + b"\0" * 64)
    with pytest.raises(windows_signature.SignatureError):
        windows_signature.signer(plain)
    with pytest.raises(windows_signature.SignatureError, match="not a file"):
        windows_signature.signer(tmp_path / "gone.exe")
    with pytest.raises(windows_signature.SignatureError, match="no signer"):
        windows_signature.require(plain, "")
    exe = getattr(sys, "_base_executable", "") or sys.executable
    assert windows_signature.file_version(exe).startswith(
        f"{sys.version_info.major}.{sys.version_info.minor}.")
    assert windows_signature.file_version(plain) == ""


# Checks that the check refuses off Windows rather than answering.
@pytest.mark.skipif(sys.platform == "win32", reason="off Windows only")
def test_off_windows_there_is_no_signature_check(tmp_path):
    f = tmp_path / "chrome.exe"
    f.write_bytes(b"MZ")
    with pytest.raises(windows_signature.SignatureError, match="Windows only"):
        windows_signature.signer(f)
    assert windows_signature.file_version(f) == ""


# ---------------------------------------------------------------- finding Chrome, with fakes


# Makes a fake Chrome Application folder under ``base`` (<base>\Google\Chrome\Application):
#   chrome.exe, chrome_proxy.exe, and its version folder's chrome.dll, chrome_elf.dll and
#   d3dcompiler_47.dll. Returns the folder.
def _chrome_at(base: Path) -> Path:
    app = base / "Google" / "Chrome" / "Application"
    (app / VERSION).mkdir(parents=True)
    for rel in ("chrome.exe", "chrome_proxy.exe", f"{VERSION}/chrome.dll",
                f"{VERSION}/chrome_elf.dll", f"{VERSION}/d3dcompiler_47.dll",
                f"{VERSION}/resources.pak"):
        (app / rel).write_bytes(b"MZ " + rel.encode())
    return app


# The sys module as ``platform`` names it, for one module of Haskap's (its own ``sys``), so
#   nothing else in this process takes itself to be on another system.
class _Sys:

    def __init__(self, platform: str):
        self.platform = platform

    def __getattr__(self, name):
        return getattr(sys, name)


# Makes each of ``modules`` see ``platform`` as sys.platform.
def _on(monkeypatch, platform: str, *modules) -> None:
    for m in modules:
        monkeypatch.setattr(m, "sys", _Sys(platform))


# A Windows PC, faked: win32 for the modules that ask, the browser declaration DECL (or
#   ``decl``), this user's and every user's folders under tmp_path, and signatures from
#   ``signers`` ({file path or name: Signer or an error}, GOOGLE for any other), each check counted in
#   ``calls``.
@pytest.fixture
def pc(monkeypatch, tmp_path):
    from harness import install
    from harness.machines import capabilities
    from harness.runtime import confine, host_view

    _on(monkeypatch, "win32", ti, install, capabilities, confine, host_view)
    monkeypatch.setattr(toolchains, "is_darwin", lambda: False)
    state = SimpleNamespace(decl=dict(DECL), signers={}, calls=[], user=tmp_path / "user",
                            every=tmp_path / "pf")
    monkeypatch.setattr(toolchains, "declared", lambda: {"browser": dict(state.decl)})
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "toolchains")
    monkeypatch.setenv("LOCALAPPDATA", str(state.user))
    monkeypatch.setenv("ProgramFiles", str(state.every))
    for var in ("ProgramW6432", "ProgramFiles(x86)"):
        monkeypatch.delenv(var, raising=False)

    def signer(path):
        state.calls.append(Path(path).name)
        got = state.signers.get(str(path), state.signers.get(Path(path).name, GOOGLE))
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.setattr(windows_signature, "signer", signer)
    monkeypatch.setattr(windows_signature, "file_version",
                        lambda p: VERSION if Path(p).is_file() else "")
    ti._VERIFIED.clear()
    yield state
    ti._VERIFIED.clear()


# Checks that the Chrome installed for this user is found before every user's, once Google LLC
#   signed every program and library in it, and that the pass is reused until a file changes.
def test_this_users_chrome_is_found_first_and_kept_until_it_changes(pc):
    mine, theirs = _chrome_at(pc.user), _chrome_at(pc.every)
    assert ti.windows_chrome_folders()[:2] == [mine, theirs]
    pc.signers["d3dcompiler_47.dll"] = MICROSOFT
    assert ti.resolve_chrome_app() == mine
    assert ti.resolve_chrome_executable() == mine / "chrome.exe" and ti.chrome_installed()
    assert sorted(pc.calls) == sorted(["chrome.exe", "chrome_proxy.exe", "chrome.dll",
                                       "chrome_elf.dll", "d3dcompiler_47.dll"])
    pc.calls.clear()
    assert ti.resolve_chrome_app() == mine and pc.calls == []
    (mine / "chrome_proxy.exe").write_bytes(b"MZ changed, and longer than before")
    assert ti.resolve_chrome_app() == mine and "chrome_proxy.exe" in pc.calls


# Checks every way an installed Chrome is refused (and the next folder tried): Chrome's own code
#   not Google's, a library by a publisher not pinned, a signature Windows does not accept, no
#   version folder, and a link inside it.
@pytest.mark.parametrize("spoil", ["own", "stranger", "rejected", "no_version", "link"])
def test_a_chrome_that_fails_its_check_is_not_used(pc, spoil):
    mine, theirs = _chrome_at(pc.user), _chrome_at(pc.every)
    if spoil == "own":
        pc.signers[str(mine / VERSION / "chrome.dll")] = MICROSOFT
    elif spoil == "stranger":
        pc.signers[str(mine / VERSION / "d3dcompiler_47.dll")] = \
            windows_signature.Signer("Evil LLC", "Evil LLC")
    elif spoil == "rejected":
        pc.signers[str(mine / VERSION / "chrome_elf.dll")] = \
            windows_signature.SignatureError("bad digest")
    elif spoil == "no_version":
        shutil.rmtree(mine / VERSION)
    else:
        target = pc.user / "elsewhere"
        target.mkdir()
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(mine / "plugins"))
        else:
            os.symlink(target, mine / "plugins", target_is_directory=True)
    assert ti.resolve_chrome_app() == theirs
    shutil.rmtree(theirs)
    ti._VERIFIED.clear()
    assert ti.resolve_chrome_app() is None and not ti.chrome_installed()


# Checks that no Chrome is looked at when no signer is pinned for this PC.
def test_no_pinned_signer_means_no_chrome(pc):
    _chrome_at(pc.user)
    pc.decl.pop("signer")
    assert "no verifiable Chrome is pinned for Windows" in ti.chrome_unavailable()
    assert ti.resolve_chrome_app() is None and pc.calls == []


# ---------------------------------------------------------------- what the Machines page says


# Fakes the parts of local_capabilities that are not looked at here: no git, Docker or Node on
#   PATH, no document readers, and ``which`` finding the Microsoft Store's python3 stand-in.
@pytest.fixture
def quiet(monkeypatch):
    from harness.documents import runtime as doc_runtime
    from harness.machines import capabilities

    store = r"C:\Users\me\AppData\Local\Microsoft\WindowsApps\python3.exe"
    monkeypatch.setattr(capabilities.shutil, "which",
                        lambda name: store if name == "python3" else None)
    monkeypatch.setattr(toolchains, "node", lambda: None)
    monkeypatch.setattr(doc_runtime, "preflight", lambda probe=False: {"state": "missing"})
    return capabilities


# Checks that on Windows "bubblewrap" is Haskap's Windows sandbox once its checks pass,
#   "python3" is Haskap's own Python whatever "python3" finds, and "chrome" is a verified Chrome.
@pytest.mark.parametrize("sandbox,chrome", [(True, True), (False, False)])
def test_windows_capabilities(pc, quiet, monkeypatch, sandbox, chrome):
    from harness.entries import support

    monkeypatch.setattr(support, "windows_readiness",
                        lambda: "" if sandbox else "its checks did not pass")
    monkeypatch.setattr(ti, "resolve_chrome_executable",
                        lambda: Path("C:/chrome.exe") if chrome else None)
    caps = quiet.local_capabilities()
    assert ("bubblewrap" in caps) is sandbox and ("chrome" in caps) is chrome
    assert "python3" in caps
    monkeypatch.setattr(quiet.shutil, "which", lambda name: None)
    assert "python3" in quiet.local_capabilities()


# Checks that the Machines page's hints on Windows name Windows' own ways (setup.ps1, the sandbox
#   check), not apt or ./setup.sh, and that each is a text the catalogues translate.
def test_windows_hints_name_windows_ways(pc, quiet):
    from harness.ui import words

    chrome = quiet.setup_hint("chrome")
    assert ".\\setup.ps1 install chrome" in chrome and "apt" not in chrome
    assert "sandbox-check" in quiet.setup_hint("bubblewrap")
    for code in ("de", "ja", "ar"):
        cat = json.loads((Path(words.SERVER) / f"{code}.json").read_text(encoding="utf-8"))
        for text in quiet.WINDOWS_SETUP.values():
            assert ".\\" in cat[text]


# Checks setup's Chrome component on Windows: installable for this user, ready once verified.
@pytest.mark.parametrize("ok", [True, False])
def test_setup_offers_chrome_on_windows(pc, monkeypatch, ok):
    from harness import install

    monkeypatch.setattr(ti, "chrome_installed", lambda: ok)
    got = install._chrome()
    assert got.installable and got.state == ("ready" if ok else "missing")
    assert ("Debian" not in got.detail) and (ok or "sha256" in got.detail)
    pc.decl["unavailable"] = "config/toolchains.yaml pins no win32-arm64 build of this"
    off = install._chrome()
    assert off.state == "unavailable" and "this PC" in off.detail


# ---------------------------------------------------------------- the browser tool's sandbox


# Checks that a tool that runs Chrome is given the verified Chrome's folder and its launch's own
#   pipe names, and is refused when there is no verified Chrome (never run without the check).
def test_confine_gives_the_verified_chrome_and_refuses_without_one(pc, monkeypatch, tmp_path):
    from harness.runtime import confine, host_view, windows_jail

    seen = {}
    monkeypatch.setattr(windows_jail, "confine_argv",
                        lambda argv, writable, **kw: seen.update(kw) or ["launcher"])
    monkeypatch.setattr(host_view, "windows_chrome", lambda: ())
    with pytest.raises(ValueError, match="signature check"):
        confine.command(["chrome.exe"], [str(tmp_path)], chrome=True)
    assert seen == {}
    folder = tmp_path / "Application"
    monkeypatch.setattr(host_view, "windows_chrome", lambda: (folder,))
    assert confine.command(["chrome.exe"], [str(tmp_path)], chrome=True) == ["launcher"]
    assert seen["pipes"] is True and str(folder) in seen["readable"]
    confine.command(["git.exe"], [str(tmp_path)])
    assert seen["pipes"] is False


# Checks that host_view gives no Chrome off Windows and only a verified one on it.
def test_host_view_gives_only_the_verified_chrome(monkeypatch, tmp_path):
    from harness.runtime import host_view

    monkeypatch.setattr(ti, "resolve_chrome_app", lambda: tmp_path)
    _on(monkeypatch, "linux", host_view)
    assert host_view.windows_chrome() == ()
    _on(monkeypatch, "win32", host_view)
    assert host_view.windows_chrome() == (tmp_path,)
    monkeypatch.setattr(ti, "resolve_chrome_app", lambda: None)
    assert host_view.windows_chrome() == ()


# ---------------------------------------------------------------- live, on this Windows PC


def _ready() -> bool:
    if sys.platform != "win32":
        return False
    from harness.entries import support

    return not support.windows_readiness()


ready = pytest.mark.skipif(not _ready(), reason="the Windows sandbox does not pass its checks here")


# Checks that the jail's plan gives its programs the container's own pipe names when asked.
@ready
def test_a_jail_asked_for_pipes_names_them_its_own(tmp_path):
    from harness.runtime import windows_jail

    for pipes in (True, False):
        argv = windows_jail.confine_argv([sys.executable, "-c", "pass"], [str(tmp_path)],
                                         pipes=pipes)
        plan = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
        assert bool(plan.get("pipe_names")) is pipes


# Checks that this PC's Google Chrome, once it passes its signature check, starts in Haskap's
#   Windows sandbox the way a browser tool runs it (confine.command chrome=True), loads and runs a
#   local page in the folder it is given, and reads nothing outside it.
@ready
def test_chrome_loads_a_local_page_in_the_windows_sandbox(tmp_path):
    from harness.runtime import confine

    exe = ti.resolve_chrome_executable()
    if exe is None:
        pytest.skip("no Google Chrome that passes its signature check is installed here")
    assert windows_signature.signer(exe) == GOOGLE
    work, outside = tmp_path / "work", tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    page = work / "page.html"
    page.write_text("<p id=x>haskap-page</p><script>document.getElementById('x')"
                    ".textContent += '-ran'</script>", encoding="utf-8")
    secret = outside / "secret.html"
    secret.write_text("<p>not-for-the-browser</p>", encoding="utf-8")

    def dump(target: Path) -> subprocess.CompletedProcess:
        profile = work / f"profile-{target.stem}"
        profile.mkdir()
        argv = confine.command(
            [str(exe), "--headless", "--no-sandbox", f"--user-data-dir={profile}",
             "--no-first-run", "--no-default-browser-check", "--disable-gpu",
             "--disable-features=NetworkServiceSandbox", "--dump-dom", target.as_uri()],
            [str(work)], chrome=True)
        return subprocess.run(argv, capture_output=True, timeout=180, check=False)

    got = dump(page)
    out = got.stdout.decode("utf-8", "replace")
    assert got.returncode == 0 and "haskap-page-ran" in out, got.stderr.decode("utf-8", "replace")[-800:]
    hidden = dump(secret)
    assert "not-for-the-browser" not in hidden.stdout.decode("utf-8", "replace")
