# tests/execution/test_launch_contract.py
# Purpose: Checks the launch contract (harness.specialists.launch) by which a candidate's application
#   starts for Browser acceptance: resolution, the sandboxed start, probe and stop, its use in the
#   specialist engine (with the base revision deciding whose a failed start is) and a whole run,
#   a start command as a loop rubric names it, and the refusal of a run whose definition named
#   its application, as builds before the launch contract wrote it.
# Used by: pytest (scripts/run_tests.py collects it); tests/installation/test_node_toolchain.py
#   imports engine_check.
# Nobody is asked for a start command and no file name decides it. A new application's
# builder states the launch in its completion; an existing application's own configuration
# is read. Either is recorded with the exact candidate and the run's environment, checked,
# started and probed inside the browser sandbox on ports Haskap picks, and stopped
# completely. A launch that is missing, wrong, needs what is not installed or never becomes
# ready is the candidate's failure, told to its builder; Browser acceptance is then neither
# skipped nor passed.
#
# The sandbox tests run the real bubblewrap sandbox and Chrome; the models are scripted
# (the acceptance agent's steps go through the browser tool's own executor).

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents.schemas import BrowserAcceptanceOut, BrowserCheckOut, BuilderOut
from harness.specialists import browser, launch, runners
from harness.specialists.engine import Hooks

PY_SERVER = '''import http.server, os, sys
VALUE = os.environ.get("VALUE_FROM", "")


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/api/v":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"from-backend")
            return
        if self.path == "/health":
            self.send_response(204)
            self.end_headers()
            return
        return super().do_GET()


print("serving on", os.environ["PORT"], flush=True)
http.server.HTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
'''

# The page needs its backend: served as a file alone it never shows the value.
PAGE = ('<p id="v">loading</p><script>fetch("/api/v").then(r => r.text())'
        '.then(t => document.getElementById("v").textContent = t)</script>')


# Writes `files` (relative path to text) into a candidate tree under `tmp`.
# Returns: the tree.
def _app(tmp: Path, files: dict[str, str]) -> Path:
    tree = tmp / "candidate"
    for rel, text in files.items():
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text(text)
    return tree


# Returns: a builder-style launch with one python service `web` (server.py, ready on
# /health), with `svc` overriding fields.
def _declared(**svc) -> dict:
    return {"services": [{"name": "web", "runtime": "python", "argv": ["python", "server.py"],
                          "readiness_path": "/health", **svc}]}


# ------------------------------------------------------------------ resolution

# A builder's declared launch resolves with its source, defaults and open path, and the files
# found are kept only as hints.
def test_a_new_application_s_launch_is_the_builder_s_and_is_checked_against_the_tree(tmp_path):
    tree = _app(tmp_path, {"server.py": PY_SERVER, "index.html": PAGE})
    rec = launch.resolve(tree, BuilderOut(implemented=True, what_changed="x",
                                           launch=_declared()).launch)
    assert (rec["status"], rec["source"]) == ("resolved", "builder")
    [svc] = rec["services"]
    assert (svc["runtime"], svc["cwd"], svc["argv"], svc["ready_path"], svc["port_env"]) == (
        "python", ".", ["python", "server.py"], "/health", "PORT")
    assert rec["open"] == {"service": "web", "path": "/health"}
    # The file names are noted for words, never taken as the launch.
    assert "index.html" in rec["hints"] and "server.py (reads PORT)" in rec["hints"]


# Each unusable declaration resolves as invalid with a problem the builder can act on.
@pytest.mark.parametrize(("change", "says"), [
    ({"working_directory": "web"}, "does not exist in this candidate"),
    ({"working_directory": "../elsewhere"}, "not a path inside the repository"),
    ({"argv": ["/usr/bin/python3", "server.py"]}, "names an interpreter by its path"),
    ({"argv": []}, "no command (argv)"),
    ({"readiness_path": "health"}, "must be a path on the service"),
    ({"environment": ["STRIPE_SECRET_KEY"]}, "needs STRIPE_SECRET_KEY, which the browser sandbox"),
    ({"environment": ["TOKEN=abc"]}, "names only"),
    ({"argv": ["python", "server.py", "--api", "{url:api}"]}, "{url:api} names no service"),
    ({"runtime": "ruby"}, "is not one of python, node, static, other"),
    ({"port_env": ""}, "it is not given a port"),
])
def test_an_unusable_declaration_is_invalid_with_words_the_builder_can_act_on(tmp_path, change,
                                                                               says):
    tree = _app(tmp_path, {"server.py": PY_SERVER})
    rec = launch.resolve(tree, _declared(**change))
    assert rec["status"] == "invalid" and rec["source"] == "builder"
    assert any(says in p for p in rec["problems"]), rec["problems"]


# Environment names Haskap provides (HOST, PORT, another service's <NAME>_URL) and a `{port}`
# argument without port_env are accepted.
def test_provided_names_are_accepted_and_a_second_service_s_address_too(tmp_path):
    tree = _app(tmp_path, {"api/server.py": PY_SERVER, "web/front.py": PY_SERVER})
    rec = launch.resolve(tree, {"services": [
        {"name": "web", "runtime": "python", "working_directory": "web",
         "argv": ["python", "front.py"], "readiness_path": "/health",
         "environment": ["HOST", "PORT", "API_URL"]},
        {"name": "api", "runtime": "python", "working_directory": "api",
         "argv": ["python", "server.py", "--port", "{port}"], "port_env": "",
         "readiness_path": "/health"}]})
    assert rec["status"] == "resolved", rec["problems"]


