#!/usr/bin/env python3
# dev/tools/ui_preview.py
# Purpose: Serve or export the real frontend with fictional data and no backend execution.
# Used by: Developer previews and tests/ui_refresh.
"""Preview Haskap's real frontend with fictional, in-memory API fixtures.

This development server never imports the execution backend, calls a model,
connects an account, sends email, changes a repository, or accepts real keys.
It binds only to 127.0.0.1. Start it with Python 3.10+:

    python scripts/ui_preview.py --port 8870

Open /?preview=home (default), empty, signin, setup, error, loading, or review.
Use the real navigation for Settings, Appearance and Workflows. Setup uses the
fake fragment #setup=preview; no real enrollment occurs. Any preview form data
is discarded. This is visual/interaction QA, not a replacement for running the
application and its Linux sandbox.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import mimetypes
import re
import shutil
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "harness" / "ui"
SCENARIOS = {"home", "empty", "signin", "setup", "error", "loading", "review", "working"}
PREVIEW_NOTE = "UI preview · fictional data · no models, email or repository changes"
MAX_BODY = 64 * 1024

_review_spec = importlib.util.spec_from_file_location("haskap_ui_preview_run", Path(__file__).with_name("ui_preview_run.py"))
_review_module = importlib.util.module_from_spec(_review_spec)
assert _review_spec.loader is not None
_review_spec.loader.exec_module(_review_module)


# Injected only into preview responses/exports, before the real SETUP parser.
# Clear only our own fake grant when switching scenarios; never touch an
# application's real token or its production authentication implementation.
SETUP_PREVIEW_JS = r"""
  if (mode === 'setup') {
    if (location.hash !== '#setup=preview') history.replaceState(null, '', location.pathname + location.search + '#setup=preview');
  } else {
    try { if (sessionStorage.getItem('haskap_setup') === 'preview') sessionStorage.removeItem('haskap_setup'); } catch (_) {}
  }
  if (mode === 'review' && !location.hash) history.replaceState(null, '', location.pathname + location.search + '#run/preview/review');
  if (mode === 'working' && !location.hash) history.replaceState(null, '', location.pathname + location.search + '#run/preview/activity');
