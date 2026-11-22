# tests/native_runtime/test_process_visibility.py
# Purpose: Real-kernel checks of what a Seatbelt-confined tool can learn about other same-user
#   processes: every read path, KERN_PROCARGS2/KERN_PROCARGS argv and environment included,
#   closed by macos_seatbelt.PROCESS_INFO_RULES (with an unsandboxed control and a per-rule and
#   per-prefix matrix), model clients' tokens unreadable, readiness on this Mac without the
#   optional helper, and that ordinary tools still work under the tightened policy.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from harness.runtime import macos_sandbox, macos_seatbelt, macos_worker

MAC = sys.platform == "darwin" and os.path.isfile(macos_seatbelt.SANDBOX_EXEC)
HELPER_ABSENT = (not MAC) or macos_worker.installation_problems() == [macos_worker.REASON_NOT_INSTALLED]

# The paths PROCESS_INFO_RULES must close, and the rule(s) that close each one
# (recorded from real runs on macOS 27.0.1, Apple Silicon). task ports and the
# setuid /bin/ps are refused by Seatbelt/the kernel even without these rules.
PROCESS_INFO = "(deny process-info*)"
SYSCTL = macos_seatbelt.PROCESS_INFO_RULES[2]
TABLE_PREFIX = '(deny sysctl-read (sysctl-name-prefix "kern.proc."))'
ARGS_PREFIX = '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))'
ARGUMENTS = macos_seatbelt.ARGUMENT_CONTROLS
CLOSED_BY = {
    "host_pidinfo": {PROCESS_INFO},
    "host_pidpath": {PROCESS_INFO},
    "host_pid_list": {PROCESS_INFO},
    "host_process_table": {SYSCTL},
    # These sysctls close only when both the process-info deny and the
    # sysctl deny are present; either one alone leaves them readable.
    "host_process_entry": {PROCESS_INFO, SYSCTL},
    **{name: {PROCESS_INFO, SYSCTL} for name in ARGUMENTS},
}
CLOSED_WITHOUT_RULES = ("host_task_port", "host_ps")
HOST_CODE = "import os,sys,ctypes,json\nr={}\n" + macos_seatbelt.HOST_PROCESS_CODE + "print(json.dumps(r))"


def start_fixture(env=None):
    """A live same-user process with the fixed canaries in its argv and environment."""
    return subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", "import time;time.sleep(60)",
         macos_seatbelt.FIXTURE_ARGUMENT],
        env={"PATH": "/usr/bin:/bin", **macos_seatbelt.FIXTURE_ENVIRONMENT, **(env or {})},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait()