# With no builder launch, an existing application's own declaration (Procfile, package.json,
# manage.py, docker-compose.yml, pyproject scripts) is read into argv with its evidence.
@pytest.mark.parametrize(("files", "argv", "evidence"), [
    ({"Procfile": "web: gunicorn app:app --bind 127.0.0.1:$PORT\n"},
     ["bash", "-c", "gunicorn app:app --bind 127.0.0.1:$PORT"], "Procfile web"),
    ({"package.json": json.dumps({"scripts": {"start": "node server.mjs", "build": "x"}}),
      "package-lock.json": "{}"}, ["npm", "run", "start"], "package.json scripts.start"),
    ({"manage.py": "import django\n"},
     ["python", "manage.py", "runserver", "127.0.0.1:{port}", "--noreload"], "manage.py (Django)"),
    ({"docker-compose.yml": "services:\n  web:\n    build: ./site\n    command: python -m http.server 8080\n"
                            "    ports: ['9000:8080']\n", "site/index.html": "x"},
     ["python", "-m", "http.server", "{port}"], "docker-compose.yml service web"),
    ({"pyproject.toml": '[project]\nname = "x"\ndependencies = ["flask"]\n'
                        '[project.scripts]\nserve = "x.app:main"\n'},
     ["python", "-c", "import sys; from x.app import main as _m; sys.exit(_m())"],
     "pyproject.toml [project.scripts] serve"),
])
def test_an_existing_application_s_own_declaration_is_read(tmp_path, files, argv, evidence):
    tree = _app(tmp_path, files)
    rec = launch.resolve(tree, None)
    assert (rec["status"], rec["source"]) == ("resolved", "project"), rec["problems"]
    assert rec["services"][0]["argv"] == argv
    assert any(e.startswith(evidence) for e in rec["evidence"])


# A package-lock.json makes `npm ci` the node service's preparation and scripts.build its build.
def test_the_lockfile_and_build_script_become_the_node_service_s_steps(tmp_path):
    tree = _app(tmp_path, {"package.json": json.dumps({"scripts": {"dev": "vite", "build": "vite build"}}),
                           "package-lock.json": "{}"})
    [svc] = launch.resolve(tree, None)["services"]
    assert (svc["runtime"], svc["prepare"], svc["build"]) == ("node", ["npm", "ci"],
                                                              ["npm", "run", "build"])


# An index.html beside a server is not a launch: with nothing stated, the launch is missing
# and names what was found, for a candidate and for a base revision alike.
def test_an_index_html_beside_a_server_is_not_a_launch(tmp_path):
    tree = _app(tmp_path, {"index.html": PAGE, "server.py": PY_SERVER})
    for base in (False, True):
        rec = launch.resolve(tree, None, base=base)
        assert rec["status"] == "missing" and not rec["services"]
        assert "Found index.html, server.py (reads PORT)" in rec["problems"][0]


# A plain static site is inferred as a launch only for a base revision; a candidate's builder
# must state it.
def test_a_plain_static_site_is_served_as_found_only_for_a_base_revision(tmp_path):
    tree = _app(tmp_path, {"site/index.html": "<h1>hi</h1>", "lib/paginate.py": "x = 1\n"})
    assert launch.resolve(tree, None)["status"] == "missing", "a candidate's builder states it"
    rec = launch.resolve(tree, None, base=True)
    assert (rec["status"], rec["source"]) == ("resolved", "inferred")
    assert rec["services"][0]["runtime"] == "static" and rec["services"][0]["cwd"] == "site"


# A start command as a loop rubric names it (command, port, path, prepare, build) becomes a
# `command` launch of one service on that port, which validates like any other launch; no
# command names nothing, and a port that is not one from 1024 to 65535 is not used.
def test_a_start_command_becomes_a_launch_checked_like_any_other(tmp_path):
    tree = _app(tmp_path, {"serve.py": PY_SERVER})
    given = {"command": "python3 serve.py", "port": 8000, "path": "/x", "prepare": "",
             "build": "python3 build.py"}
    rec = launch.from_command(given)
    assert (rec["status"], rec["source"]) == ("resolved", "command")
    assert rec["open"] == {"service": "app", "path": "/x"}
    [svc] = rec["services"]
    assert svc["argv"] == ["bash", "-c", "python3 serve.py"] and svc["fixed_port"] == 8000
    assert svc["build"] == ["bash", "-c", "python3 build.py"] and svc["prepare"] == []
    assert (svc["port_env"], svc["ready_path"]) == ("PORT", "")
    assert launch.validate(rec, tree, require_ready=False) == []
    for nothing in (None, "python3 serve.py", {"port": 8000}, {**given, "command": " "}):
        assert launch.from_command(nothing) is None
    for port in ("8000", 80, 70000, True, None):
        [svc] = launch.from_command({**given, "port": port})["services"]
        assert "fixed_port" not in svc, port


# A run whose saved definition names its application (parameters.app) is unsupported: refused
# at resume with words that say so, not shown, and a definition naming one does not validate.
@pytest.mark.parametrize("features", [None, "now"])
def test_a_run_whose_definition_names_its_application_is_refused_and_not_shown(
        tmp_path, features):
    from harness.config import load_config
    from harness.record import resume_preview, run_build
    from harness.ui import reader
    from harness.workflow import definition as wf
    from tests.execution.test_earlier_build_refusal import _run
    from tests.planning.test_workflow_definition import CONFIG

    trial = load_config(CONFIG, mode="trial")
    doc = wf.default_definition(trial, CONFIG, ["prepare", "implement", "browser-validation",
                                                "independent-review"])
    doc["parameters"]["app"] = {"command": "python3 serve.py", "port": 8000, "path": "/",
                                "prepare": "", "build": "", "network": "none"}
    run = _run(tmp_path / "runs", "run-oldapp", definition=doc,
               features=list(run_build.FEATURES) if features else None)
    why = run_build.refusal_of(run)
    assert run_build.WORDS in why, why
    if features:
        assert "an application start command in its settings" in why, why
    report = resume_preview.preview(run, config_path=CONFIG, check_ticket=False)
    assert report["starts"] is False and any(run_build.WORDS in r for r in report["refusals"])
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(doc, trial, CONFIG)
    assert "an application start command in its settings" in str(err.value)
    # Not shown: the run page says the unsupported sentence only.
    with pytest.raises(reader.UnreadableRun, match="unsupported development version"):
        reader.build_view(run)


