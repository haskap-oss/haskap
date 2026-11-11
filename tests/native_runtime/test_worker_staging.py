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
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-stage-")).resolve()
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


class EmbeddedArguments(StagingFixture):
    """Paths inside one argument: authorised like whole paths, then translated."""

    def setUp(self):
        super().setUp()
        self.evil = self.owner / "candidate-evil"
        self.evil.mkdir()
        (self.evil / "x.txt").write_text("evil\n")

    def staged_argv(self, args):
        job, argv, writes, reads, *_ = self.prepare(
            writes=[self.cand], readable=[self.snap], protected=[self.cand / "src" / "a.py"],
            argv=["/bin/true", *args])
        self.addCleanup(self.space.finish, job)
        return argv[1:], Path(writes[0]), reads

    def test_each_form_is_translated_to_the_staged_path(self):
        c = self.cand
        argv, stage, reads = self.staged_argv([
            f"--file={c}/src/a.py", f"-I{c}/src", f"-o{c}/build/out.bin", f"-o={c}/o2",
            f"--output={c}/build/", f"key={self.snap}/view.txt", f"of={c}/dd.img",
            f"PATH={c}/bin:/usr/bin", f"--inside={c}/inside", f"--norm={c}/src/../run.sh"])
        snap = Path([r for r in reads if r.endswith("/snapshot")][0])
        self.assertEqual(argv, [
            f"--file={stage}/src/a.py", f"-I{stage}/src", f"-o{stage}/build/out.bin",
            f"-o={stage}/o2", f"--output={stage}/build/", f"key={snap}/view.txt",
            f"of={stage}/dd.img", f"PATH={stage}/bin:/usr/bin",
            f"--inside={stage}/src/a.py", f"--norm={stage}/run.sh"])
        self.assertEqual(Path(argv[0].split("=", 1)[1]).read_text(), "print('a')\n")

    def test_system_places_stay_and_runtime_inputs_are_staged_read_only(self):
        argv, _stage, reads = self.staged_argv(
            ["-I/usr/include", f"--module={self.runtime}/pkg/tool.py"])
        self.assertEqual(argv[0], "-I/usr/include")
        staged = Path(argv[1].split("=", 1)[1])
        self.assertTrue(staged.is_relative_to(self.space.root), staged)
        self.assertEqual(staged.read_text(), "print('tool')\n")
        self.assertIn(str(staged.parents[1]), reads)

    def test_urls_relative_values_and_plain_words_are_left_alone(self):
        args = ["--url=https://example.com/a/b", "repo=https://example.com/x.git",
                "--file=src/a.py", "-Wall", "--flag", "x=y", "-", "--", "-o", "--opt=",
                "--proxy=http://127.0.0.1:1/", "msg=hello /proj", "-c\nx=/etc/passwd"]
        argv, *_ = self.staged_argv(args)
        self.assertEqual(argv, args)

    def assert_refused(self, arg, words):
        with self.assertRaisesRegex(StagingError, words, msg=arg):
            self.prepare(writes=[self.cand], readable=[self.snap],
                         protected=[self.cand / "src" / "a.py"], argv=["/bin/true", arg])

    def test_escapes_and_ungranted_paths_are_refused(self):
        c, o = self.cand, self.owner
        for arg in (f"--file={c}/../secret.txt",        # ".." out of the grant
                    f"-I{c}/src/../../secret.txt",
                    f"--file={c}/escape",                # link out of the grant
                    f"key={c}/abs",
                    f"--file={self.evil}/x.txt",         # /candidate-evil vs /candidate
                    f"-I{self.evil}",
                    f"--file={o}/secret.txt",            # an ungranted absolute path
                    "--conf=/private/var/root/x",
                    f"PATH={c}/bin:{o}/bin"):            # one ungranted list element
            self.assert_refused(arg, "outside this tool's grants")

    def test_writes_outside_write_grants_or_to_protected_inputs_are_refused(self):
        self.assert_refused(f"--output={self.snap}/view.txt", "write grants")
        self.assert_refused(f"of={self.snap}/new.img", "write grants")
        self.assert_refused("-o/usr/local/bin/x", "write grants")
        self.assert_refused(f"-o{self.cand}/src/a.py", "protected")
        self.assert_refused(f"--output={self.cand}-evil/x", "write grants")

    def test_hidden_excluded_and_stage_paths_are_refused(self):
        self.assert_refused(f"--token={self.denied}/token", "hidden or excluded")
        job, *_ = self.prepare(writes=[self.cand])
        self.space.finish(job)
        self.assert_refused(f"--file={self.space.root}/t01", "staged workspace")
        with self.assertRaisesRegex(StagingError, "hidden"):
            self.prepare(writes=[self.cand], hidden=[self.cand / "src"],
                         argv=["/bin/true", f"--file={self.cand}/src/a.py"])

    def test_a_refusal_leaves_no_tree_in_use(self):
        self.assert_refused(f"--file={self.owner}/secret.txt", "grants")
        job, *_ = self.prepare(writes=[self.owner / "candidate"])
        self.space.finish(job)
        self.assertTrue(all(t.live == 0 for t in self.space.trees))


