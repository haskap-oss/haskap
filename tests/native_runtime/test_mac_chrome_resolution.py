"""How the native macOS runtime finds Google Chrome, and that Linux is unchanged.

On a Mac only a Chrome bundle that passes the existing Developer ID checks
(toolchain_install._check_mac_signature: codesign --strict --deep, team
EQHXZ8M8AV, bundle id com.google.Chrome, spctl notarization) is resolved: the
toolchains' copy first, then /Applications/Google Chrome.app. The macOS tools are
stubbed with fixture bundles, so these run on any OS; the Seatbelt profile check
and the opt-in real-Chrome check run only on a Mac.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

from harness.machines import capabilities
from harness.runtime import host_view, macos_seatbelt, toolchains
from harness.runtime import toolchain_install as ti

TEAM = "EQHXZ8M8AV"
GOOD = {
    "codesign --verify": (0, ""),
    "codesign -dvv": (0, f"Identifier=com.google.Chrome\nTeamIdentifier={TEAM}\n"),
    "spctl": (0, ("accepted\nsource=Notarized Developer ID\n"
                 f"origin=Developer ID Application: Google LLC ({TEAM})\n")),
}


_REAL_UNAME = os.uname()


def _uname(system, machine):
    real = _REAL_UNAME
    return os.uname_result((system, real.nodename, real.release, real.version, machine))


def _bundle(at: Path) -> Path:
    """A fixture app bundle laid out like Chrome's (its contents are not Chrome)."""
    exe = at / "Contents/MacOS/Google Chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\necho fixture\n")
    exe.chmod(0o755)
    (at / "Contents/Info.plist").write_text("<plist/>")
    seal = at / "Contents/_CodeSignature/CodeResources"
    seal.parent.mkdir(parents=True)
    seal.write_text("<plist/>")
    return at


