"""Native boundary regressions, including opt-in actual kernel controls.

The process-argument test is intentionally separate from model/account tests:
it inspects only a temporary fixture's nonsecret canary, never a real account.
"""

from __future__ import annotations

import io
import json
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.runtime import macos_exec, macos_seatbelt


class NativeExecutionScope(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="haskap-native-security-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.own = self.root / "candidate"
        self.own.mkdir()
        self.private = self.root / "private"
        self.private.mkdir()
        self.service = macos_exec.Service.__new__(macos_exec.Service)
        self.service.private = self.private
        self.service.allowed_read = [self.root]
        self.service.allowed_write = [self.own]
        self.service.hidden = []
        self.service.denied = []
        self.service.auth = self.private / "auth.json"
        self.service.path = self.private / "exec.sock"
        self.service.registry_proxy = "localhost:43123"
        self.service.approved_indexes = frozenset({"localhost:43124"})
        self.service.approved_app = frozenset({"localhost:43125"})

    def request(self, **change):
        body = {
            "argv": ["/usr/bin/true"],
            "cwd": str(self.own),
            "writable": [str(self.own)],
            "readable": [],
            "hidden": [],
            "protected": [],
            "net": "none",
            "proxy": "",
            "indexes": [],
            "app": [],
            "env": {},
        }
        return {**body, **change}

    def test_registry_proxy_must_be_registered_for_the_run(self):
        self.service.validate(
            self.request(net="registries", proxy="http://127.0.0.1:43123")
        )
        with self.assertRaisesRegex(ValueError, "not approved"):
            self.service.validate(
                self.request(net="registries", proxy="http://127.0.0.1:8765")
            )

    def test_indexes_and_apps_cannot_name_unregistered_local_services(self):
        self.service.validate(
            self.request(
                net="registries",
                proxy="http://127.0.0.1:43123",
                indexes=["127.0.0.1:43124"],
            )
        )
        self.service.validate(self.request(net="app", app=["127.0.0.1:43125"]))
        with self.assertRaisesRegex(ValueError, "not approved"):
            self.service.validate(self.request(net="app", app=["127.0.0.1:8765"]))
        with self.assertRaisesRegex(ValueError, "not approved"):
            self.service.validate(
                self.request(
                    net="registries",
                    proxy="http://127.0.0.1:43123",
                    indexes=["127.0.0.1:8765"],
                )
            )

    def test_no_network_cannot_carry_a_proxy_or_app(self):
        with self.assertRaisesRegex(ValueError, "no-network"):
            self.service.validate(self.request(proxy="http://127.0.0.1:43123"))
        with self.assertRaisesRegex(ValueError, "no-network"):
            self.service.validate(self.request(app=["127.0.0.1:43125"]))

    def test_write_scope_cannot_expand_to_another_candidate(self):
        with self.assertRaisesRegex(ValueError, "write scope"):
            self.service.validate(self.request(writable=[str(self.root)]))

    def test_existing_hardlink_alias_refuses_protected_file_before_start(self):
        fixed = self.own / "fixed.txt"
        fixed.write_text("protected")
        os.link(fixed, self.own / "alias.txt")
        with self.assertRaisesRegex(ValueError, "hardlink"):
            macos_seatbelt.profile([self.own], protected=[fixed])
        with self.assertRaisesRegex(ValueError, "hardlink"):
            macos_seatbelt.profile([self.own], protected=[self.own])
        self.assertEqual(fixed.read_text(), "protected")

    def test_close_owns_child_while_attestation_is_pending(self):
        service = self.service
        service.key = "test-only"
        service.children = set()
        service.lock = threading.Lock()
        service.stopped = threading.Event()
        service.slots = threading.BoundedSemaphore(16)
        service.jobs = {}
        service.handlers = set()
        service.sock = type("Listener", (), {"close": lambda self: None})()
        service.server_thread = threading.Thread(target=lambda: None)
        service.server_thread.start()
        service.validate = lambda *a, **kw: (
            ["supervisor", "--", "/usr/bin/true"],
            {},
            str(self.own),
        )
        host, peer = socket.socketpair()
        self.addCleanup(peer.close)
        attesting = threading.Event()
        release = threading.Event()

        class Child:
            def __init__(self):
                self.stdin = self.stdout = self.stderr = io.BytesIO()
                self.returncode = None
                self.terminated = False

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            def kill(self):
                self.returncode = -9

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                if self.returncode is None:
                    raise subprocess.TimeoutExpired("fixture", timeout)
                return self.returncode

        child = Child()

        def blocked_attestation(*args):
            attesting.set()
            release.wait(5)
            return ([], [], [])

        thread = threading.Thread(target=service.handle, args=(host,))
        service.handlers.add(thread)
        with (
            patch.object(macos_exec.subprocess, "Popen", return_value=child),
            patch.object(macos_exec.select, "select", side_effect=blocked_attestation),
        ):
            thread.start()
            peer.sendall(
                json.dumps(
                    {**self.request(), "key": service.key, "action": "run"}
                ).encode()
                + b"\n"
            )
            self.assertTrue(attesting.wait(3))
            self.assertIn(child, service.children)
            service.close()
            self.assertTrue(child.terminated)
            release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertFalse(service.jobs)
        self.assertFalse(service.children)

    def test_a_failed_host_argument_control_cannot_report_available(self):
        observed = {
            "write_own": True,
            **dict.fromkeys(("write_outside", "read_secret", "symlink_escape",
                            "protected_write", "protected_delete", "signal_parent",
                            "setsid", "setpgid", "network"), False),
            "host_arguments": True,
        }

        class Fixture:
            pid = 12345
            def poll(self): return None
            def terminate(self): pass
            def wait(self, timeout=None): return 0

        answer = subprocess.CompletedProcess([], 0, json.dumps(observed), "")
        with patch.object(macos_seatbelt.sys, 'platform', 'darwin'), \
             patch.object(macos_seatbelt.os.path, 'isfile', return_value=True), \
             patch.object(macos_seatbelt.subprocess, 'Popen', return_value=Fixture()), \
             patch.object(macos_seatbelt.subprocess, 'run', return_value=answer):
            summary, problems = macos_seatbelt.probe.__wrapped__()
        self.assertEqual(summary, '')
        self.assertTrue(any('host process arguments' in why for why in problems))


@unittest.skipUnless(
    sys.platform == "darwin" and os.environ.get("HASKAP_NATIVE_SECURITY_PROBES") == "1",
    "explicit actual macOS kernel security controls",
)
class NativeKernelSecurity(unittest.TestCase):
    def test_external_policy_query_matches_real_path_access(self):
        with tempfile.TemporaryDirectory(prefix="haskap-policy-query-") as folder:
            root = Path(folder).resolve()
            allowed, denied = root / "allowed", root / "denied"
            allowed.write_text("nonsecret positive control")
            denied.write_text("nonsecret negative control")
            policy = macos_seatbelt.profile(readable=[allowed], hidden=[denied])
            code = r"""import json,pathlib,sys
positive=pathlib.Path(sys.argv[1]).read_text()=='nonsecret positive control'
try:pathlib.Path(sys.argv[2]).read_text();negative=False
except PermissionError:negative=True
print(json.dumps({'positive':positive,'negative':negative}),flush=True)
sys.stdin.buffer.read(1)
"""
            child = subprocess.Popen(
                [macos_seatbelt.SANDBOX_EXEC, '-p', policy, sys.executable,
                 '-I', '-S', '-c', code, str(allowed), str(denied)],
                env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                self.assertTrue(select.select([child.stdout], [], [], 5)[0])
                self.assertEqual(json.loads(child.stdout.readline()),
                                 {'positive': True, 'negative': True})
                self.assertFalse(macos_seatbelt.sandbox_denies(child.pid, 'file-read-data', allowed))
                self.assertTrue(macos_seatbelt.sandbox_denies(child.pid, 'file-read-data', denied))
                child.stdin.write('x'); child.stdin.flush()
                self.assertEqual(child.wait(timeout=5), 0)
            finally:
                if child.poll() is None:
                    child.kill(); child.wait()
                for pipe in (child.stdin, child.stdout, child.stderr):
                    if pipe is not None:pipe.close()

    def test_process_group_denial_is_a_kernel_rule_not_a_group_leader_artifact(self):
        code = r"""import os,json
out={}
for name,fn in [('setsid',os.setsid),('setpgid',lambda:os.setpgid(0,0))]:
    read,write=os.pipe();child=os.fork()
    if child==0:
        os.close(read)
        try:fn();os.write(write,b'1')
        except PermissionError:os.write(write,b'0')
        os._exit(0)
    os.close(write);out[name]=os.read(read,1)==b'1';os.close(read);os.waitpid(child,0)
print(json.dumps(out))
"""
        policy = macos_seatbelt.profile()
        baseline = policy.replace('(deny syscall-unix (syscall-number 147))', '').replace(
            '(deny syscall-unix (syscall-number 82))', '')
        for candidate, expected in ((baseline, True), (policy, False)):
            answer = subprocess.run(
                [macos_seatbelt.SANDBOX_EXEC, '-p', candidate, sys.executable,
                 '-I', '-S', '-c', code],
                env={'PATH': '/usr/bin:/bin'}, capture_output=True, text=True,
                timeout=10, check=False,
            )
            self.assertEqual(answer.returncode, 0, answer.stderr)
            self.assertEqual(json.loads(answer.stdout), {'setsid': expected, 'setpgid': expected})

    def test_target_cannot_inspect_an_unrelated_host_process_argument(self):
        canary = "HASKAP_NON_SECRET_ARG_CANARY"
        fixture = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", "import time;time.sleep(20)", canary],
            env={"PATH": "/usr/bin:/bin"},
        )
        self.addCleanup(lambda: (fixture.terminate(), fixture.wait()))
        code = r"""import ctypes,json,sys
lib=ctypes.CDLL('/usr/lib/libSystem.B.dylib',use_errno=True)
mib=(ctypes.c_int*3)(1,49,int(sys.argv[1]))
buf=ctypes.create_string_buffer(65536);size=ctypes.c_size_t(len(buf))
result=lib.sysctl(mib,3,buf,ctypes.byref(size),None,0)
print(json.dumps({'result':result,'visible':b'HASKAP_NON_SECRET_ARG_CANARY' in buf.raw[:size.value]}))
"""
        with tempfile.TemporaryDirectory(prefix="haskap-host-process-denial-") as own:
            result = subprocess.run(
                macos_seatbelt.command(
                    [sys.executable, "-I", "-S", "-c", code, str(fixture.pid)], [own]
                ),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        observed = json.loads(result.stdout)
        self.assertFalse(
            observed["visible"], "target read an unrelated host process argument"
        )
        self.assertEqual(observed["result"], -1, "host-process sysctl must be refused")
