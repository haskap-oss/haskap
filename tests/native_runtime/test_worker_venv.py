"""Python venvs in native worker slots (harness.runtime.macos_venv via macos_staging).

A real venv is created in a temporary folder with the current interpreter, a
real wheel is installed into it with its own pip (offline), and the venv is
relocated as a read-only copy inside a temporary run root and executed:
directly, and through the real launcher, Lease and Service(worker=lease) over a
socketpair as the other staging tests do. Everything here runs as ONE user:
it proves relocation, translation, refusal and policy wiring, not the worker
UID boundary (InstalledStagedRun in test_worker_staging covers that once the
helper is installed).
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from harness.runtime import macos_exec, macos_staging, macos_worker

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "worker_launcher_under_venv_test",
    ROOT / "desktop" / "native-macos" / "worker-helper" / "launcher.py")
launcher = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = launcher
_spec.loader.exec_module(launcher)

StagingError = macos_staging.StagingError
venvs = macos_staging.venvs


def _interpreter_facts(python: str) -> dict | None:
    """{"python", "base", "prefix", "stdlib", "version"} of an interpreter, None if it cannot say.

    "base" is the real path of the interpreter a venv made with it runs on.
    """
    code = ("import json, os, sys, sysconfig, ensurepip, venv; print(json.dumps({"
            "'base': os.path.realpath(getattr(sys, '_base_executable', '') or sys.executable), "
            "'prefix': os.path.realpath(sys.base_prefix), "
            "'stdlib': os.path.realpath(sysconfig.get_path('stdlib')), "
            "'version': '%d.%d' % sys.version_info[:2]}))")
    try:
        out = subprocess.run([python, "-I", "-c", code], capture_output=True, text=True,
                             timeout=30, check=True, env={"PATH": "/usr/bin:/bin"})
        return {"python": python, **json.loads(out.stdout)}
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _venv_python() -> dict | None:
    """The interpreter the relocated venvs are made with, or None when this host has none.

    A worker slot runs a venv's base interpreter in place only when another user can
    reach it (macos_venv.plan; a uv-managed Python in a private home is refused, which
    Refusal checks). This interpreter when it qualifies, else the system's python3
    (with venv and ensurepip, for the venv's own pip).
    """
    from harness.runtime import macos_venv

    for python in (sys.executable, "/usr/bin/python3", "/usr/local/bin/python3"):
        facts = _interpreter_facts(python)
        if facts and macos_venv.world_reachable(facts["base"]) \
                and macos_venv.world_reachable(facts["stdlib"]):
            return facts
    return None


VENV_PYTHON = _venv_python()
PYTHON = VENV_PYTHON["python"] if VENV_PYTHON else sys.executable
BASE = VENV_PYTHON["prefix"] if VENV_PYTHON else os.path.realpath(sys.base_prefix)
SYSTEM = [BASE, "/usr", "/bin", "/System"]
PACKAGE = "haskapvenvprobe"
VERSION = VENV_PYTHON["version"] if VENV_PYTHON else "{}.{}".format(*sys.version_info[:2])


def make_wheel(folder: Path) -> Path:
    """A minimal pure-Python wheel with a module and a console script."""
    dist = PACKAGE + "-1.0.dist-info"
    files = {
        PACKAGE + "/__init__.py":
            b"VALUE = 'probe-ok'\ndef main():\n    print('script', VALUE)\n",
        dist + "/METADATA": b"Metadata-Version: 2.1\nName: %s\nVersion: 1.0\n" % PACKAGE.encode(),
        dist + "/WHEEL":
            b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        dist + "/entry_points.txt": b"[console_scripts]\nprobe-script = %s:main\n" % PACKAGE.encode(),
    }
    record = []
    for name, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        record.append(f"{name},sha256={digest},{len(data)}")
    record.append(dist + "/RECORD,,")
    path = folder / (PACKAGE + "-1.0-py3-none-any.whl")
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr(dist + "/RECORD", "\n".join(record) + "\n")
    return path


def make_venv(path: Path, *, pip=False) -> Path:
    args = [PYTHON, "-m", "venv"] + ([] if pip else ["--without-pip"]) + [str(path)]
    subprocess.run(args, check=True, capture_output=True)
    return path


def tree(root: Path) -> dict:
    """{relative path: (kind, size, link)} without following links."""
    found = {}
    for folder, dirs, files in os.walk(root):
        for name in [*dirs, *files]:
            path = Path(folder) / name
            info = path.lstat()
            found[str(path.relative_to(root))] = (
                stat.S_IFMT(info.st_mode), info.st_size,
                os.readlink(path) if path.is_symlink() else None)
    return found


class VenvFixture(unittest.TestCase):
    """A real venv (with pip and an installed wheel) shared by the class."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="haskap-venv-")).resolve()
        cls.owner = cls.tmp / "owner"
        cls.proj = cls.owner / "proj"
        cls.proj.mkdir(parents=True)
        (cls.proj / "main.py").write_text("print('main')\n")
        cls.venv = make_venv(cls.proj / ".venv", pip=True)
        wheel = make_wheel(cls.tmp)
        subprocess.run([str(cls.venv / "bin" / "python"), "-m", "pip", "install", "-q",
                        "--no-index", "--no-deps", str(wheel)], check=True, capture_output=True)
        cls.before = tree(cls.venv)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def setUp(self):
        self.case = Path(tempfile.mkdtemp(prefix="case-", dir=self.tmp)).resolve()
        self.addCleanup(shutil.rmtree, self.case, True)
        self.home = self.case / "home"
        self.home.mkdir()
        self.run_root = self.case / "slot" / "run-x"
        (self.run_root / "work").mkdir(parents=True, mode=0o700)
        self.space = self.workspace()

    def workspace(self, **extra):
        options = {"system": SYSTEM, "home": str(self.home), "min_interval": 0, "bundled": []}
        options.update(extra)
        space = macos_staging.Workspace(self.run_root / "work" / "stage", **options)
        self.addCleanup(space.close)
        return space

    def prepare(self, *, argv, readable=(), writes=(), env=None, cwd=None, space=None):
        return (space or self.space).prepare(
            argv=list(argv), writes=[str(p) for p in writes],
            readable=[str(p) for p in readable], hidden=[], protected=[],
            env=dict(env or {}), cwd=str(cwd or self.proj), run_root=str(self.run_root))


@unittest.skipIf(VENV_PYTHON is None,
                 "no Python whose venvs a worker slot may run: this one's base interpreter is "
                 "only in a private home (a uv-managed Python) and there is no system python3 "
                 "with venv and ensurepip")
class Relocation(VenvFixture):
    def test_a_venv_is_relocated_read_only_and_runs_with_its_package(self):
        job, argv, writes, reads, _h, _p, env, _cwd = self.prepare(
            argv=[str(self.venv / "bin" / "python"), "-c",
                  f"import sys, {PACKAGE} as m; print(sys.prefix); print(m.VALUE)"],
            readable=[self.proj], env={"PATH": f"{self.venv}/bin:/usr/bin",
                                       "VIRTUAL_ENV": str(self.venv)})
        self.addCleanup(self.space.finish, job)
        copy = Path(argv[0]).parents[1]
        self.assertTrue(copy.is_relative_to(self.space.root / "venvs"), copy)
        self.assertIn(str(copy), reads)
        self.assertEqual(writes, [])
        self.assertEqual(env["VIRTUAL_ENV"], str(copy))
        self.assertEqual(env["PATH"], f"{copy}/bin:/usr/bin")
        # The project tree is staged without its venv; the venv is its own copy.
        staged_proj = next(Path(r) for r in reads if Path(r).name == "proj")
        self.assertTrue((staged_proj / "main.py").is_file())
        self.assertFalse(os.path.lexists(staged_proj / ".venv"))
        cfg = (copy / "pyvenv.cfg").read_text()
        # (The interpreter the venv runs on: /usr/bin/python3 is Xcode's shim for another.)
        base = VENV_PYTHON["base"] if VENV_PYTHON else os.path.realpath(PYTHON)
        self.assertIn(f"home = {os.path.dirname(base)}", cfg)
        self.assertNotIn(str(self.venv), cfg)
        out = subprocess.run(argv, capture_output=True, text=True, env={"PATH": "/usr/bin"}, check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.splitlines(), [str(copy), "probe-ok"])
        script = copy / "bin" / "probe-script"
        # Long paths (and macOS Application Support paths with spaces) require
        # the existing shell trampoline instead of a direct kernel shebang.
        text = script.read_text()
        if len(os.fsencode(copy)) > 110 or re.search(r"\s", str(copy)):
            self.assertTrue(text.startswith(
                f'#!/bin/sh\n\'\'\'exec\' "{copy}/bin/python" "$0" "$@"\n\' \'\'\'\n'))
        else:
            self.assertTrue(text.startswith(f"#!{copy}/bin/python"))
        self.assertNotIn(str(self.venv), text)
        out = subprocess.run([str(script)], capture_output=True, text=True, check=False)
        self.assertEqual(out.stdout, "script probe-ok\n", out.stderr)
        for path in [copy, *copy.rglob("*")]:
            if not path.is_symlink():
                self.assertEqual(path.lstat().st_mode & 0o222, 0, path)
        self.assertEqual(tree(self.venv), self.before)

    def test_an_unchanged_venv_is_reused_and_a_changed_one_recopied(self):
        venv = make_venv(self.case / "v")
        argv = [str(venv / "bin" / "python")]
        job, first, *_ = self.prepare(argv=argv, readable=[venv])
        marker = Path(first[0]).parents[1] / "pyvenv.cfg"
        inode = marker.stat().st_ino
        self.space.finish(job)
        job, again, *_ = self.prepare(argv=argv, readable=[venv])
        self.assertEqual(again, first)
        self.assertEqual(marker.stat().st_ino, inode)
        self.space.finish(job)
        site = venv / "lib" / ("python" + VERSION) / "site-packages"
        (site / "added.py").write_text("A = 1\n")
        job, changed, *_ = self.prepare(argv=argv, readable=[venv])
        self.space.finish(job)
        self.assertNotEqual(changed, first)
        self.assertFalse(marker.exists(), "the replaced copy is removed once unused")
        self.assertTrue((Path(changed[0]).parents[1] / "lib" / ("python" + VERSION)
                         / "site-packages" / "added.py").is_file())

    def test_a_tampered_cached_copy_is_refused(self):
        venv = make_venv(self.case / "v")
        job, argv, *_ = self.prepare(argv=[str(venv / "bin" / "python")], readable=[venv])
        self.space.finish(job)
        site = Path(argv[0]).parents[1] / "lib"
        os.chmod(site, 0o700)
        (site / "planted.py").write_text("x = 1\n")
        with self.assertRaisesRegex(StagingError, "changed after it was copied"):
            self.prepare(argv=[str(venv / "bin" / "python")], readable=[venv])

    def test_a_venv_outside_the_grants_is_not_relocated(self):
        venv = make_venv(self.case / "v")
        job, argv, _w, _reads, *_ = self.prepare(argv=[str(venv / "bin" / "python")],
                                                readable=[self.proj])
        self.space.finish(job)
        self.assertEqual(argv, [str(venv / "bin" / "python")])
        self.assertEqual(self.space.venvs, {})
        self.assertFalse((self.space.root / "venvs").exists())

    def test_writes_into_a_venv_are_refused(self):
        site = self.venv / "lib" / ("python" + VERSION) / "site-packages"
        for grant in (self.venv, site):
            with self.assertRaisesRegex(StagingError, "cannot write a Python venv"):
                self.prepare(argv=["/bin/true"], writes=[grant])
        with self.assertRaisesRegex(StagingError, "venv|write grants"):
            self.prepare(argv=["/bin/true", f"-o{site}/out.txt"], readable=[self.proj],
                         writes=[self.owner])
        self.assertTrue(all(not t.live for t in self.space.trees))

    def test_links_leaving_a_venv_are_not_copied(self):
        venv = make_venv(self.case / "v")
        secret = self.case / "secret.txt"
        secret.write_text("owner secret\n")
        (venv / "lib" / "up").symlink_to("../../secret.txt")
        (venv / "lib" / "abs").symlink_to(secret)
        (venv / "lib" / "same").symlink_to(".")
        (venv / "lib" / "chain").symlink_to("same/../..")
        job, argv, *_ = self.prepare(argv=[str(venv / "bin" / "python")], readable=[venv])
        self.space.finish(job)
        lib = Path(argv[0]).parents[1] / "lib"
        for name in ("up", "abs", "chain"):
            self.assertFalse(os.path.lexists(lib / name), name)
        self.assertTrue((lib / "same").is_symlink())

    def test_a_venv_in_a_writable_tree_is_never_staged_or_returned(self):
        cand = self.case / "cand"
        cand.mkdir()
        (cand / "a.txt").write_text("a\n")
        make_venv(cand / ".venv")
        job, _argv, writes, *_ = self.prepare(argv=["/bin/true"], writes=[cand], cwd=cand)
        staged = Path(writes[0])
        self.assertFalse(os.path.lexists(staged / ".venv"))
        (staged / "made").mkdir()
        (staged / "made" / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (staged / "b.txt").write_text("b\n")
        self.space.finish(job)
        self.assertEqual((cand / "b.txt").read_text(), "b\n")
        self.assertFalse(os.path.lexists(cand / "made"))
        self.assertTrue((cand / ".venv" / "pyvenv.cfg").is_file())


class Refusal(VenvFixture):
    def fake_home_python(self, version=VERSION):
        prefix = self.home / ".local" / "share" / "uv" / "python" / "cpython"
        (prefix / "bin").mkdir(parents=True)
        (prefix / "lib" / ("python" + version)).mkdir(parents=True)
        (prefix / "lib" / ("python" + version) / "os.py").write_text("")
        interp = prefix / "bin" / ("python" + version)
        interp.write_text("#!/bin/sh\nexit 0\n")
        interp.chmod(0o755)
        return interp

    def fake_venv(self, interp, version=VERSION):
        venv = self.case / "work" / "uvvenv"
        (venv / "bin").mkdir(parents=True)
        (venv / "lib" / ("python" + version) / "site-packages").mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text(
            f"home = {interp.parent}\nimplementation = CPython\nversion_info = {version}.0\n"
            "include-system-site-packages = false\n")
        (venv / "bin" / "python").symlink_to(interp)
        return venv

    def test_an_owner_home_only_interpreter_is_refused_with_the_reason(self):
        venv = self.fake_venv(self.fake_home_python())
        with self.assertRaisesRegex(StagingError, "only in the owner's home"):
            self.prepare(argv=[str(venv / "bin" / "python"), "-V"], readable=[venv])
        self.assertEqual(self.space.venvs, {})
        self.assertFalse(any((self.space.root / "venvs").glob("*/*"))
                         if (self.space.root / "venvs").exists() else False)

    def test_a_refused_venv_named_only_in_the_environment_does_not_fail_the_tool(self):
        venv = self.fake_venv(self.fake_home_python())
        job, argv, *_rest = self.prepare(argv=["/bin/true"], readable=[venv.parent],
                                         env={"VIRTUAL_ENV": str(venv)})
        self.space.finish(job)
        self.assertEqual(argv, ["/bin/true"])
        self.assertEqual(self.space.venvs, {})

    @unittest.skipUnless(list(Path.home().glob(".local/share/uv/python/cpython-3.*/bin/python3")),
                         "no uv-managed Python on this host")
    def test_a_real_uv_managed_venv_is_refused(self):
        uv = min(Path.home().glob(".local/share/uv/python/cpython-3.*/bin/python3"))
        venv = self.case / "realuv"
        subprocess.run([str(uv), "-m", "venv", "--without-pip", str(venv)], check=True,
                       capture_output=True, env={"PYTHONDONTWRITEBYTECODE": "1",
                                                 "PATH": "/usr/bin:/bin"})
        self.space.home = os.path.realpath(str(Path.home()))
        with self.assertRaisesRegex(StagingError, "only in the owner's home"):
            self.prepare(argv=[str(venv / "bin" / "python"), "-V"], readable=[venv])


class Bundled(VenvFixture):
    """A manifest-verified bundled runtime that lives only in the owner's home."""

    def make_runtime(self, *, version="3.12"):
        rt = self.home / "Haskap-dev" / "runtime"
        py = rt / "python"
        (py / "bin").mkdir(parents=True)
        lib = py / "lib" / ("python" + version)
        (lib / "site-packages" / "bigpkg").mkdir(parents=True)
        (lib / "os.py").write_text("# stdlib\n")
        (lib / "site-packages" / "bigpkg" / "__init__.py").write_text("")
        interp = py / "bin" / ("python" + version)
        interp.write_text("#!/bin/sh\necho fake\n")
        interp.chmod(0o755)
        (py / "lib" / (f"libpython{version}.dylib")).write_bytes(b"\0dylib")
        (py / "bin" / "python3").symlink_to("python" + version)
        files, links = {}, {}
        for path in sorted(rt.rglob("*")):
            rel = str(path.relative_to(rt))
            if path.is_symlink():
                links[rel] = os.readlink(path)
            elif path.is_file():
                files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest = {"format": 1, "files": files, "symlinks": links,
                    "digest": venvs.tree_digest(files, links),
                    "python": {"binary": "python/bin/python" + version, "version": version}}
        (rt / venvs.MANIFEST).write_text(json.dumps(manifest))
        venv = self.case / "bvenv"
        (venv / "bin").mkdir(parents=True)
        (venv / "lib" / ("python" + version) / "site-packages").mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text(
            f"home = {interp.parent}\nversion = {version}.1\nexecutable = {interp}\n"
            f"command = {interp} -m venv {venv}\n")
        (venv / "bin" / ("python" + version)).symlink_to(interp)
        (venv / "bin" / "python").symlink_to("python" + version)
        return rt, venv

    def test_a_venv_on_the_bundled_runtime_is_relocated_onto_a_verified_copy(self):
        rt, venv = self.make_runtime()
        self.space.bundled = [str(rt)]
        job, argv, _w, reads, *_ = self.prepare(argv=[str(venv / "bin" / "python")],
                                                readable=[venv])
        self.space.finish(job)
        copy = Path(argv[0]).parents[1]
        runtime = next(Path(r) for r in reads if Path(r).name == "runtime")
        self.assertTrue(runtime.is_relative_to(self.space.root / "venvs"))
        interp = runtime / "python" / "bin" / "python3.12"
        self.assertEqual(os.readlink(copy / "bin" / "python3.12"), str(interp))
        self.assertIn(f"home = {interp.parent}", (copy / "pyvenv.cfg").read_text())
        self.assertNotIn("command", (copy / "pyvenv.cfg").read_text())
        self.assertTrue((runtime / "python" / "lib" / "python3.12" / "os.py").is_file())
        self.assertFalse((runtime / "python" / "lib" / "python3.12" / "site-packages").exists())
        self.assertEqual(os.readlink(runtime / "python" / "bin" / "python3"), "python3.12")
        self.assertNotIn(str(self.home), str(reads))

    def test_a_runtime_that_differs_from_its_manifest_is_refused(self):
        rt, venv = self.make_runtime()
        self.space.bundled = [str(rt)]
        (rt / "python" / "lib" / "python3.12" / "os.py").write_text("# changed\n")
        with self.assertRaisesRegex(StagingError, "differs from its manifest"):
            self.prepare(argv=[str(venv / "bin" / "python")], readable=[venv])
        (rt / "python" / "bin" / "python3.12").write_text("#!/bin/sh\necho swapped\n")
        with self.assertRaisesRegex(StagingError, "differs from its manifest"):
            self.prepare(argv=[str(venv / "bin" / "python")], readable=[venv])

    def test_an_inconsistent_manifest_is_refused(self):
        rt, venv = self.make_runtime()
        self.space.bundled = [str(rt)]
        manifest = json.loads((rt / venvs.MANIFEST).read_text())
        manifest["digest"] = "0" * 64
        (rt / venvs.MANIFEST).write_text(json.dumps(manifest))
        with self.assertRaisesRegex(StagingError, "digest"):
            self.prepare(argv=[str(venv / "bin" / "python")], readable=[venv])

    def test_without_the_manifest_the_same_interpreter_is_refused(self):
        _rt, venv = self.make_runtime()
        with self.assertRaisesRegex(StagingError, "only in the owner's home"):
            self.prepare(argv=[str(venv / "bin" / "python")], readable=[venv])

    @unittest.skipUnless(os.environ.get("HASKAP_TEST_BUNDLED_RUNTIME"),
                         "set HASKAP_TEST_BUNDLED_RUNTIME to a staged runtime "
                         "(desktop/electron/staged/runtime) to run it")
    def test_a_real_bundled_runtime_venv_runs_from_its_relocated_copy(self):
        rt = os.path.realpath(os.environ["HASKAP_TEST_BUNDLED_RUNTIME"])
        manifest = venvs.read_manifest(rt)
        binary = os.path.join(rt, manifest["python"]["binary"])
        venv = self.case / "realbundled"
        subprocess.run([binary, "-m", "venv", "--without-pip", str(venv)], check=True,
                       capture_output=True, env={"PYTHONDONTWRITEBYTECODE": "1"})
        self.space.bundled = [rt]
        self.space.home = os.path.realpath(str(Path.home()))
        job, argv, *_ = self.prepare(
            argv=[str(venv / "bin" / "python"), "-c",
                  "import sys; print(sys.prefix); print(sys.base_prefix)"], readable=[venv])
        self.space.finish(job)
        out = subprocess.run(argv, capture_output=True, text=True, env={"PATH": "/usr/bin"}, check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        prefix, base = out.stdout.splitlines()
        self.assertTrue(Path(prefix).is_relative_to(self.space.root), prefix)
        self.assertTrue(Path(base).is_relative_to(self.space.root), base)


def run_request(service, cwd, argv, *, readable=(), writable=(), env=None):
    body = {"key": service.key, "action": "run", "argv": argv, "cwd": str(cwd),
            "writable": [str(p) for p in writable], "readable": [str(p) for p in readable],
            "hidden": [], "protected": [], "net": "none", "proxy": "", "indexes": [],
            "app": [], "env": env or {"PATH": "/usr/bin:/bin"}}
    out, records = b"", []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(120)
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


@unittest.skipUnless(sys.platform == "darwin" and os.path.exists(launcher.SANDBOX_EXEC),
                     "needs macOS sandbox-exec")
class SameUserVenvEndToEnd(VenvFixture):
    """Real launcher + Lease + Service(worker=lease), one UID: wiring, not the UID boundary."""

    def setUp(self):
        super().setUp()
        self.layout = macos_worker.Layout(str(self.case / "helper-root"))
        self.slot = macos_worker.Slot(1, os.getuid(), os.getgid())
        self.slot.root(self.layout).mkdir(parents=True)
        self.layout.helper.mkdir(parents=True, exist_ok=True)
        shutil.copy(macos_worker.TOOL_PROBE_SOURCE, self.layout.tool_probe)
        self.config = {"protocol": 1, "owner_uid": os.getuid(), "python": sys.executable,
                       "slots": [{"index": 1, "uid": self.slot.uid, "gid": self.slot.gid,
                                  "root": str(self.slot.root(self.layout))}]}
        state = launcher.SlotState(self.config, self.config["slots"][0], processes=list,
                                   kill_all=lambda: None)
        server = launcher.Server(self.config, self.config["slots"][0], state)
        server.active = 1
        owner_side, launcher_side = socket.socketpair()
        threading.Thread(target=server.handle, args=(launcher_side,), daemon=True).start()
        self.lease = macos_worker.Lease(self.slot, owner_side, self.config, self.layout).begin()
        self.addCleanup(self.lease.release)
        # Short, as a run's own is (/private/tmp/haskap-mac-...): a Unix socket's path on
        # macOS is at most 103 bytes, and this case's folder is under the deep TMPDIR.
        private = Path(tempfile.mkdtemp(prefix="hx-", dir="/tmp")).resolve()
        self.addCleanup(shutil.rmtree, private, True)
        self.service = macos_exec.Service(private, readable=[self.proj], writable=[self.proj],
                                          worker=self.lease)
        self.addCleanup(self.service.close)

    def test_a_venv_tool_runs_imports_its_package_and_cannot_write_the_venv(self):
        script = (
            f"import sys, pathlib, {PACKAGE} as m\n"
            "print(sys.prefix)\nprint(m.VALUE)\n"
            "try:\n    (pathlib.Path(sys.prefix) / 'planted.txt').write_text('x')\n"
            "    print('venv-writable')\n"
            "except OSError:\n    print('venv-read-only')\n"
            "pathlib.Path('out.txt').write_text('from venv\\n')\n")
        out, records = run_request(
            self.service, self.proj, [str(self.venv / "bin" / "python"), "-c", script],
            readable=[self.proj], writable=[self.proj])
        self.assertTrue(records[0].get("ready"), records)
        self.assertEqual(records[-1].get("exit"), 0, records)
        prefix, value, written = out.splitlines()
        stage = Path(self.lease.work) / "stage" / "venvs"
        self.assertTrue(Path(prefix).is_relative_to(stage), prefix)
        self.assertEqual((value, written), ("probe-ok", "venv-read-only"))
        self.assertEqual((self.proj / "out.txt").read_text(), "from venv\n")
        out, records = run_request(self.service, self.proj,
                                   [str(self.venv / "bin" / "probe-script")],
                                   readable=[self.proj], writable=[self.proj])
        self.assertEqual(records[-1].get("exit"), 0, records)
        self.assertEqual(out, "script probe-ok\n")
        self.service.close()
        self.assertEqual(list(self.service.staging_problems), [])
        self.assertEqual(tree(self.venv), self.before)
        self.assertFalse((Path(self.lease.work) / "stage").exists())

    def test_the_policy_grants_nothing_outside_the_run_and_system_places(self):
        jobs = []
        policy, argv, env, _cwd = self.service.validate_worker(
            {"argv": [str(self.venv / "bin" / "python"), "-V"], "cwd": str(self.proj),
             "writable": [str(self.proj)], "readable": [str(self.proj)], "hidden": [],
             "protected": [], "net": "none", "proxy": "", "indexes": [], "app": [],
             "env": {"VIRTUAL_ENV": str(self.venv)}}, jobs=jobs)
        self.addCleanup(self.service.staging.finish, jobs[0])
        run = str(Path(self.lease.root).resolve())
        self.assertTrue(argv[0].startswith(run), argv)
        self.assertTrue(env["VIRTUAL_ENV"].startswith(run), env)
        allowed = [run, *self.service.worker_defaults, str(self.lease.tool_probe)]
        writes, grants = [], []
        for line in policy.splitlines():
            found = re.findall(r'\((?:subpath|literal) "([^"]+)"\)', line)
            if line.startswith("(allow file-read*"):
                grants += found
            elif line.startswith("(allow file-write*"):
                writes += found
        fixed = {"/", "/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/tty"}
        for grant in [*grants, *writes]:
            if grant not in fixed:
                self.assertTrue(any(grant == a or grant.startswith(a.rstrip("/") + "/")
                                    for a in allowed), grant)
        copy = str(Path(argv[0]).parents[1])
        self.assertIn(copy, grants)
        self.assertFalse(any(w == copy or w.startswith(copy + "/") or copy.startswith(w + "/")
                             for w in writes if w not in fixed), writes)
        self.assertNotIn(str(self.venv), policy)
        self.assertNotIn(str(self.proj), policy)
        self.assertEqual(launcher.check_policy(policy), policy)

    def test_an_owner_home_only_venv_is_refused_before_anything_runs(self):
        fake = Refusal.fake_home_python(self)
        venv = Refusal.fake_venv(self, fake)
        shutil.move(str(venv), str(self.proj / "uvvenv"))
        self.service.staging.home = str(self.home)
        out, records = run_request(self.service, self.proj,
                                   [str(self.proj / "uvvenv" / "bin" / "python"), "-V"],
                                   readable=[self.proj], writable=[self.proj])
        self.assertEqual(out, "")
        self.assertIn("error", records[-1], records)
        self.assertIn("owner's home", records[-1]["error"])


if __name__ == "__main__":
    unittest.main()