class _Base(unittest.TestCase):
    system = ("Darwin", "arm64")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-chrome-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.calls = []
        self.replies = dict(GOOD)
        ti._VERIFIED.clear()
        self.addCleanup(ti._VERIFIED.clear)
        patches = [
            mock.patch.object(os, "uname", lambda: _uname(*self.system)),
            mock.patch.dict(os.environ, {"HASKAP_TOOLCHAINS": str(self.tmp / "toolchains")}),
            mock.patch.object(ti, "_mac_tool", self._tool),
            mock.patch.object(ti, "SYSTEM_CHROME_APP", self.tmp / "Applications/Google Chrome.app"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _tool(self, argv, timeout=600):
        self.calls.append(argv)
        joined = " ".join(argv)
        for key, reply in self.replies.items():
            if key in joined:
                return reply
        return 0, ""

    def toolchains_copy(self, *, marker=True) -> Path:
        home = toolchains.install_root() / f"chrome-{toolchains.platform_tag()}"
        app = _bundle(home / "Google Chrome.app")
        if marker:
            decl = toolchains.declared()["browser"]
            (home / toolchains.MARKER).write_text(ti._chrome_marker(decl) + "\n")
        return app

    def system_copy(self) -> Path:
        return _bundle(self.tmp / "Applications/Google Chrome.app")

    def verified(self):
        return [c for c in self.calls if c[:3] == ["/usr/bin/codesign", "--verify", "--strict"]]


class MacResolutionTests(_Base):
    def test_verified_toolchains_copy_resolves(self):
        app = self.toolchains_copy()
        self.system_copy()
        self.assertEqual(ti.resolve_chrome_app(), app)
        self.assertEqual(ti.resolve_chrome_executable(), app / "Contents/MacOS/Google Chrome")
        self.assertTrue(ti.chrome_installed())
        self.assertEqual(host_view.mac_chrome(), (app,))
        # The very checks the installer makes, on the bundle itself.
        self.assertIn(["/usr/bin/codesign", "--verify", "--strict", "--deep", str(app)], self.calls)
        self.assertIn(["/usr/sbin/spctl", "--assess", "--type", "execute", "-vv", str(app)],
                      self.calls)
        # The toolchains copy is preferred: /Applications was never checked.
        self.assertFalse(any("Applications" in " ".join(c) for c in self.calls))

    def test_verified_system_chrome_is_the_fallback(self):
        app = self.system_copy()
        self.assertEqual(ti.resolve_chrome_app(), app)

    def test_unmarked_toolchains_copy_is_skipped(self):
        self.toolchains_copy(marker=False)
        app = self.system_copy()
        self.assertEqual(ti.resolve_chrome_app(), app)

    def test_pass_is_reused_until_the_bundle_changes(self):
        app = self.toolchains_copy()
        ti.resolve_chrome_app()
        ti.resolve_chrome_app()
        self.assertEqual(len(self.verified()), 1)
        exe = app / "Contents/MacOS/Google Chrome"
        exe.write_text("#!/bin/sh\necho replaced\n")
        self.replies["codesign --verify"] = (1, "a sealed resource is missing or invalid")
        self.assertIsNone(ti.resolve_chrome_app())
        self.assertEqual(len(self.verified()), 2)

    def test_capability_bind_and_viewer_use_the_verified_bundle(self):
        from harness.specialists import cad_viewer

        app = self.toolchains_copy()
        with mock.patch("harness.runtime.sandbox.available", return_value=(False, "")):
            self.assertIn("chrome", capabilities.local_capabilities())

        class Binds:
            def __init__(self):
                self.ro = []

            def add_ro(self, p):
                self.ro.append(Path(p))

        b = Binds()
        toolchains.bind(b)
        self.assertIn(app, b.ro)
        cfg = {}
        self.assertEqual(cad_viewer._mac_chrome(cfg), (app,))
        self.assertEqual(cfg["chrome"], str(app / "Contents/MacOS/Google Chrome"))
        self.assertTrue(cad_viewer._chrome_here())


class MacRefusalTests(_Base):
    def assertRefused(self):
        self.assertIsNone(ti.resolve_chrome_app())
        self.assertIsNone(ti.resolve_chrome_executable())
        self.assertFalse(ti.chrome_installed())
        self.assertEqual(host_view.mac_chrome(), ())

    def test_wrong_team(self):
        self.toolchains_copy()
        self.system_copy()
        self.replies["codesign -dvv"] = (0, "Identifier=com.google.Chrome\nTeamIdentifier=ABCDE12345\n")
        self.assertRefused()

    def test_unsigned(self):
        self.toolchains_copy()
        self.system_copy()
        self.replies["codesign --verify"] = (1, "code object is not signed at all")
        self.assertRefused()

    def test_wrong_bundle_id(self):
        self.toolchains_copy()
        self.replies["codesign -dvv"] = (0, f"Identifier=org.chromium.Chromium\nTeamIdentifier={TEAM}\n")
        self.assertRefused()

    def test_not_notarized(self):
        self.toolchains_copy()
        self.replies["spctl"] = (0, f"accepted\nsource=Developer ID\norigin=({TEAM})")
        self.assertRefused()

    def test_missing(self):
        self.assertRefused()
        self.assertEqual(self.calls, [])

    def test_missing_executable(self):
        app = self.toolchains_copy()
        (app / "Contents/MacOS/Google Chrome").unlink()
        self.assertRefused()

    def test_executable_link_out_of_the_bundle(self):
        app = self.toolchains_copy()
        exe = app / "Contents/MacOS/Google Chrome"
        exe.unlink()
        outside = self.tmp / "evil"
        outside.write_text("#!/bin/sh\n")
        outside.chmod(0o755)
        exe.symlink_to(outside)
        self.assertRefused()
        self.assertEqual(self.verified(), [])

    def test_a_failure_is_not_cached(self):
        self.toolchains_copy()
        self.replies["codesign --verify"] = (1, "code object is not signed at all")
        self.assertIsNone(ti.resolve_chrome_app())
        self.replies["codesign --verify"] = (0, "")
        self.assertIsNotNone(ti.resolve_chrome_app())

    def test_unverified_chrome_on_path_gives_no_capability(self):
        from harness.specialists import cad_viewer

        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name in ("google-chrome", "google-chrome-stable"):
            (bin_dir / name).write_text("#!/bin/sh\n")
            (bin_dir / name).chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:/usr/bin:/bin"}), \
                mock.patch("harness.runtime.sandbox.available", return_value=(False, "")):
            self.assertNotIn("chrome", capabilities.local_capabilities())
            self.assertFalse(cad_viewer._chrome_here())
        with self.assertRaises(cad_viewer.ViewerError):
            cad_viewer._mac_chrome({})

    def test_no_bind_when_refused(self):
        app = self.toolchains_copy()
        self.replies["codesign --verify"] = (1, "code object is not signed at all")

        class Binds:
            ro: ClassVar[list] = []

            def add_ro(self, p):
                self.ro.append(Path(p))

        b = Binds()
        toolchains.bind(b)
        self.assertNotIn(app, b.ro)


class LinuxUnchangedTests(_Base):
    system = ("Linux", "x86_64")

    def test_nothing_mac_is_resolved_or_checked(self):
        self.toolchains_copy(marker=False)
        self.system_copy()
        self.assertIsNone(ti.resolve_chrome_app())
        self.assertEqual(host_view.mac_chrome(), ())
        self.assertEqual(host_view.CHROME, ("/opt/google/chrome",))
        self.assertEqual(self.calls, [])

    def test_chrome_on_path_is_the_capability_as_before(self):
        from harness.specialists import cad_viewer

        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "google-chrome").write_text("#!/bin/sh\n")
        (bin_dir / "google-chrome").chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:/usr/bin:/bin"}), \
                mock.patch("harness.runtime.sandbox.available", return_value=(False, "")):
            self.assertIn("chrome", capabilities.local_capabilities())
            self.assertTrue(ti.chrome_installed())
            self.assertTrue(cad_viewer._chrome_here())
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}), \
                mock.patch.object(Path, "exists", lambda self: False), \
                mock.patch("harness.runtime.sandbox.available", return_value=(False, "")):
            self.assertNotIn("chrome", capabilities.local_capabilities())
        self.assertEqual(self.calls, [])

    def test_bind_and_viewer_config_unchanged(self):
        from harness.specialists import cad_viewer

        with mock.patch.object(ti, "resolve_chrome_app") as resolve:
            class Binds:
                ro: ClassVar[list] = []

                def add_ro(self, p):
                    self.ro.append(Path(p))

            toolchains.bind(Binds())
            cfg = {"model": "m"}
            self.assertEqual(cad_viewer._mac_chrome(cfg), ())
            self.assertEqual(cfg, {"model": "m"})
            resolve.assert_not_called()