"""


def inject_before_scripts(page: bytes, script: str) -> bytes:
    at = page.find(b"<script>")
    encoded = script.encode("utf-8")
    return page[:at] + encoded + page[at:] if at >= 0 else encoded + page


def scenario_page(scenario: str) -> bytes:
    if scenario not in SCENARIOS:
        raise ValueError("Unknown preview scenario")
    bootstrap = ("<script>\n// UI PREVIEW SCENARIO ONLY. A fake setup grant, never a real account.\n"
                 "(() => { const mode = " + json.dumps(scenario) + ";\n" + SETUP_PREVIEW_JS + "})();\n</script>\n")
    return inject_before_scripts(page_bytes(), bootstrap)


def asset_files(ui: Path = UI) -> dict[str, Path]:
    allowed = {".svg", ".png", ".ico", ".woff2", ".webmanifest", ".txt"}
    assets = ui / "assets"
    return {path.relative_to(assets).as_posix(): path for path in assets.rglob("*")
            if path.is_file() and path.suffix in allowed}


def page_bytes(ui: Path = UI) -> bytes:
    """Use the production page's ordered script assembly and asset versioner."""
    page = (ui / "index.html").read_bytes()
    # Preview status stays readable without borrowing the real error banner tone.
    page = page.replace(b"</style>", b".demo-banner:not(.offline){background:var(--panel);color:var(--dim);font-size:12px;font-weight:400;line-height:1.5;padding:7px 16px;border-bottom:1px solid var(--line-soft)}\n</style>", 1)
    extra = b"".join(b"<script>\n" + b"<\\/script".join(path.read_bytes().split(b"</script"))
                     + b"\n</script>\n" for path in sorted((ui / "page").glob("*.js")))
    at = page.rfind(b"</body>")
    page = page[:at] + extra + page[at:] if at >= 0 else page + extra
    spec = importlib.util.spec_from_file_location("haskap_preview_asset_version", ui / "asset_version.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    # The logo's rasters are rendered from its SVG, versioned by its digest (harness.ui.brand).
    from harness.ui import brand

    return module.versioned(page, asset_files(ui), dict.fromkeys(brand.DERIVED, brand.digest()))


def workflows() -> list[dict]:
    rows = [
        ("implement", "Build a feature", "Turn a clear idea into a reviewed change.", "Features and everyday improvements"),
        ("diagnose-repair", "Find and fix a bug", "Investigate the cause, fix it and check the result.", "A reproducible failure"),
        ("independent-review", "Review a change", "Get another model's perspective before you approve.", "An independent second opinion"),
        ("evidence-research", "Research a question", "Explore sources and return an evidence-backed answer.", "Decisions that need research"),
        ("browser-validation", "Check an interface", "Exercise the UI and inspect the experience.", "Browser and visual acceptance"),
        ("cad-design", "Design a part", "Create a parametric model and inspect it in 3D.", "Parts and small assemblies"),
    ]
    return [{"id": key, "name": name, "summary": summary, "purpose": summary,
             "best_for": best, "useful_when": best, "outcome": "A result you can inspect before deciding what to do.",
             "available": True, "steps": [{"id": "plan", "text": "Plan the work"},
                {"id": "build", "text": "Make the change"}, {"id": "review", "text": "Review the evidence"}],
             "roles": [], "options": [], "workflow": "build"} for key, name, summary, best in rows]


def providers() -> dict:
    cards, routes = [], []
    for key, name in (("openai", "OpenAI"), ("anthropic", "Anthropic"), ("moonshot", "Moonshot")):
        route = {"id": key, "name": name, "route": "api", "label": "API", "key": True,
                 "state": "not_connected", "status": "Unavailable", "status_reason": "Not connected",
                 "connected": False, "enabled": False, "models": [], "warnings": [], "unused_keys": []}
        cards.append({"id": key, "name": name, "routes": [route]})
        routes.append(route)
    return {"cards": cards, "providers": routes, "running": {"runs": 0}}


def fixture_api(path: str, method: str = "GET", body: dict | None = None,
                scenario: str = "home", state: dict | None = None) -> tuple[int, dict]:
    """Return fictional UI records; never delegate a request to real services."""
    state = state if state is not None else {}
    parsed = urlsplit(path)
    path = parsed.path
    body = body or {}
    locked = scenario in {"signin", "setup"}
    if path == "/api/auth/status":
        return 200, {"owner": scenario != "setup", "ready": scenario != "setup", "signed_in": not locked,
                     "password": True, "preview": True}
    if path == "/api/setup/status":
        return 200, {"mode": "enroll", "draft": {}, "mail": {"ready": False, "preset": "gmail",
                     "presets": [{"id": "gmail", "name": "Gmail", "host": "smtp.gmail.com", "port": 465,
                                  "security": "tls", "username": "address", "password_label": "App password",
                                  "password_help": "Preview only. Do not enter real account credentials."}]}, "preview": True}
    if path == "/api/system/checks" and method == "GET":
        return 200, {"state": "idle", "suite_available": False, "preview": True}
    if method != "GET":
        if path in {"/api/auth/sign-in", "/api/auth/verify", "/api/setup/owner", "/api/setup/verify"}:
            return 422, {"ok": False, "error": "Preview only. No account was changed and no email was sent.", "preview": True}
        if path == "/api/conversation-settings":
            allowed = {k: v for k, v in body.items() if k in {"ask_before_delete", "auto_cleanup", "cleanup_days"}}
            state.setdefault("conversation_settings", {}).update(allowed)
            return fixture_api(path, state=state)
        if path == "/api/projects/settings":
            return 200, {"ok": True, "auto_group": bool(body.get("auto_group")), "preview": True}
        if path == "/api/session":
            return 422, {"error": "This is a UI preview. Start the full app to create a conversation.", "preview": True}
        return 403, {"ok": False, "error": "This action is disabled in the UI preview. No data was saved.", "preview": True}
    if scenario == "review":
        result = _review_module.review_fixture(path)
        if result is not None:
            return result
    if scenario == "working":
        result = _review_module.working_fixture(path)
        if result is not None:
            return result
    if scenario == "error" and path in {"/api/providers", "/api/library"}:
        return 503, {"error": "Preview: the service is temporarily unavailable. Try again.", "preview": True}
    if path == "/api/meta":
        return 200, {"version": "0.6.0-alpha.1", "demo": PREVIEW_NOTE, "repo_chosen": scenario != "empty",
                     "repo_path": "/projects/website" if scenario != "empty" else "", "repo_github": "andrew/website",
                     "repo_name": "website", "host_name": "Your computer", "modes": [], "preview": True}
    if path == "/api/github":
        return 200, {"connected": scenario != "empty", "login": "andrew", "source": "preview"}
    if path == "/api/planner":
        return 200, {"configured": True, "selected": {"name": "Haskap", "route_kind": "subscription",
                     "route_name": "your connected plan"}, "allowance_usd": 2, "chain": [], "connections": [], "status": {"available": True}}
    if path == "/api/runs":
        return 200, {"runs": []}
    if path == "/api/sessions":
        return 200, {"sessions": []}
    if path == "/api/conversations":
        return 200, {"conversations": [], "projects": [], "hidden_sessions": [], "hidden_runs": [], "settings": {"auto_group": True}}
    if path == "/api/conversation-settings":
        return 200, {"ask_before_delete": True, "auto_cleanup": False, "cleanup_days": 90,
                     "choices": [7, 30, 60, 90, 180], **state.get("conversation_settings", {})}
    if path == "/api/conversation-settings/preview":
        return 200, {"count": 0, "words": "No conversations would be moved to Trash."}
    if path == "/api/trash":
        return 200, {"conversations": [], "items": []}
    if path == "/api/providers":
        return 200, providers()
    if path == "/api/library":
        return 200, {"workflows": workflows(), "steps_workflows": [], "agents": [], "blueprints": [], "categories": []}
    if path in {"/api/custom/workflows", "/api/custom/agents"}:
        return 200, {"workflows": [], "agents": [], "items": []}
    if path == "/api/agent-profiles":
        return 200, {"profiles": [], "connections": [], "running": {"runs": 0}}
    if path == "/api/recommended-setup":
        return 200, {"available": False, "why": "Preview: connect providers in the full app."}
    if path == "/api/request-settings":
        return 200, {"settings": {"ceiling": 300}}
    if path == "/api/token-settings":
        return 200, {"settings": {}, "routes": []}
    if path == "/api/machines":
        return 200, {"machines": [], "joins": [], "needs": [], "uses": {}}
    if path == "/api/access":
        return 200, {"owner": {"email": "owner@example.com"}, "devices": [], "account": {}, "remote": {"enabled": False}}
    if path == "/api/install":
        return 200, {"components": [], "preview": True}
    if re.fullmatch(r"/api/run/[A-Za-z0-9_.-]+/live", path):
        return 200, {"error": "Preview record", "run_id": "preview", "reason": "starting", "message": "A preview run has no executing backend. Start the full app to inspect a real change."}
    return 404, {"error": "This endpoint is not included in the UI preview.", "preview": True}


def export_preview(destination: Path) -> Path:
    """Export the actual assembled UI plus fixture-only fetch and local assets.

    This mode exists for offline visual QA and the synchronized browser file
    surface. Its fake fetch is injected only into the exported copy. Neither
    production frontend files nor production authentication are modified.
    """
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    files = asset_files()
    for name, source in files.items():
        target = destination.parent / "assets" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    from harness.ui import brand

    for name in brand.DERIVED:
        (destination.parent / "assets" / name).write_bytes(brand.asset(name))
    endpoints = ["/api/auth/status", "/api/setup/status", "/api/meta", "/api/github", "/api/planner",
                 "/api/runs", "/api/sessions", "/api/conversations", "/api/conversation-settings",
                 "/api/conversation-settings/preview", "/api/trash", "/api/providers", "/api/library",
                 "/api/custom/workflows", "/api/custom/agents", "/api/agent-profiles",
                 "/api/recommended-setup", "/api/request-settings", "/api/token-settings", "/api/machines",
                 "/api/access", "/api/install", "/api/system/checks", "/api/run/preview/live", "/api/run/preview/diff", "/api/run/preview/graph"]
    fixtures = {scenario: {path: fixture_api(path, scenario=scenario) for path in endpoints}
                for scenario in sorted(SCENARIOS)}
    serialized = json.dumps(fixtures, separators=(",", ":")).replace("</", "<\\/")
    bootstrap = r"""<script>
// OFFLINE UI PREVIEW ONLY. No backend, real accounts, model calls or email.
(() => {
  // The Pearl approval preview opens light; production still follows System.
  try { if (localStorage.getItem('theme') === null) localStorage.setItem('theme', 'light'); } catch (_) {}
  const fixtures = __FIXTURES__;
  const selected = new URL(location.href).searchParams.get('preview') || 'home';
  const mode = Object.prototype.hasOwnProperty.call(fixtures, selected) ? selected : 'home';
__SETUP_PREVIEW__
  const originalFetch = window.fetch.bind(window);
  window.fetch = async (input, options = {}) => {
    const source = typeof input === 'string' ? input : input.url;
    if (!source.startsWith('/api/')) return originalFetch(input, options);
    const path = source.split('?')[0];
    const method = (options.method || 'GET').toUpperCase();
    if (mode === 'loading' && path !== '/api/auth/status') await new Promise(resolve => setTimeout(resolve, 1200));
    let [status, body] = fixtures[mode][path] || [404, {error: 'This endpoint is not included in the UI preview.', preview: true}];
    if (method !== 'GET') {
      status = 403;
      body = {ok: false, error: 'Preview only. No model was called, no email was sent and no changes were saved.', preview: true};
    }
    return new Response(JSON.stringify(body), {status, headers: {'Content-Type': 'application/json', 'X-Haskap-UI-Preview': 'fictional-data'}});
  };
})();
</script>
""".replace("__FIXTURES__", serialized).replace("__SETUP_PREVIEW__", SETUP_PREVIEW_JS)
    page = page_bytes().replace(b"/assets/", b"assets/").replace(b"/favicon.ico", b"assets/favicon.ico")
    page = inject_before_scripts(page, bootstrap)
    # Replace storage identifiers throughout the export, including aliases and
    # its initial-theme seed. The adapters are injected after replacement so
    # they alone reach the browser's real storage. Production is unchanged.
    page = re.sub(rb"\b(localStorage|sessionStorage)\b",
                  lambda match: b"__haskapPreviewLocalStorage" if match[1] == b"localStorage"
                  else b"__haskapPreviewSessionStorage", page)
    storage_adapter = b"""
const __haskapPreviewStorage = kind => ({
  getItem(key) { return window[kind].getItem('haskap-preview:pearl:' + key); },
  setItem(key, value) { return window[kind].setItem('haskap-preview:pearl:' + key, value); },
  removeItem(key) { return window[kind].removeItem('haskap-preview:pearl:' + key); }
});
const __haskapPreviewLocalStorage = __haskapPreviewStorage('localStorage');
const __haskapPreviewSessionStorage = __haskapPreviewStorage('sessionStorage');
"""
    marker = b"// OFFLINE UI PREVIEW ONLY. No backend, real accounts, model calls or email."
    page = page.replace(marker, marker + storage_adapter, 1)
    destination.write_bytes(page)
    return destination


class PreviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 8870, scenario: str = "home"):
        if scenario not in SCENARIOS:
            raise ValueError("Unknown preview scenario")
        self.scenario = scenario
        self.state: dict = {}
        super().__init__(("127.0.0.1", port), PreviewHandler)


