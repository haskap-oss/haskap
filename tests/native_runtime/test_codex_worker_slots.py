"""Native Codex workflow runs go through leased worker slots, as Claude's do.

The Codex app-server is the trusted model client: it holds the OAuth token and
stays in the owner UID under its own Seatbelt policy (native_codex.command).
What a Codex run does to a workspace happens only through Haskap's MCP tools,
which execute through confine.command -> macos_exec.Service(worker=lease) on
staged copies whose results return through the validated copy-back.

NotReady: no command is built and no session starts while the native workflow
sandbox is NOT READY, with the readiness reason, and nothing falls back to
same-user execution.

SameUserCodexThroughLease: with readiness patched true, a stand-in Codex CLI is
started by the real native_codex.command (real sandbox-exec, owner UID). It
cannot write the owner's workspace itself; it asks for an edit over its tool
socket, a minimal stand-in for ToolServer runs it through the production
confine.command -> macos_exec client -> Service(worker=lease) over a socketpair
to the real slot launcher, the edit lands on the staged copy and comes back to
the owner tree. As in test_worker_staging this is one UID: it proves wiring,
not the UID boundary. InstalledCodexRun needs the installed helper and skips
with the install hint until then.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.runtime import confine, macos_exec, macos_seatbelt, macos_worker
from harness.subscription import codex_runtime as cr
from harness.subscription import native_codex as native

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "worker_launcher_under_codex_test",
    ROOT / "desktop" / "native-macos" / "worker-helper" / "launcher.py")
launcher = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = launcher
_spec.loader.exec_module(launcher)

DARWIN = sys.platform == "darwin" and Path(macos_seatbelt.SANDBOX_EXEC).exists()
SECRET = "codex-oauth-test-value-not-for-argv"
HELPER_ABSENT = "the native worker identity helper is not installed"

# A stand-in for the pinned Codex app-server: reports what it holds, tries to
# write the owner's workspace itself (its Seatbelt policy must deny it), then asks
# Haskap's tool socket for the edit, as Codex's MCP bridge would.
STAND_IN = r'''
import json, os, socket, sys
args = sys.argv[1:]
sock_path = next(a.split("=", 1)[1] for a in args if a.startswith("haskap_socket="))
workspace = next(a.split("=", 1)[1] for a in args if a.startswith("workspace="))
report = {"argv": args, "token_present": bool(os.environ.get("ACCESS_TOKEN"))}
try:
    with open(os.path.join(workspace, "direct.txt"), "w") as f:
        f.write("codex wrote directly\n")
    report["direct_write"] = "allowed"
except OSError as exc:
    report["direct_write"] = type(exc).__name__
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
    s.connect(sock_path)
    f = s.makefile("rwb")
    def call(i, method, params):
        f.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method,
                            "params": params}).encode() + b"\n")
        f.flush()
        return json.loads(f.readline())
    call(1, "initialize", {"protocolVersion": "2025-06-18"})
    answer = call(2, "tools/call", {"name": "terminal", "arguments": {
        "command": "pwd; echo edited-by-codex >> input.txt"}})
report["tool"] = answer.get("result")
print(json.dumps(report))
'''


class ToolSocketStandIn:
    """The run's tool socket: each ``terminal`` call runs as ToolServer's tools do.

    A minimal stand-in for harness.subscription.tool_server.ToolServer (whose SDK is
    not installed here): the command goes through the production
    ``confine.command`` with the run's executor authorization, i.e. through the
    macos_exec client to ``Service`` (with a lease, a worker slot on staged trees).
    """

    def __init__(self, path: Path, service, workspace: Path):
        self.path, self.service, self.workspace = path, service, workspace
        self.argvs: list[list[str]] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        os.chmod(path, 0o600)
        self.sock.listen(1)
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self.sock.close()
        self.path.unlink(missing_ok=True)

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn, conn.makefile("rwb") as f:
            for line in f:
                msg = json.loads(line)
                if msg["method"] == "tools/call":
                    result = self._terminal(msg["params"]["arguments"]["command"])
                else:
                    result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                              "serverInfo": {"name": "haskap"}}
                f.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                                    "result": result}).encode() + b"\n")
                f.flush()

    def _terminal(self, command: str) -> dict:
        with patch.dict(os.environ, self.service.environment):
            argv = confine.command(["/bin/sh", "-c", command], [self.workspace],
                                   readable=[self.workspace])
        self.argvs.append(argv)
        done = subprocess.run(argv, cwd=self.workspace, env={"PATH": "/usr/bin:/bin"},
                              capture_output=True, text=True, timeout=60, check=False)
        return {"content": [{"type": "text", "text": done.stdout}],
                "isError": done.returncode != 0, "stderr": done.stderr}


class NotReady(unittest.TestCase):
    def not_ready(self):
        from harness.runtime import macos_sandbox

        return (
            patch.object(native, "enabled", return_value=True),
            patch.object(native.sys, "platform", "darwin"),
            patch.object(macos_sandbox, "available",
                         return_value=(False, HELPER_ABSENT)),
        )

    def test_readiness_carries_the_sandbox_reason(self):
        from harness.runtime import macos_sandbox

        a, b, c = self.not_ready()
        with a, b, c:
            ok, why = native.readiness()
        self.assertFalse(ok)
        self.assertTrue(why.startswith(native.NOT_READY), why)
        self.assertIn(HELPER_ABSENT, why)
        with (patch.object(native, "enabled", return_value=True),
              patch.object(native.sys, "platform", "darwin"),
              patch.object(macos_sandbox, "available", return_value=(True, "")),
              patch.object(macos_sandbox, "same_user_ready", return_value=False),
              patch.object(macos_worker, "routing_enabled", return_value=False)):
            ok, why = native.readiness()
            self.assertFalse(ok)
            self.assertIn("leased worker slots", why)
        # A same-user boundary that passes every control needs no helper.
        with (patch.object(native, "enabled", return_value=True),
              patch.object(native.sys, "platform", "darwin"),
              patch.object(macos_sandbox, "available", return_value=(True, "")),
              patch.object(macos_sandbox, "same_user_ready", return_value=True),
              patch.object(macos_worker, "routing_enabled", return_value=False),
              patch.object(native, "tls_control", return_value="")):
            self.assertEqual(native.readiness(), (True, ""))
        with (patch.object(native, "enabled", return_value=True),
              patch.object(native.sys, "platform", "darwin"),
              patch.object(macos_sandbox, "available", side_effect=RuntimeError("probe")),):
            ok, why = native.readiness()
            self.assertFalse(ok)
            self.assertIn("readiness check failed (RuntimeError)", why)
        with (patch.object(native, "enabled", return_value=True),
              patch.object(native.sys, "platform", "darwin"),
              patch.object(macos_sandbox, "available", return_value=(True, "")),
              patch.object(macos_worker, "routing_enabled", return_value=True),
              patch.object(native, "tls_control", return_value="")):
            self.assertEqual(native.readiness(), (True, ""))

    def test_no_command_is_built_when_not_ready(self):
        a, b, c = self.not_ready()
        with (a, b, c,
              patch.object(native, "installed") as installed,
              patch.object(macos_seatbelt, "profile") as profile,
              patch.object(macos_seatbelt, "command") as same_user,
              patch.object(subprocess, "Popen") as popen,
              self.assertRaises(cr.RuntimeUnavailable) as caught):
            native.command(["/opt/homebrew/codex", "app-server", "--listen", "stdio://"],
                           home=Path("/private/tmp/h"), workdir=Path("/private/tmp/w"),
                           binary_dir=Path("/opt/homebrew"))
        self.assertIn(HELPER_ABSENT, str(caught.exception))
        installed.assert_not_called()
        profile.assert_not_called()
        same_user.assert_not_called()
        popen.assert_not_called()

    def test_a_session_refuses_before_writing_or_starting_anything(self):
        from harness.subscription import launcher as spawner

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "runtime"
            server = cr.AppServer(token=SECRET, base_url="http://127.0.0.1:9/v1", home=home,
                                  workdir=Path(temp) / "work",
                                  tools_socket=Path(temp) / "haskap-tools-abcdef.sock")
            a, b, c = self.not_ready()
            with (a, b, c,
                  patch.object(cr, "model_catalog") as catalog,
                  patch.object(macos_seatbelt, "command") as same_user,
                  patch.object(spawner, "spawn") as spawn,
                  self.assertRaises(cr.RuntimeUnavailable) as caught):
                server.start()
            self.assertIn(HELPER_ABSENT, str(caught.exception))
            self.assertFalse(home.exists())
            catalog.assert_not_called()
            same_user.assert_not_called()
            spawn.assert_not_called()
            self.assertIsNone(server.proc)

    @unittest.skipUnless(DARWIN and macos_worker.installation_problems()
                         == [macos_worker.REASON_NOT_INSTALLED],
                         "needs macOS without the optional worker identity helper installed")
    def test_this_mac_without_the_helper_follows_the_real_gate(self):
        from harness.runtime import macos_sandbox

        with (patch.object(native, "enabled", return_value=True),
              patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "1"})):
            ok, why = native.readiness()
            same_user = macos_sandbox.same_user_ready()
        # No helper: ready exactly when the same-user boundary passes every
        # control (it does on macOS 27); otherwise refused with no install.
        self.assertEqual(ok, same_user, why)
        if not ok:
            self.assertTrue(why.startswith(native.NOT_READY), why)
            self.assertNotIn("sudo", why)


@unittest.skipUnless(DARWIN, "needs macOS sandbox-exec")
class SameUserCodexThroughLease(unittest.TestCase):
    """Real native_codex.command + real launcher, Lease and Service(worker=lease), one UID."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-codex-e2e-", dir="/private/tmp")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        layout = macos_worker.Layout(str(self.tmp / "w"))
        slot = macos_worker.Slot(1, os.getuid(), os.getgid())
        slot.root(layout).mkdir(parents=True)
        layout.helper.mkdir(parents=True, exist_ok=True)
        shutil.copy(macos_worker.TOOL_PROBE_SOURCE, layout.tool_probe)
        config = {"protocol": 1, "owner_uid": os.getuid(), "python": sys.executable,
                  "slots": [{"index": 1, "uid": slot.uid, "gid": slot.gid,
                             "root": str(slot.root(layout))}]}
        state = launcher.SlotState(config, config["slots"][0], processes=list,
                                   kill_all=lambda: None)
        server = launcher.Server(config, config["slots"][0], state)
        server.active = 1
        owner_side, launcher_side = socket.socketpair()
        threading.Thread(target=server.handle, args=(launcher_side,), daemon=True).start()
        self.lease = macos_worker.Lease(slot, owner_side, config, layout).begin()
        self.addCleanup(self.lease.release)
        self.cand = self.tmp / "owner" / "candidate"
        self.cand.mkdir(parents=True)
        (self.cand / "input.txt").write_text("staged\n")
        private = self.tmp / "p"
        private.mkdir(mode=0o700)
        self.service = macos_exec.Service(private, readable=[self.cand], writable=[self.cand],
                                          worker=self.lease)
        self.addCleanup(self.service.close)
        self.socket = self.tmp / "haskap-tools-codexe2e.sock"
        self.tools = ToolSocketStandIn(self.socket, self.service, self.cand)
        self.addCleanup(self.tools.close)
        bindir = self.tmp / "codex-bin"
        bindir.mkdir()
        self.binary = bindir / "codex"
        self.binary.write_text(f"#!{Path(sys.executable).resolve()} -I\n" + STAND_IN)
        self.binary.chmod(0o755)
        self.home, self.work = self.tmp / "codex-home", self.tmp / "codex-work"
        self.home.mkdir()
        self.work.mkdir()
        self.found = {"binary": self.binary.resolve(), "home": bindir.resolve(),
                      "version": native.VERSION, "native_macos": True,
                      "sha256": native.BINARY_SHA256}

    def codex_argv(self):
        argv = [str(self.binary), "app-server", "--listen", "stdio://",
                f"haskap_socket={self.socket}", f"workspace={self.cand}"]
        with (patch.object(native, "readiness", return_value=(True, "")),
              patch.object(native, "installed", return_value=self.found)):
            return native.command(argv, home=self.home, workdir=self.work,
                                  binary_dir=self.binary.parent, sockets=[self.socket])

    def test_codex_edits_only_through_the_leased_slot_and_the_edit_returns(self):
        argv = self.codex_argv()
        self.assertEqual(argv[0], macos_seatbelt.SANDBOX_EXEC)
        done = subprocess.run(argv, cwd=self.work, capture_output=True, text=True, timeout=120,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(self.home),
                                   "CODEX_HOME": str(self.home), "ACCESS_TOKEN": SECRET}, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(done.stdout.strip().splitlines()[-1])
        # The model client holds its token in its environment only.
        self.assertTrue(report["token_present"])
        self.assertNotIn(SECRET, " ".join(argv))
        self.assertNotIn(SECRET, " ".join(" ".join(a) for a in self.tools.argvs))
        # It cannot touch the owner's workspace itself.
        self.assertEqual(report["direct_write"], "PermissionError")
        self.assertFalse((self.cand / "direct.txt").exists())
        # Its tool call ran in the slot on the staged copy, and the edit came back.
        tool = report["tool"]
        self.assertFalse(tool["isError"], tool)
        cwd = tool["content"][0]["text"].splitlines()[0]
        self.assertTrue(Path(cwd).is_relative_to(Path(self.lease.work) / "stage"), cwd)
        self.assertNotEqual(Path(cwd), self.cand)
        self.assertEqual((self.cand / "input.txt").read_text(), "staged\nedited-by-codex\n")
        # The tool went through the executor client, never a same-user Seatbelt launch.
        self.assertEqual(len(self.tools.argvs), 1)
        self.assertEqual(self.tools.argvs[0][-2], "--client")
        self.assertEqual(Path(self.tools.argvs[0][-3]).name, "macos_exec.py")
        self.service.close()
        self.assertEqual(list(self.service.staging_problems), [])
        self.assertFalse((Path(self.lease.work) / "stage").exists())

    def test_the_codex_policy_grants_nothing_beyond_its_existing_policy(self):
        policy = self.codex_argv()[2]
        real_home = Path.home().resolve()
        expected = macos_seatbelt.profile(
            [self.home, self.work],
            readable=[self.binary.resolve(), Path(sys.executable).resolve(),
                      Path(sys.base_prefix)],
            hidden=[real_home, Path("/private/tmp")],
            denied=[real_home / ".codex", real_home / ".claude", real_home / ".ssh",
                    real_home / "Library/Keychains"],
            net="orchestrator", sockets=[self.socket], trusted_outer=True,
        ) + native.PREFERENCES_POLICY
        self.assertEqual(policy, expected)
        for place in (self.cand, Path(self.lease.root), Path(self.lease.work)):
            self.assertNotIn(str(place), policy)
        grants = re.findall(r'\(allow file-write\*[^\n]*', policy)
        written = {g for line in grants for g in re.findall(r'"(/[^"]+)"', line)}
        for grant in written:
            self.assertTrue(any(grant == str(p) or grant.startswith(str(p) + "/")
                                for p in (self.home, self.work, self.socket))
                            or grant.startswith("/dev/"), grant)

    def test_the_tool_policy_in_the_slot_grants_nothing_outside_the_run(self):
        jobs = []
        policy, _argv, _env, cwd = self.service.validate_worker(
            {"argv": ["/bin/sh", "-c", "true"], "cwd": str(self.cand),
             "writable": [str(self.cand)], "readable": [str(self.cand)], "hidden": [],
             "protected": [], "net": "none", "proxy": "", "indexes": [], "app": [],
             "env": {}}, jobs=jobs)
        self.addCleanup(self.service.staging.finish, jobs[0])
        self.assertNotIn(str(self.cand), policy)
        self.assertNotIn(str(self.home), policy)
        self.assertNotIn("(remote ip)", policy)
        self.assertTrue(cwd.startswith(str(Path(self.lease.root).resolve())), cwd)
        self.assertEqual(launcher.check_policy(policy), policy)


