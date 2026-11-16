# tests/ui/test_ui.py
# Purpose: Checks the UI's guarantees and its run reader: it writes no artifact itself,
#   it answers only this machine and same-site writes, reopening a planning conversation
#   re-runs nothing, and run records are read honestly or refused.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The structural tests read harness/ui/*.py and harness/ui/index.html as source; the
# reader tests use run directories written by the real writers
# (tests/support/audit_fixture.py); the server tests run the real UI server on a free
# loopback port with spec turns taken in this process.

from __future__ import annotations

import ast
import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import spec_session
from harness.record import events
from harness.ui import server
from tests.support import audit_fixture as F

ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "harness" / "ui"


# --------------------------------------------------------------------------
# Read-only, structurally
# --------------------------------------------------------------------------

# Calls that put bytes on disk or take them off it. `subprocess` is absent
# deliberately: starting a run is a thing the UI may do, and the child process
# writing its own artifacts is the pipeline writing, not the UI.
_WRITE_ATTRS = {
    "write_text", "write_bytes", "writelines", "mkdir", "touch", "unlink",
    "rmdir", "rename", "replace", "symlink_to", "chmod",
}
_WRITE_FUNCS = {"rmtree", "copy", "copy2", "copyfile", "copytree", "move", "remove"}


# Returns (file name, parsed AST) for every .py file directly in harness/ui, sorted by
# name.
def _ui_sources() -> list[tuple[str, ast.Module]]:
    return [
        (p.name, ast.parse(p.read_text(encoding="utf-8")))
        for p in sorted(UI_DIR.glob("*.py"))
    ]


# The harness/ui glob finds host_runs.py and server.py, so the structural tests below
# cannot pass on an empty list.
def test_the_ui_package_has_sources_to_check():
    names = [n for n, _ in _ui_sources()]
    assert {"host_runs.py", "server.py"} <= set(names), names


# No module directly in harness/ui calls a file-writing method or function, or open()
# with a write mode, itself.
# Writes the UI causes go through the modules named in the next test.
def test_the_ui_never_writes_a_file():
    offences = []
    for name, tree in _ui_sources():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if isinstance(f, ast.Attribute) and (
                    f.attr in _WRITE_ATTRS or f.attr in _WRITE_FUNCS):
                offences.append(f"harness/ui/{name}: {f.attr}() at line {node.lineno}")
            if isinstance(f, ast.Name) and f.id == "open":
                mode = ""
                for kw in node.keywords:
                    if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                        mode = str(kw.value.value)
                if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                    mode = str(node.args[1].value)
                if any(c in mode for c in "wax+"):
                    offences.append(f"harness/ui/{name}: open(..., {mode!r}) at line {node.lineno}")
    assert not offences, f"the UI writes to disk: {offences}"


# Calls whose name says they write, by the verb the writers' names start with: what the next
# test looks for in server.py. A heuristic: a writer named otherwise is not found.
_WRITE_VERB = re.compile(r"^(save|write|delete|forget|remove|clear|restore|apply|record_|remember|"
                         r"append|set_|enable|disable|add|trust|rescan|test|approve|end|withdraw|"
                         r"release|disconnect|grant|request_|fill_|ensure_|register)")


