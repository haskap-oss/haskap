"""The CAD viewer on a Mac: mocked checks of what macOS changes, and an opt-in end-to-end render.

The mocked tests always run: macOS cannot lower RLIMIT_AS, so the kernel worker and the model
runner tolerate that refusal on a Mac only (and nowhere else), and the kernel worker refuses a
STEP file that reads as empty (the kernel's reader gives an empty shape for a file it cannot
open) instead of showing an empty model.

The end-to-end test is opt-in because it needs the CAD tools installed in a scratch toolchains
folder (`install_component("cad")`, about 35 s): set HASKAP_CAD_TEST=1 and HASKAP_TOOLCHAINS
(with the pinned Node, uv and CAD tools), run with a Python that has Playwright (the Mac app's),
and a scratch HASKAP_HOME. It renders a model to a PNG through the confined kernel and the
confined viewer (Chrome under the WebGL Seatbelt policy) and checks the picture's pixels.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from harness.runtime import macos_seatbelt

MAC = sys.platform == "darwin" and os.path.isfile(macos_seatbelt.SANDBOX_EXEC)
SOURCE = ("from build123d import *\n"
          "with BuildPart() as p:\n    Box(40, 30, 20)\n    Cylinder(8, 30, mode=Mode.SUBTRACT)\n"
          "export_step(p.part, __import__('sys').argv[1])\n")


class Rlimit(unittest.TestCase):
    def test_kernel_worker_tolerates_the_refused_address_space_cap_on_a_mac_only(self):
        from harness.specialists import cad_kernel_worker as w

        def refuse(which, limits):
            raise ValueError("current limit exceeds maximum limit")

        with mock.patch.object(w.resource, "setrlimit", side_effect=refuse), \
                mock.patch.object(sys, "argv", ["w", '{"model": "/nope"}']), \
                mock.patch.object(w, "_say"), \
                mock.patch.object(w, "Model", side_effect=ValueError("stop here")):
            with mock.patch.object(sys, "platform", "darwin"):
                self.assertEqual(w.main(), 3)          # got past the limit, then the model
            with mock.patch.object(sys, "platform", "linux"), self.assertRaises(ValueError):
                w.main()

    def test_model_runner_limits_tolerate_only_the_address_space_cap_on_a_mac(self):
        from harness.cad import driver

        calls = []

        def setrlimit(which, limits):
            calls.append(which)
            if which == driver.resource.RLIMIT_AS:
                raise ValueError("current limit exceeds maximum limit")

        with mock.patch.object(driver.resource, "setrlimit", side_effect=setrlimit), \
                mock.patch.object(driver.signal, "signal"):
            with mock.patch.object(sys, "platform", "darwin"):
                driver._limit([5, 64, 8])
            self.assertEqual(calls, [driver.resource.RLIMIT_CPU, driver.resource.RLIMIT_AS,
                                     driver.resource.RLIMIT_FSIZE, driver.resource.RLIMIT_CORE])
            with mock.patch.object(sys, "platform", "linux"), self.assertRaises(ValueError):
                driver._limit([5, 64, 8])
        # A refusal of any other limit is still an error on a Mac.
        def other(which, limits):
            if which == driver.resource.RLIMIT_FSIZE:
                raise OSError("no")

        with mock.patch.object(driver.resource, "setrlimit", side_effect=other), \
                mock.patch.object(driver.signal, "signal"), \
                mock.patch.object(sys, "platform", "darwin"), self.assertRaises(OSError):
            driver._limit([5, 64, 8])


class EmptyStep(unittest.TestCase):
    def test_a_step_that_reads_as_empty_is_refused(self):
        from harness.specialists import cad_kernel_worker as w

        empty = types.SimpleNamespace(name="part1", faces=lambda: [], edges=lambda: [])
        solid = types.SimpleNamespace(name="body", faces=lambda: [object()], edges=lambda: [])
        for parts, ok in (([empty], False), ([solid], True), ([empty, solid], True)):
            kernel = types.SimpleNamespace(import_step=lambda path, parts=parts: parts)
            with mock.patch.dict(sys.modules, {"kernel": kernel}):
                if ok:
                    self.assertEqual(len(w.Model("x.step").parts), len(parts))
                else:
                    with self.assertRaises(ValueError) as cm:
                        w.Model("x.step")
                    self.assertIn("no solids", str(cm.exception))


@unittest.skipUnless(MAC and os.environ.get("HASKAP_CAD_TEST") and os.environ.get("HASKAP_TOOLCHAINS"),
                     "opt-in: HASKAP_CAD_TEST=1 and HASKAP_TOOLCHAINS with the CAD tools")
class RealViewer(unittest.TestCase):
    def setUp(self):
        from harness.specialists import cad_viewer

        problem = cad_viewer.missing()
        if problem:
            self.skipTest("the CAD tools, Chrome or Playwright are missing: " + "; ".join(problem))
        self.cv = cad_viewer
        self.work = Path(tempfile.mkdtemp(prefix="hkcad-")).resolve()
        self.addCleanup(shutil.rmtree, self.work, True)
        self.step = self.work / "box.step"
        subprocess.run([str(cad_viewer.cad_python()), "-I", "-c", SOURCE, str(self.step)],
                       check=True, capture_output=True, timeout=120)

    def review(self):
        review = self.cv.Review(self.step)
        self.addCleanup(review.close)
        # The kernel may read only inside the review's folder (open_bound copies the export there).
        shutil.copyfile(self.step, review.work / "model.step")
        review.step = review.work / "model.step"
        return review

    def test_renders_the_model_under_the_webgl_seatbelt_policy(self):
        from harness.runtime import confine

        seen = []
        real = confine.command

        def spy(argv, writable, **kw):
            seen.append(kw.get("chrome", False))
            return real(argv, writable, **kw)

        review = self.review()
        with mock.patch.object(confine, "command", side_effect=spy):
            out = review.call("parts", picture=True)
        self.assertEqual(seen, [False, "webgl"])        # kernel plain, viewer with WebGL grants
        self.assertEqual(out["result"][0]["bbox"], {"min": [-20, -15, -10], "max": [20, 15, 10]})
        from PIL import Image

        im = Image.open(out["picture"]).convert("RGBA")
        self.assertEqual(im.size, (960, 720))
        colours = im.getcolors(maxcolors=1 << 20) or []
        self.assertGreater(len(colours), 20)             # shading, edges, not a blank canvas
        opaque = sum(n for n, c in colours if c[3] > 0)
        self.assertGreater(opaque, 100_000)              # the model's faces cover the view
        # A second view from another side draws a different picture.
        side = review.call("view", "top", picture=True)
        self.assertTrue(side["ok"])
        self.assertNotEqual(Path(out["picture"]).read_bytes(), Path(side["picture"]).read_bytes())

    def test_the_viewer_does_not_start_without_the_chrome_grants(self):
        review = self.review()
        with mock.patch.object(macos_seatbelt, "chrome_rules", return_value=[]), \
                mock.patch("harness.runtime.confine_check.chrome_problems", return_value=[]):
            with self.assertRaises(self.cv.ViewerError):
                review.call("parts")

    def test_a_file_outside_the_review_folder_is_not_shown(self):
        review = self.cv.Review(self.step)               # not copied into review.work
        self.addCleanup(review.close)
        with self.assertRaises(self.cv.ViewerError):
            review.viewer_worker()


if __name__ == "__main__":
    unittest.main()