class PreviewHandler(BaseHTTPRequestHandler):
    server_version = "Haskap-UI-Preview"

    def log_message(self, *_):
        pass

    def _scenario(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            pass
        mode = cookies.get("haskap_preview")
        return mode.value if mode and mode.value in SCENARIOS else self.server.scenario

    def _send(self, status: int, data: bytes, content_type: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Haskap-UI-Preview", "fictional-data")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in {"127.0.0.1", "localhost"}

    def do_GET(self):
        if not self._allowed():
            self._send(403, b"Local preview only", "text/plain")
            return
        parsed = urlsplit(self.path)
        if parsed.path in {"/", "/index.html"}:
            mode = parse_qs(parsed.query).get("preview", [self.server.scenario])[0]
            if mode not in SCENARIOS:
                self._send(400, b"Unknown preview scenario", "text/plain")
                return
            headers = {"Set-Cookie": f"haskap_preview={mode}; Path=/; HttpOnly; SameSite=Strict"}
            self._send(200, scenario_page(mode), "text/html; charset=utf-8", headers)
            return
        if parsed.path == "/healthz":
            self._send(200, b'{"ok":true,"preview":true}', "application/json")
            return
        if parsed.path.startswith("/api/"):
            if self._scenario() == "loading" and parsed.path not in {"/api/auth/status"}:
                time.sleep(1.5)
            status, payload = fixture_api(self.path, scenario=self._scenario(), state=self.server.state)
            self._send(status, json.dumps(payload).encode(), "application/json; charset=utf-8")
            return
        name = "favicon.ico" if parsed.path == "/favicon.ico" else parsed.path.removeprefix("/assets/")
        found = asset_files().get(name) if parsed.path.startswith("/assets/") or parsed.path == "/favicon.ico" else None
        if found:
            content_type = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
            self._send(200, found.read_bytes(), content_type)
            return
        from harness.ui import brand

        if (parsed.path.startswith("/assets/") or parsed.path == "/favicon.ico") and name in brand.DERIVED:
            self._send(200, brand.asset(name), mimetypes.guess_type(name)[0] or "image/png")
            return
        self._send(404, b"Not found", "text/plain")

    def do_POST(self):
        origin = self.headers.get("Origin")
        expected = {f"http://127.0.0.1:{self.server.server_port}", f"http://localhost:{self.server.server_port}"}
        if not self._allowed() or (origin and origin not in expected):
            self._send(403, b"Local preview only", "text/plain")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= MAX_BODY:
                raise ValueError("body too large")
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("expected object")  # noqa: TRY004 - handled with the JSON errors
        except (ValueError, json.JSONDecodeError):
            self._send(400, b'{"error":"Invalid preview request"}', "application/json")
            return
        status, payload = fixture_api(self.path, "POST", body, self._scenario(), self.server.state)
        self._send(status, json.dumps(payload).encode(), "application/json; charset=utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8870)
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="home")
    parser.add_argument("--export", type=Path, metavar="HTML", help="export an offline fixture copy plus its assets")
    args = parser.parse_args(argv)
    if args.export is not None:
        print(export_preview(args.export), flush=True)
        return 0
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    with PreviewServer(args.port, args.scenario) as server:
        print(f"Haskap UI preview: http://127.0.0.1:{server.server_port}/?preview={args.scenario}", flush=True)
        print(PREVIEW_NOTE + ". Press Ctrl+C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
