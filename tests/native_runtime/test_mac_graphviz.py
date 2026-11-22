"""Graphviz built on a Mac (harness.writing.install._graphviz) rendering through diagrams.render.

Opt-in, because the build downloads the pinned sources and Kitware's CMake and takes minutes:
set HASKAP_GRAPHVIZ_TEST=1 and HASKAP_TOOLCHAINS to a scratch toolchains folder whose writing
tools include the Mac Graphviz build. The render runs confined by the plain tool policy (no
Chrome grants), with no ps2pdf anywhere: PDF and PNG come from Graphviz's Quartz plugin.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness.runtime import macos_seatbelt

MAC = sys.platform == "darwin" and os.path.isfile(macos_seatbelt.SANDBOX_EXEC)


@unittest.skipUnless(MAC and os.environ.get("HASKAP_GRAPHVIZ_TEST")
                     and os.environ.get("HASKAP_TOOLCHAINS"),
                     "opt-in: HASKAP_GRAPHVIZ_TEST=1 and HASKAP_TOOLCHAINS with the Mac Graphviz")
class MacGraphviz(unittest.TestCase):
    def setUp(self):
        from harness.writing import runtime

        self.dot = runtime.tool("dot")
        if self.dot is None:
            self.skipTest("Graphviz is not installed in HASKAP_TOOLCHAINS")
        self.work = Path(tempfile.mkdtemp(prefix="hkgv-")).resolve()
        self.addCleanup(shutil.rmtree, self.work, True)
        (self.work / "tree").mkdir()
        self.source = self.work / "tree" / "flow.dot"
        self.source.write_text('digraph flow {\n  start [label="Start é"];\n'
                               '  start -> check;\n  check -> done [label="ok"];\n}\n')

    def test_the_build_links_only_macos_and_its_own_libraries(self):
        from harness.writing import install

        self.assertEqual(self.dot.name, "dot_builtins")
        self.assertEqual(install._foreign_libraries(self.dot), [])
        for lib in sorted((self.dot.parent.parent / "lib" / "graphviz").glob("*.dylib")):
            self.assertEqual(install._foreign_libraries(lib), [], lib.name)

    def test_renders_svg_and_pdf_confined_without_ps2pdf(self):
        from harness.runtime import confine
        from harness.writing import diagrams, runtime

        self.assertTrue(runtime.preflight()["diagrams"])
        seen = []
        real = confine.command

        def spy(argv, writable, **kw):
            seen.append(kw.get("chrome", False))
            return real(argv, writable, **kw)

        with mock.patch.object(confine, "command", side_effect=spy), \
                mock.patch.object(shutil, "which", return_value=None):
            result = diagrams.render(self.source, out_dir=self.work / "out")
        self.assertEqual(seen, [False, False])          # confined, without the Chrome grants
        svg = result["svg"].read_text()
        self.assertIn("<svg", svg)
        self.assertIn("Start é", svg)
        self.assertEqual(result["pdf"].read_bytes()[:5], b"%PDF-")
        self.assertEqual(sorted(p.name for p in (self.work / "out").iterdir()),
                         ["flow.pdf", "flow.svg"])
        self.assertEqual([e["id"] for e in result["elements"] if e["kind"] == "edge"],
                         ["start->check", "check->done"])

    def test_the_tool_policy_confines_dot(self):
        # The plain tool policy: dot cannot write outside its writable folder.
        outside = self.work / "outside.svg"
        policy = macos_seatbelt.profile([self.work / "tree"], readable=[self.dot.parent.parent])
        done = subprocess.run([macos_seatbelt.SANDBOX_EXEC, "-p", policy, str(self.dot), "-Tsvg",
                               str(self.source), "-o", str(outside)],
                              capture_output=True, text=True, timeout=60, check=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse(outside.exists())


if __name__ == "__main__":
    unittest.main()
