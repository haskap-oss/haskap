# tests/installation/test_mac_writing_chrome.py
# Purpose: Checks the macOS pins of the writing tools and Google Chrome: each pin carries a
#   digest or signature identity that can be verified the way Linux's are, per-machine
#   resolution of the writing tools (Linux ARM64 included), and the Developer ID checks of the
#   Chrome install, with the macOS tools stubbed (nothing is downloaded or mounted).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from harness.runtime import toolchain_install as ti
from harness.runtime import toolchains
from harness.writing import install as winstall

ROOT = Path(__file__).resolve().parents[2]
DOC = yaml.safe_load((ROOT / "config/toolchains.yaml").read_text())
WRITING = DOC["writing"]
BROWSER = DOC["browser"]


def _as(monkeypatch, system, machine):
    real = os.uname()
    fake = os.uname_result((system, real.nodename, real.release, real.version, machine))
    monkeypatch.setattr(os, "uname", lambda: fake)


# Checks that each Tectonic pin is the build for its machine with its own sha256, and that no
#   machine resolves to another machine's archive.
def test_tectonic_pins_per_machine():
    seen = {}
    for tag, triple in (("linux-x64", "x86_64-unknown-linux-musl"),
                        ("linux-arm64", "aarch64-unknown-linux-musl"),
                        ("darwin-arm64", "aarch64-apple-darwin"),
                        ("darwin-x64", "x86_64-apple-darwin")):
        got = toolchains.resolve(WRITING["tectonic"], tag)
        assert got["url"].endswith(f"tectonic-0.17.0-{triple}.tar.gz"), tag
        assert len(got["sha256"]) == 64 and not toolchains.unavailable(got)
        seen[tag] = got["sha256"]
    assert len(set(seen.values())) == 4
    assert seen["darwin-arm64"] == "a3f1cac7c5678f01661a92212f58480ae3b0634115d880dbc59e2953ded45667"
    assert seen["darwin-x64"] == "7c90ef5b6ddb1eb1937e4337add5237b79338e4b9676459fa91187d24d6cdf80"


# Checks that Graphviz builds from its pinned source on Apple Silicon (PDF through Quartz) and
#   is refused only on an Intel Mac, with its reason; the other writing tools are pinned on both.
def test_graphviz_mac_pins():
    arm = toolchains.resolve(WRITING["graphviz"], "darwin-arm64")
    assert not toolchains.unavailable(arm) and arm["pdf"] == "quartz"
    assert arm["url"] == WRITING["graphviz"]["url"] and arm["sha256"] == WRITING["graphviz"]["sha256"]
    assert "never on an Intel Mac" in toolchains.unavailable(
        toolchains.resolve(WRITING["graphviz"], "darwin-x64"))
    for tag in ("darwin-arm64", "darwin-x64"):
        for name in ("tectonic", "mermaid", "m4", "bison", "flex"):
            assert not toolchains.unavailable(toolchains.resolve(WRITING[name], tag)), name
    assert not toolchains.unavailable(toolchains.resolve(WRITING["graphviz"], "linux-x64"))


# Checks that the Mac CMake pin is Kitware's universal release with its published sha256 and
#   Developer ID identity, the same for both Macs; Linux keeps no CMake download.
def test_cmake_mac_pin():
    for tag in ("darwin-arm64", "darwin-x64"):
        got = toolchains.resolve(WRITING["cmake"], tag)
        assert got["url"] == ("https://github.com/Kitware/CMake/releases/download/v4.4.4/"
                              "cmake-4.4.4-macos-universal.tar.gz")
        assert got["sha256"] == "4b7b73704b1db9b374e5c9ab8e17ac6148b817b6396ee75cd94a852cbac9d305"
        assert got["team_id"] == "W38PE5Y733" and got["bundle_id"] == "org.cmake.cmake"
        assert got["app"].endswith("/CMake.app")
    assert "url" not in toolchains.resolve(WRITING["cmake"], "linux-x64")


# Checks that install_writing resolves the tools for this machine (on Linux ARM64 this picks the
#   aarch64 Tectonic, which the top-level resolution never did).
@pytest.mark.parametrize("system,machine,suffix", [
    ("Linux", "aarch64", "aarch64-unknown-linux-musl.tar.gz"),
    ("Darwin", "arm64", "aarch64-apple-darwin.tar.gz"),
    ("Darwin", "x86_64", "x86_64-apple-darwin.tar.gz")])
def test_install_resolves_writing_tools(monkeypatch, system, machine, suffix):
    _as(monkeypatch, system, machine)
    got = winstall._resolved(WRITING)
    assert got["tectonic"]["url"].endswith(suffix)
    assert got["mermaid"] == WRITING["mermaid"] and got["templates"] == WRITING["templates"]


