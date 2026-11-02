"""Dependency-free HTTP/export and actual frontend behavior checks.

Run: python -m unittest discover -s tests/ui_refresh -v
Node, when installed, checks the real page scripts and interaction functions.
These tests do not claim browser rendering or native-platform verification.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("haskap_ui_preview_tests", ROOT / "scripts" / "ui_preview.py")
preview = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = preview
spec.loader.exec_module(preview)


class ScriptCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.current = None
        self.ids = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if "id" in attributes:
            self.ids.append(attributes["id"])
        if tag == "script":
            self.current = []

    def handle_data(self, text):
        if self.current is not None:
            self.current.append(text)

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.scripts.append("".join(self.current))
            self.current = None


class AssemblyTests(unittest.TestCase):
    def test_real_page_and_every_ordered_page_part_are_assembled(self):
        page = preview.page_bytes()
        self.assertIn(b'id="input"', page)
        self.assertIn(b'designing ? \'Design a workflow with Designer\' : welcomeHeading()', page)
        parts = sorted((preview.UI / "page").glob("*.js"))
        positions = []
        for part in parts:
            marker = part.read_bytes().splitlines()[0]
            positions.append(page.index(marker))
        self.assertEqual(positions, sorted(positions))
        self.assertIn(b"?v=", page)
        parsed = ScriptCollector()
        parsed.feed(page.decode("utf-8"))
        self.assertEqual(len(parsed.scripts), len(parts) + 2)

    def test_persistent_shell_ids_are_unique_and_accessible(self):
        parser = ScriptCollector()
        parser.feed((preview.UI / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(len(parser.ids), len(set(parser.ids)))
        for required in ("side", "menu", "thread", "input", "send", "nav-settings", "nav-workflows", "announce"):
            self.assertIn(required, parser.ids)

    def test_offline_export_keeps_real_source_unchanged_and_uses_local_assets(self):
        before = (preview.UI / "index.html").read_bytes()
        with tempfile.TemporaryDirectory() as temporary:
            path = preview.export_preview(Path(temporary) / "Haskap-Preview.html")
            html = path.read_bytes()
            self.assertIn(b"OFFLINE UI PREVIEW ONLY", html)
            self.assertIn(b"window.fetch = async", html)
            self.assertIn(b"__haskapPreviewLocalStorage.getItem('theme')", html)
            self.assertIn(b"for (const st of [__haskapPreviewLocalStorage, __haskapPreviewSessionStorage])", html)
            self.assertIn(b"window[kind].removeItem('haskap-preview:pearl:' + key)", html)
            self.assertNotIn(b"/assets/", html)
            self.assertTrue((path.parent / "assets" / "fonts" / "Geist-Variable.woff2").is_file())
            self.assertTrue((path.parent / "assets" / "fonts" / "InstrumentSerif-Italic.woff2").is_file())
            self.assertEqual((preview.UI / "index.html").read_bytes(), before)

    @unittest.skipUnless(shutil.which("node"), "Node is needed to parse actual JavaScript")
    def test_all_actual_scripts_parse_and_frontend_behaviors_hold(self):
        result = subprocess.run([shutil.which("node"), str(ROOT / "tests" / "ui_refresh" / "check_ui.js"), str(ROOT)],
                                text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["combined_parse"])
        self.assertGreaterEqual(report["behavior_checks"], 9)
        self.assertFalse(report["browser"])

    @unittest.skipUnless(shutil.which("node"), "Node is needed to parse offline JavaScript")
    def test_exported_fixture_bootstrap_and_actual_scripts_parse_together(self):
        with tempfile.TemporaryDirectory() as temporary:
            exported = preview.export_preview(Path(temporary) / "Preview.html")
            parser = ScriptCollector()
            parser.feed(exported.read_text(encoding="utf-8"))
            result = subprocess.run([shutil.which("node"), "--check"], input="\n".join(parser.scripts),
                                    text=True, capture_output=True, timeout=30, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class SetupScenarioBootstrapTests(unittest.TestCase):
    def bootstrap(self, html):
        parser = ScriptCollector()
        parser.feed(html)
        return parser.scripts[0]

    def test_http_setup_page_primes_fake_fragment_before_real_setup_parser(self):
        html = preview.scenario_page("setup").decode("utf-8")
        self.assertLess(html.index("UI PREVIEW SCENARIO ONLY"), html.index("const SETUP ="))
        self.assertIn("#setup=preview", self.bootstrap(html))
        self.assertIn("const mode = \"setup\"", self.bootstrap(html))

    @unittest.skipUnless(shutil.which("node"), "Node is needed to exercise the real setup parser")
    def test_http_and_offline_setup_bootstraps_reach_the_actual_setup_parser(self):
        actual = (preview.UI / "index.html").read_text(encoding="utf-8")
        start = actual.index("const SETUP = (() => {")
        setup_parser = actual[start:actual.index("})();", start) + 5]
        with tempfile.TemporaryDirectory() as temporary:
            exported = preview.export_preview(Path(temporary) / "Preview.html").read_text(encoding="utf-8")
            cases = [(self.bootstrap(preview.scenario_page("setup").decode()), "setup", ""),
                     (self.bootstrap(exported), "setup", ""),
                     (self.bootstrap(preview.scenario_page("home").decode()), "home", "preview"),
                     (self.bootstrap(preview.scenario_page("home").decode()), "home", "real-existing-grant")]
            payload = json.dumps({"cases": cases, "parser": setup_parser})
            script = r"""