class SeatbeltGrantTests(unittest.TestCase):
    def test_the_only_added_rule_is_a_read_of_the_bundle(self):
        with tempfile.TemporaryDirectory(prefix="haskap-chrome-") as tmp:
            root = Path(tmp).resolve()
            app = _bundle(root / "Google Chrome.app")
            work = root / "work"
            work.mkdir()
            before = macos_seatbelt.profile([work], defaults=[]).splitlines()
            after = macos_seatbelt.profile([work], readable=[app], defaults=[]).splitlines()
            added = [line for line in after if line not in before]
            self.assertEqual(added, ["(allow file-read* (subpath " + json.dumps(str(app)) + "))"])
            self.assertEqual([line for line in before if line not in after], [])


@unittest.skipUnless(sys.platform == "darwin" and os.environ.get("HASKAP_REAL_CHROME_TEST"),
                     "opt-in: set HASKAP_REAL_CHROME_TEST=1 on a Mac with Google Chrome installed")
class RealChromeTests(unittest.TestCase):
    """Runs the real codesign and spctl against an installed Google Chrome."""

    def test_installed_chrome_passes_and_runs_only_with_its_grant(self):
        import subprocess

        ti._VERIFIED.clear()
        decl = toolchains.declared()["browser"]
        app = ti._verified_bundle(ti.SYSTEM_CHROME_APP, decl)
        self.assertEqual(app, ti.SYSTEM_CHROME_APP.resolve())
        exe = app / decl["binary"]
        with tempfile.TemporaryDirectory(prefix="haskap-chrome-", dir="/private/tmp") as work:
            for grant, ok in (([app], True), ([], False)):
                policy = macos_seatbelt.profile([work], readable=grant)
                done = subprocess.run([macos_seatbelt.SANDBOX_EXEC, "-p", policy, str(exe),
                                       "--version"], capture_output=True, text=True, timeout=60, check=False)
                self.assertEqual(done.returncode == 0, ok, done.stdout + done.stderr)
                if ok:
                    self.assertIn("Google Chrome", done.stdout)


if __name__ == "__main__":
    unittest.main()