# ------------------------------------------------------------------ setup asks nothing

# Builds a specialist engine Hooks without its constructor, with stand-in team, audit (a list
# of events), paths and config. Inputs: the specialists' `roles` and `authority`, `origin` run
# folder for resumes, `traced` stand-in for the role call.
# Returns: the Hooks.
def _hooks(*, roles=("browser_acceptance",), authority="blocking", tmp=None, origin=None,
           traced=None):
    h = Hooks.__new__(Hooks)
    specs = [SimpleNamespace(role=r, stage="acceptance", model=None, timeout_seconds=300,
                             profile=SimpleNamespace(ref=f"{r}@1", id=r,
                                                     authority=SimpleNamespace(kind=authority)))
             for r in roles]
    h.team = SimpleNamespace(specialists=specs, viewports=None, sharing=(),
                             get=lambda r: next((s for s in specs if s.role == r), None),
                             shares=lambda a, b: False)
    h.tests, h.results, h.by_diff, h.test_runs = None, {}, {}, {}
    h.audit = SimpleNamespace(events=[])
    h.audit.record = h.audit.events.append
    h.run_dir = (tmp or Path("/nonexistent")) / "run"
    h.repo = (tmp or Path("/nonexistent")) / "no-repo"
    h.worktree_root = (tmp or Path("/nonexistent")) / "wt"
    h.run_id, h.origin_dir, h.traced = "run-launchtest", origin, traced
    h.config = SimpleNamespace(gate=SimpleNamespace(denylist_paths=()))
    h.config_path = None
    return h


# The builder's brief asks for a `launch` with a readiness route and <NAME>_URL and lists no
# file-name conventions.
def test_the_builder_is_told_to_state_the_launch_and_given_no_file_name_conventions():
    brief = _hooks().builder_brief()
    assert "`launch`" in brief and "readiness route" in brief and "<NAME>_URL" in brief
    # No file-name convention list: no file name decides the launch.
    assert "serve.py" not in brief and "public/, static/" not in brief


# The builder's brief is empty when no browser role opens the application.
@pytest.mark.parametrize("roles", [("test_engineer",), ()])
def test_nothing_is_said_when_nothing_opens_the_application(roles):
    assert _hooks(roles=roles).builder_brief() == ""


# A new run's default definition, and the setup page's specialist settings, carry no `app`
# (no start command, port or page as if known) and still validate.
@pytest.mark.parametrize("stack", [["prepare", "implement", "browser-validation", "independent-review"],
                                   ["browser-validation", "browser-screenshots"]])
def test_a_new_setup_names_no_application_and_still_validates(stack):
    from harness.config import load_config
    from harness.workflow import definition as wf
    from tests.planning.test_workflow_definition import CONFIG

    trial = load_config(CONFIG, mode="trial")
    doc = wf.default_definition(trial, CONFIG, stack)
    assert "app" not in doc["parameters"]
    assert wf.validate(doc, trial, CONFIG) == json.loads(json.dumps(doc))
    # The setup page's parameters (a version 3 team) are made without one too.
    from harness.workflow import v4

    settings = v4.specialist_settings(trial, ["browser-acceptance", "visual-inspector"])
    assert "app" not in settings and settings["viewports"]


# ------------------------------------------------------------------ the sandbox

# Skips the test (fails it under HASKAP_BROWSER_TESTS=required) when bubblewrap, Chrome or
# Playwright is missing; tests/planning/test_specialists.py's check.
def _need_browser():
    from tests.planning.test_specialists import _need_browser as need

    need()


# Provides a short temporary directory set as TMPDIR for this test's sessions and processes,
# removed afterwards (tests/execution/test_webapp_build.py's _own_tmp).
@pytest.fixture
def own_tmp(monkeypatch):
    from tests.execution.test_webapp_build import _own_tmp

    yield from _own_tmp(monkeypatch)


# Returns: the command lines (first 120 characters) of running processes that carry `marker`,
# or its -child or -daemon form, as an argument of their own.
def _marker_procs(marker: str) -> list[str]:
    from tests.support import procs

    # The service, its child and its daemon carry the marker as an argument
    # of their own (the sandbox's and the worker's arguments only mention it).
    own = {marker, marker + "-child", marker + "-daemon"}
    return [" ".join(a)[:120] for a in procs.commands().values() if own & set(a)]


# A builder's launch starts on a port Haskap picks, is probed on its readiness route, is stopped,
# and its page gets its data from the backend in a session whose copy is then removed.
@pytest.mark.browser
def test_a_declared_backend_is_started_probed_and_its_page_works(tmp_path, own_tmp):
    _need_browser()
    tree = _app(tmp_path, {"server.py": PY_SERVER, "index.html": PAGE})
    rec = launch.resolve(tree, {**_declared(), "open_path": "/"})
    got = browser.check_launch(tree, tmp_path / "check", rec)
    assert got["ready"], got
    [svc] = got["services"]
    assert svc["port"] != 8000 and svc["ready"]["status"] == 204
    assert svc["ready"]["url"] == f"http://127.0.0.1:{svc['port']}/health"
    assert "serving on" in (tmp_path / "check" / "app-web.log").read_text()
    assert got["stopped"]["services"] == ["web"]
    s = browser.open_session(tree, tmp_path / "art", rec)
    try:
        s.request({"op": "goto", "path": "/"})
        s.request({"op": "wait_for", "selector": "#v:has-text('from-backend')"})
        assert s.request({"op": "read", "selector": "#v"})["result"] == "from-backend"
    finally:
        s.close()
    assert not list(own_tmp.glob("haskap-app-*")), "the session's copy is gone"