const vm = require('node:vm');
const payload = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const results = payload.cases.map(([bootstrap, mode, initial]) => {
  const storage = new Map(initial ? [['haskap_setup', initial]] : []);
  const location = {href: 'file:///preview/Preview.html?preview=' + mode, pathname: '/preview/Preview.html', search: '?preview=' + mode, hash: ''};
  const context = vm.createContext({URL, location, SETUP_KEY: 'haskap_setup',
    window: {fetch() {throw new Error('No actual network in setup fixture test');}},
    history: {replaceState(_state, _title, next) { const url = new URL(next, location.href); Object.assign(location, {href: url.href, pathname: url.pathname, search: url.search, hash: url.hash}); }},
    sessionStorage: {getItem: key => storage.get(key) || null, removeItem: key => storage.delete(key)},
    keepSignin: (key, value) => storage.set(key, value), keptSignin: key => storage.get(key) || '',
  });
  vm.runInContext(bootstrap, context);
  vm.runInContext(payload.parser, context);
  return vm.runInContext('SETUP', context);
});
console.log(JSON.stringify(results));
"""
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as fixture:
                fixture.write(script)
                script_path = Path(fixture.name)
            try:
                result = subprocess.run([shutil.which("node"), str(script_path)], input=payload,
                                        text=True, capture_output=True, timeout=30, check=False)
            finally:
                script_path.unlink(missing_ok=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout), ["preview", "preview", "", "real-existing-grant"])


class FixtureSafetyTests(unittest.TestCase):
    def test_home_and_locked_auth_records_are_distinct(self):
        for scenario in preview.SCENARIOS:
            status, body = preview.fixture_api("/api/auth/status", scenario=scenario)
            self.assertEqual(status, 200)
            self.assertEqual(body["signed_in"], scenario not in {"signin", "setup"})
            self.assertTrue(body["preview"])

    def test_real_credential_and_execution_actions_are_disabled_and_discarded(self):
        state = {}
        for path in ("/api/auth/sign-in", "/api/setup/owner", "/api/providers/openai/key",
                     "/api/run/preview/git/authorize", "/api/run"):
            status, body = preview.fixture_api(path, "POST", {"password": "do-not-store", "key": "do-not-store"}, state=state)
            self.assertGreaterEqual(status, 400)
            self.assertTrue(body["preview"])
        self.assertEqual(state, {})

    def test_error_scenario_exercises_service_failure(self):
        status, body = preview.fixture_api("/api/providers", scenario="error")
        self.assertEqual(status, 503)
        self.assertIn("temporarily unavailable", body["error"])

    def test_ui_preferences_only_mutate_whitelisted_in_memory_fixture_values(self):
        state = {}
        status, _ = preview.fixture_api("/api/conversation-settings", "POST",
                                      {"auto_cleanup": True, "provider_key": "do-not-store"}, state=state)
        self.assertEqual(status, 200)
        self.assertEqual(state, {"conversation_settings": {"auto_cleanup": True}})

    def test_workflow_cards_have_the_fields_real_ui_reads(self):
        _, body = preview.fixture_api("/api/library")
        self.assertGreaterEqual(len(body["workflows"]), 5)
        for row in body["workflows"]:
            self.assertTrue(row["id"] and row["name"] and row["summary"] and row["steps"])


class PreviewHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = preview.PreviewServer(0)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join(timeout=3)

    def request(self, path, method="GET", body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        payload = json.dumps(body) if body is not None else None
        connection.request(method, path, payload, headers or {})
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_server_is_only_bound_to_loopback(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_actual_page_and_font_are_served(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("fictional-data", headers["X-Haskap-UI-Preview"])
        self.assertIn(b'prompt-ideas', body)
        status, _, font = self.request("/assets/fonts/Geist-Variable.woff2")
        self.assertEqual(status, 200)
        self.assertGreater(len(font), 1000)

    def test_scenario_cookie_selects_locked_signin_without_changing_production(self):
        status, headers, _ = self.request("/?preview=signin")
        self.assertEqual(status, 200)
        self.assertIn("haskap_preview=signin", headers["Set-Cookie"])
        status, _, raw = self.request("/api/auth/status", headers={"Cookie": "haskap_preview=signin"})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw)["signed_in"])

    def test_setup_query_includes_fake_grant_bootstrap(self):
        status, headers, raw = self.request("/?preview=setup")
        self.assertEqual(status, 200)
        self.assertIn("haskap_preview=setup", headers["Set-Cookie"])
        self.assertIn(b"#setup=preview", raw)
        self.assertLess(raw.index(b"UI PREVIEW SCENARIO ONLY"), raw.index(b"const SETUP ="))

    def test_unknown_asset_and_traversal_are_not_exposed(self):
        for path in ("/assets/../../README.md", "/README.md", "/assets/private-key"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)

    def test_foreign_host_and_cross_origin_write_are_refused(self):
        self.assertEqual(self.request("/", headers={"Host": "attacker.example"})[0], 403)
        self.assertEqual(self.request("/api/session", "POST", {}, {"Origin": "https://attacker.example"})[0], 403)

    def test_unknown_scenario_is_reported(self):
        self.assertEqual(self.request("/?preview=unknown")[0], 400)


if __name__ == "__main__":
    unittest.main()
