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


# Checks that Graphviz (and nothing else in the writing set) is refused on a Mac, with its reason.
def test_graphviz_is_the_only_refused_writing_tool_on_macos():
    for tag in ("darwin-arm64", "darwin-x64"):
        assert "publishes no macOS binary" in toolchains.unavailable(
            toolchains.resolve(WRITING["graphviz"], tag))
        for name in ("tectonic", "mermaid"):
            assert not toolchains.unavailable(toolchains.resolve(WRITING[name], tag)), name
    assert not toolchains.unavailable(toolchains.resolve(WRITING["graphviz"], "linux-x64"))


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
        "spctl": (0, "x: accepted\nsource=Notarized Developer ID\n"
                     "origin=Developer ID Application: Google LLC (EQHXZ8M8AV)\n")}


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