# Served as static files, the same candidate's page never shows its backend's data; with nothing
# stated, opening a session fails in the launch phase.
@pytest.mark.browser
def test_serving_the_index_html_alone_would_not_start_what_the_page_needs(tmp_path, own_tmp):
    _need_browser()
    tree = _app(tmp_path, {"server.py": PY_SERVER, "index.html": PAGE})
    files = {"services": [{"name": "site", "runtime": "static", "readiness_path": "/index.html"}],
             "open_path": "/"}
    s = browser.open_session(tree, tmp_path / "art", launch.resolve(tree, files))
    try:
        s.request({"op": "goto", "path": "/"})
        time.sleep(1)
        shown = s.request({"op": "read", "selector": "#v"})["result"]
    finally:
        s.close()
    assert "from-backend" not in shown and "404" in shown, "its data never arrives"
    # And with nothing stated, nothing is started at all.
    with pytest.raises(browser.BrowserError) as err:
        browser.open_session(tree, tmp_path / "none", launch.resolve(tree, None))
    assert err.value.failure["phase"] == "launch"


FRONT = '''import http.server, os, urllib.request


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/ready":
            self.send_response(200)
            self.end_headers()
            return
        if self.path == "/api/v":
            body = urllib.request.urlopen(os.environ["API_URL"] + "/api/v").read()
        else:
            body = PAGE.encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)


PAGE = PAGE_TEXT
http.server.HTTPServer((os.environ["HOST"], int(os.environ["PORT"])), H).serve_forever()
'''.replace("PAGE_TEXT", repr(PAGE))


# A frontend and a backend start together on two picked ports, the frontend reaches the backend
# through API_URL, and both are stopped.
@pytest.mark.browser
def test_a_frontend_and_a_backend_start_together_and_reach_each_other(tmp_path, own_tmp):
    _need_browser()
    tree = _app(tmp_path, {"api/server.py": PY_SERVER, "web/front.py": FRONT})
    rec = launch.resolve(tree, {"services": [
        {"name": "web", "runtime": "python", "working_directory": "web",
         "argv": ["python", "front.py"], "readiness_path": "/ready",
         "environment": ["API_URL", "HOST"]},
        {"name": "api", "runtime": "python", "working_directory": "api",
         "argv": ["python", "server.py"], "readiness_path": "/health"}], "open_path": "/"})
    assert rec["status"] == "resolved", rec["problems"]
    s = browser.open_session(tree, tmp_path / "art", rec)
    try:
        ports = {x["name"]: x["port"] for x in s.services}
        assert len(set(ports.values())) == 2 and 8000 not in ports.values()
        s.request({"op": "goto", "path": "/"})
        s.request({"op": "wait_for", "selector": "#v:has-text('from-backend')"})
        assert s.request({"op": "read", "selector": "#v"})["result"] == "from-backend"
    finally:
        closed = s.close()
    assert sorted(closed["stopped"]["services"]) == ["api", "web"]
    launched = json.loads((tmp_path / "art" / "launch.json").read_text())
    assert [x["name"] for x in launched["services"]] == ["web", "api"]


# A static service is served by Haskap from its working directory.
@pytest.mark.browser
def test_a_static_site_is_served_by_haskap_from_its_folder(tmp_path, own_tmp):
    _need_browser()
    tree = _app(tmp_path, {"site/index.html": '<h1 id="t">Static</h1>'})
    rec = launch.resolve(tree, {"services": [{"name": "site", "runtime": "static",
                                              "working_directory": "site",
                                              "readiness_path": "/index.html"}],
                                "open_path": "/"})
    s = browser.open_session(tree, tmp_path / "art", rec)
    try:
        s.request({"op": "goto", "path": "/"})
        assert s.request({"op": "read", "selector": "#t"})["result"] == "Static"
    finally:
        s.close()


# A service that exits on a missing import fails in start, and the words name the import and
# requirements.txt.
@pytest.mark.browser
def test_a_missing_dependency_is_said_with_what_to_declare(tmp_path, own_tmp):
    _need_browser()
    tree = _app(tmp_path, {"server.py": "import flask_not_installed_here\n" + PY_SERVER})
    got = browser.check_launch(tree, tmp_path / "check", launch.resolve(tree, _declared()),
                               start_seconds=20)
    assert not got["ready"]
    f = got["failure"]
    assert (f["phase"], f["service"], f["exit_code"]) == ("start", "web", 1)
    assert "No module named 'flask_not_installed_here'" in f["log"]
    words = runners.launch_words(f)
    assert "exited with code 1 before it was ready" in words
    assert "imports flask_not_installed_here" in words and "requirements.txt" in words


