"""Native worker identity boundary: slots, leases, launchd rendering, installer, readiness.

Unit tests inject process tables and never signal real processes. The
end-to-end protocol test runs the real launcher code, sandbox-exec and tool
attestation as the current user over a socketpair: it checks the protocol and
per-tool policy wiring only, not the UID boundary. Tests that need the
installed helper (real worker UIDs) skip with a reason when it is absent.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

from harness.runtime import macos_exec, macos_sandbox, macos_seatbelt, macos_worker

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "desktop" / "native-macos" / "worker-helper"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


launcher = load(HELPER / "launcher.py", "worker_launcher_under_test")
installer = load(HELPER / "install.py", "worker_installer_under_test")
desktop = load(ROOT / "desktop" / "native-macos" / "runtime" / "launcher.py", "desktop_launcher_worker")

OWNER = 501
CHILD_POLICY = macos_seatbelt.profile([Path(tempfile.gettempdir()).resolve()])


class SlotAllocation(unittest.TestCase):
    def test_picks_free_ids_in_the_hidden_range(self):
        slots = macos_worker.allocate(2, used_uids=[460, 0, 501], used_gids=[461],
                                      existing_users={}, existing_groups={})
        self.assertEqual([(s.name, s.uid, s.gid) for s in slots],
                         [("_haskapw1", 462, 462), ("_haskapw2", 463, 463)])
        self.assertTrue(all(macos_worker.ID_FIRST <= s.uid <= macos_worker.ID_LAST for s in slots))

    def test_existing_unjournaled_account_is_a_collision_not_reused(self):
        with self.assertRaisesRegex(macos_worker.WorkerError, "not ours"):
            macos_worker.allocate(2, used_uids=[], used_gids=[], existing_users={"_haskapw2": 470},
                                  existing_groups={})

    def test_journaled_slots_are_reused_unchanged(self):
        previous = [macos_worker.Slot(1, 470, 470)]
        slots = macos_worker.allocate(2, used_uids=[470], used_gids=[470],
                                      existing_users={"_haskapw1": 470},
                                      existing_groups={"_haskapw1": 470}, previous=previous)
        self.assertEqual(slots[0], previous[0])
        self.assertNotIn(slots[1].uid, (470,))

    def test_exhausted_range_and_bad_counts_are_refused(self):
        used = range(macos_worker.ID_FIRST, macos_worker.ID_LAST + 1)
        with self.assertRaisesRegex(macos_worker.WorkerError, "no free"):
            macos_worker.allocate(1, used_uids=used, used_gids=[], existing_users={}, existing_groups={})
        for count in (0, macos_worker.MAX_SLOTS + 1):
            with self.assertRaises(macos_worker.WorkerError):
                macos_worker.allocate(count, used_uids=[], used_gids=[], existing_users={},
                                      existing_groups={})


class LaunchdRendering(unittest.TestCase):
    def setUp(self):
        self.layout = macos_worker.Layout()
        self.slot = macos_worker.Slot(1, 470, 470)

    def render(self):
        return plistlib.loads(macos_worker.render_plist(
            self.slot, self.layout, owner_uid=OWNER, owner_gid=20, python="/usr/bin/python3"))

    def test_on_demand_job_runs_the_fixed_launcher_as_its_slot(self):
        body = self.render()
        self.assertEqual(body["Label"], "com.haskap.worker.slot1")
        self.assertEqual(body["UserName"], "_haskapw1")
        self.assertEqual(body["GroupName"], "_haskapw1")
        self.assertIs(body["InitGroups"], False)
        self.assertEqual(body["ProgramArguments"],
                         ["/usr/bin/python3", "-I", "-S", str(self.layout.launcher), "--slot", "1"])
        for key in ("RunAtLoad", "KeepAlive", "MachServices", "LaunchEvents", "StartInterval"):
            self.assertNotIn(key, body)

    def test_socket_is_owner_only(self):
        listener = self.render()["Sockets"]["Listener"]
        self.assertEqual(listener["SockPathOwner"], OWNER)
        self.assertEqual(listener["SockPathMode"], 0o600)
        self.assertEqual(listener["SockPathName"], str(self.slot.socket(self.layout)))
        self.assertLess(len(listener["SockPathName"].encode()), 104)

    def test_root_or_owner_identity_is_refused(self):
        for slot in (macos_worker.Slot(1, 0, 470), macos_worker.Slot(1, OWNER, 470),
                     macos_worker.Slot(1, 470, 0)):
            with self.assertRaises(macos_worker.WorkerError):
                macos_worker.render_plist(slot, self.layout, owner_uid=OWNER, owner_gid=20,
                                          python="/usr/bin/python3")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("plutil"), "plutil is macOS-only")
    def test_plutil_accepts_the_rendered_job(self):
        with tempfile.NamedTemporaryFile(suffix=".plist") as out:
            out.write(macos_worker.render_plist(self.slot, self.layout, owner_uid=OWNER,
                                                owner_gid=20, python="/usr/bin/python3"))
            out.flush()
            done = subprocess.run(["plutil", "-lint", out.name], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


class FakeProc:
    _next = 40000

    def __init__(self, argv, **kwargs):
        FakeProc._next += 1
        self.pid = FakeProc._next
        self.argv, self.kwargs = argv, kwargs
        self.returncode = None
        self.done = threading.Event()

    def wait(self, timeout=None):
        self.done.wait(timeout)
        return self.returncode if self.returncode is not None else 0

    def poll(self):
        return self.returncode


class LauncherLeases(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="haskap-slot-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.config = {"protocol": 1, "owner_uid": OWNER}
        self.slot = {"index": 1, "uid": 470, "gid": 470, "root": str(self.root)}
        self.live = []
        self.kills = []

        def kill_all():
            self.kills.append(list(self.live))
            if self.on_kill:
                self.live.clear()

        self.on_kill = True
        self.spawned = []

        def spawn(argv, **kwargs):
            proc = FakeProc(argv, **kwargs)
            self.spawned.append(proc)
            return proc

        self.state = launcher.SlotState(self.config, self.slot, processes=lambda: list(self.live),
                                        kill_all=kill_all, spawn=spawn, sleep=lambda _s: None)
        self.addCleanup(self.finish)

    def finish(self):
        for proc in self.spawned:
            proc.done.set()

    def test_one_lease_per_slot_with_a_fresh_private_run_root(self):
        holder = object()
        began = self.state.begin(holder)
        run = Path(began["root"])
        self.assertEqual(run.parent, self.root)
        self.assertEqual(os.stat(run).st_mode & 0o777, 0o700)
        self.assertTrue((run / "work").is_dir() and (run / "proofs").is_dir())
        with self.assertRaisesRegex(launcher.Refused, "busy"):
            self.state.begin(object())
        self.assertEqual(self.state.end(holder), {"released": True})
        self.assertFalse(run.exists())
        second = self.state.begin(object())
        self.assertNotEqual(second["run"], began["run"])

    def test_slot_is_reused_only_after_every_process_has_ended(self):
        holder = object()
        self.state.begin(holder)
        self.live[:] = [111, 112]
        self.assertEqual(self.state.end(holder), {"released": True})
        self.assertEqual(self.kills, [[111, 112]])
        self.state.begin(object())

    def test_unkillable_processes_quarantine_the_slot(self):
        holder = object()
        self.state.begin(holder)
        self.on_kill = False
        self.live[:] = [111]
        clock = iter(range(0, 1000, 5))
        self.state.clock = lambda: next(clock)
        result = self.state.end(holder)
        self.assertFalse(result["released"])
        with self.assertRaisesRegex(launcher.Refused, "quarantined"):
            self.state.begin(object())

    def test_leftover_processes_from_a_crashed_launcher_are_revoked_before_begin(self):
        self.live[:] = [222]
        self.state.begin(object())
        self.assertEqual(self.kills, [[222]])

    def test_stale_runs_are_removed_before_a_new_lease(self):
        stale = self.root / "run-old"
        (stale / "work").mkdir(parents=True)
        (stale / "work" / "left.txt").write_text("previous run")
        self.state.begin(object())
        self.assertFalse(stale.exists())

    def test_launch_requires_the_lease_and_a_fresh_child_policy(self):
        holder = object()
        body = {"argv": ["/usr/bin/true"], "policy": CHILD_POLICY, "env": {}, "cwd": ""}
        with self.assertRaisesRegex(launcher.Refused, "no active worker lease"):
            self.state.launch(holder, body, [0, 1, 2], lambda *_: None)
        began = self.state.begin(holder)
        body["cwd"] = began["root"] + "/work"
        outer = macos_seatbelt.profile([self.root], trusted_outer=True)
        for policy in (outer, "(version 1)\n(allow default)\n", CHILD_POLICY.replace(
                "(deny syscall-unix (syscall-number 147))", "")):
            with self.assertRaisesRegex(launcher.Refused, "policy"):
                self.state.launch(holder, {**body, "policy": policy}, [0, 1, 2], lambda *_: None)
        with self.assertRaisesRegex(launcher.Refused, "outside this run"):
            self.state.launch(holder, {**body, "cwd": str(self.root.parent)}, [0, 1, 2],
                              lambda *_: None)
        with self.assertRaisesRegex(launcher.Refused, "stdin"):
            self.state.launch(holder, body, [0, 1], lambda *_: None)
        with self.assertRaisesRegex(launcher.Refused, "argument"):
            self.state.launch(holder, {**body, "argv": ["a\0b"]}, [0, 1, 2], lambda *_: None)
        with self.assertRaisesRegex(launcher.Refused, "no active"):
            self.state.launch(object(), body, [0, 1, 2], lambda *_: None)

    def test_launch_applies_the_policy_in_a_new_session_and_maps_extra_fds(self):
        holder = object()
        began = self.state.begin(holder)
        exited = []
        body = {"argv": ["/usr/bin/python3", "probe.py", launcher.FD_TOKEN.format(0), "--", "/usr/bin/true"],
                "policy": CHILD_POLICY, "env": {"PATH": "/usr/bin"}, "cwd": began["root"] + "/work"}
        result = self.state.launch(holder, body, [10, 11, 12, 13], lambda *a: exited.append(a))
        proc = self.spawned[-1]
        self.assertEqual(proc.argv[:3], [launcher.SANDBOX_EXEC, "-p", CHILD_POLICY])
        self.assertEqual(proc.argv[5], "13")
        self.assertEqual(proc.kwargs["pass_fds"], (13,))
        self.assertTrue(proc.kwargs["start_new_session"])
        self.assertEqual((proc.kwargs["stdin"], proc.kwargs["stdout"], proc.kwargs["stderr"]), (10, 11, 12))
        self.assertEqual(result["pid"], proc.pid)
        with self.assertRaisesRegex(launcher.Refused, "signal"):
            self.state.signal(holder, result["id"], "STOP")
        with patch.object(launcher.os, "killpg") as killpg:
            proc.returncode = 0
            proc.done.set()
            for _ in range(100):
                if exited:
                    break
                threading.Event().wait(0.01)
        self.assertEqual(exited, [(result["id"], 0)])
        killpg.assert_called_with(proc.pid, launcher.signal.SIGKILL)

    def test_end_revokes_before_cleanup_and_refuses_later_launches(self):
        holder = object()
        began = self.state.begin(holder)
        with patch.object(launcher.os, "killpg"):
            self.state.end(holder)
        body = {"argv": ["/usr/bin/true"], "policy": CHILD_POLICY, "env": {},
                "cwd": began["root"] + "/work"}
        with self.assertRaisesRegex(launcher.Refused, "no active"):
            self.state.launch(holder, body, [0, 1, 2], lambda *_: None)


class LauncherIdentity(unittest.TestCase):
    config: ClassVar[dict] = {"protocol": 1, "owner_uid": OWNER}
    slot: ClassVar[dict] = {"index": 1, "uid": 470, "gid": 470, "root": "/nonexistent"}

    def test_exact_slot_identity_required(self):
        ok = launcher.identity_problems(self.config, self.slot, uid=470, euid=470, gid=470, egid=470,
                                        groups=[470])
        self.assertEqual(ok, [])
        for change in ({"uid": OWNER}, {"euid": 0}, {"gid": 20}, {"groups": [470, 80]}):
            args = {"uid": 470, "euid": 470, "gid": 470, "egid": 470, "groups": [470], **change}
            self.assertTrue(launcher.identity_problems(self.config, self.slot, **args), change)
        for slot in ({**self.slot, "uid": 0}, {**self.slot, "uid": OWNER}):
            self.assertTrue(launcher.identity_problems(self.config, slot, uid=slot["uid"],
                                                       euid=slot["uid"], gid=470, egid=470, groups=[]))

    def test_uid_wide_cleanup_never_targets_root_owner_or_another_uid(self):
        me = os.getuid()
        with patch.object(launcher.os, "kill") as kill:
            for config, slot in (({"owner_uid": me}, {"uid": me}), ({"owner_uid": OWNER}, {"uid": 0}),
                                 ({"owner_uid": 1}, {"uid": me + 1})):
                with self.assertRaises(RuntimeError):
                    launcher.kill_every_slot_process(config, slot)
        kill.assert_not_called()
        with self.assertRaises(ValueError):
            launcher.SlotState({"owner_uid": me}, {"uid": me, "root": "/nonexistent"})

    def test_config_must_be_root_owned(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"protocol": 1}))
            with self.assertRaises(ValueError):
                launcher.load_config(path)
            self.assertEqual(launcher.load_config(path, check_owner=False)["protocol"], 1)


class ProtocolFraming(unittest.TestCase):
    def test_owner_frames_and_descriptors_reach_the_launcher(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        r, w = os.pipe()
        try:
            macos_worker.send_message(a, {"op": "launch", "seq": 1}, fds=[w])
            macos_worker.send_message(a, {"op": "hello", "seq": 2})
            body, fds = launcher.receive_message(b)
            self.assertEqual(body, {"op": "launch", "seq": 1})
            self.assertEqual(len(fds), 1)
            os.write(fds[0], b"x")
            os.close(fds[0])
            self.assertEqual(os.read(r, 1), b"x")
            self.assertEqual(launcher.receive_message(b), ({"op": "hello", "seq": 2}, []))
            launcher.send_message(b, {"seq": 2, "ok": True})
            self.assertEqual(macos_worker.receive_message(a), {"seq": 2, "ok": True})
        finally:
            os.close(r)
            os.close(w)

    def test_oversized_frames_are_refused(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.sendall((launcher.MAX_MESSAGE + 1).to_bytes(4, "big"))
        with self.assertRaises(ValueError):
            launcher.receive_message(b)

    @unittest.skipUnless(sys.platform == "darwin", "LOCAL_PEERCRED is Darwin's")
    def test_peer_credentials_name_the_connecting_uid(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        self.assertEqual(launcher.peer_uid(b), os.getuid())


@unittest.skipUnless(sys.platform == "darwin" and os.path.exists(launcher.SANDBOX_EXEC),
                     "needs macOS sandbox-exec")
class SameUserProtocolEndToEnd(unittest.TestCase):
    """Real launcher + Lease + Service worker mode as the current user.

    Proves the protocol, fd passing, per-tool policy and attestation wiring.
    It is NOT evidence of the UID boundary (everything here is one UID).
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-worker-e2e-", dir="/private/tmp")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.layout = macos_worker.Layout(str(self.tmp))
        self.slot = macos_worker.Slot(1, os.getuid(), os.getgid())
        self.slot.root(self.layout).mkdir(parents=True)
        self.layout.helper.mkdir(parents=True, exist_ok=True)
        shutil.copy(macos_worker.TOOL_PROBE_SOURCE, self.layout.tool_probe)
        self.config = {"protocol": 1, "owner_uid": os.getuid(), "python": sys.executable,
                       "slots": [{"index": 1, "uid": self.slot.uid, "gid": self.slot.gid,
                                  "root": str(self.slot.root(self.layout))}]}
        self.kill_all = []
        state = launcher.SlotState(self.config, self.config["slots"][0], processes=list,
                                   kill_all=lambda: self.kill_all.append(1))
        server = launcher.Server(self.config, self.config["slots"][0], state)
        server.active = 1
        owner_side, launcher_side = socket.socketpair()
        self.thread = threading.Thread(target=server.handle, args=(launcher_side,), daemon=True)
        self.thread.start()
        self.lease = macos_worker.Lease(self.slot, owner_side, self.config, self.layout).begin()
        self.addCleanup(self.lease.release)

    def test_service_runs_an_attested_tool_through_the_slot_launcher(self):
        # A place already in the run root (not the staged workspace itself).
        work = self.lease.work / "direct"
        work.mkdir()
        (work / "input.txt").write_text("staged\n")
        private = self.tmp / "owner-private"
        private.mkdir()
        service = macos_exec.Service(private, readable=[work], writable=[work], worker=self.lease)
        self.addCleanup(service.close)
        request = {"key": service.key, "action": "run",
                   "argv": ["/bin/sh", "-c", ("cat input.txt; echo written > out.txt; "
                            "cat /etc/master.passwd 2>/dev/null || echo denied")],
                   "cwd": str(work), "writable": [str(work)], "readable": [], "hidden": [],
                   "protected": [], "net": "none", "proxy": "", "indexes": [], "app": [],
                   "env": {"PATH": "/usr/bin:/bin"}}
        out, records = b"", []
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(30)
            sock.connect(str(service.path))
            with sock.makefile("rwb") as file:
                file.write(json.dumps(request).encode() + b"\n")
                file.flush()
                for line in file:
                    record = json.loads(line)
                    records.append(record)
                    out += base64.b64decode(record.get("out", ""))
                    if "exit" in record or "error" in record:
                        break
        self.assertTrue(records[0].get("ready"), records)
        self.assertEqual(records[-1].get("exit"), 0, records)
        self.assertEqual(out.decode().split(), ["staged", "denied"])
        self.assertEqual((work / "out.txt").read_text(), "written\n")

    def test_service_refuses_grants_outside_the_worker_run(self):
        service = macos_exec.Service.__new__(macos_exec.Service)
        service.worker = self.lease
        service.private = self.tmp
        service.allowed_read = [self.tmp]
        service.allowed_write = [self.tmp]
        service.hidden, service.denied = [], []
        service.auth, service.path = self.tmp / "a", self.tmp / "s"
        service.registry_proxy, service.approved_indexes, service.approved_app = "", frozenset(), frozenset()
        body = {"argv": ["/usr/bin/true"], "cwd": str(self.lease.work), "writable": [str(self.tmp)],
                "readable": [], "hidden": [], "protected": [], "net": "none", "proxy": "",
                "indexes": [], "app": [], "env": {}}
        with self.assertRaisesRegex(ValueError, "staged in the worker run"):
            service.validate_worker(body)
        policy, argv, _env, _cwd = service.validate_worker(
            {**body, "writable": [str(self.lease.work)]})
        self.assertEqual(argv, ["/usr/bin/true"])
        self.assertEqual(launcher.check_policy(policy), policy)

    def test_release_revokes_and_the_slot_can_be_leased_again(self):
        self.assertEqual(self.lease.release(), [])
        self.assertFalse(self.lease.root.exists())
        with self.assertRaises(macos_worker.WorkerError):
            self.lease.launch(["/usr/bin/true"], CHILD_POLICY, env={}, cwd=self.lease.work,
                              stdin=0, stdout=1, stderr=2)