# Checks that Mac Chrome is pinned to Google's universal image and Developer ID team.
def test_chrome_mac_pin_is_team_pinned():
    for tag in ("darwin-arm64", "darwin-x64"):
        got = toolchains.resolve(BROWSER, tag)
        assert got["url"] == "https://dl.google.com/chrome/mac/universal/stable/GGRO/googlechrome.dmg"
        assert got["team_id"] == "EQHXZ8M8AV" and got["bundle_id"] == "com.google.Chrome"
        assert not toolchains.unavailable(got)


def _stub(monkeypatch, replies):
    calls = []

    def run(argv, timeout=600):
        calls.append(argv)
        for key, reply in replies.items():
            if key in " ".join(argv):
                return reply
        return 0, ""
    monkeypatch.setattr(ti, "_mac_tool", run)
    return calls


GOOD = {"codesign -dvv": (0, "Identifier=com.google.Chrome\nTeamIdentifier=EQHXZ8M8AV\n"),
        "spctl": (0, ("x: accepted\nsource=Notarized Developer ID\n"
                     "origin=Developer ID Application: Google LLC (EQHXZ8M8AV)\n"))}


# Checks that a signature by the pinned team, accepted as notarized, passes for an app and a
#   disk image, and that the app check uses --deep.
def test_signature_check_accepts_the_pinned_team(monkeypatch):
    calls = _stub(monkeypatch, GOOD)
    ti._check_mac_signature(Path("Google Chrome.app"), "EQHXZ8M8AV", bundle_id="com.google.Chrome",
                            is_app=True)
    ti._check_mac_signature(Path("chrome.dmg"), "EQHXZ8M8AV", is_app=False)
    assert ["/usr/bin/codesign", "--verify", "--strict", "--deep", "Google Chrome.app"] in calls
    assert any("context:primary-signature" in " ".join(c) for c in calls)


# Checks every way the signature check refuses: failed codesign, another team, another bundle,
#   and Gatekeeper not reporting a notarized Developer ID from the pinned team.
@pytest.mark.parametrize("replies,match", [
    ({"codesign --verify": (1, "invalid signature")}, "fails codesign"),
    ({**GOOD, "codesign -dvv": (0, "Identifier=com.google.Chrome\nTeamIdentifier=ABCDE12345\n")},
     "signed by team"),
    ({**GOOD, "codesign -dvv": (0, "Identifier=evil.app\nTeamIdentifier=EQHXZ8M8AV\n")},
     "has identifier"),
    ({**GOOD, "spctl": (3, "rejected")}, "Gatekeeper"),
    ({**GOOD, "spctl": (0, "accepted\nsource=Developer ID\norigin=(EQHXZ8M8AV)")}, "Gatekeeper"),
    ({**GOOD, "spctl": (0, "accepted\nsource=Notarized Developer ID\norigin=(ABCDE12345)")},
     "Gatekeeper")])
def test_signature_check_refuses(monkeypatch, replies, match):
    _stub(monkeypatch, replies)
    with pytest.raises(ti.InstallError, match=match):
        ti._check_mac_signature(Path("Google Chrome.app"), "EQHXZ8M8AV",
                                bundle_id="com.google.Chrome", is_app=True)


# Checks that a bad image signature stops the install before anything is mounted or copied.
def test_chrome_install_stops_at_a_bad_image_signature(monkeypatch, tmp_path):
    _as(monkeypatch, "Darwin", "arm64")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path))

    class Body:
        sent = False

        def read(self, n):
            if self.sent:
                return b""
            self.sent = True
            return b"not a disk image"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(ti.urllib.request, "urlopen", lambda *a, **k: Body())
    calls = _stub(monkeypatch, {"codesign --verify": (1, "code object is not signed at all")})
    with pytest.raises(ti.InstallError, match="fails codesign"):
        ti.install_chrome()
    assert not any("hdiutil" in c[0] for c in calls)
    assert ti.chrome_installed() is False and not (tmp_path / "chrome-darwin-arm64").exists()


def _tar_gz(top: str, files: dict[str, bytes]) -> bytes:
    import io
    import tarfile

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def _mac_decl():
    return winstall._resolved(WRITING)