# A service that never answers its readiness route fails in the ready phase within the bound,
# with the probe's last answer in the reason and its output kept.
@pytest.mark.browser
def test_a_service_that_never_becomes_ready_is_stopped_within_the_bound(tmp_path, own_tmp):
    _need_browser()
    never = PY_SERVER.replace('if self.path == "/health":', 'if self.path == "/never":')
    tree = _app(tmp_path, {"server.py": never})
    t0 = time.time()
    got = browser.check_launch(tree, tmp_path / "check", launch.resolve(tree, _declared()),
                               start_seconds=6)
    assert time.time() - t0 < 30, "startup is bounded"
    f = got["failure"]
    assert not got["ready"] and f["phase"] == "ready" and f["probe"]["last"] == "HTTP 404"
    assert "answered /health with HTTP 404 instead of a 2xx or 3xx within 6s" in f["reason"]
    assert "serving on" in f["log"], "its output is kept"


STUBBORN = '''import os, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
# One child in its process group, one that leaves it (a daemon).
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", sys.argv[1] + "-child"])
subprocess.Popen([sys.executable, "-c", "import os, time; os.setsid(); time.sleep(600)",
                  sys.argv[1] + "-daemon"])
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers()
http.server.HTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
'''


# Closing a session kills a service that ignores SIGTERM and finds a daemon that left its process
# group, so nothing it started keeps running.
@pytest.mark.browser
def test_every_service_ends_even_one_ignoring_sigterm_or_leaving_its_group(tmp_path, own_tmp):
    _need_browser()
    marker = f"haskap-launch-{uuid.uuid4().hex[:10]}"
    tree = _app(tmp_path, {"server.py": STUBBORN})
    rec = launch.resolve(tree, _declared(argv=["python", "server.py", marker],
                                         readiness_path="/"))
    s = browser.open_session(tree, tmp_path / "art", rec, browser=False)
    deadline = time.time() + 10
    while len(_marker_procs(marker)) < 3 and time.time() < deadline:
        time.sleep(0.2)
    time.sleep(0.5)
    assert len(_marker_procs(marker)) == 3, "the service, its child and its daemon run"
    closed = s.close()
    stopped = closed["stopped"]
    assert stopped["killed_after_grace"] == ["web"], "SIGTERM was ignored, so it was killed"
    # Only the daemon was left once the service's group was killed.
    assert stopped["left_their_group"] == 1, "the daemon outside its group was found too"
    time.sleep(0.5)
    assert _marker_procs(marker) == [], "nothing the session started is still running"


# A worker killed outright (a cancelled run) takes every service with it: they run in its
# sandbox's PID namespace.
@pytest.mark.browser
def test_a_cancelled_session_leaves_nothing_running(tmp_path, own_tmp):
    _need_browser()
    marker = f"haskap-launch-{uuid.uuid4().hex[:10]}"
    tree = _app(tmp_path, {"server.py": STUBBORN})
    rec = launch.resolve(tree, _declared(argv=["python", "server.py", marker],
                                         readiness_path="/"))
    s = browser.open_session(tree, tmp_path / "art", rec, browser=False)
    assert _marker_procs(marker)
    browser._end(s.proc)                         # no close: killed
    s._cleanup()
    deadline = time.time() + 5
    while _marker_procs(marker) and time.time() < deadline:
        time.sleep(0.2)
    assert _marker_procs(marker) == []


# `python` in a launch is the run's own environment (harness.runtime.run_python): a package
# installed only there is importable, and the launch record is bound to that environment.
@pytest.mark.browser
def test_the_application_runs_on_the_run_s_environment_with_what_it_installed(tmp_path,
                                                                             own_tmp):
    import subprocess
    import sys

    from harness.runtime import run_python

    _need_browser()
    place = run_python.make_place("run-launchenv01")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(place / "venv")], check=True)
    rp = run_python.RunPython(place)
    (rp.site_packages() / "runonly_marker.py").write_text("VALUE = 'from-the-run-env'\n")
    server = PY_SERVER.replace('b"from-backend"', '(runonly_marker.VALUE + "|" + sys.prefix).encode()')
    tree = _app(tmp_path, {"server.py": "import runonly_marker\n" + server})
    rec = launch.resolve(tree, _declared())
    s = browser.open_session(tree, tmp_path / "art", rec, python=place)
    try:
        s.request({"op": "goto", "path": "/api/v"})
        value, prefix = s.request({"op": "read", "selector": "body"})["result"].split("|")
    finally:
        s.close()
    assert (value, prefix) == ("from-the-run-env", str(rp.venv))
    os.environ[run_python.ENV] = str(place)
    try:
        env = launch.environment(rec["services"])
    finally:
        del os.environ[run_python.ENV]
    assert env["python"] == {"env": "run-launchenv01", "interpreter": str(rp.python),
                             "version": run_python._version(rp),
                             "packages": run_python.identity(rp)["packages"]}


# ------------------------------------------------------------------ in the engine

# Returns: a stand-in build of `tree` for the engine, with the candidate, commit and launch given.
def _build(tree: Path, *, launch_=None, commit="c" * 40, cid="candidate-a"):
    from harness.models import Diff

    return SimpleNamespace(candidate_id=cid, builder_id="builder-a", commit_sha=commit,
                           worktree_path=str(tree), diff=Diff(patch="", files=(), lines_changed=0),
                           launch=launch_)


# Returns: a stand-in ticket with one criterion about the backend's value.
def _ticket():
    return SimpleNamespace(id="T-1", problem="Show the value.",
                           definition_of_done="1. The page shows the value from the backend.")


# Returns: the EVENT names of the records the stand-in audit received, in order.
def _names(h):
    return [e.EVENT for e in h.audit.events]


