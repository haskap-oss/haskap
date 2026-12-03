"""Actual Darwin process identity, cancellation and parent lifecycle tests."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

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
                timeout=10, check=False)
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
        from unittest.mock import patch

        from harness.runtime import run_control as rc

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


# On a Mac: a child posix_spawned with SETSID out of a marked policy, whose parent then exits,
# is found by the mark (and nothing unconfined is), and the sweep ends it.
@unittest.skipUnless(sys.platform == "darwin", "Darwin sandbox_check")
class MarkSweepTests(unittest.TestCase):
    def test_escaped_child_is_found_and_swept(self):
        from harness.runtime import macos_process as mp
        from harness.runtime import macos_seatbelt

        mark = macos_seatbelt.new_mark()
        with tempfile.TemporaryDirectory(prefix="hx-mark-", dir="/tmp") as folder:
            folder = os.path.realpath(folder)
            pidfile = Path(folder) / "child.pid"
            policy = macos_seatbelt.profile([folder], mark=mark)
            code = ("import os,sys;p=os.posix_spawn('/bin/sleep',['sleep','60'],{},"
                    "setsid=True);open(sys.argv[1],'w').write(str(p));os._exit(0)")
            subprocess.run([macos_seatbelt.SANDBOX_EXEC, "-p", policy, sys.executable, "-I",
                            "-S", "-c", code, str(pidfile)], check=True, timeout=30)
            child = int(pidfile.read_text())
            try:
                row = mp.stat(child)
                self.assertTrue(row and row["state"] != "Z", "the escaped child is running")
                self.assertNotEqual(row["pgrp"], os.getpgrp())
                self.assertIn(child, mp.jail_members(mark))
                self.assertNotIn(os.getpid(), mp.jail_members(mark))
                self.assertEqual(mp.jail_members(macos_seatbelt.new_mark()), {})
                self.assertEqual(mp.sweep(mark), [])
                deadline = time.monotonic() + 5
                while (r := mp.stat(child)) and r["state"] != "Z" and \
                        time.monotonic() < deadline:
                    time.sleep(0.05)
                r = mp.stat(child)
                self.assertTrue(r is None or r["state"] == "Z", "the sweep ended it")
            finally:
                try:
                    os.kill(child, signal.SIGKILL)
                except OSError:
                    pass


# Inside a jail getpwuid has no Open Directory to ask (KeyError "uid not found: 501"); the
# modules a jailed program imports still load, both naming the same marks from $HOME.
class MarkDirWithoutThePasswordDatabase(unittest.TestCase):
    def test_both_modules_fall_back_to_home_and_never_to_a_relative_path(self):
        import pwd
        from unittest.mock import patch

        from harness.runtime import macos_process, macos_seatbelt

        def missing(uid):
            raise KeyError(f"getpwuid(): uid not found: {uid}")

        with tempfile.TemporaryDirectory() as home:
            with patch.object(pwd, "getpwuid", missing), patch.dict(os.environ, {"HOME": home}):
                found = {macos_seatbelt._mark_dir(), macos_process._mark_dir()}
            self.assertEqual(found, {os.path.realpath(
                os.path.join(home, "Library", "Caches", "org.haskap.jail-marks"))})
        for value in (None, "", "relative"):
            env = {k: v for k, v in os.environ.items() if k != "HOME"}
            if value is not None:
                env["HOME"] = value
            with patch.object(pwd, "getpwuid", missing), patch.dict(os.environ, env, clear=True):
                found = {macos_seatbelt._mark_dir(), macos_process._mark_dir()}
            self.assertEqual(found, {os.path.realpath(
                "/var/empty/Library/Caches/org.haskap.jail-marks")})