# Returns: every call in server.py, as server.py spells it ("alias.function" or "function"),
# to a function of a module it imports, or to a function it imports, whose name matches
# _WRITE_VERB.
def _server_write_calls() -> set[str]:
    tree = ast.parse((UI_DIR / "server.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imported |= {(a.asname or a.name).split(".")[0] for a in node.names}
    calls = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                and f.value.id in imported and _WRITE_VERB.match(f.attr)):
            calls.add(f"{f.value.id}.{f.attr}")
        elif isinstance(f, ast.Name) and f.id in imported and _WRITE_VERB.match(f.id):
            calls.add(f.id)
    return calls


# Every write server.py causes goes through a named, responsible module, and each one in the
# table is still called: a new call whose name says it writes fails until it is listed here.
# The GitHub token is saved only after GitHub accepted it, publishing is spawned as a child,
# and spec.advance validates a ticket before writing it.
def test_every_write_server_py_causes_goes_through_a_named_module():
    sanctioned = {
        "spec_session.save": "persists the conversation after every turn",
        "ticket_doc.write": "writes a task the Task Planner wrote in a run, after the task check "
                            "passes again",
        "spec_mod.approve_paid_backups": "records the Allow for a conversation's paid backups on "
                                         "the session, which spec_session.save writes",
        "spec_session.record_edit": "replaces the person's latest message with its edited "
                                    "revision on the session, which spec_session.save writes",
        # Connecting GitHub and choosing a repository, each only on request.
        "auth.save_token": "stores the token, 0600, after GitHub accepted it",
        "auth.forget_token": "removes it when the person disconnects",
        "ensure_clone": "clones or fast-forwards the chosen repository",
        "ui_target.remember": "keeps the repository chosen on the page for the next start, never a token",
        "ui_target.forget": "forgets that choice when the person disconnects GitHub",
        # Provider connections, each only when a person changes one.
        "pk.save": "stores a provider key, 0600, outside the checkout",
        "local_models.save": "stores a local model server's address and model names, when the "
                             "person connects one",
        "accounts.clear_disconnected": "clears a connection's disconnected mark when the person "
                                       "connects it again",
        "accounts.disconnect": "removes a connection's saved key or sign-in",
        "accounts.set_permitted": "writes a connection's Use this connection switch",
        "accounts.grant_retry": "writes one Try again allowance for a connection at a limit",
        "provider_keys.record_rejection": "records that a provider refused the current key",
        "quota.set_tier": "records which plan an account has",
        # Remote access and execution hosts, each only when a person on this
        # computer changes them.
        "remote_access.enable": "turns remote access on for one address",
        "remote_access.disable": "turns it off",
        "remote_access.save_caddyfile": "saves the gateway's Caddyfile unless it was customised",
        "exec_hosts.add": "registers an SSH host and its scanned keys, trusting none",
        "exec_hosts.trust": "pins the host keys a person confirmed",
        "exec_hosts.rescan": "records the keys a host offers now",
        "exec_hosts.test": "records when a host last answered and what it has",
        "exec_hosts.forget": "forgets a host and closes its connection",
        # Agent profiles and settings a person saves.
        "agent_profiles.save": "saves a profile's chain",
        "agent_profiles.clear": "removes a profile's saved chain",
        "profile_defaults.apply": "writes the recommended profiles a person applied",
        "profile_defaults.restore": "puts a backup's profiles back",
        "profile_defaults.fill_new_connections": "fills empty profiles once a new subscription "
                                                 "connection is usable",
        "agent_profiles.set_spread_reviewers": "saves the Spread reviewers across connections switch",
        "context_strategy.save_profile": "saves a profile's Context management mode",
        "request_settings.save": "saves the model requests per run",
        "token_settings.save": "saves the task token usage limit",
        "search_settings_view.save": "saves the web search settings",
        "search_settings_view.save_profile": "saves one profile's Web search mode",
        "search_settings_view.save_profile_settings": "saves one profile's Downloads, Communication "
                                                       "and Interrupts",
        "planning_requests.approve_more": "writes the approval of a conversation's larger budget",
        # This PC's per-run compute limits, saved only when the owner changes them.
        "settings.save_defaults": "saves the local compute resource's default limits",
        # Library deletion and its limit, each only on an explicit owner action.
        "library_view.delete": "permanently deletes selected Library bytes and records their tombstones",
        "library_view.save_limit": "saves the Library storage limit",
        "download_scope.set_enabled": "saves the Models & usage Safety checks switch",
        # A run the UI started (an earlier window's) and its records.
        "run_control.append_event": "appends one of the UI's own events to the run's audit log",
        "run_control.register_spawn": "writes a 0600 receipt binding a run the UI started to its "
                                      "token (macOS keeps no environment to read it from)",
        "drafts.remove_leftovers": "removes what interrupted drafting calls and Task Planner "
                                   "turns left in the runs folder, once their process is gone",
        # The same tidy-up for Designer's drafting calls (harness.workflow.drafting): only
        # runs folder entries named designer-draft-<id>, each record kept in Haskap's own
        # designer-drafting folder.
        "drafting.remove_leftovers": "removes what interrupted Designer drafting calls left in "
                                     "the runs folder, once their process is gone",
        # Approve on a proposal of Designer's (harness.workflow.designer): the shown record,
        # checked again, saved by harness.workflow.custom_workflows.
        # The sidebar's Projects (harness.decide.conversations): a conversation opened from
        # a project is put in it, as the person's own choice, in <tickets>/conversations.json.
        "conversations.set_project": "puts a conversation started from a project in that project",
        "conversations.clear_automatic_title": "lets a stored automatic title follow an edited "
                                               "opening message; a person's title is kept",
    }
    # Names that match the verb and write nothing.
    not_writes = {
        "spec_session.append": "adds a turn in memory; spec_session.save writes it",
        "spec_session.end_operation": "ends the turn in memory; spec_session.save writes it",
        "download_scope.enabled": "reads whether the Safety checker is enabled",
        "interruptions.request_for": "reads the exact pending request before recording its decision",
        "agent_profiles.saved": "reads the saved chains",
        "auth.disconnected": "reads the disconnect marker",
        "_gh_auth.disconnected": "reads the disconnect marker",
        "gh_auth.disconnected": "reads the disconnect marker",
        "chain.approved_allowance": "reads the approved allowance",
        "chain.append": "a local list named chain",
        "lineage.register": "process memory only",
        "reclaim.register_config": "process memory only",
        "run_control.end_tree": "signals a run's processes",
    }
    calls = _server_write_calls()
    assert calls - set(sanctioned) - set(not_writes) == set(), "a write no one sanctioned"
    assert set(sanctioned) <= calls, set(sanctioned) - calls
    text = (UI_DIR / "server.py").read_text()

    # The token is stored only after GitHub accepted it.
    connect = text[text.index("def github_connect("):text.index("def github_disconnect(")]
    assert connect.index(".viewer()") < connect.index("save_token(")
    # A loop run's publishing (its Approve tab and its publisher child) went with the run page
    # (M13 S4): nothing here commits, pushes, opens a pull request or merges, or spawns what
    # would. A host run publishes from its own page (harness.ui.host_runs through
    # harness.github.publishing).
    assert "_start_publisher" not in text and '"publish"' not in text
    assert "from harness.github.publish import publish" not in text
    assert "stages.execute" not in text and "def start_publish(" not in text

    # And the ticket write is still behind both checks.
    spec_src = (ROOT / "harness" / "agents" / "spec.py").read_text()
    writer = spec_src[spec_src.index("async def advance("):]
    assert "validate(ticket, config" in writer
    assert writer.index("validate(ticket, config") < writer.index("ticket_doc.write")


# The views read from records import no model SDK or network client, so what they show is
# what was recorded: a run's folders (harness.record.run_dirs, from the old run page's reader,
# deleted with it, M13 S4), a conversation's report and a host run's results.
@pytest.mark.parametrize("rel", ["harness/record/run_dirs.py", "harness/ui/troubleshooting.py",
                                 "harness/ui/result_view.py", "harness/ui/conversation_list.py"])
def test_the_reader_makes_no_model_calls(rel):
    forbidden = {"openhands", "litellm", "anthropic", "openai", "httpx",
                 "requests", "urllib", "socket"}
    tree = ast.parse((ROOT / rel).read_text())
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    assert not (roots & forbidden), roots & forbidden


# No harness/ui module names the verdict collector, consensus, gate evaluation or branch
# review, so a display never feeds a running pipeline.
def test_the_ui_never_calls_into_a_running_pipeline():
    banned = {"VerdictCollector", "resolve_consensus", "evaluate", "review_branch"}
    for name, tree in _ui_sources():
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        used |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        assert not (used & banned), f"harness/ui/{name} touches {used & banned}"


# --------------------------------------------------------------------------
# Reading real artifacts
# --------------------------------------------------------------------------

# Writes a run directory "run-test" under tmp_path with the real writers.
# Inputs: records are audit events (a run_start is prepended when the first is not a
# RunStart or SpecStart); files maps an artifact name to the rows of <name>.jsonl.
# Returns: the run directory.
def _write_run(tmp_path: Path, records: list, **files) -> Path:
    d = tmp_path / "run-test"
    d.mkdir(parents=True, exist_ok=True)
    if not records or not isinstance(records[0], (events.RunStart, events.SpecStart)):
        records = [F.run_start(), *records]
    F.write(d, *records)
    for name, rows in files.items():
        (d / f"{name}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows))
    return d


# Returns build records for candidates a, b and c on branches b0, b1 and b2.
def _three_builds():
    return [F.build(branch=f"b{i}", candidate_id=f"candidate-{c}")
            for i, c in enumerate("abc")]


# --------------------------------------------------------------------------
# The server
# --------------------------------------------------------------------------

# The real UI server on a free loopback port, runs and tickets under tmp_path, spec
# turns taken in this process and the harness checkout as the chosen target.
# Fills SIGNED with a signed-in session's headers; clears them and stops the server
# afterwards.
@pytest.fixture
def httpd(tmp_path):
    # The server's runs go under the test's directory: a spec turn is a run,
    # with an audit log, a trace and a proxy log.
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    from tests.support import signin
    from tests.support.ui_helpers import spec_turns_in_process
    spec_turns_in_process(srv.RequestHandlerClass.state)
    # Chosen, as a person would before talking: nothing is targeted until
    # someone picks it. These tests' tickets name the harness's own files.
    srv.RequestHandlerClass.state.target_override = ROOT
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    # Signed in, as every request must be (tests.support.signin).
    SIGNED.update(signin.headers(signin.owner_session(
        f"http://127.0.0.1:{srv.server_address[1]}")))
    yield srv
    SIGNED.clear()
    srv.shutdown()
    srv.server_close()


# The signed-in session headers for the server the httpd fixture started.
SIGNED: dict = {}


# The base URL of the httpd server.
@pytest.fixture
def live(httpd):
    host, port = httpd.server_address[0], httpd.server_address[1]
    return f"http://{host}:{port}"


# GETs url with the signed-in headers and an optional Host header.
# Returns: the parsed JSON for a JSON answer, else the body text.
# Errors: urllib.error.HTTPError for an error status.
def _get(url, host=None):
    req = urllib.request.Request(url, headers=SIGNED)
    if host:
        req.add_header("Host", host)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read()) if r.headers.get_content_type() == \
            "application/json" else r.read().decode()


# The listening socket is bound to 127.0.0.1, read from the socket itself.
def test_the_server_binds_loopback_only(httpd):
    bound = httpd.socket.getsockname()[0]
    assert bound == "127.0.0.1", f"listening on {bound}, which is not loopback"


# A request with a non-loopback Host header (DNS rebinding) gets 403.
def test_a_non_loopback_host_header_is_refused(live):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(live + "/api/sessions", host="evil.example.com")
    assert exc.value.code == 403


# POSTs body bytes to url with the signed-in headers plus headers (underscores become
# hyphens).
# Returns: (status, parsed JSON body), for error statuses too.
def _post_raw(url, body: bytes, **headers):
    req = urllib.request.Request(url, data=body, method="POST", headers=SIGNED)
    for k, v in headers.items():
        req.add_header(k.replace("_", "-"), v)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


# A form post from another site, shaped the way one actually arrives: a simple
# request, so no preflight, with the JSON smuggled in a text/plain body.
_CSRF_BODY = b'{"objective": "start a run I never asked for", "human_approved": true, "x": "=y"}'


# A text/plain POST to /api/run with a foreign Origin gets 403 "cross-site", although
# its body is valid JSON.
def test_a_write_posted_from_another_site_is_refused(live):
    status, body = _post_raw(live + "/api/run", _CSRF_BODY,
                             Content_Type="text/plain;charset=UTF-8",
                             Origin="https://evil.example.com")
    assert status == 403 and "cross-site" in body["error"]
    assert json.loads(_CSRF_BODY)["objective"], "the body was valid JSON, as sent"


# A text/plain POST with no Origin gets 403 asking for application/json, which a
# cross-site form cannot send without a preflight.
def test_a_simple_form_body_is_refused_even_with_no_origin_header(live):
    status, body = _post_raw(live + "/api/run", _CSRF_BODY,
                             Content_Type="text/plain;charset=UTF-8")
    assert status == 403 and "application/json" in body["error"]


# A same-origin JSON POST passes the site check and is refused only for its empty
# a missing repository (400, from the repository picker's own check).
def test_the_pages_own_write_still_goes_through(live):
    status, body = _post_raw(live + "/api/target", b'{"path": "/nonexistent/haskap-probe"}',
                             Content_Type="application/json", Origin=live)
    assert status == 400 and body.get("ok") is False and body.get("problems"), (
        "refused for its missing path, which means it got past the site check")


# The index page and /api/runs are served.
def test_the_index_and_run_list_are_served(live):
    assert "Haskap" in _get(live + "/")
    assert "sessions" in _get(live + "/api/sessions")


# The old run page's routes are gone: a run's address there is a 404, not a crash.
def test_an_unknown_run_is_a_404_not_a_crash(live):
    for tail in ("run-nope", "run-nope/live", "run-nope/graph"):
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(live + "/api/run/" + tail)
        assert exc.value.code == 404


# --------------------------------------------------------------------------
# Sessions: reconnecting is a read
# --------------------------------------------------------------------------

# A saved planning session loads with its turns and is awaiting a human and open.
def test_a_session_round_trips_through_disk(tmp_path):
    s = spec_session.Session(session_id="spec-abc", objective="fix median")
    spec_session.append(s, "human", "median is wrong")
    spec_session.append(s, "spec", "which file?")
    spec_session.save(s, tmp_path)
    back = spec_session.load(tmp_path, "spec-abc")
    assert [t.who for t in back.turns] == ["human", "spec"]
    assert back.awaiting_human is True
    assert back.open is True


# A session file is written in the tickets folder's sessions directory, not a scratch
# directory.
def test_a_session_is_written_beside_the_tickets_not_in_a_scratch_dir(tmp_path):
    s = spec_session.Session(session_id="spec-abc", objective="x")
    path = spec_session.save(s, tmp_path)
    assert path.parent == tmp_path / "sessions"
    assert ".scratch" not in str(path)


# A half-written last line of a session file is skipped and the completed turns load.
def test_a_torn_session_file_still_loads_its_completed_turns(tmp_path):
    s = spec_session.Session(session_id="spec-abc", objective="x")
    spec_session.append(s, "human", "one")
    p = spec_session.save(s, tmp_path)
    with p.open("a") as fh:
        fh.write('{"who": "spe')
    assert len(spec_session.load(tmp_path, "spec-abc").turns) == 1


# A session file with a newer format version raises SessionError.
def test_a_future_session_format_is_refused(tmp_path):
    s = spec_session.Session(session_id="spec-abc", objective="x")
    p = spec_session.save(s, tmp_path)
    lines = p.read_text().splitlines()
    head = json.loads(lines[0]); head["v"] = spec_session.FORMAT_VERSION + 1
    p.write_text(json.dumps(head) + "\n")
    with pytest.raises(spec_session.SessionError):
        spec_session.load(tmp_path, "spec-abc")


# A save interrupted after a partial write leaves the previous session file unchanged
# and loadable.
def test_a_save_that_dies_mid_write_leaves_the_previous_session_intact(
        monkeypatch, tmp_path):
    s = spec_session.Session(session_id="spec-abc", objective="x")
    spec_session.append(s, "human", "one")
    spec_session.append(s, "spec", "a question?")
    path = spec_session.save(s, tmp_path)
    good = path.read_text()

    real = Path.write_text

    # Stand-in Path.write_text that writes a partial file and then raises OSError.
    def die(self, *a, **k):
        real(self, "{trunc")          # a partial write, then the process dies
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", die)
    spec_session.append(s, "human", "two")
    with pytest.raises(OSError):
        spec_session.save(s, tmp_path)
    monkeypatch.undo()

    assert path.read_text() == good, "the interrupted save destroyed the session"
    assert len(spec_session.load(tmp_path, "spec-abc").turns) == 2
    # The partial temporary file the dead save left is never listed as a session.
    assert [(r["session_id"], r["status"]) for r in spec_session.listing(tmp_path)] == [
        ("spec-abc", s.status)]


# spec.advance on a session awaiting a human answer raises SpecError without a model
# call, so reconnecting re-sends no turn.
def test_advancing_a_session_that_awaits_a_human_is_refused(monkeypatch, tmp_path):
    import asyncio

    from harness.agents import sdk_stages, spec

    # Stand-in model call that fails the test if it is made.
    async def forbidden(**_kw):
        raise AssertionError("a model call was made without a new human answer")

    monkeypatch.setattr(sdk_stages, "run_traced_role", forbidden)
    s = spec_session.Session(session_id="spec-abc", objective="x")
    spec_session.append(s, "human", "one")
    spec_session.append(s, "spec", "a question?")
    with pytest.raises(spec.SpecError):
        asyncio.run(spec.advance(
            session=s, config=load_config(ROOT / "config/pipeline.yaml"),
            config_path=ROOT / "config/pipeline.yaml", tickets_root=tmp_path))


# spec.advance on a ready, refused or exhausted session attempts no model call, keeps
# its status and writes nothing.
@pytest.mark.parametrize("status", ["ready", "refused", "exhausted"])
def test_advancing_a_finished_session_makes_no_model_call(monkeypatch, tmp_path,
                                                          status):
    import asyncio

    from harness.agents import sdk_stages, spec

    # Stand-in model call that fails the test if it is made.
    async def forbidden(**_kw):
        raise AssertionError("a model call was made on a finished session")

    monkeypatch.setattr(sdk_stages, "run_traced_role", forbidden)
    s = spec_session.Session(session_id="spec-abc", objective="x", status=status)
    out = asyncio.run(spec.advance(
        session=s, config=load_config(ROOT / "config/pipeline.yaml"),
        config_path=ROOT / "config/pipeline.yaml", tickets_root=tmp_path))
    assert out.status == status
    assert not (tmp_path / "sessions").exists(), "a read wrote to disk"


# GET /api/session three times returns the session awaiting a human and leaves its file
# unchanged.
def test_reading_a_session_over_http_never_advances_it(live, tmp_path):
    s = spec_session.Session(session_id="spec-abc", objective="x")
    spec_session.append(s, "human", "one")
    spec_session.append(s, "spec", "a question?")
    spec_session.save(s, tmp_path / "tickets")

    before = (tmp_path / "tickets" / "sessions" / "spec-abc.jsonl").read_text()
    for _ in range(3):
        got = _get(live + "/api/session/spec-abc")
        assert got["awaiting_human"] is True
        assert len(got["turns"]) == 2
    after = (tmp_path / "tickets" / "sessions" / "spec-abc.jsonl").read_text()
    assert before == after, "a read changed the session on disk"


# --------------------------------------------------------------------------
# Live, finished, stalled
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Metering and the agent-turn loop
# --------------------------------------------------------------------------

# A planning run's ledger starts at zero with ceilings reduced by what the session
# already spent.
def test_a_spec_run_is_bounded_by_what_its_session_has_left(tmp_path):
    from harness.agents import spec

    config = load_config(ROOT / "config/pipeline.yaml")
    s = spec_session.Session(session_id="spec-abc", objective="x", spend_usd=0.75)
    ledger = spec.spec_ledger(config, s)
    assert ledger.usd == 0.0, "this run has spent nothing yet"
    assert ledger.stage_usd_ceilings["spec"] == pytest.approx(
        config.budget.stage_usd["spec"] - 0.75)
    assert ledger.run_usd_ceiling == pytest.approx(config.budget.run_usd - 0.75)


# Each resumed spec.advance with a fresh ledger adds its own spend to the session's
# total instead of replacing it.
def test_spend_survives_a_process_boundary(monkeypatch, tmp_path):
    import asyncio

    from harness.agents import sdk_stages, spec
    from harness.agents.schemas import SpecOut
    from harness.record.budget import Ledger

    config = load_config(ROOT / "config/pipeline.yaml")

    # Stand-in model call that charges 0.10 USD to the ledger and asks a question.
    async def fake(**kw):
        kw["ledger"].charge(stage="spec", role="spec", cost_usd=0.10, tokens=10)
        return SpecOut(ready=False, reply="a question?", ticket=None), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    s = spec_session.Session(session_id="spec-abc", objective="x")
    spec_session.append(s, "human", "x")

    # Deliberately NOT seeded from the session: this is the shape the CLI has
    # when it resumes a session that already cost something in an earlier
    # process. Reading `ledger.usd` directly here would silently reset the
    # total to whatever this process alone has spent.
    s.spend_usd = 0.75
    for expected in (0.85, 0.95, 1.05):
        ledger = Ledger(run_usd_ceiling=99.0,
                        stage_usd_ceilings={"spec": 9.0})
        s = asyncio.run(spec.advance(
            session=s, config=config, config_path=ROOT / "config/pipeline.yaml",
            tickets_root=tmp_path, ledger=ledger))
        assert s.spend_usd == pytest.approx(expected), \
            "resuming discarded what the session had already spent"
        spec_session.append(s, "human", "next")


# A ticket the gate rejects leaves the session needing the agent, with its problems
# recorded and fed back as a system turn.
def test_a_gate_rejection_leaves_the_session_needing_the_agent_not_a_human(
        monkeypatch, tmp_path):
    import asyncio

    from harness.agents import sdk_stages, spec
    from harness.agents.schemas import SpecOut, TicketOut

    # Stand-in model call that returns a ticket naming a file that does not exist.
    async def bad_ticket(**_kw):
        return SpecOut(ready=True, reply="here it is", ticket=TicketOut(
            id="T-1", problem="p", expected_files=["src/does_not_exist.py"],
            definition_of_done="a test covers the new behaviour")), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", bad_ticket)
    s = spec_session.Session(session_id="spec-abc", objective="x")
    spec_session.append(s, "human", "x")
    s = asyncio.run(spec.advance(
        session=s, config=load_config(ROOT / "config/pipeline.yaml"),
        config_path=ROOT / "config/pipeline.yaml", tickets_root=tmp_path))

    assert s.needs_agent is True
    assert s.awaiting_human is False
    assert s.problems, "the gate's reason was not recorded for the operator"
    # Fed back as the harness's turn, not the person's: they did not say it.
    assert s.turns[-1].who == "system", "the reason was not fed back as the harness's turn"
    assert s.turns[-1].text.startswith(spec_session.VALIDATION_FEEDBACK)


# POSTs a JSON body to url with the signed-in headers and a loopback Host header.
# Returns: the parsed JSON body, for error statuses too.
def _post_now(url, body):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Host": "127.0.0.1", **SIGNED})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read())


# POSTs, then waits for any agent turn the request started, as the page does
# (tests.support.ui_helpers.settle).
# Returns: the conversation as the page would then show it.
def _post(url, body):
    from tests.support.ui_helpers import settle
    return settle(_post_now, _get, url, body)


# A ticket the gate rejects within one request is retried by the agent in the same
# request, which ends ready with a ticket.
def test_one_request_runs_until_a_person_is_needed(monkeypatch, live, tmp_path, planner_ready):
    from harness.agents import sdk_stages
    from harness.agents.schemas import SpecOut, TicketOut

    calls = []

    # Stand-in model call: a ticket the gate rejects, then a valid one.
    async def scripted(**kw):
        calls.append(kw)
        if len(calls) == 1:      # a ticket the gate will reject
            t = TicketOut(id="T-1", problem="p",
                          expected_files=["src/does_not_exist.py"],
                          definition_of_done="a test covers the new behaviour")
        else:                    # then a good one
            t = TicketOut(id="T-1", problem="p",
                          expected_files=["harness/agents/spec.py"],
                          definition_of_done="a test covers the new behaviour",
                          acceptance_criteria=["a test covers the new behaviour"])
        return SpecOut(ready=True, reply="here it is", ticket=t), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", scripted)
    out = _post(live + "/api/session", {"objective": "fix the thing"})
    assert len(calls) == 2, "the request stopped before the agent could recover"
    assert out["status"] == "ready"
    assert out["ticket_path"]
    assert out["needs_agent"] is False


# A model that keeps failing validation is called server.MAX_AGENT_TURNS_PER_REQUEST
# times in one request, which ends needing the agent with its problems shown.
def test_the_agent_turn_loop_is_bounded(monkeypatch, live, tmp_path, planner_ready):
    from harness.agents import sdk_stages
    from harness.agents.schemas import SpecOut, TicketOut

    calls = []

    # Stand-in model call that always returns a ticket the gate rejects.
    async def always_bad(**kw):
        calls.append(kw)
        return SpecOut(ready=True, reply="here it is", ticket=TicketOut(
            id="T-1", problem="p", expected_files=["src/does_not_exist.py"],
            definition_of_done="a test covers the new behaviour")), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", always_bad)
    out = _post(live + "/api/session", {"objective": "fix the thing"})
    assert len(calls) == server.MAX_AGENT_TURNS_PER_REQUEST
    assert out["needs_agent"] is True, "the operator has no way to continue"
    assert out["problems"], "no reason was surfaced for why it stopped"


# Returns harness/ui/index.html with CSS and JS block comments and JS line comments
# removed, so a comment cannot fail the page tests.
def _page_code() -> str:
    import re
    page = (UI_DIR / "index.html").read_text()
    page = re.sub(r"/\*.*?\*/", "", page, flags=re.DOTALL)      # css + js block
    return re.sub(r"^\s*//.*$", "", page, flags=re.MULTILINE)       # js line


# The page never uses innerHTML, outerHTML, insertAdjacentHTML or document.write, so
# untrusted run text is shown as text.
def test_the_page_never_uses_innerhtml():
    code = _page_code()
    for bad in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write("):
        assert bad not in code, f"the page uses {bad}"


# The page references no outside address, CDN or remote script; the one exception is the
# Google app-password link the person opens.
def test_the_page_loads_nothing_from_the_network():
    code = _page_code()
    # The one outside address is a link the person follows (Google's app
    # password page, opened in a new tab): the page never loads it.
    link = "'https://myaccount.google.com/apppasswords'"
    assert code.count(link) == 1 and "a.href = APP_PASSWORDS_URL" in code
    code = code.replace(link, "''")
    for bad in ("http://", "https://", "//cdn", "integrity=", "src="):
        assert bad not in code, f"the page references {bad}"


# --------------------------------------------------------------------------
# In-flight builders, read from the log
# --------------------------------------------------------------------------

# Returns n identical proxy rows for builder_id on provider, with grant g-<builder_id>.
def _builder_calls(builder_id: str, provider: str, n: int) -> list[dict]:
    return [F.proxy_row(role="builder", builder_id=builder_id, grant_id=f"g-{builder_id}",
                        provider=provider)] * n


# --------------------------------------------------------------------------
# Runs started from the UI work on the UI's target
# --------------------------------------------------------------------------

# Runs harness's CLI on argv with cmd_<command> replaced, stopping before the command
# runs.
# Returns: the parsed argparse namespace.
def _parsed(monkeypatch, argv, command):
    from harness import cli

    seen = {}
    monkeypatch.setattr(cli, f"cmd_{command}", lambda args: seen.setdefault("args", args) and 0)
    cli.main(argv)
    return seen["args"]


# Parses the UI's argv, starts a run from a UIState with that target and captures the
# spawned argv instead of starting a process.
# Returns: the run command's parsed arguments, as the child process would parse them.
def _launched(monkeypatch, tmp_path, ui_argv, **run):
    from harness import cli

    ui_args = _parsed(monkeypatch, ui_argv, "ui")
    argv = []

    # Stand-in spawned process that never exits.
    class _Proc:
        pid = 4242

        # Returns None: still running.
        def poll(self):
            return None

    state = server.UIState(load_config(ROOT / "config/pipeline.yaml"),
                           ROOT / "config/pipeline.yaml", tmp_path / "tickets",
                           cli.ui_target_args(ui_args))
    state.spawn = lambda a, **kw: argv.extend(a) or _Proc()
    state.start_run(**run)
    assert argv[1:3] == ["-m", "harness.cli"]
    return _parsed(monkeypatch, argv[3:], "run")


# --------------------------------------------------------------------------
# Choosing what runs work on
# --------------------------------------------------------------------------

# Returns a UIState with runs and tickets under tmp_path and no target.
def _state(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    return server.UIState(config=config, config_path=ROOT / "config/pipeline.yaml",
                          tickets_root=tmp_path / "tickets")


# browse lists only non-hidden directories, marks git checkouts, and gives the parent.
def test_browsing_lists_directories_and_marks_the_checkouts(tmp_path):
    (tmp_path / "a-repo" / ".git").mkdir(parents=True)
    (tmp_path / "plain").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "a-file.txt").write_text("x")
    out = _state(tmp_path).browse(str(tmp_path))
    names = {e["name"]: e for e in out["entries"]}
    assert set(names) == {"a-repo", "plain"}, "files or dotfiles leaked into the picker"
    assert names["a-repo"]["is_repo"] is True
    assert names["plain"]["is_repo"] is False
    assert out["parent"] == str(tmp_path.parent)


# set_target refuses a directory that is not a git checkout and does not adopt it.
def test_a_target_the_cli_would_refuse_is_refused_here(tmp_path):
    plain = tmp_path / "not-a-checkout"
    plain.mkdir()
    state = _state(tmp_path)
    out = state.set_target(str(plain))
    assert out["ok"] is False
    assert any("git" in p["check"] for p in out["problems"])
    assert state.target_override is None, "a refused target was still adopted"


# inspect_target on a missing directory answers not ok and not existing.
def test_a_missing_directory_says_so_rather_than_raising(tmp_path):
    out = _state(tmp_path).inspect_target(str(tmp_path / "nope"))
    assert out["ok"] is False and out["exists"] is False


# inspect_target reports every problem with a check and a detail, here both "not a git
# repository" and "archive inside the repository".
def test_every_problem_is_reported_not_just_the_first(tmp_path):
    # The test run's own temporary directory, which holds the archive
    # (tests/support/testroot.py): not a repository, and the archive would be
    # inside it; two problems, on any machine.
    import os

    holder = Path(os.environ["HASKAP_ARCHIVE_ROOT"]).parent
    out = _state(tmp_path).inspect_target(str(holder))
    assert {p["check"] for p in out["problems"]} >= {"repo_is_git", "archive_root_outside_repo"}, out["problems"]
    assert all(p["check"] and p["detail"] for p in out["problems"])


# The page has the directory picker, posts the target to /api/target and reads it from
# meta.repo_path.
def test_the_page_offers_the_picker_and_reads_the_target_from_meta():
    code = _page_code()
    assert "openPicker" in code and "/api/browse" in code
    assert "post('/api/target'" in code
    assert "meta.repo_path" in code