# A missing launch fails the candidate as a blocking launch failure, recorded, without a browser
# agent call, and blocks approval as a failure rather than an incomplete check.
def test_a_missing_launch_fails_the_candidate_without_asking_the_browser_agent(tmp_path):
    asked = []

    # Stand-in role call: records that it was asked.
    async def traced(**kw):
        asked.append(kw)
        return None, None
    tree = _app(tmp_path, {"index.html": PAGE, "server.py": PY_SERVER})
    h = _hooks(tmp=tmp_path, traced=traced)
    [r] = asyncio.run(h.check_candidate(_ticket(), _build(tree), 1))
    assert not asked, "no model call for an application that cannot start"
    assert (r.outcome, r.classification, r.blocking) == ("failed", "launch", True)
    assert "Nothing states how this application starts" in r.summary
    assert "Found index.html, server.py (reads PORT)" in r.summary
    assert _names(h) == ["app_launch", "check_started", "check_ended", "app_readiness",
                         "specialist_checked"]
    la, _s, end, ready, _c = h.audit.events
    assert (la.status, la.revision, la.candidate_id) == ("missing", "c" * 40, "candidate-a")
    assert end.check == "app_launch" and end.outcome == "failed"
    assert not ready.ready and ready.phase == "launch"
    # The candidate's failure: it blocks approval as a failure (not as an
    # incomplete check) and its builder is told why.
    assert h.blocking_for("candidate-a") == [f"browser acceptance: {r.summary}"]
    assert h.incomplete_for("candidate-a") == []
    assert h.required_results("candidate-a")["browser_acceptance"][0] is False


# An advisory Browser acceptance with no launch still reports a failure (not blocking), never a pass.
def test_an_advisory_check_still_reports_the_failure_and_never_a_pass(tmp_path):
    # Stand-in role call that must not be reached.
    async def traced(**kw):
        raise AssertionError("not asked")
    tree = _app(tmp_path, {"index.html": PAGE})
    h = _hooks(tmp=tmp_path, traced=traced, authority="advisory")
    [r] = asyncio.run(h.check_candidate(_ticket(), _build(tree), 1))
    assert r.outcome == "failed" and not r.blocking


# In the engine, the builder's launch is recorded, started and probed, then the acceptance
# agent's browser session starts the application through it and the check passes.
@pytest.mark.browser
def test_a_ready_launch_reaches_the_acceptance_agent_s_session(tmp_path, own_tmp):
    _need_browser()
    from harness.agents.browser_tool import BrowserExecutor, HaskapBrowserAction

    # Stand-in acceptance agent: drives the real browser executor to assert the backend's value.
    async def traced(**kw):
        b = kw["browser"]
        ex = BrowserExecutor(b["app_dir"], b["artifacts"], b["app"], b["seconds"], b["viewport"])
        try:
            ex(HaskapBrowserAction(op="goto", path="/"))
            ex(HaskapBrowserAction(op="wait_for", selector="#v:has-text('from-backend')"))
            ex(HaskapBrowserAction(op="assert_text", selector="#v", text="from-backend"))
        finally:
            ex.close()
        return BrowserAcceptanceOut(checks=[BrowserCheckOut(criterion="1", assertions=["A1"],
                                                            outcome="checked")]), None
    tree = _app(tmp_path, {"index.html": PAGE, "server.py": PY_SERVER})
    h = _hooks(tmp=tmp_path, traced=traced)
    [r] = asyncio.run(h.check_candidate(_ticket(), _build(tree, launch_={**_declared(),
                                                                         "open_path": "/"}), 1))
    assert r.outcome == "passed", r.summary
    la, ready = h.audit.events[0], h.audit.events[3]
    assert (la.status, la.resolved_from) == ("resolved", "builder")
    assert ready.ready and ready.services[0]["ready"]["status"] == 204
    art = h.run_dir / r.artifacts
    phases = json.loads((art / "session.json").read_text())["phases"]
    assert phases[0]["service"] == "web" and phases[0]["probe"]["url"].endswith("/health")


# Runs the engine's check of the candidate at app_dir (Hooks.check_candidate: launch_for,
# app_ready, then Browser acceptance through `traced`), with the base revision `base` written
# afresh under tmp for each comparison, as Hooks.control writes it (None: nothing to compare).
# Inputs: launch_ is the builder's launch (None: the project's own is read); traced defaults to a
#   stand-in role call that fails the test when it is reached.
# Returns: (the Browser acceptance result, the Hooks).
def engine_check(tmp: Path, app_dir: Path, *, base: Path | None = None, launch_=None,
                 traced=None):
    import shutil

    # Stand-in role call: the application never became ready, so no browser agent is asked.
    async def unasked(**kw):
        raise AssertionError("the browser agent is asked only once the application is ready")

    h = _hooks(tmp=tmp, traced=traced or unasked)

    # Returns a fresh copy of `base` (tmp/control-N), or None without one.
    def control():
        if base is None:
            return None
        dest = tmp / f"control-{len(list(tmp.glob('control-*')))}"
        shutil.copytree(base, dest, symlinks=True)
        return dest

    h.control = control
    [r] = asyncio.run(h.check_candidate(_ticket(), _build(app_dir, launch_=launch_), 1))
    return r, h


# Returns: the base revision tree of the web-app fixture (tests/support/webapp_fixture.py) at
#   tmp/<name>, written with `page`, and with a Procfile so it states a launch of its own.
def _webapp_base(tmp: Path, name: str, **kw) -> Path:
    from tests.support import webapp_fixture as fx

    tree = fx.write(tmp / name, **kw)
    (tree / "Procfile").write_text("web: python3 serve.py\n")
    return tree