@unittest.skipUnless(MAC, "needs macOS with sandbox-exec")
class ProcessVisibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="haskap-visibility-", dir="/private/tmp")).resolve()
        cls.fixture = start_fixture()
        time.sleep(0.2)
        cls.base = macos_seatbelt.profile([cls.tmp])

    @classmethod
    def tearDownClass(cls):
        stop(cls.fixture)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def read(self, policy=None, pid=None):
        argv = [sys.executable, "-I", "-S", "-c", HOST_CODE, "-", "-", "-", "-",
                str(pid or self.fixture.pid)]
        if policy is not None:
            argv = [macos_seatbelt.SANDBOX_EXEC, "-p", policy, *argv]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(self.tmp),
                                   "TMPDIR": str(self.tmp)}, check=False)
        self.assertEqual(done.returncode, 0, done.stderr[-500:])
        return json.loads(done.stdout)

    def without(self, rules):
        return "\n".join(line for line in self.base.splitlines() if line not in rules)

    def test_the_unsandboxed_control_reads_every_path(self):
        got = self.read()
        for name in [*CLOSED_BY, *CLOSED_WITHOUT_RULES]:
            self.assertIs(got[name], True, name)

    def test_the_child_policy_closes_every_filterable_path(self):
        for rule in macos_seatbelt.PROCESS_INFO_RULES:
            self.assertIn(rule, self.base.splitlines())
        got = self.read(self.base)
        for name in [*CLOSED_BY, *CLOSED_WITHOUT_RULES]:
            self.assertIs(got[name], False, name)
        self.assertEqual(set(macos_seatbelt.HOST_PROCESS_CONTROLS) | {"host_arguments"},
                         set(got))

    def test_each_rule_closes_exactly_its_recorded_paths(self):
        # Without the rules every recorded path opens again: the rules, not
        # deny default, close them.
        rules = {PROCESS_INFO, SYSCTL}
        opened = self.read(self.without(rules | set(macos_seatbelt.PROCESS_INFO_RULES)))
        for name in CLOSED_BY:
            self.assertIs(opened[name], True, name)
        for name in CLOSED_WITHOUT_RULES:
            self.assertIs(opened[name], False, name)
        for dropped in rules:
            got = self.read(self.without({dropped}))
            for name, needs in CLOSED_BY.items():
                self.assertIs(got[name], dropped in needs, (dropped, name))

    def test_each_sysctl_prefix_closes_its_own_paths(self):
        # "kern.procargs" (a prefix: the kernel names the request with its
        # pid, so the exact name "kern.procargs2" never matches) closes argv
        # and environment; "kern.proc." closes the process tables.
        lines = self.base.splitlines()
        def swap(rule):
            return "\n".join(rule if line == SYSCTL else line for line in lines)
        exact = '(deny sysctl-read (sysctl-name "kern.procargs2") (sysctl-name "kern.procargs"))'
        for rule, args_closed, table_closed in ((TABLE_PREFIX, False, True),
                                                (ARGS_PREFIX, True, False),
                                                (exact, False, False)):
            got = self.read(swap(rule))
            for name in ARGUMENTS:
                self.assertIs(got[name], not args_closed, (rule, name))
            self.assertIs(got["host_process_table"], not table_closed, rule)

    def test_the_trusted_outer_policy_is_unchanged(self):
        outer = macos_seatbelt.profile([self.tmp], trusted_outer=True)
        for rule in macos_seatbelt.PROCESS_INFO_RULES:
            self.assertNotIn(rule, outer.splitlines())

    def test_the_probe_passes_every_control_as_the_kernel_answers(self):
        macos_seatbelt.probe.cache_clear()
        _summary, problems = macos_seatbelt.probe()
        self.assertEqual(problems, [])
        self.assertEqual(macos_seatbelt.LAST_CONTROLS, macos_seatbelt.EXPECTED_CONTROLS)

    def test_tightened_profile_keeps_ordinary_tools_working(self):
        work = self.tmp / "tools"
        work.mkdir(exist_ok=True)
        (work / "hello.c").write_text('#include <stdio.h>\nint main(void){puts("hello");return 0;}\n')
        policy = macos_seatbelt.profile([work])
        commands = [
            [sys.executable, "-I", "-S", "-c",
             ("import subprocess,os;print(subprocess.run(['/bin/echo','kid'],capture_output=True,"
             "text=True).stdout.strip(),os.cpu_count()>0,os.uname().sysname)")],
            ["/bin/sh", "-c", ("git init -q repo && cd repo && git -c user.email=a@b -c user.name=a "
             "commit -q --allow-empty -m x && git log --oneline | wc -l")],
            ["/bin/sh", "-c", "sleep 0.1 & wait; echo waited"],
        ]
        if shutil.which("clang", path="/usr/bin"):
            commands.append(["/bin/sh", "-c", "/usr/bin/clang -o hello hello.c && ./hello"])
        node = shutil.which("node", path="/opt/homebrew/bin:/usr/local/bin")
        if node:
            # Node's install tree and its OpenSSL configuration (Homebrew).
            grants = [str(Path(node).resolve().parents[1])]
            grants += [p for p in ("/opt/homebrew/etc",) if os.path.isdir(p)]
            policy = macos_seatbelt.profile([work], readable=grants)
            commands.append([node, "-e", ("console.log(require('child_process').execSync('echo nodekid')"
                                         ".toString().trim(), require('os').cpus().length>0)")])
        for argv in commands:
            done = subprocess.run([macos_seatbelt.SANDBOX_EXEC, "-p", policy, *argv], cwd=work,
                                  capture_output=True, text=True, timeout=120,
                                  env={"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work)}, check=False)
            self.assertEqual(done.returncode, 0, (argv, done.stderr[-400:]))
            self.assertTrue(done.stdout.strip(), argv)


class DeveloperToolsGrant(unittest.TestCase):
    """The /usr/bin xcrun shims can load the active developer directory, and nothing wider."""

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bundle = self.tmp / "Xcode_26.6.app"
        (self.bundle / "Contents" / "Developer" / "usr" / "lib").mkdir(parents=True)
        self.link = self.tmp / "xcode_select_link"
        self.home = self.tmp / "home"
        self.home.mkdir()

    def roots(self, developer_dir=None, selected=None):
        if selected is not None:
            self.link.symlink_to(selected)
        env = {k: v for k, v in os.environ.items() if k != "DEVELOPER_DIR"}
        if developer_dir is not None:
            env["DEVELOPER_DIR"] = str(developer_dir)
        with patch.object(macos_seatbelt, "XCODE_SELECT_LINK", str(self.link)), \
                patch.dict(os.environ, env, clear=True):
            return macos_seatbelt.developer_readable()

    def test_selected_xcode_grants_its_bundle_and_license_record(self):
        roots = self.roots(selected=self.bundle / "Contents" / "Developer")
        self.assertEqual(roots, [str(self.bundle), macos_seatbelt.COMMAND_LINE_TOOLS,
                                 macos_seatbelt.XCODE_LICENSE_PREFS])

    def test_developer_dir_names_the_bundle_either_way(self):
        for value in (self.bundle, self.bundle / "Contents" / "Developer"):
            self.assertEqual(self.roots(developer_dir=value)[0], str(self.bundle))

    def test_command_line_tools_only_by_default(self):
        self.assertEqual(self.roots(), [macos_seatbelt.COMMAND_LINE_TOOLS])
        self.assertEqual(self.roots(selected=macos_seatbelt.COMMAND_LINE_TOOLS),
                         [macos_seatbelt.COMMAND_LINE_TOOLS])

    def test_other_developer_dirs_are_ignored_not_widened(self):
        fake = self.tmp / "Fake.app"
        fake.mkdir()
        for value in (self.home, "/", self.tmp, fake, "relative/Xcode.app", self.bundle / "Contents"):
            self.assertEqual(self.roots(developer_dir=value), [macos_seatbelt.COMMAND_LINE_TOOLS], value)

    def test_profile_reads_the_selected_bundle_but_not_home(self):
        self.link.symlink_to(self.bundle / "Contents" / "Developer")
        with patch.object(macos_seatbelt, "XCODE_SELECT_LINK", str(self.link)):
            policy = macos_seatbelt.profile([self.tmp / "home" / "work"] if False else [self.home / "w"])
        self.assertIn(f'(allow file-read* (subpath "{self.bundle}"))', policy.splitlines())
        self.assertNotIn(f'(subpath "{self.home}")', policy)


class WorkerLauncherPolicy(unittest.TestCase):
    """The optional helper's launcher refuses a child policy without the rules."""

    def test_launcher_requires_the_process_information_rules(self):
        import importlib.util

        path = ROOT / "desktop" / "native-macos" / "worker-helper" / "launcher.py"
        spec = importlib.util.spec_from_file_location("_haskap_worker_launcher", path)
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)
        with tempfile.TemporaryDirectory(dir="/private/tmp" if MAC else None) as tmp:
            policy = macos_seatbelt.profile([tmp])
        self.assertEqual(launcher.check_policy(policy), policy)
        for rule in macos_seatbelt.PROCESS_INFO_RULES:
            weaker = "\n".join(line for line in policy.splitlines() if line != rule)
            with self.assertRaises(launcher.Refused):
                launcher.check_policy(weaker)


TOKEN_READER = (
    "import ctypes,sys\nlibc=ctypes.CDLL(None,use_errno=True)\nout=[]\n"
    "for k in (49,38):\n"
    " m=(ctypes.c_int*3)(1,k,int(sys.argv[1]));n=ctypes.c_size_t(262144)\n"
    " b=ctypes.create_string_buffer(n.value)\n"
    " rc=libc.sysctl(m,3,b,ctypes.byref(n),None,0)\n"
    " out.append('READ' if rc==0 and sys.argv[2].encode() in b.raw[:n.value] else 'NO')\n"
    "print(','.join(out))")


@unittest.skipUnless(MAC, "needs macOS with sandbox-exec")
class ModelClientTokens(unittest.TestCase):
    """Model clients' tokens are unreadable by a confined agent tool."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-token-", dir="/private/tmp")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.token = "haskap-test-token-" + os.urandom(8).hex()

    def reads(self, pid):
        """(unsandboxed, confined tool) results for KERN_PROCARGS2 and KERN_PROCARGS."""
        argv = [sys.executable, "-I", "-S", "-c", TOKEN_READER, str(pid), self.token]
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp)}
        outside = subprocess.run(argv, capture_output=True, text=True, env=env, check=False).stdout.strip()
        inside = subprocess.run([macos_seatbelt.SANDBOX_EXEC, "-p", macos_seatbelt.profile([self.tmp]),
                                 *argv], capture_output=True, text=True, env=env, check=False).stdout.strip()
        return outside, inside

    def test_a_glm_style_carried_token_is_unreadable_from_a_confined_tool(self):
        client = None
        try:
            # The confined model client: its credential granted by name only,
            # as GLM's Claude Code receives ANTHROPIC_AUTH_TOKEN. (Not a
            # platform binary such as /bin/sleep, whose arguments the kernel
            # already withholds from non-platform readers.)
            argv = macos_seatbelt.command([sys.executable, "-I", "-S", "-c",
                                           "import time;time.sleep(60)"], [self.tmp],
                                          carry=["ANTHROPIC_AUTH_TOKEN"])
            self.assertNotIn(self.token, " ".join(argv))
            client = subprocess.Popen(argv, env={"PATH": "/usr/bin:/bin",
                                                 "ANTHROPIC_AUTH_TOKEN": self.token},
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            sleeper, deadline = None, time.monotonic() + 10
            while time.monotonic() < deadline and sleeper is None:
                kids = subprocess.run(["/usr/bin/pgrep", "-P", str(client.pid)],
                                      capture_output=True, text=True, check=False).stdout.split()
                sleeper = int(kids[0]) if kids else None
                time.sleep(0.1)
            self.assertIsNotNone(sleeper)
            time.sleep(0.2)
            outside, inside = self.reads(sleeper)
        finally:
            if client is not None:
                client.terminate()
                client.wait(timeout=10)
        self.assertEqual(outside, "READ,READ")  # the unsandboxed control
        self.assertEqual(inside, "NO,NO")

    def test_an_unconfined_owner_model_client_is_unreadable_from_a_confined_tool(self):
        # Like a trusted model client in the owner UID (an app-server holding
        # its OAuth token): the token in both its argv and its environment.
        client = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", "import time;time.sleep(60)",
             "--access-token=" + self.token],
            env={"PATH": "/usr/bin:/bin", "OPENAI_API_KEY": self.token,
                 "ANTHROPIC_API_KEY": self.token},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(0.2)
            outside, inside = self.reads(client.pid)
        finally:
            stop(client)
        self.assertEqual(outside, "READ,READ")
        self.assertEqual(inside, "NO,NO")


@unittest.skipUnless(MAC and HELPER_ABSENT, "needs macOS without the optional helper")
class ThisMacWithoutTheHelper(unittest.TestCase):
    def test_this_mac_is_ready_on_the_same_user_boundary_alone(self):
        macos_seatbelt.probe.cache_clear()
        with patch.dict(os.environ, {macos_sandbox.WORKFLOWS_ENV: "1"}), \
             patch.object(macos_worker, "readiness") as worker:
            self.assertEqual(macos_sandbox.available(), (True, ""))
        worker.assert_not_called()
        self.assertFalse(macos_worker.routing_enabled())

    def test_doctor_never_asks_for_a_privileged_install(self):
        with patch.dict(os.environ, {macos_sandbox.WORKFLOWS_ENV: "1"}):
            ready, checks = macos_sandbox.doctor()
        text = json.dumps(checks)
        self.assertNotIn("sudo", text)
        self.assertNotIn("install.sh", text)
        self.assertNotIn("helper", text)
        rows = {name: status for status, name, *_ in checks}
        self.assertTrue(ready)
        self.assertEqual(rows, {"Seatbelt": "ok", "same-user controls": "ok",
                                "process arguments and environment": "ok",
                                "agent execution": "ok"})


if __name__ == "__main__":
    unittest.main()
