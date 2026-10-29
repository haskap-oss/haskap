"""Actual Darwin process identity, cancellation and parent lifecycle tests."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(sys.platform == "darwin", "Darwin process APIs")
class MacProcessTests(unittest.TestCase):
    def test_identity_exit_and_stale_start(self):
        from harness.runtime import macos_process as mp

        proc = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
        fd = None
        try:
            row = mp.stat(proc.pid)
            self.assertIsNotNone(row)
            self.assertTrue(
                mp.boot_id(),
                "run this test outside a nested sandbox that denies kern.boottime",
            )
            self.assertIsNone(
                mp.pin(proc.pid, str(int(row["start"]) + 1), mp.boot_id())
            )
            fd = mp.pin(proc.pid, row["start"], mp.boot_id())
            self.assertIsNotNone(fd)
            self.assertFalse(mp.ended(fd))
            self.assertTrue(mp.signal_pin(fd, signal.SIGTERM, group=True))
            proc.wait(timeout=5)
            self.assertTrue(mp.ended(fd))
            self.assertFalse(mp.signal_pin(fd, signal.SIGKILL))
        finally:
            if fd is not None:
                os.close(fd)
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_keeper_ends_leftover_child_before_reaping_leader(self):
        from harness.runtime import macos_process as mp

        with tempfile.TemporaryDirectory(prefix="haskap-native-keeper-") as folder:
            pidfile = Path(folder) / "child.pid"
            members = Path(folder) / "members.json"
            code = 'import subprocess,sys,time; p=subprocess.Popen(["/bin/sleep","30"]);open(sys.argv[1],"w").write(str(p.pid));time.sleep(.2)'
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    str(ROOT / "harness/runtime/macos_keeper.py"),
                    str(members),
                    "--",
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    code,
                    str(pidfile),
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            pid = int(pidfile.read_text())
            deadline = time.monotonic() + 3
            while (
                (row := mp.stat(pid))
                and row["state"] != "Z"
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            self.assertTrue(row is None or row["state"] == "Z")
            self.assertTrue(json.loads(members.read_text())["ended"])

    def test_known_spawn_receipt_survives_ui_lookup_but_rejects_wrong_token(self):
        from harness.runtime import run_control as rc
        from unittest.mock import patch

        with (
            tempfile.TemporaryDirectory(prefix="haskap-native-receipt-") as folder,
            patch("harness.paths.state_dir", return_value=Path(folder)),
        ):
            proc = subprocess.Popen(["/bin/sleep", "30"])
            try:
                rc.register_spawn(proc.pid, "fixture-token")
                self.assertIsNotNone(rc.identify(proc.pid, "fixture-token"))
                self.assertFalse(rc.carries(proc.pid, "another-token"))
                receipt = Path(folder) / "native-processes" / f"{proc.pid}.json"
                body = json.loads(receipt.read_text())
                body["start"] = "1"
                receipt.write_text(json.dumps(body))
                self.assertFalse(rc.carries(proc.pid, "fixture-token"))
            finally:
                proc.terminate()
                proc.wait()