INSTALLED = sys.platform == "darwin" and not macos_worker.installation_problems()


@unittest.skipUnless(INSTALLED, "the optional native worker identity helper is not installed on this host "
                     "(see desktop/native-macos/worker-helper/DESIGN.md)")
class InstalledCodexRun(unittest.TestCase):
    """A Codex tool call as a real worker UID: runs only after the helper is installed."""

    def test_a_codex_tool_call_runs_as_the_slot_uid_and_its_edit_returns(self):
        tmp = Path(tempfile.mkdtemp(prefix="haskap-codex-", dir="/private/tmp")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        cand = tmp / "candidate"
        cand.mkdir()
        (cand / "input.txt").write_text("staged\n")
        private = tmp / "p"
        private.mkdir(mode=0o700)
        lease = macos_worker.acquire(timeout=30)
        try:
            service = macos_exec.Service(private, readable=[cand], writable=[cand], worker=lease)
            tools = ToolSocketStandIn(tmp / "haskap-tools-installed.sock", service, cand)
            try:
                result = tools._terminal("id -u; echo edited-by-codex >> input.txt")
            finally:
                tools.close()
                service.close()
            self.assertFalse(result["isError"], result)
            uid = int(result["content"][0]["text"].split()[0])
            self.assertEqual(uid, lease.slot.uid)
            self.assertNotEqual(uid, os.getuid())
            self.assertEqual((cand / "input.txt").read_text(), "staged\nedited-by-codex\n")
            self.assertEqual(list(service.staging_problems), [])
        finally:
            self.assertEqual(lease.release(), [])


if __name__ == "__main__":
    unittest.main()