# A launch the change breaks (its build fails) while the same launch becomes ready on the base
# revision fails the candidate as a blocking launch failure, with the base's start and the
# build's output in the evidence; the base copy is removed.
@pytest.mark.browser
def test_a_launch_the_change_breaks_where_the_base_starts_fails_the_candidate(tmp_path,
                                                                             own_tmp):
    from tests.support import webapp_fixture as fx

    _need_browser()
    base = _webapp_base(tmp_path, "base")
    app = fx.write(tmp_path / "broken", page=fx.PAGE.replace("<h1>{{title}}", "<h1>{{totle}}"))
    r, h = engine_check(tmp_path, app, base=base, launch_=fx.LAUNCH)
    assert (r.outcome, r.classification, r.blocking) == ("failed", "launch", True), r.summary
    assert any(e.startswith("the build failed for service web") for e in r.evidence), r.evidence
    assert any("{{totle}}" in e for e in r.evidence), r.evidence
    assert "on the base revision the same launch became ready" in r.evidence
    ready = next(e for e in h.audit.events if e.EVENT == "app_readiness")
    assert ready.base == {"compared": True, "same": False, "ready": True}
    assert not list(tmp_path.glob("control-*")), "the base copy is removed"


# The same launch failing at the same step on the base revision is the environment's: the check
# is incomplete, not blocking, and says the base fails the same way.
@pytest.mark.browser
def test_a_launch_that_fails_on_the_base_too_is_the_environment_s(tmp_path, own_tmp):
    from tests.support import webapp_fixture as fx

    _need_browser()
    broken = fx.PAGE.replace("<h1>{{title}}", "<h1>{{totle}}")
    base = _webapp_base(tmp_path, "base", page=broken)
    app = fx.write(tmp_path / "candidate", page=broken)
    r, h = engine_check(tmp_path, app, base=base, launch_=fx.LAUNCH)
    assert (r.outcome, r.classification, r.blocking) == ("incomplete", "environment", False)
    assert any("on the base revision the same launch failed too" in e for e in r.evidence)
    assert r.uncertainty
    ended = next(e for e in h.audit.events if e.EVENT == "check_ended")
    assert ended.outcome == "environment"


# A resume takes up the launch the origin run recorded for the same revision only, and a
# builder answer replayed on resume carries its launch as given.
def test_a_resumed_run_keeps_the_launch_of_the_same_revision_only(tmp_path):
    # Stand-in role call that must not be reached.
    async def traced(**kw):
        raise AssertionError("not asked")
    tree = _app(tmp_path, {"server.py": PY_SERVER})
    origin = tmp_path / "origin"
    origin.mkdir()
    rec = launch.bind(launch.resolve(tree, _declared()), revision="a" * 40,
                      candidate_id="candidate-a", round_no=2)
    line = {"ts": "2026-10-11T00:00:00Z", "run_id": "run-origin1", "event": "app_launch",
            "ticket_id": "T-1", **{k: rec[k] for k in ("round", "candidate_id", "revision",
                                                       "status", "services", "open",
                                                       "environment", "evidence", "problems",
                                                       "hints")},
            "resolved_from": rec["source"], "from_run": ""}
    (origin / "audit.jsonl").write_text(json.dumps(line) + "\n")
    h = _hooks(tmp=tmp_path, origin=origin, traced=traced)
    same = h.launch_for(_ticket(), _build(tree, commit="a" * 40), tree, 2)
    assert (same["status"], same["source"], same["from_run"]) == ("resolved", "builder",
                                                                  "run-origin1")
    assert same["services"] == rec["services"] and same["revision"] == "a" * 40
    other = h.launch_for(_ticket(), _build(tree, commit="b" * 40), tree, 2)
    assert other["status"] == "missing" and other["from_run"] == ""
    # A builder's answer replayed on resume carries its launch as it was given.
    answer = BuilderOut(implemented=True, what_changed="x", launch=_declared())
    again = BuilderOut.model_validate_json(answer.model_dump_json())
    assert launch.resolve(tree, again.launch)["services"] == launch.resolve(
        tree, answer.launch)["services"]


PREPARED = '''import http.server, os, sys
sys.path.insert(0, ".deps")
import runonly_marker, vendoredpkg


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        v = f"{vendoredpkg.VALUE}|{runonly_marker.VALUE}|{sys.prefix}"
        self.wfile.write(f"<p id=v>{v}</p>".encode())


http.server.HTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
'''


# A preparation step that runs `python -m pip` (uv's pip in the run's environment) and the
# service after it both stay on the run's own interpreter.
@pytest.mark.browser
def test_a_preparation_step_runs_on_the_run_s_python_and_never_switches_interpreter(
        tmp_path, monkeypatch, own_tmp):
    from harness.runtime import run_python, toolchains
    from tests.support.pypi_standin import wheel

    _need_browser()
    if toolchains.uv() is None:
        pytest.skip("this computer lacks uv")
    place = run_python.make_place("run-launchprep01")
    monkeypatch.setenv(run_python.ENV, str(place))
    rp = run_python.ensure()
    assert rp is not None
    (rp.site_packages() / "runonly_marker.py").write_text("VALUE = 'from-the-run-env'\n")
    tree = tmp_path / "site"
    (tree / "vendor" / "wheels").mkdir(parents=True)
    wheel(tree / "vendor" / "wheels", "vendoredpkg")
    (tree / "requirements.txt").write_text("vendoredpkg\n")
    (tree / "serve.py").write_text(PREPARED)
    rec = launch.resolve(tree, {"services": [{
        "name": "web", "runtime": "python", "argv": ["python", "serve.py"], "readiness_path": "/",
        "prepare": ["python", "-m", "pip", "install", "--no-index", "--find-links",
                    "vendor/wheels", "--target", ".deps", "-r", "requirements.txt"]}]})
    assert rec["status"] == "resolved", rec["problems"]
    s = browser.open_session(tree, tmp_path / "art", rec, python=place)
    try:
        s.request({"op": "goto", "path": "/"})
        shown = s.request({"op": "read", "selector": "#v"})["result"]
        prepared = s.phases[0]
    finally:
        s.close()
    vendored, from_run, prefix = shown.split("|")
    assert (vendored, from_run) == ("vendoredpkg-ok", "from-the-run-env")
    assert prefix == str(rp.venv), "the application ran on another interpreter"
    assert prepared["phase"] == "prepare" and prepared["exit_code"] == 0
    assert prepared["toolchain"]["python3"] == run_python._version(rp).split()[0]


