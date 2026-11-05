# tests/ui_refresh/test_desktop_setup.py
# Purpose: Runs index.html's setup wording (check_desktop_setup.js) on a Linux installation and
#   with each desktop host's description from harness.desktop_host, so the page and the server
#   agree on the menu actions that replace ./setup.sh.
# Used by: pytest (scripts/run_tests.py collects it).
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from harness import desktop_host

ROOT = Path(__file__).resolve().parents[2]


class DesktopSetupWordingTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node exercises the real UI functions")
    def test_linux_and_desktop_setup_wording(self):
        hosts = {
            "container": desktop_host.describe({"HASKAP_DESKTOP_CONTAINER": "1"}, "linux"),
            "native-macos": desktop_host.describe({"HASKAP_NATIVE_DESKTOP": "1"}, "darwin"),
        }
        result = subprocess.run([shutil.which("node"), str(Path(__file__).with_name("check_desktop_setup.js")),
                                 str(ROOT), json.dumps(hosts)],
                                capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["desktop_setup_checks"], 3)