class WorkerPolicy(unittest.TestCase):
    def test_split_defaults_keeps_owner_places_out_of_worker_grants(self):
        home = os.path.realpath(os.path.expanduser("~"))
        # Use existing system places: /System is macOS-only and split_defaults
        # deliberately omits nonexistent paths rather than granting them.
        places = [os.path.realpath(p) for p in ("/usr", "/bin")]
        places = list(dict.fromkeys(places))
        system, owner = macos_staging.split_defaults(
            [*places, home + "/project", home], home=home)
        self.assertEqual(system, places)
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


@unittest.skipUnless(sys.platform == "darwin" and os.path.exists(launcher.SANDBOX_EXEC),
                     "needs macOS sandbox-exec")
class SameUserStagedEndToEnd(unittest.TestCase):
    """Real launcher + Lease + Service(worker=lease) with owner paths, as one UID.

    Proves request translation, staging and validated return wiring end to end.
    It is NOT evidence of the UID boundary (everything here is one UID).
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-stage-e2e-", dir="/private/tmp")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.layout = macos_worker.Layout(str(self.tmp))
        self.slot = macos_worker.Slot(1, os.getuid(), os.getgid())
        self.slot.root(self.layout).mkdir(parents=True)
        self.layout.helper.mkdir(parents=True, exist_ok=True)
        shutil.copy(macos_worker.TOOL_PROBE_SOURCE, self.layout.tool_probe)
        self.config = {"protocol": 1, "owner_uid": os.getuid(), "python": sys.executable,
                       "slots": [{"index": 1, "uid": self.slot.uid, "gid": self.slot.gid,
                                  "root": str(self.slot.root(self.layout))}]}
        state = launcher.SlotState(self.config, self.config["slots"][0], processes=lambda: [],
                                   kill_all=lambda: None)
        server = launcher.Server(self.config, self.config["slots"][0], state)
        server.active = 1
        owner_side, launcher_side = socket.socketpair()
        threading.Thread(target=server.handle, args=(launcher_side,), daemon=True).start()
        self.lease = macos_worker.Lease(self.slot, owner_side, self.config, self.layout).begin()
        self.addCleanup(self.lease.release)
        self.cand = self.tmp / "owner" / "candidate"
        self.cand.mkdir(parents=True)
        (self.cand / "input.txt").write_text("staged\n")
        (self.cand / "gone.txt").write_text("gone\n")
        self.secret = self.tmp / "owner" / "secret.txt"
        self.secret.write_text("owner secret\n")
        private = self.tmp / "owner-private"
        private.mkdir()
        self.service = macos_exec.Service(private, readable=[self.cand], writable=[self.cand],
                                          worker=self.lease)
        self.addCleanup(self.service.close)

    def request(self, script, **extra):
        return run_request(self.service, self.cand, script, **extra)

    def test_a_tool_runs_on_the_staged_tree_and_its_changes_return(self):
        out, records = self.request(
            'pwd; cat input.txt; echo "$HOME"; echo written > out.txt; rm gone.txt; '
            f'cat {self.secret} 2>/dev/null || echo denied')
        self.assertTrue(records[0].get("ready"), records)
        self.assertEqual(records[-1].get("exit"), 0, records)
        cwd, content, home, denied = out.splitlines()
        stage = Path(self.lease.work) / "stage"
        self.assertTrue(Path(cwd).is_relative_to(stage), cwd)
        self.assertEqual(home, cwd)
        self.assertEqual((content, denied), ("staged", "denied"))
        self.assertEqual((self.cand / "out.txt").read_text(), "written\n")
        self.assertFalse((self.cand / "gone.txt").exists())

    def test_the_policy_grants_nothing_outside_the_run_and_system_places(self):
        jobs = []
        policy, argv, _env, cwd = self.service.validate_worker(
            {"argv": ["/bin/sh", "-c", "true"], "cwd": str(self.cand),
             "writable": [str(self.cand)], "readable": [str(self.cand)], "hidden": [],
             "protected": [], "net": "none", "proxy": "", "indexes": [], "app": [], "env": {}},
            jobs=jobs)
        self.addCleanup(self.service.staging.finish, jobs[0])
        run = str(Path(self.lease.root).resolve())
        allowed = [run, *self.service.worker_defaults, str(self.lease.tool_probe)]
        grants = []
        for line in policy.splitlines():
            if line.startswith("(allow file-read*") or line.startswith("(allow file-write*"):
                grants += re.findall(r'\((?:subpath|literal) "([^"]+)"\)', line)
        self.assertTrue(grants)
        fixed = {"/", "/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/tty"}
        for grant in grants:
            if grant in fixed:
                continue
            self.assertTrue(any(grant == a or grant.startswith(a.rstrip("/") + "/")
                                for a in allowed), grant)
        self.assertNotIn(str(self.cand), policy)
        self.assertNotIn(str(macos_seatbelt.HERE.parent), policy)
        self.assertTrue(cwd.startswith(run), cwd)
        self.assertEqual(launcher.check_policy(policy), policy)

    def test_an_escaping_link_is_refused_and_the_owner_tree_is_unchanged(self):
        out, records = self.request(f"ln -s {self.secret} leak; echo done")
        self.assertIn("error", records[-1], records)
        self.assertIn("staged results were not returned", records[-1]["error"])
        self.assertFalse(os.path.lexists(self.cand / "leak"))
        self.assertTrue((self.cand / "gone.txt").exists())

    def test_paths_embedded_in_arguments_are_staged_and_results_return(self):
        script = ('printf "%s\\n" "$1" "$2"; cat "${1#--file=}"; '
                  'echo made > "${2#-o}"')
        body = {"argv": ["/bin/sh", "-c", script, "sh", f"--file={self.cand}/input.txt",
                         f"-o{self.cand}/made.txt"]}
        out, records = self.request("", **body)
        self.assertEqual(records[-1].get("exit"), 0, records)
        first, second, content = out.splitlines()
        stage = Path(self.lease.work) / "stage"
        self.assertTrue(Path(first.split("=", 1)[1]).is_relative_to(stage), first)
        self.assertTrue(Path(second[2:]).is_relative_to(stage), second)
        self.assertEqual(content, "staged")
        self.assertEqual((self.cand / "made.txt").read_text(), "made\n")

    def test_an_embedded_path_outside_the_grants_is_refused(self):
        for arg in (f"--file={self.secret}", f"--file={self.cand}/../secret.txt"):
            out, records = self.request("", argv=["/bin/cat", arg])
            self.assertEqual(out, "")
            self.assertIn("error", records[-1], records)
            self.assertIn("refused", records[-1]["error"])

    def test_close_removes_the_staged_tree_and_release_the_run_root(self):
        self.request("echo kept > kept.txt")
        stage = Path(self.lease.work) / "stage"
        self.assertTrue(stage.exists())
        self.service.close()
        self.assertEqual(list(self.service.staging_problems), [])
        self.assertFalse(stage.exists())
        self.assertEqual((self.cand / "kept.txt").read_text(), "kept\n")
        root = self.lease.root
        self.assertEqual(self.lease.release(), [])
        self.assertFalse(root.exists())


INSTALLED = sys.platform == "darwin" and not macos_worker.installation_problems()


@unittest.skipUnless(INSTALLED, "the optional native worker identity helper is not installed on this host "
                     "(see desktop/native-macos/worker-helper/DESIGN.md)")
class InstalledStagedRun(unittest.TestCase):
    """A real worker UID on staged trees: runs only after the helper is installed."""

    def test_a_worker_uid_tool_uses_the_staged_tree_and_its_results_return(self):
        tmp = Path(tempfile.mkdtemp(prefix="haskap-staged-", dir="/private/tmp")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        cand = tmp / "candidate"
        cand.mkdir()
        (cand / "input.txt").write_text("staged\n")
        secret = tmp / "owner-only.txt"
        secret.write_text("owner only\n")
        private = tmp / "private"
        private.mkdir(mode=0o700)
        lease = macos_worker.acquire(timeout=30)
        try:
            service = macos_exec.Service(private, readable=[cand], writable=[cand], worker=lease)
            try:
                out, records = run_request(
                    service, cand, f"id -u; cat input.txt; echo w > out.txt; "
                    f"cat {secret} 2>/dev/null || echo denied")
            finally:
                service.close()
            self.assertEqual(records[-1].get("exit"), 0, records)
            uid, content, denied = out.splitlines()
            self.assertEqual(int(uid), lease.slot.uid)
            self.assertNotEqual(int(uid), os.getuid())
            self.assertEqual((content, denied), ("staged", "denied"))
            self.assertEqual((cand / "out.txt").read_text(), "w\n")
            self.assertEqual(list(service.staging_problems), [])
            self.assertFalse((Path(lease.work) / "stage").exists())
        finally:
            self.assertEqual(lease.release(), [])


if __name__ == "__main__":
    unittest.main()
