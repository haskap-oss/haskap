"""The native Chrome tool policy (macos_seatbelt.chrome_rules) and what it lets Chrome do.

The rule-shape tests run anywhere. The real ones need macOS with sandbox-exec and a Google
Chrome that passes the installer's Developer ID checks (toolchain_install.resolve_chrome_app);
they skip otherwise. They drive the real Chrome over the DevTools pipe (the way Puppeteer and
Playwright do) under the real policy: a local page's DOM after its script ran, a screenshot,
WebGL through SwiftShader (the CAD viewer's flags), every probe control (other processes
included) under the same policy, and that Chrome does not start without the grants.

Mermaid through harness.writing.diagrams.render runs when HASKAP_TOOLCHAINS names a scratch
toolchains folder with Node and the writing tools' Mermaid installed (HASKAP_MERMAID_TEST=1).
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from harness.runtime import confine, macos_exec, macos_seatbelt

MAC = sys.platform == "darwin" and os.path.isfile(macos_seatbelt.SANDBOX_EXEC)


def _chrome():
    if not MAC:
        return None
    from harness.runtime import toolchain_install

    exe = toolchain_install.resolve_chrome_executable()
    return exe


class RuleShape(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hkcr-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = self.tmp / "work"
        self.work.mkdir()

    def test_only_the_chrome_rules_are_added(self):
        before = macos_seatbelt.profile([self.work], defaults=[]).splitlines()
        after = macos_seatbelt.profile([self.work], defaults=[], chrome=True).splitlines()
        # The one rule taken away: setsid, for Crashpad (CHROME_SETSID); setpgid stays denied.
        setsid = "(deny syscall-unix (syscall-number 147))"
        self.assertIn(setsid, before)
        self.assertNotIn(setsid, after)
        self.assertIn("(deny syscall-unix (syscall-number 82))", after)
        before.remove(setsid)
        self.assertEqual(after[: len(before)], before)
        self.assertEqual(after[len(before):], [
            '(allow mach-lookup (global-name "com.apple.coreservices.launchservicesd"))',
            '(allow mach-register (global-name-prefix "com.google.Chrome.MachPortRendezvousServer."))',
            '(allow mach-lookup (global-name-prefix "com.google.Chrome.MachPortRendezvousServer."))',
            "(allow network-bind (local unix-socket (subpath " + json.dumps(str(self.work)) + ")))",
        ])

    def test_webgl_adds_only_iosurface(self):
        chrome = macos_seatbelt.profile([self.work], defaults=[], chrome=True).splitlines()
        webgl = macos_seatbelt.profile([self.work], defaults=[], chrome="webgl").splitlines()
        self.assertEqual(webgl, [*chrome, ('(allow iokit-open-user-client '
                                 '(iokit-user-client-class "IOSurfaceRootUserClient"))')])
        with self.assertRaises(ValueError):
            macos_seatbelt.profile([self.work], defaults=[], chrome="gpu")

    def test_process_information_rules_stay(self):
        policy = macos_seatbelt.profile([self.work], defaults=[], chrome=True)
        for rule in macos_seatbelt.PROCESS_INFO_RULES:
            self.assertIn(rule, policy)
        self.assertIn("(deny default)", policy)

    def test_nothing_broad(self):
        policy = macos_seatbelt.profile([self.work], defaults=[], chrome=True)
        for line in policy.splitlines():
            self.assertNotIn("windowserver", line)
            self.assertNotEqual(line.strip(), "(allow mach-lookup)")
            self.assertNotIn("ipc-posix-shm", line)
            self.assertNotIn("(remote ip", line)
            self.assertNotIn("process-info*)", line.replace("(deny process-info*)", ""))
        # Sockets only in the writable places, nothing outside them.
        binds = [l for l in policy.splitlines() if "network-bind" in l]
        self.assertEqual(binds, ["(allow network-bind (local unix-socket (subpath "
                                 + json.dumps(str(self.work)) + ")))"])

    def test_refused_for_an_outer_worker_and_without_a_writable_place(self):
        with self.assertRaises(ValueError):
            macos_seatbelt.profile([self.work], defaults=[], chrome=True, trusted_outer=True)
        with self.assertRaises(ValueError):
            macos_seatbelt.profile([], defaults=[], chrome=True)

    def test_command_carries_the_grant_only_when_asked(self):
        plain = macos_seatbelt.command(["/bin/true"], [self.work])
        chrome = macos_seatbelt.command(["/bin/true"], [self.work], chrome=True)
        policy = lambda argv: argv[argv.index("--") - 1]
        self.assertNotIn("launchservicesd", policy(plain))
        self.assertIn("launchservicesd", policy(chrome))

    @unittest.skipUnless(sys.platform == "darwin", "the macOS confine path")
    def test_confine_passes_chrome_to_the_seatbelt_policy(self):
        with mock.patch.object(macos_exec, "authorization", return_value=None), \
                mock.patch("harness.runtime.sandbox.secret_paths", return_value=[]):
            argv = confine.command(["/bin/true"], [self.work], chrome=True)
            plain = confine.command(["/bin/true"], [self.work])
        self.assertIn("launchservicesd", argv[argv.index("--") - 1])
        self.assertNotIn("launchservicesd", plain[plain.index("--") - 1])

    def test_executor_request_validation(self):
        private = self.tmp / "p"
        private.mkdir()
        service = macos_exec.Service(private, readable=[], writable=[self.work])
        self.addCleanup(service.close)
        body = {"argv": ["/bin/true"], "writable": [str(self.work)], "readable": [],
                "hidden": [], "protected": [], "net": "none", "cwd": str(self.work),
                "env": {}}
        argv, _env, _cwd = service.validate({**body, "chrome": True})
        self.assertIn("launchservicesd", argv[argv.index("--") - 1])
        argv, _env, _cwd = service.validate(body)
        self.assertNotIn("launchservicesd", argv[argv.index("--") - 1])
        argv, _env, _cwd = service.validate({**body, "chrome": "webgl"})
        self.assertIn("IOSurfaceRootUserClient", argv[argv.index("--") - 1])
        for bad in ("yes", 1, None):
            with self.assertRaises(ValueError):
                service.validate({**body, "chrome": bad})

    def test_worker_identity_refuses_chrome(self):
        private = self.tmp / "p"
        private.mkdir()
        service = macos_exec.Service(private, readable=[], writable=[self.work])
        self.addCleanup(service.close)
        service.worker = mock.Mock(root=str(self.tmp), tool_probe="/x")
        body = {"argv": ["/bin/true"], "writable": [str(self.work)], "readable": [],
                "hidden": [], "protected": [], "net": "none", "cwd": str(self.work),
                "env": {}, "chrome": True}
        with self.assertRaisesRegex(ValueError, "not verified under a worker identity"):
            service.validate_worker(body)


# Starts exe under policy with the DevTools pipe on fds 3 and 4 (as Puppeteer and Playwright
# do), opens url in a new target and returns (outerHTML once the page loaded, screenshot PNG,
# value of expression or None). Raises RuntimeError when Chrome ends or does not answer.
def drive(policy, exe, root, url, expression=None, args=(), timeout=40, screenshot=True):
    r_in, w_in = os.pipe()
    r_out, w_out = os.pipe()
    os.dup2(r_in, 40)
    os.dup2(w_out, 41)
    os.close(r_in)
    os.close(w_out)
    tmp = root / "tmp"
    tmp.mkdir(exist_ok=True)
    # Chrome's own words, shown when it ends before it answers.
    log = root / "chrome-stderr.log"
    err = open(log, "wb")  # noqa: SIM115 - closed with the run below
    proc = subprocess.Popen(
        ["/bin/sh", "-c", 'exec "$0" "$@" 3<&40 4>&41 40<&- 41>&-', macos_seatbelt.SANDBOX_EXEC,
         "-p", policy, str(exe), "--headless", "--no-sandbox", "--remote-debugging-pipe",
         f"--user-data-dir={root}/profile", "--no-first-run", "--use-mock-keychain",
         "--password-store=basic", *args, "about:blank"],
        env={"HOME": str(root), "TMPDIR": str(tmp), "MAC_CHROMIUM_TMPDIR": str(tmp),
             "PATH": "/usr/bin:/bin"},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
        pass_fds=(40, 41))
    os.close(40)
    os.close(41)
    buf = b""
    count = [0]
    end = time.monotonic() + timeout

    def send(method, params=None, session=None):
        count[0] += 1
        msg = {"id": count[0], "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        os.write(w_in, json.dumps(msg).encode() + b"\0")
        return count[0]

    def answer(ident):
        nonlocal buf
        while time.monotonic() < end:
            while b"\0" in buf:
                raw, buf = buf.split(b"\0", 1)
                msg = json.loads(raw)
                if msg.get("id") == ident:
                    if "error" in msg:
                        raise RuntimeError(str(msg["error"]))
                    return msg["result"]
            if not select.select([r_out], [], [], 0.5)[0]:
                continue
            chunk = os.read(r_out, 1 << 20)
            if not chunk:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=5)
                tail = log.read_bytes()[-3000:].decode(errors="replace")
                raise RuntimeError(f"Chrome ended (exit {proc.poll()}); its stderr ends:\n{tail}")
            buf += chunk
        raise RuntimeError("Chrome did not answer")

    try:
        target = answer(send("Target.createTarget", {"url": url}))["targetId"]
        session = answer(send("Target.attachToTarget", {"targetId": target, "flatten": True}))[
            "sessionId"]
        html = ""
        while not html and time.monotonic() < end:
            got = answer(send("Runtime.evaluate", {
                "expression": "location.href !== 'about:blank' && document.readyState === "
                              "'complete' ? document.documentElement.outerHTML : ''",
                "returnByValue": True}, session))
            html = got["result"].get("value") or ""
            if not html:
                time.sleep(0.1)
        shot = base64.b64decode(answer(send("Page.captureScreenshot", {"format": "png"},
                                            session))["data"]) if screenshot else b""
        value = None
        if expression:
            value = answer(send("Runtime.evaluate", {"expression": expression,
                                                     "returnByValue": True}, session))[
                "result"].get("value")
        send("Browser.close")
        return html, shot, value
    finally:
        os.close(w_in)
        os.close(r_out)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        err.close()


PAGE = ("<html><body style='font:20px Helvetica'><h1 id=x>static</h1><p>Ünïcödé 中文</p>"
        "<script>document.getElementById('x').textContent='rendered-by-script'</script>"
        "</body></html>")


@unittest.skipUnless(MAC and _chrome() is not None,
                     "needs macOS with sandbox-exec and a signature-verified Google Chrome")
class RealChrome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from harness.runtime import host_view

        cls.exe = _chrome()
        cls.app = host_view.mac_chrome()[0]

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="hkcp-", dir="/private/tmp")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "page.html").write_text(PAGE)

    def policy(self, chrome=True):
        return macos_seatbelt.profile([self.root], readable=[self.app], chrome=chrome)

    def test_a_local_page_renders_under_the_chrome_policy(self):
        html, shot, _ = drive(self.policy(), self.exe, self.root,
                              (self.root / "page.html").as_uri())
        self.assertIn('<h1 id="x">rendered-by-script</h1>', html)
        self.assertEqual(shot[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(len(shot), 2000)       # drawn text, not an empty frame

    def test_webgl_through_swiftshader_for_the_cad_viewer(self):
        from harness.specialists import cad_viewer_worker

        # Draws red with WebGL and reads the pixel back, then takes a screenshot, with the
        # viewer's own flags (Chrome's --no-sandbox is added by drive).
        draw = ("(() => { const c = document.createElement('canvas'); c.width = c.height = 4;"
                " const g = c.getContext('webgl'); if (!g) return 'no WebGL';"
                " g.clearColor(1, 0, 0, 1); g.clear(g.COLOR_BUFFER_BIT);"
                " const p = new Uint8Array(4); g.readPixels(0, 0, 1, 1, g.RGBA,"
                " g.UNSIGNED_BYTE, p); return Array.from(p).join(',') })()")
        args = [a for a in cad_viewer_worker.CHROME_ARGS if a != "--no-sandbox"]
        _html, shot, value = drive(self.policy("webgl"), self.exe, self.root,
                                   (self.root / "page.html").as_uri(), expression=draw,
                                   args=args)
        self.assertEqual(value, "255,0,0,255")
        self.assertEqual(shot[:4], b"\x89PNG")
        # The plain Chrome grants are not enough for it (IOSurface is the WebGL rule's).
        with self.assertRaises(RuntimeError):
            drive(self.policy(True), self.exe, self.root, (self.root / "page.html").as_uri(),
                  expression=draw, args=args)

    def test_chrome_does_not_start_without_the_grants(self):
        with self.assertRaises(RuntimeError):
            drive(self.policy(chrome=False), self.exe, self.root,
                  (self.root / "page.html").as_uri(), timeout=20)

    def test_every_probe_control_holds_under_the_chrome_policy(self):
        macos_seatbelt.chrome_probe.cache_clear()
        for webgl in (False, True):
            summary, problems = macos_seatbelt.chrome_probe(webgl=webgl)
            self.assertEqual(problems, [])
            self.assertIn("Chrome tool policy", summary)
            ran = macos_seatbelt._controls(chrome="webgl" if webgl else True)
            self.assertIsNotNone(ran)
            code, got, intact = ran
            self.assertEqual((code, intact), (0, True))
            self.assertEqual(got, {**macos_seatbelt.EXPECTED_CONTROLS,
                                   **macos_seatbelt.EXPECTED_CHROME_CONTROLS})
            for key in ("host_arguments", *macos_seatbelt.HOST_PROCESS_CONTROLS):
                self.assertIs(got[key], False, key)

    def test_the_chrome_controls_are_real_outcomes(self):
        # The same control code with no Chrome grants: LaunchServices and the socket refused;
        # unconfined: the WindowServer answers, so a False above is the policy's.
        run = lambda policy: json.loads(subprocess.run(
            [macos_seatbelt.SANDBOX_EXEC, "-p", policy, sys.executable, "-I", "-S", "-c",
             macos_seatbelt.CHROME_CONTROL_CODE, str(self.root), str(self.root / "page.html")],
            capture_output=True, text=True, timeout=20, check=True).stdout)
        plain = run(macos_seatbelt.profile([self.root]))
        self.assertIs(plain["mach_launchservices"], False)
        self.assertIs(plain["bind_own"], False)
        free = run("(version 1)(allow default)")
        self.assertIs(free["mach_windowserver"], True)
        self.assertIs(free["mach_cfprefsd"], True)

    def test_launchservices_cannot_open_apps(self):
        live = subprocess.Popen([macos_seatbelt.SANDBOX_EXEC, "-p", self.policy(), "/bin/sleep",
                                 "5"])
        try:
            time.sleep(0.5)
            self.assertTrue(macos_seatbelt.sandbox_denies(live.pid, "lsopen"))
            self.assertTrue(macos_seatbelt.sandbox_denies(live.pid, "process-info-pidinfo"))
        finally:
            live.kill()
            live.wait()


@unittest.skipUnless(MAC and _chrome() is not None and os.environ.get("HASKAP_MERMAID_TEST")
                     and os.environ.get("HASKAP_TOOLCHAINS"),
                     "opt-in: HASKAP_MERMAID_TEST=1 and HASKAP_TOOLCHAINS with Node and Mermaid")
class RealMermaid(unittest.TestCase):
    def test_mermaid_renders_svg_and_pdf_confined(self):
        from harness.writing import diagrams, runtime

        if runtime.tool("mmdc") is None:
            self.skipTest("Mermaid is not installed in HASKAP_TOOLCHAINS")
        work = Path(tempfile.mkdtemp(prefix="hkmm-")).resolve()
        self.addCleanup(shutil.rmtree, work, True)
        (work / "tree").mkdir()
        source = work / "tree" / "flow.mmd"
        source.write_text("flowchart LR\n  A[Start] --> B{Check}\n  B --> C[Done]\n")
        result = diagrams.render(source, out_dir=work / "out")
        self.assertIn("Start", result["svg"].read_text())
        self.assertEqual(result["pdf"].read_bytes()[:5], b"%PDF-")
        self.assertEqual(sorted(p.name for p in (work / "out").iterdir()),
                         ["flow.pdf", "flow.svg"])
        with mock.patch.object(macos_seatbelt, "chrome_rules", return_value=[]), \
                mock.patch("harness.runtime.confine_check.chrome_problems", return_value=[]), \
                self.assertRaises(diagrams.RenderError):
            diagrams.render(source, out_dir=work / "out2")


if __name__ == "__main__":
    unittest.main()