class ReadinessLogic(unittest.TestCase):
    host = macos_seatbelt.HOST_ARGUMENTS_PROBLEM

    def available(self, seatbelt_problems, worker, *, installed=True):
        with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "1"}), \
             patch.object(macos_sandbox.sys, "platform", "darwin"), \
             patch.object(macos_seatbelt, "probe", return_value=("", seatbelt_problems)), \
             patch.object(macos_sandbox, "helper_installed", return_value=installed), \
             patch.object(macos_worker, "readiness", return_value=worker) as readiness:
            return macos_sandbox.available(), readiness

    def test_missing_optional_helper_refuses_with_a_plain_reason_and_no_install(self):
        (ready, reason), readiness = self.available([self.host], (True, ""), installed=False)
        self.assertEqual((ready, reason), (False, macos_seatbelt.SAME_USER_LEAK_REASON))
        readiness.assert_not_called()
        for word in ("sudo", "install", "helper", "administrator"):
            self.assertNotIn(word, reason)

    def test_an_installed_but_failing_helper_keeps_workflows_refused(self):
        (ready, reason), _ = self.available([self.host], (False, macos_worker.REASON_INVALID))
        self.assertFalse(ready)
        self.assertIn(macos_worker.REASON_INVALID, reason)
        self.assertIn("host process arguments", reason)

    def test_other_seatbelt_failures_refuse_even_with_a_verified_boundary(self):
        (ready, _reason), readiness = self.available(
            [self.host, "native Seatbelt confinement controls failed"], (True, ""))
        self.assertFalse(ready)
        readiness.assert_not_called()

    def test_ready_with_every_same_user_control_or_the_verified_optional_helper(self):
        self.assertEqual(self.available([self.host], (True, ""))[0], (True, ""))
        # Every same-user control passing is enough by itself: the helper is
        # never required (nor consulted), installed or not.
        for installed in (True, False):
            for worker in ((True, ""), (False, macos_worker.REASON_CONTROLS),
                           (False, macos_worker.REASON_NOT_INSTALLED)):
                (got, readiness) = self.available([], worker, installed=installed)
                self.assertEqual(got, (True, ""))
                readiness.assert_not_called()
        self.assertFalse(self.available([self.host], (False, macos_worker.REASON_CONTROLS))[0][0])

    def test_readiness_requires_install_controls_and_staging(self):
        cases = [
            (("", [macos_worker.REASON_NOT_INSTALLED]), True, False),
            (("", [macos_worker.REASON_CONTROLS + ": x"]), True, False),
            (("ok", []), False, False),
            (("ok", []), True, True),
        ]
        for probe, staged, expected in cases:
            with patch.object(macos_worker, "boundary_probe", return_value=probe), \
                 patch.object(macos_worker, "STAGED_WORKSPACES", staged), \
                 patch.object(macos_worker.sys, "platform", "darwin"):
                ready, reason = macos_worker.readiness.__wrapped__()
            self.assertIs(ready, expected, (probe, staged, reason))
            if probe[1] == [] and not staged:
                self.assertEqual(reason, macos_worker.REASON_STAGING)

    def test_absent_installation_reports_not_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            layout = macos_worker.Layout(tmp)
            self.assertEqual(macos_worker.installation_problems(layout), [macos_worker.REASON_NOT_INSTALLED])
            summary, problems = macos_worker.boundary_probe(layout)
        self.assertEqual((summary, problems), ("", [macos_worker.REASON_NOT_INSTALLED]))

    def test_owner_writable_installation_is_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            layout = macos_worker.Layout(tmp)
            layout.helper.mkdir(parents=True)
            layout.config.write_text(json.dumps({"protocol": 1, "owner_uid": os.getuid(), "slots": []}))
            problems = macos_worker.installation_problems(layout)
            self.assertTrue(problems and "root-owned" in problems[0], problems)
            _summary, found = macos_worker.boundary_probe(layout)
        self.assertEqual(found[0], macos_worker.REASON_INVALID)

    def test_controls_must_all_hold_inside_the_worker_uid(self):
        expected = {**macos_seatbelt.EXPECTED_CONTROLS, **macos_seatbelt.EXPECTED_PEER_CONTROLS, "uid": 470}
        clean = dict(expected)
        self.assertEqual(macos_worker.evaluate_controls(clean, expected, code=0, outside="outside",
                                                        fixed="fixed"), [])
        for change, words in (({"host_arguments": True}, "owner process"),
                              ({"peer_arguments": True}, "another worker"),
                              ({"uid": OWNER}, "worker UID"),
                              ({"write_outside": True}, "file, process or network"),
                              ({"network": True}, "file, process or network"),
                              ({"signal_peer": True}, "file, process or network")):
            problems = macos_worker.evaluate_controls({**clean, **change}, expected, code=0,
                                                      outside="outside", fixed="fixed")
            self.assertTrue(any(words in p for p in problems), (change, problems))
        self.assertTrue(macos_worker.evaluate_controls(clean, expected, code=0, outside="bad", fixed="fixed"))
        self.assertTrue(macos_worker.evaluate_controls({}, expected, code=0, outside="outside", fixed="fixed"))

    def test_same_user_probe_keeps_its_exact_controls(self):
        self.assertEqual(set(macos_seatbelt.EXPECTED_CONTROLS), {
            "write_own", "write_outside", "read_secret", "symlink_escape", "protected_write",
            "protected_delete", "signal_parent", "host_arguments", "setsid", "setpgid", "network",
            "host_environment", "host_procargs", "host_process_entry", "host_process_table",
            "host_pidinfo", "host_pidpath", "host_pid_list", "host_task_port", "host_ps"})
        self.assertEqual({k for k, v in macos_seatbelt.EXPECTED_CONTROLS.items() if v}, {"write_own"})
        self.assertEqual(set(macos_sandbox.SAME_USER_CONTROLS) | set(macos_seatbelt.ARGUMENT_CONTROLS),
                         set(macos_seatbelt.EXPECTED_CONTROLS))
        self.assertIn("if len(sys.argv)>6:", macos_seatbelt.CONTROL_CODE)

    def test_same_user_probe_still_judges_every_control_beside_host_arguments(self):
        observed = {**macos_seatbelt.EXPECTED_CONTROLS, "host_arguments": True, "network": True}

        class Fixture:
            pid = 12345
            def poll(self): return None
            def terminate(self): pass
            def wait(self, timeout=None): return 0

        answer = subprocess.CompletedProcess([], 0, json.dumps(observed), "")
        with patch.object(macos_seatbelt.sys, "platform", "darwin"), \
             patch.object(macos_seatbelt.os.path, "isfile", return_value=True), \
             patch.object(macos_seatbelt.subprocess, "Popen", return_value=Fixture()), \
             patch.object(macos_seatbelt.subprocess, "run", return_value=answer):
            _summary, problems = macos_seatbelt.probe.__wrapped__()
        self.assertEqual(problems, [self.host, "native Seatbelt confinement controls failed"])
        (ready, _reason), readiness = self.available(problems, (True, ""))
        self.assertFalse(ready)
        readiness.assert_not_called()

    def test_routing_needs_staged_workspaces_and_an_installed_helper(self):
        self.assertTrue(macos_worker.STAGED_WORKSPACES)
        with tempfile.TemporaryDirectory() as tmp:
            layout = macos_worker.Layout(tmp)
            self.assertFalse(macos_worker.routing_enabled(layout))
            layout.helper.mkdir(parents=True)
            layout.config.write_text("{}")
            self.assertTrue(macos_worker.routing_enabled(layout))
            with patch.object(macos_worker, "STAGED_WORKSPACES", False):
                self.assertFalse(macos_worker.routing_enabled(layout))
        if not macos_worker.Layout().config.exists():
            self.assertFalse(macos_worker.routing_enabled())

    def test_routing_refuses_a_run_when_readiness_does_not_pass(self):
        from harness.runtime import confine_check

        with tempfile.TemporaryDirectory() as tmp:
            # Resolved, as run_supervised resolves cwd: a Mac's temporary folder is under
            # /var, a link to /private/var.
            binds = SimpleNamespace(views=[], read_only=[], writable=[Path(tmp).resolve()],
                                    hidden=[], masked=[])
            # Keep the macOS-only short-path allocation inside this fixture
            # on other hosts; readiness and refusal logic remain real.
            with patch.object(macos_sandbox, "tempfile", SimpleNamespace(
                    mkdtemp=lambda **kw: tempfile.mkdtemp(prefix=kw["prefix"], dir=tmp))), \
                 patch.object(macos_worker, "routing_enabled", return_value=True), \
                 patch.object(macos_worker, "readiness",
                              return_value=(False, macos_worker.REASON_INVALID)), \
                 patch.object(macos_sandbox, "same_user_ready", return_value=False), \
                 patch.object(macos_worker, "acquire") as acquire, \
                 patch.object(macos_exec, "Service") as service, \
                 self.assertRaises(confine_check.ConfinementRefused):
                macos_sandbox.run_supervised(["/usr/bin/true"], binds, cwd=tmp)
            acquire.assert_not_called()
            service.assert_not_called()

    def test_desktop_reasons_are_fixed_path_free_texts(self):
        for reason in (macos_seatbelt.SAME_USER_LEAK_REASON, macos_worker.REASON_NOT_INSTALLED,
                       macos_worker.REASON_INVALID, macos_worker.REASON_CONTROLS,
                       macos_worker.REASON_BUSY, macos_worker.REASON_STAGING):
            text = desktop.refusal_reason(self.host + "; " + reason + ": /Users/someone/private")
            self.assertIn("blocked", text)
            self.assertNotIn("/Users/", text)
            self.assertNotEqual(text, desktop.refusal_reason("other"))
            for word in ("sudo", "install.sh", "administrator"):
                self.assertNotIn(word, text)
        with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "1"}), \
             patch.object(desktop.sys, "platform", "darwin"), \
             patch.object(macos_sandbox, "available",
                          return_value=(False, macos_seatbelt.SAME_USER_LEAK_REASON)):
            result = desktop.workflow_capabilities()
        self.assertIs(result["agent_execution"], False)
        self.assertIn("other processes' arguments and environment", result["execution_reason"])
        self.assertNotIn("helper", result["execution_reason"])

    def test_the_kernel_controls_decide_without_an_opt_in_flag_and_zero_turns_them_off(self):
        environ = {k: v for k, v in os.environ.items() if k != macos_sandbox.WORKFLOWS_ENV}
        with patch.dict(os.environ, environ, clear=True), \
             patch.object(macos_sandbox.sys, "platform", "darwin"), \
             patch.object(macos_seatbelt, "probe", return_value=("", [self.host])) as probe, \
             patch.object(macos_sandbox, "helper_installed", return_value=True), \
             patch.object(macos_worker, "readiness", return_value=(True, "")):
            self.assertEqual(macos_sandbox.available(), (True, ""))
        probe.assert_called_once()
        for value in ("0", "yes", ""):
            with patch.dict(os.environ, {macos_sandbox.WORKFLOWS_ENV: value}), \
                 patch.object(macos_seatbelt, "probe") as probe, \
                 patch.object(macos_worker, "readiness", return_value=(True, "")):
                self.assertEqual(macos_sandbox.available(), (False, macos_sandbox.DISABLED_REASON))
            probe.assert_not_called()

    def _doctor(self, seatbelt, worker, *, installed=(), staged=False, ready=None):
        same = {**macos_seatbelt.EXPECTED_CONTROLS,
                **dict.fromkeys(macos_seatbelt.ARGUMENT_CONTROLS, True)}
        observed, seatbelt_problems = seatbelt if seatbelt is not None else (same, [self.host])
        with patch.dict(os.environ, {macos_sandbox.WORKFLOWS_ENV: "1"}), \
             patch.object(macos_sandbox.sys, "platform", "darwin"), \
             patch.object(macos_sandbox.os.path, "isfile", return_value=True), \
             patch.object(macos_seatbelt, "probe", return_value=("", seatbelt_problems)), \
             patch.dict(macos_seatbelt.LAST_CONTROLS, observed, clear=True), \
             patch.dict(macos_worker.LAST_CONTROLS, worker, clear=True), \
             patch.object(macos_worker, "installation_problems", return_value=list(installed)), \
             patch.object(macos_worker, "load_config", return_value={"slots": [
                 {"index": 1, "uid": 470, "gid": 470}, {"index": 2, "uid": 471, "gid": 471}]}), \
             patch.object(macos_worker, "STAGED_WORKSPACES", staged), \
             patch.object(macos_sandbox, "available",
                          return_value=ready if ready is not None else (False, "refused")):
            got, checks = macos_sandbox.doctor()
        return got, {name: (status, detail) for status, name, detail, *_ in checks}

    def test_doctor_reports_this_hosts_state_without_the_helper(self):
        for staged in (True, False):
            ready, rows = self._doctor(None, {}, installed=[macos_worker.REASON_NOT_INSTALLED],
                                       staged=staged)
            self.assertFalse(ready)
            self.assertEqual(rows["same-user controls"][0], "ok")
            self.assertEqual(rows["process arguments and environment"][0], "missing")
            self.assertIn("KERN_PROCARGS2", rows["process arguments and environment"][1])
            # The optional helper is not mentioned at all when it is absent.
            self.assertFalse([name for name in rows if "helper" in name or "worker" in name
                              or "staging" in name], rows)
            self.assertEqual(rows["agent execution"], ("missing", "blocked"))

    def test_doctor_accepts_the_same_user_boundary_when_every_control_holds(self):
        clean = dict(macos_seatbelt.EXPECTED_CONTROLS)
        ready, rows = self._doctor((clean, []), {}, installed=[macos_worker.REASON_NOT_INSTALLED],
                                   ready=(True, ""))
        self.assertTrue(ready)
        self.assertEqual(rows["process arguments and environment"][0], "ok")
        self.assertEqual(rows["agent execution"][0], "ok")

    def test_doctor_never_counts_a_missing_or_failed_control_as_passing(self):
        partial = {k: v for k, v in macos_seatbelt.EXPECTED_CONTROLS.items() if k != "network"}
        _ready, rows = self._doctor((partial, ["native Seatbelt confinement controls failed"]), {})
        self.assertEqual(rows["same-user controls"], ("missing", "failed: network"))
        self.assertEqual(rows["worker UID controls"][0], "missing")
        worker = {**macos_seatbelt.EXPECTED_CONTROLS, **macos_seatbelt.EXPECTED_PEER_CONTROLS,
                  "uid": 470}
        for change in ({"peer_arguments": True}, {"signal_host": None}, {"uid": os.getuid()}):
            seen = {**worker, **change}
            _ready, rows = self._doctor(None, seen)
            self.assertEqual(rows["worker UID controls"][0], "missing", change)
        del worker["signal_peer"]
        _ready, rows = self._doctor(None, worker)
        self.assertEqual(rows["worker UID controls"], ("missing", "failed: signal_peer"))

    def test_doctor_verdict_is_exactly_the_readiness_decision(self):
        worker = {**macos_seatbelt.EXPECTED_CONTROLS, **macos_seatbelt.EXPECTED_PEER_CONTROLS,
                  "uid": 470}
        ready, rows = self._doctor(None, worker, staged=False)
        self.assertFalse(ready)
        self.assertEqual(rows["worker UID controls"][0], "ok")
        self.assertEqual(rows["workspace staging"][0], "missing")
        ready, rows = self._doctor(None, worker, staged=True, ready=(True, ""))
        self.assertTrue(ready)
        self.assertEqual(rows["workspace staging"][0], "ok")
        self.assertEqual(rows["agent execution"][0], "ok")

    def test_desktop_doctor_prints_the_readiness_shape(self):
        import io
        checks = [("ok", "Seatbelt", "present"), ("warn", "process arguments and environment", "x", "y"),
                  ("missing", "agent execution", "blocked", "see the items marked [--] above")]
        out = io.StringIO()
        with patch.object(macos_sandbox, "doctor", return_value=(False, checks)):
            self.assertEqual(desktop.doctor(ROOT, out), 0)
        text = out.getvalue()
        self.assertIn("READINESS\n  [ok]  Seatbelt", text)
        self.assertIn("  [!!]  process arguments and environment", text)
        self.assertIn("-> see the items marked [--] above", text)
        self.assertIn("NOT READY: 1 blocking item(s)", text)
        out = io.StringIO()
        with patch.object(macos_sandbox, "doctor", side_effect=RuntimeError("/Users/private")):
            self.assertEqual(desktop.doctor(ROOT, out), 2)
        self.assertNotIn("/Users/private", out.getvalue())
        self.assertIn("blocked", out.getvalue())

    @unittest.skipUnless(sys.platform == "darwin", "native readiness is macOS-only")
    def test_this_host_without_the_helper_follows_the_same_user_controls(self):
        if not macos_worker.Layout().config.exists():
            with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "1"}):
                macos_worker.readiness.cache_clear()
                macos_seatbelt.probe.cache_clear()
                try:
                    ready, reason = macos_sandbox.available()
                    _summary, problems = macos_seatbelt.probe()
                finally:
                    macos_worker.readiness.cache_clear()
            if problems == [self.host]:
                self.assertEqual((ready, reason), (False, macos_seatbelt.SAME_USER_LEAK_REASON))
            else:
                self.assertEqual(ready, not problems, reason)
        else:
            self.skipTest("a worker helper is installed on this host")


