"""The native Mac app's in-app installer: native Claude Code and Codex installs into the
data folder with their publisher checks, the setup components the ready dialog shows on
the Mac, the backend job (refusals, one at a time, its child) and the routes' guards.

Every download here is mocked; the opt-in real install is test_real_install_* below
(HASKAP_APP_INSTALL_TEST=1, scratch HASKAP_HOME/XDG folders, network).
"""
import ast
import base64
import hashlib
import io
import json
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import time
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from harness import install
from harness.runtime import app_install, toolchain_install
from harness.subscription import native_claude, native_codex

MAC = sys.platform == "darwin"
FAKE_CLAUDE = b"#!/bin/sh\necho '" + native_claude.SUPPORTED_VERSION.encode() + b" (Claude Code)'\n"
FAKE_CODEX = b"#!/bin/sh\necho codex\n"
# What stands in for each of Codex's pinned companions (native_codex.COMPANIONS).
FAKE_COMPANION = b"#!/bin/sh\necho code-mode-host\n"


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _urlopen(payloads, seen):
    def opener(url, timeout=None):
        seen.append(url)
        return _Response(payloads[url])
    return opener


class _Env(unittest.TestCase):
    """A scratch toolchains folder, an empty home, and the native Mac app's variables."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-app-install-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tc = self.tmp / "toolchains"
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"HASKAP_TOOLCHAINS": str(self.tc),
                                                    "HASKAP_NATIVE_DESKTOP": "1",
                                                    "HASKAP_NATIVE_WORKFLOWS": "0"}))
        stack.enter_context(patch.object(Path, "home", classmethod(lambda cls: self.tmp / "home")))
        native_claude._installed = (0, None)
        self.addCleanup(setattr, native_claude, "_installed", (0, None))


@unittest.skipUnless(MAC, "the native installers run on macOS")
class NativeClaudeInstall(_Env):
    def run_install(self, served, *, pinned=FAKE_CLAUDE, size=None):
        seen = []
        url = native_claude.DOWNLOAD_URL.format(
            version=native_claude.SUPPORTED_VERSION,
            platform=native_claude._DOWNLOAD_PLATFORM[platform.machine()])
        machine = platform.machine()
        with patch.dict(native_claude.PUBLISHED_SHA256, {machine: hashlib.sha256(pinned).hexdigest()}), \
                patch.dict(native_claude.PUBLISHED_SIZE, {machine: len(pinned) if size is None else size}), \
                patch("urllib.request.urlopen", _urlopen({url: served}, seen)):
            try:
                return native_claude.install(), seen
            finally:
                self.found_after = native_claude.find(fresh=True)

    def test_installs_the_published_bytes_into_the_data_folder_and_find_accepts_them(self):
        line, seen = self.run_install(FAKE_CLAUDE)
        dest = self.tc / "native-claude" / native_claude.SUPPORTED_VERSION / "claude"
        self.assertEqual(seen, [(f"https://downloads.claude.ai/claude-code-releases/"
                                f"{native_claude.SUPPORTED_VERSION}/"
                                f"{native_claude._DOWNLOAD_PLATFORM[platform.machine()]}/claude")])
        self.assertIn("installed at", line)
        self.assertEqual(dest.read_bytes(), FAKE_CLAUDE)
        self.assertEqual(dest.stat().st_mode & 0o777, 0o755)
        self.assertEqual(Path(self.found_after["binary"]), dest.resolve())
        self.assertEqual([p.name for p in (self.tc / "native-claude").iterdir()],
                         [native_claude.SUPPORTED_VERSION], "no temporary folder is left")

    def test_other_bytes_or_size_are_refused_and_nothing_is_installed(self):
        for served, size in [(FAKE_CLAUDE + b"#", None), (FAKE_CLAUDE.replace(b"Claude", b"Claudx"), None),
                             (FAKE_CLAUDE, len(FAKE_CLAUDE) - 1)]:
            with self.assertRaisesRegex(toolchain_install.InstallError, "refused"):
                self.run_install(served, size=size)
            self.assertFalse((self.tc / "native-claude" / native_claude.SUPPORTED_VERSION).exists())
            self.assertIsNone(self.found_after)

    def test_bytes_that_do_not_report_the_version_are_removed(self):
        other = b"#!/bin/sh\necho '9.9.9 (Claude Code)'\n"
        with self.assertRaisesRegex(toolchain_install.InstallError, "did not report"):
            self.run_install(other, pinned=other)
        self.assertFalse((self.tc / "native-claude" / native_claude.SUPPORTED_VERSION).exists())

    def test_installed_needs_native_workflows_but_find_does_not(self):
        self.run_install(FAKE_CLAUDE)
        machine = platform.machine()
        with patch.dict(native_claude.PUBLISHED_SHA256, {machine: hashlib.sha256(FAKE_CLAUDE).hexdigest()}):
            self.assertIsNotNone(native_claude.find(fresh=True))
            self.assertIsNone(native_claude.installed())
            with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "1"}):
                self.assertEqual(native_claude.installed()["version"], native_claude.SUPPORTED_VERSION)

    def test_a_group_writable_app_copy_is_not_accepted(self):
        self.run_install(FAKE_CLAUDE)
        dest = native_claude.app_binary()
        dest.chmod(0o775)
        machine = platform.machine()
        with patch.dict(native_claude.PUBLISHED_SHA256, {machine: hashlib.sha256(FAKE_CLAUDE).hexdigest()}):
            self.assertIsNone(native_claude.find(fresh=True))

    def test_an_existing_verified_cli_is_kept_and_nothing_is_downloaded(self):
        official = self.tmp / "home" / ".local/bin/claude"
        official.parent.mkdir(parents=True)
        official.write_bytes(FAKE_CLAUDE)
        official.chmod(0o755)
        line, seen = self.run_install(b"never served")
        self.assertEqual(seen, [])
        self.assertIn("is installed at", line)
        self.assertFalse(native_claude.app_binary().exists())


# Returns: A package laid out as the real darwin-arm64 one is (checked 2026-12-02 against
#   codex-0.160.1-darwin-arm64.tgz, PACKAGE_INTEGRITY): the codex, each COMPANIONS program
#   beside it (``companion`` bytes; left out with companions=False) and one file installed
#   from nothing (codex-path/rg).
def _codex_tarball(member=FAKE_CODEX, *, name=None, symlink=False, companions=True,
                   companion=FAKE_COMPANION):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(name or native_codex.PACKAGE_MEMBER)
        if symlink:
            info.type, info.linkname = tarfile.SYMTYPE, "/bin/sh"
            tar.addfile(info)
        else:
            info.size, info.mode = len(member), 0o755
            tar.addfile(info, io.BytesIO(member))
        for member_name, _sha in native_codex.COMPANIONS.values() if companions else ():
            host = tarfile.TarInfo(member_name)
            host.size, host.mode = len(companion), 0o755
            tar.addfile(host, io.BytesIO(companion))
        extra = tarfile.TarInfo("package/vendor/aarch64-apple-darwin/codex-path/rg")
        extra.size = 3
        tar.addfile(extra, io.BytesIO(b"rg\n"))
    return buf.getvalue()


@unittest.skipUnless(MAC, "the native installers run on macOS")
class NativeCodexInstall(_Env):
    def run_install(self, tarball, *, integrity_of=None, member=FAKE_CODEX, machine="arm64"):
        seen = []
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(integrity_of or tarball).digest()).decode()
        with patch.object(native_codex, "PACKAGE_INTEGRITY", integrity), \
                patch.object(native_codex, "BINARY_SHA256", hashlib.sha256(member).hexdigest()), \
                patch.dict(native_codex.COMPANIONS, {
                    n: (m, hashlib.sha256(FAKE_COMPANION).hexdigest())
                    for n, (m, _sha) in native_codex.COMPANIONS.items()}), \
                patch.object(native_codex.platform, "machine", lambda: machine), \
                patch("urllib.request.urlopen", _urlopen({native_codex.PACKAGE_URL: tarball}, seen)):
            try:
                return native_codex.install(), seen
            finally:
                self.found_after = native_codex.find()

    def test_installs_only_the_checked_executable(self):
        line, seen = self.run_install(_codex_tarball())
        dest = self.tc / "native-codex" / native_codex.VERSION / "codex"
        self.assertEqual(seen, [native_codex.PACKAGE_URL])
        self.assertIn("installed at", line)
        self.assertEqual(dest.read_bytes(), FAKE_CODEX)
        self.assertEqual(sorted(p.name for p in dest.parent.iterdir()),
                         sorted(["codex", *native_codex.COMPANIONS]))
        for name in native_codex.COMPANIONS:
            self.assertEqual((dest.parent / name).read_bytes(), FAKE_COMPANION)
        self.assertEqual(Path(self.found_after["binary"]), dest.resolve())

    def test_package_integrity_member_digest_and_kind_are_enforced(self):
        good = _codex_tarball()
        cases = [
            {"tarball": good, "integrity_of": good + b"x"},                       # npm integrity differs
            {"tarball": _codex_tarball(b"#!/bin/sh\necho other\n")},            # executable digest differs
            {"tarball": _codex_tarball(name="package/other")},                  # member missing
            {"tarball": _codex_tarball(symlink=True)},                          # member not a regular file
            {"tarball": _codex_tarball(companions=False)},                      # companion missing
            {"tarball": _codex_tarball(companion=b"#!/bin/sh\necho other\n")},  # companion digest differs
        ]
        for case in cases:
            with self.subTest(case=list(case)), \
                    self.assertRaisesRegex(toolchain_install.InstallError, "refused"):
                self.run_install(**case)
            self.assertFalse((self.tc / "native-codex" / native_codex.VERSION).exists())
            self.assertIsNone(self.found_after)

    def test_intel_macs_are_refused_before_any_download(self):
        with self.assertRaisesRegex(toolchain_install.InstallError, "Apple silicon"):
            self.run_install(_codex_tarball(), machine="x86_64")


class NativeComponents(_Env):
    def test_the_ready_dialog_shows_the_mac_pins_and_native_status(self):
        with patch.object(sys, "platform", "darwin"), \
                patch.object(native_claude, "find", return_value=None), \
                patch.object(native_codex, "find", return_value={"binary": Path("/x/codex")}), \
                patch.object(install.platform, "machine", lambda: "arm64"):
            claude, codex = install._toolchain("claude-code"), install._toolchain("codex")
        self.assertEqual(claude.name, f"Claude Code {native_claude.SUPPORTED_VERSION}")
        self.assertEqual((claude.state, claude.installable), ("missing", True))
        self.assertIn("Tools on this Mac", claude.view()["detail"])
        self.assertNotIn("cannot install", claude.view()["detail"])
        self.assertEqual((codex.name, codex.state), (f"Codex {native_codex.VERSION}", "ready"))
        self.assertEqual(codex.binary_sha256, native_codex.BINARY_SHA256)

    def test_ready_claude_and_intel_codex(self):
        with patch.object(sys, "platform", "darwin"), \
                patch.object(native_claude, "find", return_value={"binary": Path("/x/claude")}), \
                patch.object(install.platform, "machine", lambda: "x86_64"):
            claude, codex = install._toolchain("claude-code"), install._toolchain("codex")
        self.assertEqual(claude.state, "ready")
        self.assertEqual(claude.binary_sha256, native_claude.PUBLISHED_SHA256["x86_64"])
        self.assertEqual(codex.state, "unavailable")

    def test_linux_and_the_container_keep_the_toolchains_pins(self):
        with patch.dict(os.environ, {"HASKAP_NATIVE_DESKTOP": "0"}), \
                patch.object(install, "_native_claude", side_effect=AssertionError("native")):
            self.assertFalse(install.native_mac())
            self.assertFalse(install._toolchain("claude-code").name.endswith(native_claude.SUPPORTED_VERSION))

    def test_other_components_name_the_in_app_install(self):
        with patch.object(sys, "platform", "darwin"):
            c = install.Component("node", "Node 24.21.0", False, "x", "missing",
                                  "Not installed yet: ./setup.sh installs it (a run that failed is retried).",
                                  installable=True)
            self.assertEqual(c.view()["detail"], "Not installed yet; choose Install for it in "
                                                 "Settings > System > Tools on this Mac.")

    def test_install_component_routes_claude_and_codex_to_the_native_installers(self):
        with patch.object(sys, "platform", "darwin"), \
                patch.object(native_claude, "install", return_value="claude done") as c, \
                patch.object(native_codex, "install", side_effect=toolchain_install.InstallError("refused: x")), \
                patch.object(toolchain_install, "install_claude_code", side_effect=AssertionError):
            self.assertEqual(install.install_component("claude-code"), (True, "claude done"))
            self.assertEqual(install.install_component("codex"), (False, "codex: refused: x"))
        c.assert_called_once()

    def test_kimi_code_installs_node_first(self):
        calls = []
        with patch.dict(toolchain_install.INSTALLERS, {"node": lambda: calls.append("node") or "n",
                                                       "kimi-code": lambda: calls.append("kimi") or "k"}), \
                patch("harness.runtime.toolchains.node", return_value=None):
            self.assertEqual(install.install_component("kimi-code"), (True, "k"))
        self.assertEqual(calls, ["node", "kimi"])

    def test_voice_installs_from_the_page_and_brings_its_pinned_uv_on_a_mac(self):
        from harness.voice import install as voice_install
        from harness.voice import runtime as voice_runtime

        self.assertIn("voice", app_install.APP_COMPONENTS)
        self.assertEqual(app_install.command("voice")[-1], "voice")
        got = []

        def uv_installed():
            got.append("uv")
            return "uv installed"

        # uv is missing until install_uv runs; the engine step is where the test stops.
        with patch.object(sys, "platform", "darwin"), \
                patch.object(voice_runtime, "find", return_value=None), \
                patch.object(voice_runtime, "cannot_run", return_value=""), \
                patch.object(toolchain_install, "install_uv", side_effect=uv_installed), \
                patch("harness.runtime.toolchains.uv",
                      side_effect=lambda: Path("/uv") if got else None), \
                patch.object(voice_install, "_engine",
                             side_effect=toolchain_install.InstallError("stop here")), \
                self.assertRaises(toolchain_install.InstallError) as stopped:
            voice_install.install_voice()
        self.assertEqual(str(stopped.exception), "stop here")
        self.assertEqual(got, ["uv"])

    def test_a_download_says_its_progress_and_the_job_keeps_the_latest(self):
        import urllib.request

        body = b"x" * 3000
        out = io.StringIO()
        real = urllib.request.urlopen
        resp = _Response(body)
        resp.headers = {"Content-Length": str(len(body))}
        try:
            with patch.object(urllib.request, "urlopen", return_value=resp), \
                    patch.object(app_install, "PROGRESS_EVERY", 0):
                app_install._watch_downloads(out)
                with urllib.request.urlopen("https://example.test/files/model%20a.onnx") as r:
                    got = b"".join(iter(lambda: r.read(1000), b""))
        finally:
            urllib.request.urlopen = real
        self.assertEqual(got, body)
        lines = [json.loads(x[len(app_install._PROGRESS):]) for x in out.getvalue().splitlines()]
        self.assertEqual(lines[0], {"name": "model a.onnx", "done": 1000, "total": 3000, "all": 1000})
        self.assertEqual(lines[-1]["done"], 3000)
        with patch.dict(app_install._JOB, {"state": "running"}, clear=True):
            app_install._progress(json.dumps(lines[1]))
            app_install._progress("not json")
            self.assertEqual(app_install.snapshot()["progress"],
                             {"name": "model a.onnx", "done": 2000, "total": 3000, "all": 2000})

    def test_platform_text_names_the_exact_versions(self):
        from harness.ui import platform_text

        self.assertIn(f"Claude Code {native_claude.SUPPORTED_VERSION}", platform_text.INSTALL["claude-code"][1])
        self.assertIn(f"Codex {native_codex.VERSION}", platform_text.INSTALL["codex"][1])
        for text in (platform_text.mac_text("Document readers: broken. ./setup.sh install documents installs them again."),
                     platform_text.INSTALL["kimi-code"][1]):
            self.assertIn("Tools on this Mac", text)
            self.assertNotIn("cannot install", text)


class Job(unittest.TestCase):
    def setUp(self):
        app_install._JOB.clear()
        app_install._JOB["state"] = "idle"
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(app_install, "available", return_value=True))
        comp = install.Component("documents", "Document readers", False, "x", "missing", installable=True)
        self.components = [comp, install.Component("chrome", "Google Chrome", False, "x", "unavailable",
                                                   "Browser roles are off.")]
        stack.enter_context(patch.object(install, "components", lambda: self.components))

    def wait(self):
        for _ in range(200):
            if app_install.snapshot()["state"] != "running":
                return app_install.snapshot()
            time.sleep(0.05)
        self.fail("the job did not finish")

    def test_refusals_start_nothing(self):
        with patch("threading.Thread", side_effect=AssertionError("started")):
            self.assertEqual(app_install.start("rm -rf /", busy=False)[0], 400)
            self.assertEqual(app_install.start("git", busy=False)[0], 400)
            self.assertEqual(app_install.start("chrome", busy=False)[0], 409)
            status, body = app_install.start("documents", busy=True)
            self.assertEqual(status, 409)
            self.assertIn("runs and conversations", body["error"])
            with patch.object(app_install, "available", return_value=False):
                self.assertEqual(app_install.start("documents", busy=False)[0], 404)
            app_install._JOB["state"] = "running"
            self.assertEqual(app_install.start("documents", busy=False)[0], 409)

    def test_the_child_runs_in_the_backend_and_its_result_is_kept(self):
        script = ("import sys; print('step one'); print('" + app_install._RESULT
                  + "' + '{\"ok\": true, \"line\": \"documents installed\"}')")
        with patch.object(app_install, "command", lambda cid: [sys.executable, "-c", script]):
            status, body = app_install.start("documents", busy=False)
            self.assertEqual((status, body["state"], body["component"]), (202, "running", "documents"))
            job = self.wait()
        self.assertEqual((job["state"], job["result"]), ("installed", "documents installed"))
        self.assertIn("step one", job["lines"])

    def test_a_failed_install_is_reported(self):
        script = ("print('" + app_install._RESULT + "' + '{\"ok\": false, \"line\": \"refused: digest\"}');"
                  " raise SystemExit(1)")
        with patch.object(app_install, "command", lambda cid: [sys.executable, "-c", script]):
            app_install.start("documents", busy=False)
            job = self.wait()
        self.assertEqual((job["state"], job["result"]), ("failed", "refused: digest"))

    def test_command_is_this_file_isolated_with_the_id_only(self):
        self.assertEqual(app_install.command("node"),
                         [sys.executable, "-I", str(Path(app_install.__file__).resolve()), "node"])
        with self.assertRaises(ValueError):
            app_install.command("node; rm")

    def test_the_child_refuses_outside_the_mac_app(self):
        out = io.StringIO()
        with patch.object(install, "native_mac", return_value=False), \
                patch.object(install, "install_component", side_effect=AssertionError), \
                patch("sys.stdout", out):
            self.assertEqual(app_install._main(["node"]), 2)
        self.assertIn("refused", out.getvalue())



class Availability(unittest.TestCase):
    def test_only_the_native_mac_app_is_available(self):
        with patch.dict(os.environ, {"HASKAP_NATIVE_DESKTOP": "1"}):
            with patch.object(sys, "platform", "linux"):
                self.assertFalse(app_install.available())
            with patch.object(sys, "platform", "darwin"):
                self.assertTrue(app_install.available())
        with patch.dict(os.environ, {"HASKAP_NATIVE_DESKTOP": "", "HASKAP_DESKTOP_CONTAINER": "1"}), \
                patch.object(sys, "platform", "darwin"):
            self.assertFalse(app_install.available())


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse((ROOT / "harness/ui/server.py").read_text(encoding="utf-8"))
        methods = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in ("do_GET", "_do_post")]
        # (server.py's own: its person-facing words.)
        from harness.ui.words import tr, tr_n
        namespace = {"urlparse": urlparse, "parse_qs": parse_qs, "tr": tr, "tr_n": tr_n}
        # Runs server.py's own route methods, parsed from its source, to test them in isolation.
        exec(compile(ast.Module(body=methods, type_ignores=[]), "<actual server routes>", "exec"), namespace)  # noqa: S102
        cls.methods = namespace

    def request(self, method, path, *, locked=False, local=True, same_site=True, body=None, busy=False):
        responses = []
        handler = types.SimpleNamespace(
            path=path, _host_is_loopback=lambda: True,
            _write_is_same_site=lambda: None if same_site else "wrong origin",
            _access_post=lambda path: False, _access_get=lambda path, query: False,
            _locked=lambda: locked, _is_local=lambda: local,
            _json=lambda *args: responses.append(args), _body=lambda: body or {},
            server=types.SimpleNamespace(server_address=("127.0.0.1", 8765)),
            state=types.SimpleNamespace(work_under_way=lambda: busy))
        self.methods[method](handler)
        return responses

    def test_post_needs_owner_same_site_and_this_mac(self):
        with patch.object(app_install, "start", side_effect=AssertionError("started")):
            self.assertEqual(self.request("_do_post", "/api/install", locked=True), [])
            self.assertEqual(self.request("_do_post", "/api/install", local=False)[0][0], 403)
            self.assertEqual(self.request("_do_post", "/api/install", same_site=False)[0][0], 403)

    def test_post_hands_only_the_id_and_the_busy_state_to_the_job(self):
        with patch.object(app_install, "start", return_value=(202, {"state": "running"})) as start:
            answer = self.request("_do_post", "/api/install", body={"component": "node", "url": "x"}, busy=True)
            self.request("_do_post", "/api/install", body={"component": ["node"]})
        self.assertEqual(answer, [(202, {"state": "running"})])
        self.assertEqual(start.call_args_list[0].args, ("node",))
        self.assertEqual(start.call_args_list[0].kwargs, {"busy": True})
        self.assertEqual(start.call_args_list[1].args, ("",))

    def test_get_adds_the_job_only_in_the_mac_app(self):
        with patch.object(install, "components", return_value=[]), \
                patch.object(install, "config_steps", return_value=[]):
            with patch.object(app_install, "available", return_value=False):
                self.assertNotIn("app_install", self.request("do_GET", "/api/install")[0][1])
                self.assertEqual(self.request("do_GET", "/api/install/job")[0][0], 404)
            with patch.object(app_install, "available", return_value=True):
                self.assertIn("app_install", self.request("do_GET", "/api/install")[0][1])
                self.assertNotIn("app_install", self.request("do_GET", "/api/install", local=False)[0][1])
                self.assertEqual(self.request("do_GET", "/api/install/job")[0][0], 200)
                self.assertEqual(self.request("do_GET", "/api/install/job", local=False)[0][0], 403)
                self.assertEqual(self.request("do_GET", "/api/install/job", locked=True), [])


@unittest.skipUnless(MAC and os.environ.get("HASKAP_APP_INSTALL_TEST") == "1",
                     "opt-in: HASKAP_APP_INSTALL_TEST=1 with scratch HASKAP_HOME, HASKAP_LAYOUT=xdg "
                     "and XDG_* folders (downloads the pinned document readers and uv)")
class RealInstall(unittest.TestCase):
    def test_real_install_documents_through_the_backend_job(self):
        app_install._JOB.clear()
        app_install._JOB["state"] = "idle"
        with patch.dict(os.environ, {"HASKAP_NATIVE_DESKTOP": "1"}):
            status, body = app_install.start("documents", busy=False)
            self.assertEqual(status, 202, body)
            for _ in range(1200):
                job = app_install.snapshot()
                if job["state"] != "running":
                    break
                time.sleep(0.5)
            self.assertEqual(job["state"], "installed", json.dumps(job, indent=1))
            comp = next(c for c in install.components() if c.id == "documents")
            self.assertEqual(comp.state, "ready", comp.detail)


if __name__ == "__main__":
    unittest.main()
