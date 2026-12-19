# tests/installation/test_mac_chrome_pins.py
# Purpose: Checks the macOS pin of Google Chrome and the Developer ID checks of its install, with
#   the macOS tools stubbed (nothing is downloaded or mounted).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.runtime import toolchain_install as ti
from harness.runtime import toolchains

ROOT = Path(__file__).resolve().parents[2]
DOC = yaml.safe_load((ROOT / "config/toolchains.yaml").read_text(encoding="utf-8"))
BROWSER = DOC["browser"]


def _as(monkeypatch, system, machine):
    if not hasattr(os, "uname"):
        # Windows has no os.uname; toolchains reads one where there is one.
        fake = SimpleNamespace(sysname=system, nodename="", release="", version="", machine=machine)
        monkeypatch.setattr(os, "uname", lambda: fake, raising=False)
        return
    real = os.uname()
    fake = os.uname_result((system, real.nodename, real.release, real.version, machine))
    monkeypatch.setattr(os, "uname", lambda: fake)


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