# Checks that a CMake archive whose sha256 differs from Kitware's is refused before anything
#   is unpacked or built.
def test_mac_graphviz_refuses_a_cmake_with_another_digest(monkeypatch, tmp_path):
    _as(monkeypatch, "Darwin", "arm64")
    decl = _mac_decl()
    monkeypatch.setattr(winstall, "_fetch", lambda url, limit: b"not cmake")
    monkeypatch.setattr(winstall, "_autotools",
                        lambda *a: pytest.fail("nothing may be built before CMake passes"))
    home = tmp_path / "home"
    home.mkdir()
    with pytest.raises(ti.InstallError, match="has sha256"):
        winstall._graphviz(home, decl["graphviz"], decl)


# Checks that a CMake whose Developer ID checks fail is refused before anything is built.
def test_mac_graphviz_refuses_an_unsigned_cmake(monkeypatch, tmp_path):
    import hashlib

    _as(monkeypatch, "Darwin", "arm64")
    decl = _mac_decl()
    data = _tar_gz("cmake-4.4.4-macos-universal", {"CMake.app/Contents/bin/cmake": b"#!/bin/sh\n"})
    decl["cmake"] = {**decl["cmake"], "sha256": hashlib.sha256(data).hexdigest()}
    monkeypatch.setattr(winstall, "_fetch", lambda url, limit: data)
    monkeypatch.setattr(winstall, "_autotools",
                        lambda *a: pytest.fail("nothing may be built before CMake passes"))
    calls = _stub(monkeypatch, {"codesign --verify": (1, "code object is not signed at all")})
    home = tmp_path / "home"
    home.mkdir()
    with pytest.raises(ti.InstallError, match="fails codesign"):
        winstall._graphviz(home, decl["graphviz"], decl)
    assert calls and calls[0][-1].endswith("CMake.app")


# Checks the Mac Graphviz build's configuration (only the SDK and Apple frameworks: Homebrew,
#   MacPorts and XQuartz prefixes ignored, optional parts off), that a build linking a library
#   outside macOS is refused, and that a clean one is smoke-tested in SVG, PDF and PNG.
def test_mac_graphviz_build_is_self_contained(monkeypatch, tmp_path):
    _as(monkeypatch, "Darwin", "arm64")
    decl = _mac_decl()
    commands = []
    monkeypatch.setattr(winstall, "_mac_cmake", lambda d, tmp: tmp_path / "cmake-bin")
    monkeypatch.setattr(winstall, "_autotools", lambda *a: None)
    monkeypatch.setattr(winstall, "_download",
                        lambda url, sha, limit: _tar_gz("graphviz-16.1.0", {"COPYING": b"EPL"}))

    def command(argv, *, cwd, env, step, timeout):
        commands.append((argv, env["PATH"]))
        if "--target" in argv:
            (home / "bin" / "dot_builtins").write_text("built")
    monkeypatch.setattr(winstall, "_command", command)
    smoked = []
    monkeypatch.setattr(winstall, "_smoke", lambda h, formats: smoked.append(formats))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(winstall, "_foreign_libraries",
                        lambda binary: ["/opt/homebrew/lib/libcairo.2.dylib"])
    with pytest.raises(ti.InstallError, match="links libraries outside macOS"):
        winstall._graphviz(home, decl["graphviz"], decl)
    assert smoked == []
    configure, path = commands[0]
    assert configure[:2] == ["cmake", "-S"]
    for option in winstall.MAC_CMAKE_OPTIONS:
        assert option in configure
    assert ("-DCMAKE_IGNORE_PREFIX_PATH=/opt/homebrew;/usr/local;/opt/local;/usr/X11R6;/opt/X11"
            in configure)
    assert path.split(":")[1] == str(tmp_path / "cmake-bin")
    assert "/usr/local/bin" not in path.split(":") and "/opt/homebrew/bin" not in path
    commands.clear()
    monkeypatch.setattr(winstall, "_foreign_libraries", lambda binary: [])
    winstall._graphviz(home, decl["graphviz"], decl)
    assert smoked == [("svg", "pdf", "png")]
    assert (home / "licences" / "graphviz" / "COPYING").read_text() == "EPL"


# Checks that on a Mac the diagram preflight counts Graphviz without ps2pdf (Quartz writes PDF),
#   and that Linux still needs ps2pdf.
def test_preflight_needs_ps2pdf_only_on_linux(monkeypatch, tmp_path):
    from harness.writing import runtime

    dot = tmp_path / "dot_builtins"
    dot.write_text("")
    monkeypatch.setattr(runtime, "tool", lambda name: dot if name == "dot" else None)
    monkeypatch.setattr(runtime.shutil, "which", lambda name, *a, **k: None)
    _as(monkeypatch, "Darwin", "arm64")
    assert runtime.preflight()["diagrams"] is True
    _as(monkeypatch, "Linux", "x86_64")
    assert runtime.preflight()["diagrams"] is False
