# tests/native_runtime/test_native_integration.py
"""Opt-in real native API smoke test, with a fresh temporary data root and no model calls."""
from __future__ import annotations

import json
import os
import selectors
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
PYTHON = os.environ.get("HASKAP_NATIVE_RUNTIME_PYTHON", "")
SOURCE = Path(os.environ.get("HASKAP_NATIVE_RUNTIME_SOURCE", str(ROOT)))


@unittest.skipUnless(PYTHON, "set HASKAP_NATIVE_RUNTIME_PYTHON to the installed native environment")
class NativeAPIIntegration(unittest.TestCase):
    def test_real_api_keeps_owner_and_origin_guards_and_stops_owned_process(self):
        # Diagnostics are kept only in this private, short-lived fixture.
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryFile() as err:
            process = subprocess.Popen([PYTHON, str(SOURCE / "desktop/native-macos/runtime/launcher.py"),
                                        "--serve", "--port", "0", "--data-root", temp],
                                       stdout=subprocess.PIPE, stderr=err, text=True)
            try:
                selector = selectors.DefaultSelector()
                selector.register(process.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(timeout=40), "native API did not give a startup handshake")
                selector.close()
                record = json.loads(process.stdout.readline())
                if not record.get("ok"):
                    # Error record is already redacted; never print a successful
                    # startup record because it carries the setup grant.
                    self.fail(record.get("error", "native API prerequisite failure"))
                self.assertFalse(record["agent_execution"])
                self.assertFalse(record["virtual_machine"])
                self.assertTrue(record["url"].startswith("http://127.0.0.1:"))
                with urlopen(record["url"] + "/healthz", timeout=5) as response:
                    self.assertEqual(response.status, 200)
                with self.assertRaises(HTTPError) as refused:
                    urlopen(record["url"] + "/api/meta", timeout=5)
                self.assertEqual(refused.exception.code, 401)
                refused.exception.close()
                with self.assertRaises(HTTPError) as refused:
                    urlopen(record["url"] + "/api/native-macos/accounts", timeout=5)
                self.assertEqual(refused.exception.code, 401)
                refused.exception.close()
                request = Request(record["url"] + "/api/agents/planner", data=b'{"request":"never run"}',
                                  headers={"Content-Type": "application/json", "Origin": "https://foreign.example"})
                with self.assertRaises(HTTPError) as refused:
                    urlopen(request, timeout=5)
                self.assertEqual(refused.exception.code, 403)
                refused.exception.close()
                # First-run setup is authorized by the captured grant, not by
                # merely being on loopback or by impersonating a browser.
                self.assertTrue(record.get("setup_grant"))
                request = Request(record["url"] + "/api/setup/status",
                                  headers={"X-Haskap-Setup": record["setup_grant"]})
                with urlopen(request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    status = json.loads(response.read())
                # The signed-out page learns it runs in the Mac app, so it shows
                # Mac steps instead of ./setup.sh (harness.ui.platform_text).
                self.assertEqual(status["native_macos"]["platform"], "macos")
                with urlopen(record["url"] + "/api/auth/status", timeout=5) as response:
                    self.assertEqual(json.loads(response.read())["native_macos"]["platform"], "macos")
                # A refused setup link names the Mac app's Backend menu, not ./setup.sh.
                request = Request(record["url"] + "/api/setup/status",
                                  headers={"X-Haskap-Setup": "expired-or-wrong-grant"})
                with self.assertRaises(HTTPError) as refused:
                    urlopen(request, timeout=5)
                said = json.loads(refused.exception.read())["error"]
                refused.exception.close()
                self.assertNotIn("setup.sh", said)
                self.assertIn("Backend > Start / reconnect", said)
            finally:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                if process.stdout:
                    process.stdout.close()
            self.assertEqual(process.returncode, 0)


if __name__ == "__main__":
    unittest.main()
