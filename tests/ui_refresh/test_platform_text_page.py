"""The page applies the Mac wording exactly as the API does, and only in the Mac app."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from harness.ui import platform_text
from tests.ui.test_platform_text import (
    _backend_messages,
    _help_paragraphs_with_setup_sh,
)

ROOT = Path(__file__).resolve().parents[2]


class PlatformTextPageTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node runs the page's own platformText")
    def test_page_and_api_say_the_same_and_linux_is_unchanged(self):
        samples = _backend_messages() + _help_paragraphs_with_setup_sh() + [
            "No mail settings: run ./setup.sh recover-owner on studio-mac",
            "Nothing here is Linux-specific."]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as file:
            json.dump({"wording": platform_text.client_wording(), "samples": samples}, file)
        try:
            result = subprocess.run([shutil.which("node"),
                                     str(Path(__file__).with_name("check_platform_text.js")),
                                     str(ROOT), file.name],
                                    capture_output=True, text=True, encoding="utf-8", timeout=20,
                                    check=False)
        finally:
            Path(file.name).unlink()
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertTrue(out["macDetected"])
        self.assertFalse(out["linuxDetected"])
        self.assertEqual(out["linux"], samples)
        self.assertEqual(out["mac"], [platform_text.mac_text(s) for s in samples])
        self.assertFalse(any("setup.sh" in s for s in out["mac"]))