# ------------------------------------------------------------------ a whole run

# With HASKAP_LAUNCH_EVIDENCE set, copies the run's launch-related records and the launch and
# acceptance artifact folders to `<dir>/<name>` for reading outside the test.
def _keep_evidence(run_dir: Path, events: list[dict], name: str) -> None:
    import shutil

    dest = os.environ.get("HASKAP_LAUNCH_EVIDENCE", "")
    if not dest:
        return
    out = Path(dest) / name
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    keep = ("app_launch", "check_started", "check_ended", "app_readiness", "specialist_checked",
            "candidate_statuses", "ticket_outcome")
    (out / "events.jsonl").write_text("".join(
        json.dumps(e) + "\n" for e in events if e["event"] in keep
        and (e["event"] not in ("check_started", "check_ended") or e.get("check") == "app_launch")))
    for sub in ("specialists/launch", "specialists/acceptance"):
        if (run_dir / sub).is_dir():
            shutil.copytree(run_dir / sub, out / sub, ignore=shutil.ignore_patterns("*.zip"))


# Provides the real UI and sandboxed runs on the stand-in web-app scenario (a static counter
# page in site/), as tests/planning/test_specialists.py sets them up; shut down afterwards.
@pytest.fixture
def web(tmp_path, monkeypatch):
    import shutil

    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support import standin

    _need_browser()
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                 "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_BLOCK", "HASKAP_JOURNEY_SPEC_HOLD",
                 "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL",
                 "HASKAP_JOURNEY_PUBLISH_FAIL", "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE",
                 "HASKAP_JOURNEY_CHANGE", "HASKAP_JOURNEY_SELECT_ANYWAY", "HASKAP_JOURNEY_LAUNCH"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("launch", tmp_path.name)
    ui = standin.start_ui(tmp_path, switches, scenario="webapp")
    auth.save_token(standin.TOKEN)
    assert ui["state"].github_select(standin.FULL)["ok"]
    yield ui
    ui["httpd"].shutdown()
    ui["httpd"].server_close()
    standin.end_runs(ui)
    shutil.rmtree(switches, ignore_errors=True)


# Through the page and a sandboxed run: the first builder states no launch, so its candidate
# fails Browser acceptance without a browser agent; the next builder is told why, states the
# launch, and Browser acceptance starts the application through it and passes.
@pytest.mark.browser
def test_a_builder_that_states_no_launch_is_told_and_its_next_candidate_starts(web):
    from tests.planning.test_specialists import _ready_task, _run

    Path(os.environ["HASKAP_JOURNEY_LAUNCH"]).write_text("none-first")
    st = web["state"]
    run_dir, events = _run(st, _ready_task(st, "The counter's Add one button adds two"),
                           ["prepare", "implement", "browser-validation", "independent-review"])
    _keep_evidence(run_dir, events, "run-missing-then-declared")

    # Returns: the run's events named `name`, only those of round `rnd` when given.
    def of(name, rnd=None):
        return [e for e in events if e["event"] == name and (rnd is None or e.get("round") == rnd)]
    # The builders' own words are on their build records: none, then the launch.
    [b1], [b2] = of("build", 1), of("build", 2)
    assert b1["launch"] is None and b2["launch"]["services"][0]["runtime"] == "static"
    [l1], [l2] = of("app_launch", 1), of("app_launch", 2)
    assert (l1["status"], l1["resolved_from"]) == ("missing", "")
    assert "site/index.html" in l1["hints"], "the file was seen, and not used"
    assert (l2["status"], l2["resolved_from"]) == ("resolved", "builder")
    assert l2["services"][0]["runtime"] == "static" and l2["services"][0]["cwd"] == "site"
    [r1], [r2] = of("app_readiness", 1), of("app_readiness", 2)
    assert not r1["ready"] and r1["phase"] == "launch"
    assert r2["ready"] and r2["services"][0]["ready"]["status"] == 200
    [c1], [c2] = of("specialist_checked", 1), of("specialist_checked", 2)
    assert (c1["outcome"], c1["classification"], c1["blocking"]) == ("failed", "launch", True)
    assert not c1["assertions"], "nothing was checked in a browser"
    assert c2["outcome"] == "passed" and c2["revision"] == l2["revision"]
    [s1] = of("candidate_statuses", 1)[0]["statuses"]
    assert s1["state"] == "failed_check" and "Nothing states how this application starts" in \
        s1["reasons"][0]
    spans = [json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()]
    assert not [s for s in spans if s.get("stage") == "acceptance" and s.get("round") == 1]
    r2_prompt = next(s for s in spans if s.get("stage") == "build" and s.get("round") == 2
                     and s.get("prompt"))["prompt"]
    assert "Nothing states how this application starts" in r2_prompt
    # Readiness was proven before the browser check; the browser check is
    # what passed the criterion.
    art = run_dir / c2["artifacts"]
    phases = json.loads((art / "session.json").read_text())["phases"]
    assert phases[-1]["service"] == "site" and phases[-1]["ready"]
    assert of("ticket_outcome")[0]["status"] == "awaiting_approval"