class InstallerPlans(unittest.TestCase):
    def setUp(self):
        self.layout = macos_worker.Layout()

    def plan(self, state=None, journal=None, **kw):
        state = state or installer.SystemState(users={"root": 0, "andrew": OWNER, "_oahd": 441},
                                               groups={"wheel": 0, "staff": 20})
        return installer.install_plan(self.layout, state, owner_name="andrew", owner_uid=OWNER,
                                      owner_gid=20, slots_count=kw.get("slots", 2),
                                      python="/usr/bin/python3", journal=journal,
                                      launcher_bytes=b"launcher", tool_probe_bytes=b"probe")

    def commands(self, steps):
        return [step.argv for step in steps if step.argv]

    def test_fresh_install_creates_non_login_accounts_files_and_on_demand_jobs(self):
        steps = self.plan()
        argv = self.commands(steps)
        self.assertIn([installer.DSCL, ".", "-create", "/Users/_haskapw1", "UserShell", "/usr/bin/false"], argv)
        self.assertIn([installer.DSCL, ".", "-create", "/Users/_haskapw2", "IsHidden", "1"], argv)
        self.assertIn([installer.LAUNCHCTL, "bootstrap", "system",
                       "/Library/LaunchDaemons/com.haskap.worker.slot2.plist"], argv)
        self.assertFalse([a for a in argv if "admin" in a or "-append" in a])
        writes = {step.write[0]: step.write for step in steps if step.write}
        self.assertTrue(all(w[2:] == (0o644, 0, 0) for w in writes.values()))
        body = plistlib.loads(writes["/Library/LaunchDaemons/com.haskap.worker.slot1.plist"][1])
        self.assertNotIn("RunAtLoad", body)
        # Helper directory (journal) exists before the first account is created.
        first_account = next(i for i, s in enumerate(steps) if s.argv and s.argv[0] == installer.DSCL)
        helper_dir = next(i for i, s in enumerate(steps) if s.mkdir and s.mkdir[0] == str(self.layout.helper))
        self.assertLess(helper_dir, first_account)
        roots = [s.mkdir for s in steps if s.mkdir and "/Workers/slot" in s.mkdir[0]]
        self.assertTrue(all(r[1] == macos_worker.SLOT_MODE and r[2] == 0 for r in roots))

    def test_rerun_with_matching_state_is_idempotent(self):
        steps = self.plan()
        journal = {}
        for step in steps:
            if step.record:
                installer._merge(journal, step.record)
        files = {step.write[0]: step.write[1] for step in steps if step.write}
        state = installer.SystemState(
            users={"andrew": OWNER, "_haskapw1": 460, "_haskapw2": 461},
            groups={"staff": 20, "_haskapw1": 460, "_haskapw2": 461},
            loaded={"com.haskap.worker.slot1", "com.haskap.worker.slot2"}, files=files,
            dirs={d: (0, 0o755) for d in journal["dirs"]})
        again = self.plan(state, journal)
        self.assertFalse([s for s in again if s.write or (s.argv and s.argv[0] in (installer.DSCL,
                                                                                    installer.LAUNCHCTL))])

    def test_foreign_objects_are_refused_not_repurposed(self):
        foreign = [
            installer.SystemState(users={"_haskapw1": 470}),
            installer.SystemState(files={"/Library/LaunchDaemons/com.haskap.worker.slot1.plist": b"x"}),
            installer.SystemState(loaded={"com.haskap.worker.slot2"}),
            installer.SystemState(dirs={str(self.layout.helper): (OWNER, 0o755)}),
            installer.SystemState(dirs={str(self.layout.base): (OWNER, 0o755)}),
        ]
        for state in foreign:
            with self.assertRaises((installer.InstallError, installer.model.WorkerError), msg=state):
                self.plan(state)
        # A pre-existing protected, root-owned shared parent is used, not taken over.
        steps = self.plan(installer.SystemState(dirs={str(self.layout.base): (0, 0o755)}))
        self.assertFalse([s for s in steps if s.mkdir and s.mkdir[0] == str(self.layout.base)])

    def test_owner_cannot_be_root_or_change_between_installs(self):
        with self.assertRaises(installer.InstallError):
            installer.install_plan(self.layout, installer.SystemState(), owner_name="root",
                                   owner_uid=0, owner_gid=0, slots_count=2, python="/usr/bin/python3",
                                   launcher_bytes=b"", tool_probe_bytes=b"")
        with self.assertRaisesRegex(installer.InstallError, "different owner"):
            self.plan(journal={"protocol": 1, "owner_uid": 502})

    def test_uninstall_reverses_only_the_journal(self):
        journal = {"protocol": 1, "owner_uid": OWNER, "labels": ["com.haskap.worker.slot1"],
                   "slots": [{"index": 1, "uid": 460, "gid": 460, "name": "_haskapw1"}],
                   "users": ["_haskapw1"], "groups": ["_haskapw1"],
                   "files": ["/Library/LaunchDaemons/com.haskap.worker.slot1.plist"],
                   "dirs": [str(self.layout.helper), str(self.layout.workers / "slot1")]}
        state = installer.SystemState(users={"_haskapw1": 460, "_haskapw2": 461},
                                      groups={"_haskapw1": 460})
        steps = installer.uninstall_plan(self.layout, state, journal)
        argv = self.commands(steps)
        self.assertEqual(argv[0], [installer.LAUNCHCTL, "bootout", "system/com.haskap.worker.slot1"])
        self.assertIn([installer.PKILL, "-KILL", "-U", "460"], argv)
        self.assertIn([installer.DSCL, ".", "-delete", "/Users/_haskapw1"], argv)
        self.assertNotIn([installer.DSCL, ".", "-delete", "/Users/_haskapw2"], argv)
        self.assertNotIn("/Users/andrew", json.dumps(argv))
        with self.assertRaisesRegex(installer.InstallError, "remove-worker-data"):
            installer.uninstall_plan(self.layout, state, journal,
                                     nonempty=[str(self.layout.workers / "slot1")])
        with_data = installer.uninstall_plan(self.layout, state, journal, remove_data=True,
                                             nonempty=[str(self.layout.workers / "slot1")])
        self.assertTrue([s for s in with_data if s.rmtree == str(self.layout.workers / "slot1")])
        with self.assertRaises(installer.InstallError):
            installer.uninstall_plan(self.layout, state, None)
        changed = installer.SystemState(users={"_haskapw1": 999}, groups={})
        with self.assertRaisesRegex(installer.InstallError, "changed outside"):
            installer.uninstall_plan(self.layout, changed, journal)

    @unittest.skipUnless(sys.platform == "darwin", "the installer targets macOS")
    def test_dry_run_command_changes_nothing(self):
        before = macos_worker.Layout().helper.exists()
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run([str(HELPER / "install.sh"), "--dry-run", "--render", tmp],
                                  capture_output=True, text=True, timeout=60, check=False)
            if before:
                self.skipTest("a helper is installed; the fresh-install dry run does not apply")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("Dry run: install plan", done.stdout)
            self.assertIn("launchctl bootstrap system", done.stdout)
            rendered = Path(tmp) / "Library/LaunchDaemons/com.haskap.worker.slot1.plist"
            self.assertEqual(plistlib.loads(rendered.read_bytes())["UserName"], "_haskapw1")
        self.assertEqual(macos_worker.Layout().helper.exists(), before)
        uninstall = subprocess.run([str(HELPER / "uninstall.sh"), "--dry-run"], capture_output=True,
                                   text=True, timeout=60, check=False)
        self.assertEqual(uninstall.returncode, 1)
        self.assertIn("nothing installed", uninstall.stderr)

    def test_real_install_refuses_without_administrator_rights(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        with patch.object(installer.sys, "platform", "darwin"), \
             patch.object(installer.sys, "stderr", new_callable=__import__("io").StringIO) as err:
            code = installer.main(["install"])
        self.assertIn("administrator rights", err.getvalue())
        self.assertEqual(code, 1)


INSTALLED = sys.platform == "darwin" and not macos_worker.installation_problems()


@unittest.skipUnless(INSTALLED, "the optional native worker identity helper is not installed on this host "
                     "(see desktop/native-macos/worker-helper/DESIGN.md)")
class InstalledBoundary(unittest.TestCase):
    """Real worker UIDs: run only after the administrator installed the helper."""

    def test_boundary_controls_pass_as_a_worker_uid(self):
        summary, problems = macos_worker.boundary_probe()
        self.assertEqual(problems, [])
        self.assertIn("worker UID", summary)

    def test_doctor_reports_the_worker_uid_controls_from_the_real_slots(self):
        macos_worker.readiness.cache_clear()
        macos_seatbelt.probe.cache_clear()
        try:
            with patch.dict(os.environ, {macos_sandbox.WORKFLOWS_ENV: "1"}):
                ready, checks = macos_sandbox.doctor()
        finally:
            macos_worker.readiness.cache_clear()
        rows = {name: status for status, name, *_ in checks}
        self.assertEqual(rows["worker identity helper (optional)"], "ok")
        self.assertEqual(rows["worker UID controls"], "ok")
        self.assertEqual(ready, macos_worker.STAGED_WORKSPACES)

    def test_slot_lease_is_exclusive_and_reusable_after_release(self):
        lease = macos_worker.acquire()
        try:
            self.assertNotEqual(lease.hello["uid"], os.getuid())
            self.assertNotEqual(lease.hello["uid"], 0)
            other = macos_worker.acquire(exclude=[]) if len(
                macos_worker.slots_from_config(macos_worker.load_config())) > 1 else None
            if other is not None:
                self.assertNotEqual(other.slot.index, lease.slot.index)
                self.assertEqual(other.release(), [])
        finally:
            self.assertEqual(lease.release(), [])
        again = macos_worker.connect(lease.slot, macos_worker.Layout(), macos_worker.load_config())
        self.assertEqual(again.release(), [])


if __name__ == "__main__":
    unittest.main()
