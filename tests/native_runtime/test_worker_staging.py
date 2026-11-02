"""Workspace staging for native worker execution (harness.runtime.macos_staging).

Layout, permissions, exclusions and validated copy-back run in temporary run
roots as the current user. The end-to-end test drives the real launcher,
Lease and Service(worker=lease) over a socketpair as the existing worker
identity test does: it proves staging, translation and return wiring, not the
UID boundary. Tests needing a real worker UID live in test_worker_identity's
InstalledBoundary and skip until the helper is installed.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import importlib.util

from harness.runtime import macos_exec, macos_seatbelt, macos_staging, macos_worker

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "worker_launcher_under_staging_test",
    ROOT / "desktop" / "native-macos" / "worker-helper" / "launcher.py")
launcher = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = launcher
_spec.loader.exec_module(launcher)

StagingError = macos_staging.StagingError
SYSTEM = ["/usr", "/bin", "/System"]


def modes(root: Path):
    """Every entry beneath root (links excluded) with its permission bits."""
    found = {}
    for folder, dirs, files in os.walk(root):
        for name in [*dirs, *files]:
            path = Path(folder) / name
            if not path.is_symlink():
                found[path] = stat.S_IMODE(path.lstat().st_mode)
    return found


def run_request(service, cand, script, **extra):
    """One tool request to a Service, as the native execution client sends it."""
    body = {"key": service.key, "action": "run", "argv": ["/bin/sh", "-c", script],
            "cwd": str(cand), "writable": [str(cand)], "readable": [],
            "hidden": [], "protected": [], "net": "none", "proxy": "", "indexes": [],
            "app": [], "env": {"PATH": "/usr/bin:/bin", "HOME": str(cand)}, **extra}
    out, records = b"", []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(60)
        sock.connect(str(service.path))
        with sock.makefile("rwb") as file:
            file.write(json.dumps(body).encode() + b"\n")
            file.flush()
            for line in file:
                record = json.loads(line)
                records.append(record)
                out += base64.b64decode(record.get("out", ""))
                if "exit" in record or "error" in record:
                    break
    return out.decode(), records


class StagingFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-stage-", dir="/private/tmp")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.owner = self.tmp / "owner"
        self.cand = self.owner / "candidate"
        (self.cand / "src").mkdir(parents=True)
        (self.cand / "src" / "a.py").write_text("print('a')\n")
        (self.cand / "run.sh").write_text("#!/bin/sh\necho run\n")
        os.chmod(self.cand / "run.sh", 0o755)
        (self.cand / "gone.txt").write_text("gone\n")
        (self.cand / "inside").symlink_to("src/a.py")
        (self.cand / "tool").symlink_to("/usr/bin/true")
        (self.owner / "secret.txt").write_text("owner secret\n")
        (self.cand / "escape").symlink_to("../secret.txt")
        (self.cand / "abs").symlink_to(str(self.owner / "secret.txt"))
        os.mkfifo(self.cand / "pipe")
        self.denied = self.cand / "creds"
        self.denied.mkdir()
        (self.denied / "token").write_text("credential\n")
        self.snap = self.owner / "snapshot"
        self.snap.mkdir()
        (self.snap / "view.txt").write_text("snapshot\n")
        self.runtime = self.owner / "runtime"
        (self.runtime / "pkg" / "__pycache__").mkdir(parents=True)
        (self.runtime / "pkg" / "tool.py").write_text("print('tool')\n")
        (self.runtime / "pkg" / "__pycache__" / "x.pyc").write_bytes(b"\0")
        self.run = self.tmp / "slot" / "run-x"
        (self.run / "work").mkdir(parents=True, mode=0o700)
        self.space = macos_staging.Workspace(
            self.run / "work" / "stage", exclude=[self.denied], system=SYSTEM,
            runtime_roots=[self.runtime], home=str(self.tmp / "home"), min_interval=0)
        self.addCleanup(self.space.close)

    def prepare(self, *, writes=(), readable=(), protected=(), argv=("/bin/true",), cwd=None,
                env=None, hidden=()):
        return self.space.prepare(
            argv=list(argv), writes=[str(p) for p in writes], readable=[str(p) for p in readable],
            hidden=[str(p) for p in hidden], protected=[str(p) for p in protected],
            env=dict(env or {}), cwd=str(cwd or self.cand), run_root=str(self.run))

    def staged(self, job_result):
        return Path(job_result[2][0])


class Layout(StagingFixture):
    def test_trees_are_staged_inside_the_run_root_with_private_modes(self):
        job, argv, writes, reads, hidden, protected, env, cwd = self.prepare(
            writes=[self.cand], readable=[self.snap, self.cand / "src"],
            argv=["/bin/sh", str(self.cand / "run.sh")],
            env={"PATH": f"{self.cand}/bin{os.pathsep}/usr/bin", "HOME": str(self.cand)},
            hidden=[self.cand / "src" / "private", self.owner / "elsewhere"])
        stage = Path(writes[0])
        stage_root = self.run / "work" / "stage"
        for path in [*writes, *reads, cwd]:
            self.assertTrue(Path(path).is_relative_to(stage_root), path)
        self.assertEqual(argv, ["/bin/sh", str(stage / "run.sh")])
        self.assertEqual(env["PATH"], f"{stage}/bin{os.pathsep}/usr/bin")
        self.assertEqual(env["HOME"], str(stage))
        self.assertEqual(cwd, str(stage))
        self.assertEqual(hidden, [str(stage / "src" / "private")])
        self.assertEqual((stage / "src" / "a.py").read_text(), "print('a')\n")
        self.assertEqual(Path(reads[0], "view.txt").read_text(), "snapshot\n")
        # Owner-private modes only (the slot reaches them through the run
        # root's inherited ACL, not through group/other bits).
        for path, mode in modes(stage_root).items():
            self.assertEqual(mode & 0o077, 0, path)
        self.assertEqual(stat.S_IMODE(stage_root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((stage / "run.sh").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((stage / "src" / "a.py").stat().st_mode), 0o600)
        self.space.finish(job)

    def test_only_safe_links_and_regular_files_are_copied(self):
        job, *rest = self.prepare(writes=[self.cand])
        stage = Path(rest[1][0])
        self.assertEqual(os.readlink(stage / "inside"), "src/a.py")
        self.assertEqual(os.readlink(stage / "tool"), "/usr/bin/true")
        for name in ("escape", "abs", "pipe", "creds"):
            self.assertFalse(os.path.lexists(stage / name), name)
        copied = {p.read_bytes() for p in self.space.root.rglob("*") if p.is_file()
                  and not p.is_symlink()}
        self.assertNotIn(b"owner secret\n", copied)
        self.assertNotIn(b"credential\n", copied)
        self.space.finish(job)

    def test_nothing_outside_the_requested_trees_is_staged(self):
        job, *_ = self.prepare(readable=[self.snap], cwd=self.snap)
        names = sorted(p.name for p in self.space.root.rglob("*"))
        self.assertIn("view.txt", names)
        for name in ("a.py", "secret.txt", "token", "tool.py"):
            self.assertNotIn(name, names)
        self.space.finish(job)

    def test_an_unstaged_cwd_becomes_an_empty_directory(self):
        job, *rest = self.prepare(readable=[self.snap], cwd=self.owner)
        self.assertEqual(rest[-1], str(self.space.empty))
        self.assertEqual(list(self.space.empty.iterdir()), [])
        self.space.finish(job)

    def test_runtime_inputs_are_staged_read_only_when_named(self):
        job, argv, writes, reads, *_ = self.prepare(
            argv=[sys.executable, str(self.runtime / "pkg" / "tool.py")], readable=[self.snap])
        staged = Path(argv[1])
        self.assertTrue(staged.is_file())
        self.assertIn(str(staged.parents[1]), reads)
        self.assertFalse((staged.parent / "__pycache__").exists())
        self.assertEqual(writes, [])
        self.space.finish(job)
        with self.assertRaisesRegex(StagingError, "runtime"):
            self.prepare(writes=[self.runtime / "pkg"])

    def test_home_root_excluded_and_stage_paths_are_refused(self):
        home = self.tmp / "home"
        (home / "project").mkdir(parents=True)
        for path, words in ((home, "home"), (self.tmp, "home"), (self.denied, "excluded"),
                            (self.run / "work", "staged workspace"),
                            (self.space.root / "t01", "staged workspace")):
            with self.assertRaisesRegex(StagingError, words, msg=str(path)):
                self.prepare(writes=[path])

    def test_nested_requests_reuse_the_tree_and_outer_ones_absorb_it(self):
        job, *rest = self.prepare(writes=[self.cand / "src"])
        inner = Path(rest[1][0])
        (inner / "new.py").write_text("x = 1\n")
        with self.assertRaisesRegex(StagingError, "in use"):
            self.prepare(writes=[self.cand])
        self.space.finish(job)
        self.assertEqual((self.cand / "src" / "new.py").read_text(), "x = 1\n")
        job, *rest = self.prepare(writes=[self.cand])
        self.assertEqual(Path(rest[1][0], "src", "new.py").read_text(), "x = 1\n")
        self.assertFalse(inner.exists())
        job2, *rest2 = self.prepare(readable=[self.cand / "src"])
        self.assertEqual(Path(rest2[2][0]), Path(rest[1][0]) / "src")
        self.space.finish(job2)
        self.space.finish(job)


class CopyBack(StagingFixture):
    def stage(self, **kw):
        job, *rest = self.prepare(writes=[self.cand], **kw)
        return job, Path(rest[1][0])

    def owner_state(self):
        state = {}
        for path in sorted(self.owner.rglob("*")):
            rel = str(path.relative_to(self.owner))
            if path.is_symlink():
                state[rel] = ("link", os.readlink(path))
            elif path.is_file():
                state[rel] = ("file", path.read_bytes() if stat.S_ISREG(path.lstat().st_mode)
                              else b"")
            else:
                state[rel] = ("other",)
        return state

    def test_changes_return_to_the_owner_tree(self):
        job, stage = self.stage()
        (stage / "src" / "a.py").write_text("print('changed')\n")
        (stage / "pkg" / "deep").mkdir(parents=True)
        (stage / "pkg" / "deep" / "b.sh").write_text("#!/bin/sh\n")
        os.chmod(stage / "pkg" / "deep" / "b.sh", 0o755)
        (stage / "gone.txt").unlink()
        (stage / "link2").symlink_to("pkg/deep/b.sh")
        self.space.finish(job)
        self.assertEqual((self.cand / "src" / "a.py").read_text(), "print('changed')\n")
        self.assertEqual(stat.S_IMODE((self.cand / "pkg" / "deep" / "b.sh").stat().st_mode), 0o755)
        self.assertFalse((self.cand / "gone.txt").exists())
        self.assertEqual(os.readlink(self.cand / "link2"), "pkg/deep/b.sh")
        # Owner-only entries that were never staged are untouched.
        self.assertEqual(os.readlink(self.cand / "escape"), "../secret.txt")
        self.assertTrue(stat.S_ISFIFO((self.cand / "pipe").lstat().st_mode))
        self.assertEqual((self.denied / "token").read_text(), "credential\n")

    def test_owner_side_changes_reach_the_stage_and_are_not_overwritten(self):
        job, stage = self.stage()
        self.space.finish(job)
        (self.cand / "src" / "a.py").write_text("owner edit\n")
        (stage / "run.sh").write_text("#!/bin/sh\necho staged\n")
        job, stage = self.stage()
        self.assertEqual((stage / "src" / "a.py").read_text(), "owner edit\n")
        self.space.finish(job)
        self.assertEqual((self.cand / "src" / "a.py").read_text(), "owner edit\n")
        self.assertEqual((self.cand / "run.sh").read_text(), "#!/bin/sh\necho staged\n")

    def assert_refused(self, change, words, job_kw=None):
        job, stage = self.stage(**(job_kw or {}))
        before = self.owner_state()
        change(stage)
        with self.assertRaisesRegex(StagingError, words):
            self.space.finish(job)
        self.assertEqual(self.owner_state(), before)

    def test_links_that_leave_the_tree_are_refused(self):
        self.assert_refused(lambda s: (s / "out").symlink_to("../../../secret.txt"), "leaves")
        self.assert_refused(lambda s: (s / "out2").symlink_to(str(self.owner / "secret.txt")),
                            "leaves")

    def test_a_shallow_link_cannot_redirect_another_link_out(self):
        def change(stage):
            # "self -> ." is inside on its own; "self/self/../.." is not.
            (stage / "self").symlink_to(".")
            (stage / "up").symlink_to("self/self/../../secret.txt")
        self.assert_refused(change, "leaves")

    def test_links_through_owner_only_entries_are_refused(self):
        # "abs" was never staged (it leaves the tree); a staged link may not
        # resolve through what the owner's tree still holds there.
        self.assert_refused(lambda s: (s / "via").symlink_to("abs"), "leaves")
        self.assert_refused(lambda s: (s / "via2").symlink_to("creds/token"), "leaves")

    def test_special_files_are_refused(self):
        self.assert_refused(lambda s: os.mkfifo(s / "fifo"), "special")

    def test_changes_to_protected_inputs_are_refused(self):
        job, *rest = self.prepare(writes=[self.cand], protected=[self.cand / "src" / "a.py"])
        stage = Path(rest[1][0])
        self.assertEqual(rest[4], [str(stage / "src" / "a.py")])
        before = self.owner_state()
        (stage / "src" / "a.py").write_text("tampered\n")
        with self.assertRaisesRegex(StagingError, "protected"):
            self.space.finish(job)
        self.assertEqual(self.owner_state(), before)

    def test_conflicting_changes_are_refused(self):
        job, stage = self.stage()
        (stage / "src" / "a.py").write_text("staged edit\n")
        (self.cand / "src" / "a.py").write_text("owner edit\n")
        (stage / "other.txt").write_text("other\n")
        with self.assertRaisesRegex(StagingError, "both changed"):
            self.space.finish(job)
        # Refused as a whole: the owner's edit stays and nothing else lands.
        self.assertEqual((self.cand / "src" / "a.py").read_text(), "owner edit\n")
        self.assertFalse((self.cand / "other.txt").exists())

    def test_a_tree_root_replaced_by_a_link_is_never_followed(self):
        def change(stage):
            shutil.rmtree(stage)
            stage.symlink_to(self.owner)
        self.assert_refused(change, "link")

    def test_a_directory_replaced_by_a_link_is_never_written_through(self):
        def change(stage):
            shutil.rmtree(stage / "src")
            (stage / "src").symlink_to(str(self.owner))
        self.assert_refused(change, "leaves")

    def test_close_returns_results_and_removes_the_stage(self):
        job, stage = self.stage()
        (stage / "late.txt").write_text("late\n")
        root = self.space.root
        self.assertEqual(self.space.close(), [])
        self.assertEqual((self.cand / "late.txt").read_text(), "late\n")
        self.assertFalse(root.exists())
        with self.assertRaisesRegex(StagingError, "closed"):
            self.prepare(writes=[self.cand])

    def test_close_reports_refused_results_and_still_removes_the_stage(self):
        job, stage = self.stage()
        (stage / "bad").symlink_to("/etc/passwd")
        problems = self.space.close()
        self.assertEqual(len(problems), 1)
        self.assertIn("leaves", problems[0])
        self.assertFalse(os.path.lexists(self.cand / "bad"))
        self.assertFalse(self.space.root.exists())


class WorkerPolicy(unittest.TestCase):
    def test_split_defaults_keeps_owner_places_out_of_worker_grants(self):
        home = os.path.realpath(os.path.expanduser("~"))
        system, owner = macos_staging.split_defaults(
            ["/usr", "/System", home + "/project", home], home=home)
        self.assertEqual(system, ["/usr", "/System"])
        self.assertEqual(owner, [home + "/project", home])
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o700)
            self.assertFalse(macos_staging.world_reachable(tmp))
        self.assertTrue(macos_staging.world_reachable("/usr/bin"))

    def test_profile_defaults_replace_only_the_fixed_places(self):
        narrow = macos_seatbelt.profile(["/private/tmp/x"], defaults=["/usr"])
        self.assertIn('(allow file-read* (subpath "/usr"))', narrow)
        self.assertNotIn(str(macos_seatbelt.HERE.parent), narrow)
        self.assertIn(str(macos_seatbelt.HERE.parent), macos_seatbelt.profile(["/private/tmp/x"]))


if __name__ == "__main__":
    unittest.main()
