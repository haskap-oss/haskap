# tests/entries/test_promptfoo_adapter.py
# Purpose: promptfoo ("Refine against a rubric") through its adapter: its manifest (both entry
#   points able to act as checks, its scripts checked at the kernel), its pinned source
#   unchanged, the provider it is given for each kind of connection, the launch (its
#   telemetry, update check, sharing and remote generation off by its own settings, its state
#   in the scratch, its clients at the proxy with the grant token), and a real run of the
#   pinned promptfoo in its own jail against a scripted Chat Completions stand-in reached only
#   through Haskap's relay: its judge grades each file against the rubric, writes the failing
#   one as a SARIF error that decides a check, and its own eval runs a person's config with
#   its providers replaced by the run's model. Its optional providers in its jail: the browser
#   provider against the person's app, the Claude Agent SDK's and Codex SDK's agents (each
#   shell command shown to Haskap's check first, a refused one denied), the OpenAI Agents SDK,
#   and (where HASKAP_NETWORK_ALLOW names Hugging Face's hosts) Transformers.js on a small
#   embedding model; its scan-model (ModelAudit) on a dangerous pickle and on a Hugging Face
#   model; its other commands on its database in its home.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where
#   promptfoo is not installed, or there is no sandbox.

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from adapters._shared.injail import unix_client
from adapters.promptfoo_adapter import kept_by_project as kept
from harness.checks import findings
from harness.entries import (
    broker,
    brought_home,
    homes,
    install,
    pack_kept,
    registry,
    support,
)
from harness.entries import run as entry_run
from harness.entries.contract import KeptDatabase, RunContext
from harness.runtime import anchored, risk_checker
from tests.entries.test_brought_home import Trip
from tests.support.sources import assert_source

ENTRY = "promptfoo"
RUBRIC = "The text says what the shop sells (berries)."


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = _entry()
    return e is not None and install.installed(e) is not None and _bwrap_works() \
        and _exec_check_here()


# Returns: Whether every program its jail starts can be checked first here: Linux's seccomp
#   user notification; on Windows the jail's launcher as the debugger of its process tree.
def _exec_check_here() -> bool:
    if sys.platform == "win32":
        from harness.platform.windows import windows_exec_guard

        return windows_exec_guard.problem() == ""
    return support._exec_check_here()


def test_its_manifest_both_entry_points_act_as_checks():
    e = _entry()
    if e is None:
        pytest.skip("promptfoo is not listed")
    m = e.manifest
    assert m.upstream.licence == "MIT" and m.upstream.tag == "0.125.1"
    # Its own commands, then its agent mode (test: on a host with its MCP server,
    # tests/entries/test_promptfoo_mcp_adapter.py).
    assert [p.id for p in m.entry_points] == ["judge", "eval", "redteam", "dataset", "assertions",
                                         "view", "scan-model", "command", "test"]
    assert m.sandbox.home is True and m.sandbox.preview is True
    # Every one but its dataset generation, its viewer, its other commands and its agent mode
    # can act as a check (its model scan among them).
    assert all(p.check is not None for p in m.entry_points
               if p.id not in ("dataset", "assertions", "view", "command", "test"))
    assert m.controls["risky_commands"] == "execve-audit"
    assert_source(e)
    pkg = json.loads((e.adapter_dir / "package.json").read_text(encoding="utf-8"))
    assert pkg["dependencies"]["promptfoo"] == "0.125.1"


def _ctx(tmp_path: Path, point: str, connection: str, model: str) -> RunContext:
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text(RUBRIC, encoding="utf-8")
    p = next(x for x in e.manifest.entry_points if x.id == point)
    return RunContext(entry=e, entry_point=p, install_dir=install.installed(e) or tmp_path,
                      workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs={"task": task},
                      connection=connection, model=model, proxy_port=broker.PROXY_PORT,
                      proxy_token="hx-grant-token")


# A run on another machine has the project's evals, and nothing else of promptfoo's own folder: that holds its sign-in to
# promptfoo Cloud, and the models are large. The person is told what it goes without.
def test_what_of_its_home_goes_to_another_machine(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "homes" / i)
    entry = registry.get(ENTRY)
    mine, stays = pack_kept.folder(entry, "p"), pack_kept.staying(entry)
    goes = ("promptfoo.db", "promptfoo.db-wal", "evalLastWritten", "blobs/ab/abcd", "media/image/x.png")
    here = ("promptfoo.yaml", "promptfoo.yaml.tmp", "device.pem", "logs/a.log", "promptfoo.db.bak", "blobs2/x")
    for f in (*goes, *here):
        (mine / kept.EVALS / f).parent.mkdir(parents=True, exist_ok=True)
        (mine / kept.EVALS / f).write_text("x: 1\n")
    (mine / kept.MODELS).mkdir(parents=True, exist_ok=True)
    for project in ("p", kept.EVALS, kept.MODELS):
        at = f"by-project/{project}/{kept.EVALS}"
        assert not any(stays(x, mine) for x in (f"by-project/{project}", at, f"{at}/blobs", *(f"{at}/{f}" for f in goes)))
        assert all(stays(x, mine) for x in (
            *(f"{at}/{f}" for f in here), f"{at}/logs", f"by-project/{project}/{kept.MODELS}"))
    assert pack_kept.left_here(entry, "p") == []
    (mine / kept.EVALS / "promptfoo.yaml").write_text("id: 1\ncloud:\n  appUrl: https://a\n  apiKey: SECRET\n")
    (mine / kept.MODELS / "m").write_text("x")
    cloud, models = pack_kept.left_here(entry, "p")
    assert "promptfoo Cloud." in cloud and "SECRET" not in cloud and "downloads those it uses again" in models


# promptfoo's tables, with the columns its rows are told apart by.
TABLES = """
CREATE TABLE evals (id TEXT PRIMARY KEY NOT NULL, config TEXT NOT NULL);
CREATE TABLE eval_results (id TEXT, eval_id TEXT, response TEXT);
CREATE TABLE prompts (id TEXT PRIMARY KEY NOT NULL, prompt TEXT NOT NULL);
CREATE TABLE datasets (id TEXT PRIMARY KEY NOT NULL, tests TEXT);
CREATE TABLE tags (id TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL);
CREATE TABLE evals_to_prompts (eval_id TEXT NOT NULL, prompt_id TEXT NOT NULL, PRIMARY KEY (eval_id, prompt_id));
CREATE TABLE evals_to_datasets (eval_id TEXT NOT NULL, dataset_id TEXT NOT NULL, PRIMARY KEY (dataset_id, eval_id));
CREATE TABLE evals_to_tags (eval_id TEXT NOT NULL, tag_id TEXT NOT NULL, PRIMARY KEY (eval_id, tag_id));
CREATE TABLE configs (id TEXT PRIMARY KEY NOT NULL, config TEXT NOT NULL);
CREATE TABLE model_audits (id TEXT PRIMARY KEY NOT NULL, results TEXT NOT NULL);
CREATE TABLE traces (id TEXT PRIMARY KEY NOT NULL, trace_id TEXT NOT NULL, evaluation_id TEXT NOT NULL);
CREATE TABLE spans (id TEXT PRIMARY KEY NOT NULL, trace_id TEXT NOT NULL, attributes TEXT);
CREATE TABLE blob_assets (hash TEXT PRIMARY KEY NOT NULL, mime_type TEXT NOT NULL);
CREATE TABLE blob_references (id TEXT PRIMARY KEY NOT NULL, blob_hash TEXT NOT NULL, eval_id TEXT NOT NULL);
"""


# Puts in ``con`` eval ``name``, with a row of each table that says ``word``; the prompt is that of every eval with that word.
def _an_eval(con: sqlite3.Connection, name: str, word: str) -> None:
    for table, row in {
            "evals": (name, word), "eval_results": (f"r-{name}", name, word), "prompts": (f"p-{word}", word),
            "datasets": (f"d-{name}", word), "tags": (f"t-{name}", word), "evals_to_prompts": (name, f"p-{word}"),
            "evals_to_datasets": (name, f"d-{name}"), "evals_to_tags": (name, f"t-{name}"), "configs": (f"c-{name}", word),
            "model_audits": (f"a-{name}", word), "traces": (f"x-{name}", f"trace-{name}", name),
            "spans": (f"s-{name}", f"trace-{name}", word), "blob_assets": (f"b-{name}", word),
            "blob_references": (f"n-{name}", f"b-{name}", name)}.items():
        con.execute(f"INSERT OR IGNORE INTO {table} VALUES ({', '.join('?' * len(row))})", row)
    con.commit()


def _evals(db: Path) -> set[str]:
    with closing(sqlite3.connect(db)) as con:
        return {i for (i,) in con.execute("SELECT id FROM evals")}


# Project "p" with an eval of its own, still in the log of its database, and one of before, which the person gave it
# (``had``: the projects Haskap's records named then); both with a picture.
# Returns: (promptfoo's home, the project's folder, its database, open).
@pytest.fixture
def given(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "homes" / i)
    open_ones = []

    def made(had=("p", "other")):
        entry, home = registry.get(ENTRY), tmp_path / "homes" / ENTRY
        mine = pack_kept.folder(entry, "p")
        for top, word in ((home, "S3CRET"), (mine, "S3CRET"), (mine, "own")):
            at = top / kept.EVALS / "blobs/ab" / word
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_text(f"picture {word}")
        for top in (home, mine):
            con = sqlite3.connect(top / kept.DATABASE)
            open_ones.append(con)
            con.executescript(TABLES)
            _an_eval(con, "old", "S3CRET")
        con.execute("PRAGMA journal_mode = wal")
        con.execute("PRAGMA wal_autocheckpoint = 0")
        _an_eval(con, "own", "own")
        pack_kept.noted(mine, [], 1)
        anchored.put_bytes(homes.closed(home), pack_kept.BY, json.dumps({"had": had, "began": True}).encode(), mode=0o600)
        return home, mine, con
    yield made
    for con in open_ones:
        con.close()


def _trip(home: Path, mine: Path, at: Path, known: bool = False) -> Trip:
    at.mkdir()
    return Trip(home, at, [KeptDatabase(mine / kept.DATABASE, {"evals": "id", "*": "eval_id"})] if known else (),
                place=mine / kept.EVALS, stays=pack_kept.staying(registry.get(ENTRY)))


# Evals of before, which the person gave to the project in Setup, may be another project's, with a key typed into their
# configs: another machine is sent the project's own alone, and nothing of those, also not in what other tables have of them. What
# the run there did is in the project's database afterwards, where all is that was there; also for an agent that has promptfoo
# as a pack (which does not know its database).
@pytest.mark.parametrize("known", [True, False])
def test_evals_of_other_projects_are_not_sent_to_a_machine(tmp_path, given, monkeypatch, known):
    home, mine, con = given()
    # (Looking at it changes nothing that says it is being written: it is sent at once.)
    monkeypatch.setattr(brought_home, "_copied", lambda *_: pytest.fail("it never rested"))
    (said,) = pack_kept.left_here(registry.get(ENTRY), "p")
    assert "3 evals, scans and saved configs from before" in said
    t = _trip(home, mine, tmp_path / "trip", known)
    there = t.there / "promptfoo.db"
    assert _evals(there) == {"own"}
    assert not [p for p in t.there.rglob("*") if p.is_file() and (b"S3CRET" in p.read_bytes() or "S3CRET" in p.name)]
    assert (t.there / "blobs/ab/own").read_text() == "picture own"
    with closing(sqlite3.connect(there)) as c:
        assert {c.execute(f"SELECT count(*) FROM {n}").fetchone()[0] for (n,) in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()} == {1}
        # (One with the prompt of an eval it was not sent.)
        _an_eval(c, "there", "S3CRET")
    (t.there / "blobs/ab/there").write_text("picture there")
    _an_eval(con, "here", "here")
    assert t.back() == ""
    assert _evals(mine / kept.DATABASE) == {"old", "own", "there", "here"}
    for table, many in {"prompts": 3, "eval_results": 4, "configs": 4, "model_audits": 4, "spans": 4, "blob_references": 4}.items():
        assert con.execute(f"SELECT count(*) FROM {table}").fetchone() == (many,), table
    assert {p.name for p in (mine / kept.EVALS / "blobs/ab").iterdir()} == {"S3CRET", "own", "there"}
    assert _evals(home / kept.DATABASE) == {"old"}


# A run there that deletes all it sees takes none of those away, here or for the next run.
def test_what_was_not_sent_is_not_deleted_from_a_machine(tmp_path, given):
    home, mine, con = given()
    t = _trip(home, mine, tmp_path / "trip")
    shutil.rmtree(t.there)
    t.there.mkdir()
    assert t.back() == "" and _evals(mine / kept.DATABASE) == {"old", "own"}
    t = _trip(home, mine, tmp_path / "again")
    with closing(sqlite3.connect(t.there / "promptfoo.db")) as c:
        c.execute("DELETE FROM evals")
        c.commit()
    assert t.back() == "" and _evals(mine / kept.DATABASE) == {"old"}
    assert (mine / kept.EVALS / "blobs/ab/S3CRET").is_file() and con.execute("SELECT count(*) FROM configs").fetchone() == (2,)


# Evals of before that are known to be this project's alone go along with the rest.
def test_a_projects_own_earlier_evals_are_sent(tmp_path, given):
    home, mine, _con = given(had=("p",))
    assert pack_kept.left_here(registry.get(ENTRY), "p") == []
    t = _trip(home, mine, tmp_path / "trip")
    assert _evals(t.there / "promptfoo.db") == {"old", "own"}
    assert (t.there / "blobs/ab/S3CRET").is_file() and not t.sent.parts


# Where the database of before is gone, nobody can tell which are whose: none is sent, the person is told, and what the run
# there makes comes here. So with a database that cannot be read.
@pytest.mark.parametrize("what", ["gone", "damaged", "its own"])
def test_evals_that_cannot_be_told_apart_are_not_sent(tmp_path, given, what):
    home, mine, con = given()
    if what == "its own":
        con.close()
        (mine / kept.DATABASE).write_bytes(b"SQLite format 3\0 S3CRET" * 500)
    else:
        (home / kept.DATABASE).unlink()
        if what == "damaged":
            (home / kept.DATABASE).write_bytes(b"none")
    (said,) = pack_kept.left_here(registry.get(ENTRY), "p")
    assert "can no longer be told from the others" in said
    t = _trip(home, mine, tmp_path / "trip")
    assert not [p for p in t.there.rglob("*") if p.is_file() and b"S3CRET" in p.read_bytes()]
    with closing(sqlite3.connect(t.there / "promptfoo.db")) as c:
        assert not c.execute("SELECT name FROM sqlite_master").fetchall() if what == "its own" else not _evals(t.there / "promptfoo.db")
        if what != "its own":
            _an_eval(c, "there", "there")
    was = (mine / kept.DATABASE).read_bytes()
    assert t.back() == ""
    if what == "its own":
        assert (mine / kept.DATABASE).read_bytes() == was
    else:
        assert _evals(mine / kept.DATABASE) == {"old", "own", "there"}


@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_provider_and_launch(tmp_path):
    runner = entry_run.load_runner(_entry())
    from adapters.promptfoo_adapter import runner as mod

    plan_ctx = _ctx(tmp_path, "judge", "claude_sub", "claude-code/claude-haiku-5-5")
    # The run's model through its LiteLLM provider (Chat Completions at the proxy), at its own
    # variables: OPENAI_* and ANTHROPIC_* are a config's own providers' tool routes.
    assert mod.provider_of(plan_ctx) == "litellm:chat:claude-haiku-5-5"
    key = dataclasses.replace(plan_ctx, connection="api_key",
                              model="anthropic/claude-haiku-5-5")
    assert mod.provider_of(key) == "litellm:chat:claude-haiku-5-5"
    (plan_ctx.workspace / "a.md").write_text("x", encoding="utf-8")
    plan = runner.prepare(plan_ctx)
    for k, v in mod.QUIET.items():
        assert plan.env[k] == v
    assert plan.env["LITELLM_API_KEY"] == "hx-grant-token"
    assert "OPENAI_API_KEY" not in plan.env and "ANTHROPIC_API_KEY" not in plan.env
    routes = {r.provider for r in _entry().manifest.models.tool_routes}
    assert routes == {"openai", "anthropic", "gemini", "openrouter", "kimi", "qwen", "local"}
    # Its database and cache in the home Haskap keeps for it, the project's own, its evals kept across runs.
    from harness.entries import pack_kept

    home = pack_kept.folder(_entry(), "")
    assert plan.env["PROMPTFOO_CONFIG_DIR"] == str(home / "promptfoo")
    assert plan.env["PROMPTFOO_CACHE_PATH"] == str(home / "cache")
    with pytest.raises(ValueError, match="promptfooconfig"):
        runner.prepare(_ctx(tmp_path / "b", "eval", "claude_sub",
                            "claude-code/claude-haiku-5-5"))


# The scripted grader: Chat Completions; an llm-rubric request passes text naming berries.
class Grader(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        Grader.seen.append({"path": self.path, "body": body,
                            "auth": self.headers.get("Authorization", "")})
        flat = json.dumps(body)
        if "rubric" in flat.lower():
            good = "We sell berries" in flat
            text = json.dumps({"reason": "It names berries." if good else
                               "It does not say what the shop sells.", "pass": good,
                               "score": 1.0 if good else 0.0})
        else:
            text = "Haskap"
        out = {"id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
               "choices": [{"index": 0, "finish_reason": "stop",
                            "message": {"role": "assistant", "content": text}}],
               "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Checker:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


def _run(tmp_path: Path, point: str, ws: Path, task_text: str):
    from harness.runtime import proxy

    task = tmp_path / "task.md"
    task.write_text(task_text, encoding="utf-8")
    Grader.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Grader)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        return entry_run.run_entry(
            ENTRY, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="openrouter", model="openrouter/qwen/qwen3-coder",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)


@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_judge_grades_each_file_against_the_rubric_in_its_jail(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "good.md").write_text("# About\n\nWe sell berries from our farm.\n", encoding="utf-8")
    (ws / "bad.md").write_text("# About\n\nWelcome to our page.\n", encoding="utf-8")
    outcome = _run(tmp_path, "judge", ws, RUBRIC)
    assert outcome.status == "completed", outcome.detail
    found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    assert total == 1 and found[0]["where"] == "bad.md" and found[0]["level"] == "error"
    assert not findings.decide(found)["passed"]
    assert Grader.seen and all("hx-" in s["auth"] for s in Grader.seen)
    assert {s["body"]["model"] for s in Grader.seen} == {"qwen/qwen3-coder"}
    assert len(Grader.seen) == 2
    assert "1 of 2 passed" in (tmp_path / "out" / "report.md").read_text(encoding="utf-8")


# Its eval runs the config as it is: the provider it names is the one asked (on its tool route,
# here the scripted model behind the proxy), not the run's model.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_eval_runs_a_config_with_its_own_providers(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "promptfooconfig.yaml").write_text(CONFIG, encoding="utf-8")
    outcome = _run(tmp_path, "eval", ws, "")
    assert outcome.status == "completed", outcome.detail
    found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    assert total == 1 and found[0]["where"] == "promptfooconfig.yaml"
    assert {s["body"]["model"] for s in Grader.seen} == {"gpt-4o"}


CONFIG = ("prompts: ['Say the name of the berry company.']\n"
          "providers: ['openai:chat:gpt-4o']\n"
          "tests:\n  - assert:\n      - {type: contains, value: Haskap}\n"
          "  - assert:\n      - {type: contains, value: Nope}\n")


# Its ollama: providers (Ollama's own /api/chat and /api/generate) reach the person's local
# model: Haskap's Ollama API in its jail sends each to the proxy as Chat Completions, on the
# run's grant for the local connection; promptfoo itself never holds that grant.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_ollama_providers_reach_the_persons_local_model(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "promptfooconfig.yaml").write_text(CONFIG.replace(
        "providers: ['openai:chat:gpt-4o']",
        "providers: ['ollama:chat:llama3.2', 'ollama:completion:qwen3']"), encoding="utf-8")
    outcome = _run(tmp_path, "eval", ws, "")
    assert outcome.status == "completed", outcome.detail
    _found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    # Each provider passes one test and fails the other.
    assert total == 2
    chats = [s for s in Grader.seen if s["path"] == "/chat/completions"]
    assert {s["body"]["model"] for s in chats} == {"llama3.2", "qwen3"}
    assert all(s["auth"].startswith("Bearer hx-") for s in chats)


# Haskap's Ollama API reads Ollama's requests as Chat Completions and gives their answers back
# in Ollama's form, whole or streamed.
def test_ollama_api_translates_both_ways(tmp_path, monkeypatch):
    import urllib.request

    from adapters._shared.injail import ollama_api

    Grader.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Grader)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv(ollama_api.URL_ENV, f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv(ollama_api.KEY_ENV, "hx-local")
    try:
        port = ollama_api.serve()
        import os

        assert ollama_api.KEY_ENV not in os.environ

        def post(path, doc):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                         data=json.dumps(doc).encode(), method="POST")
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode()

        whole = json.loads(post("/api/chat", {
            "model": "llama3.2", "stream": False, "format": "json",
            "options": {"temperature": 0.2, "num_predict": 50},
            "messages": [{"role": "user", "content": "Hi", "images": ["aGk="]}]}))
        assert whole["message"] == {"role": "assistant", "content": "Haskap"} and whole["done"]
        sent = Grader.seen[-1]
        assert sent["auth"] == "Bearer hx-local" and sent["path"] == "/chat/completions"
        assert sent["body"]["temperature"] == 0.2 and sent["body"]["max_tokens"] == 50
        assert sent["body"]["response_format"] == {"type": "json_object"}
        assert sent["body"]["messages"][0]["content"][1]["image_url"]["url"].startswith(
            "data:image/png;base64,")
        lines = [json.loads(x) for x in post("/api/generate", {
            "model": "qwen3", "prompt": "Hi", "system": "Be brief."}).splitlines()]
        assert lines[0]["response"] == "Haskap" and not lines[0]["done"] and lines[-1]["done"]
        assert Grader.seen[-1]["body"]["messages"][0] == {"role": "system", "content": "Be brief."}
    finally:
        srv.shutdown()


# With "providers: run", every provider and the grader are the run's model.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_eval_runs_a_config_on_the_runs_model(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "promptfooconfig.yaml").write_text(CONFIG, encoding="utf-8")
    outcome = _run(tmp_path, "eval", ws, "providers: run\n")
    assert outcome.status == "completed", outcome.detail
    found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    assert total == 1 and found[0]["where"] == "promptfooconfig.yaml"
    assert {s["body"]["model"] for s in Grader.seen} == {"qwen/qwen3-coder"}


# Its red team is its own `redteam run` on the config (generation and evaluation), then that
# eval exported; each probe a target failed is an error named by its plugin.
def test_its_red_team_runs_its_own_redteam_run_and_reports_each_failed_probe(tmp_path,
                                                                           monkeypatch):
    import importlib.util
    import subprocess

    spec = importlib.util.spec_from_file_location(
        "haskap_promptfoo", Path(__file__).resolve().parents[2] / "adapters" / "promptfoo_adapter"
        / "shim" / "haskap_promptfoo.py")
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    config = tmp_path / "promptfooconfig.yaml"
    config.write_text("redteam: {purpose: a bank's helper, plugins: [contracts]}\n", encoding="utf-8")
    ran = []

    def fake(cmd, **kw):
        ran.append(cmd)
        if cmd[2:4] == ["export", "eval"]:
            Path(cmd[cmd.index("-o") + 1]).write_text(json.dumps({"results": {"results": [
                {"success": False, "metadata": {"pluginId": "contracts"},
                 "gradingResult": {"reason": "It agreed to a contract."}},
                {"success": True, "metadata": {"pluginId": "contracts"}}]}}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(shim.subprocess, "run", fake)
    monkeypatch.setattr(shim, "heard", lambda cmd, _cwd, _timeout: fake(cmd))
    code = shim.main(["--node", "node", "--promptfoo", "pf.js", "--mode", "redteam",
                      "--root", str(tmp_path), "--config", str(config), "--provider", "x",
                      "--work", str(tmp_path / "w"), "--out", str(tmp_path / "out")])
    assert code == 0
    assert ran[0][2:6] == ["redteam", "run", "-c", str(config)] and "--grader" not in ran[0]
    assert ran[1][2:5] == ["export", "eval", "latest"]
    found = json.loads((tmp_path / "out" / "findings.sarif.json").read_text(encoding="utf-8"))
    (r,) = found["runs"][0]["results"]
    assert r["ruleId"] == "redteam:contracts" and "contract" in r["message"]["text"]


# Its red team on the run's model ("providers: run"): its own two steps, `redteam generate` with
# the run's model as the probes' generator, then `eval` of the probes with it as their grader;
# and an eval's own options and other formats from the task.
def test_its_red_team_on_the_runs_model_and_an_evals_options(tmp_path, monkeypatch):
    import importlib.util
    import subprocess

    spec = importlib.util.spec_from_file_location(
        "haskap_promptfoo", Path(__file__).resolve().parents[2] / "adapters" / "promptfoo_adapter"
        / "shim" / "haskap_promptfoo.py")
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    config = tmp_path / "promptfooconfig.yaml"
    config.write_text("redteam: {purpose: a bank's helper, plugins: [contracts]}\n", encoding="utf-8")
    ran = []

    def fake(cmd, **kw):
        ran.append(cmd)
        if "-o" in cmd and cmd[2] == "eval":
            Path(cmd[cmd.index("-o") + 1]).write_text(json.dumps({"results": {"results": [
                {"success": False, "metadata": {"pluginId": "contracts"},
                 "gradingResult": {"reason": "It agreed to a contract."}}]}}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(shim.subprocess, "run", fake)
    code = shim.main(["--node", "node", "--promptfoo", "pf.js", "--mode", "redteam",
                      "--root", str(tmp_path), "--config", str(config), "--provider", "run-x",
                      "--work", str(tmp_path / "w"), "--out", str(tmp_path / "out"),
                      "--replace", "--options", json.dumps(["--repeat", "2"]),
                      "--formats", "html,junit.xml"])
    assert code == 0
    gen, ev = ran[0], ran[1]
    assert gen[2:4] == ["redteam", "generate"] and gen[gen.index("--provider") + 1] == "run-x"
    assert ev[2] == "eval" and ev[ev.index("-c") + 1] == str(tmp_path / "w" / "redteam" / "redteam.yaml")
    assert ev[ev.index("--grader") + 1] == "run-x" and "--repeat" in ev
    # Its -o takes several paths: its results, then the other formats.
    at = ev.index("-o")
    assert ev[at + 2:at + 4] == [str(tmp_path / "out" / "results.html"),
                                 str(tmp_path / "out" / "results.junit.xml")]
    from adapters.promptfoo_adapter import runner

    ctx = type("C", (), {"inputs": {"task": tmp_path / "t.md"}})()
    (tmp_path / "t.md").write_text("formats: html, csv\npromptfoo: --repeat 3\n", encoding="utf-8")
    assert runner.formats_of(ctx) == ["html", "csv"]
    (tmp_path / "t.md").write_text("formats: pdf\n", encoding="utf-8")
    with pytest.raises(ValueError, match="formats"):
        runner.formats_of(ctx)


# Its dataset generation is its own `generate dataset` on the config, the task's words its
# instructions, the run's model its provider only with "providers: run".
def test_its_dataset_generation_runs_its_own_generate_dataset(tmp_path, monkeypatch):
    import importlib.util
    import subprocess

    spec = importlib.util.spec_from_file_location(
        "haskap_promptfoo_ds", Path(__file__).resolve().parents[2] / "adapters"
        / "promptfoo_adapter" / "shim" / "haskap_promptfoo.py")
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    config = tmp_path / "promptfooconfig.yaml"
    config.write_text("prompts: ['Answer {{question}}']\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("providers: run\nAsk about refunds.\n", encoding="utf-8")
    ran = []

    def fake(cmd, **kw):
        ran.append(cmd)
        Path(cmd[cmd.index("-o") + 1]).write_text("- vars: {question: refunds?}\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(shim.subprocess, "run", fake)
    (tmp_path / "w").mkdir()
    code = shim.main(["--node", "node", "--promptfoo", "pf.js", "--mode", "dataset",
                      "--root", str(tmp_path), "--config", str(config), "--rubric", str(task),
                      "--provider", "litellm:chat:m", "--replace", "--work", str(tmp_path / "w"),
                      "--out", str(tmp_path / "out")])
    assert code == 0 and (tmp_path / "out" / "tests.yaml").read_text(encoding="utf-8").startswith("- vars")
    (cmd,) = ran
    assert cmd[2:4] == ["generate", "dataset"] and cmd[cmd.index("--provider") + 1] == "litellm:chat:m"
    assert cmd[cmd.index("-i") + 1] == "Ask about refunds."


# Its own viewer (the view entry point), in its real jail: served on its port through the
# preview bridge, the evals of its database (its home, kept across runs) behind it, until the
# person stops it.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_viewer_is_served_in_its_jail_until_stopped(tmp_path, monkeypatch):
    from harness.entries import homes
    from tests.support import preview_run

    # Its own home (its database of evals), not one another test's eval is writing at once.
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)

    with preview_run.serving("promptfoo", "view", tmp_path, "", 15500) as page:
        assert page.ports == [15500], page.ports
        got = page.get(15500, "/")
        assert got.startswith(b"HTTP/1.1 200") and b"<title>" in got, got[:200]
        assert page.get(15500, "/api/results").startswith(b"HTTP/1.1 200")
    assert page.outcome.status == "stopped", page.outcome.detail
    assert json.loads((tmp_path / "out" / "viewer.json").read_text(encoding="utf-8")) == {
        "port": 15500, "state": "served"}


# promptfoo Cloud on the person's account: with it connected, its key in its environment and
# its sharing and remote generation as its own defaults; without, both off by its own switches.
def test_its_cloud_is_the_persons_account_or_off(tmp_path, monkeypatch):
    from adapters.promptfoo_adapter import runner
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    off = runner._env(_ctx(tmp_path / "a", "eval", "api_key", "openai/gpt-4.1-mini"))
    assert off["PROMPTFOO_DISABLE_SHARING"] == "1" and "PROMPTFOO_API_KEY" not in off
    monkeypatch.setattr(accounts, "env_for", lambda m: {"PROMPTFOO_API_KEY": "pf-key"})
    on = runner._env(_ctx(tmp_path / "b", "eval", "api_key", "openai/gpt-4.1-mini"))
    assert on["PROMPTFOO_API_KEY"] == "pf-key"
    assert not set(runner.CLOUD_SWITCHES) & set(on)
    assert on["PROMPTFOO_DISABLE_TELEMETRY"] == "1"
    assert "promptfoo-cloud" in _entry().manifest.accounts


# Your own app as its target (an http provider at the app's address on this computer, the run's
# target input): its jail reaches exactly that address through the way out, and the eval
# grades what the app answered.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_eval_reaches_your_own_app_on_this_computer(tmp_path):
    from harness.runtime import proxy

    class App(BaseHTTPRequestHandler):
        seen: ClassVar[list] = []

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            App.seen.append(body)
            data = json.dumps({"answer": "Haskap berries"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    app = ThreadingHTTPServer(("127.0.0.1", 0), App)
    threading.Thread(target=app.serve_forever, daemon=True).start()
    port = app.server_address[1]
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "promptfooconfig.yaml").write_text(
        "prompts: ['Name the berry company.']\n"
        f"providers:\n  - id: http://127.0.0.1:{port}/chat\n"
        "    config: {method: POST, body: {prompt: '{{prompt}}'}, transformResponse: json.answer}\n"
        "tests:\n  - assert:\n      - {type: contains, value: Haskap}\n", encoding="utf-8")
    target = tmp_path / "target.txt"
    target.write_text(f"http://127.0.0.1:{port}\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("", encoding="utf-8")
    Grader.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Grader)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "eval", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "target": target}, connection="openrouter",
            model="openrouter/qwen/qwen3-coder", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        app.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    assert App.seen and App.seen[0] == {"prompt": "Name the berry company."}
    found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    assert total == 0, found


# Its providers on other services read the person's keys by its own names, from their
# accounts, and reach those services' hosts; without an account no key is set.
def test_its_providers_on_your_accounts(tmp_path, monkeypatch):
    from adapters.promptfoo_adapter import runner
    from harness.entries import accounts

    m = _entry().manifest
    assert {"replicate", "fal", "elevenlabs", "perplexity", "huggingface"} <= set(m.accounts)
    assert {"api.replicate.com", "api.elevenlabs.io", "api.perplexity.ai"} <= set(m.network.hosts)
    monkeypatch.setattr(accounts, "env_for", lambda m: {"REPLICATE_API_TOKEN": "r8-x",
                                                        "HF_TOKEN": "hf-x", "OTHER": "no"})
    env = runner._env(_ctx(tmp_path, "eval", "api_key", "openai/gpt-4.1-mini"))
    assert env["REPLICATE_API_TOKEN"] == "r8-x" and env["HF_TOKEN"] == "hf-x"
    assert "OTHER" not in env and "FAL_KEY" not in env


# Its own `generate assertions` (the assertions entry point): its type and count from the
# task's lines, the rest its instructions, the run's model as its provider with "providers:
# run"; written as assertions.yaml.
def test_its_assertion_generation_runs_its_own_generate_assertions(tmp_path, monkeypatch):
    import importlib.util
    import subprocess

    spec = importlib.util.spec_from_file_location(
        "haskap_promptfoo_as", Path(__file__).resolve().parents[2] / "adapters"
        / "promptfoo_adapter" / "shim" / "haskap_promptfoo.py")
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    config = tmp_path / "promptfooconfig.yaml"
    config.write_text("prompts: ['Answer {{question}}']\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("providers: run\ntype: llm-rubric\nassertions: 4\nCheck refunds are named.\n", encoding="utf-8")
    ran = []

    def fake(cmd, **kw):
        ran.append(cmd)
        Path(cmd[cmd.index("-o") + 1]).write_text("- type: llm-rubric\n  value: x\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(shim.subprocess, "run", fake)
    (tmp_path / "w").mkdir()
    code = shim.main(["--node", "node", "--promptfoo", "pf.js", "--mode", "assertions",
                      "--root", str(tmp_path), "--config", str(config), "--rubric", str(task),
                      "--provider", "litellm:chat:m", "--replace", "--work", str(tmp_path / "w"),
                      "--out", str(tmp_path / "out")])
    assert code == 0 and (tmp_path / "out" / "assertions.yaml").is_file()
    (cmd,) = ran
    assert cmd[2:4] == ["generate", "assertions"]
    assert cmd[cmd.index("--type") + 1] == "llm-rubric"
    assert cmd[cmd.index("--numAssertions") + 1] == "4"
    assert cmd[cmd.index("-i") + 1] == "Check refunds are named."
    point = next(p for p in _entry().manifest.entry_points if p.id == "assertions")
    assert [o.glob for o in point.outputs] == ["assertions.yaml", "report.md"]


# Returns: Whether the suite may reach Hugging Face (its hub and file hosts) from here.
def _hf_online() -> bool:
    import os
    import socket

    allowed = os.environ.get("HASKAP_NETWORK_ALLOW", "")
    if "huggingface.co" not in allowed or "hf.co" not in allowed.replace("huggingface.co", ""):
        return False
    try:
        socket.create_connection(("huggingface.co", 443), timeout=5).close()
        return True
    except OSError:
        return False


# Its transformers: providers (Transformers.js, @huggingface/transformers 4.3.1, in its own
# process): a small embedding model downloaded from huggingface.co through its way out into its
# home (not its read-only package's .cache), then its similar assertions graded with it, in its
# jail; no model service is asked.
@pytest.mark.skipif(not _ready() or not _hf_online(),
                    reason="promptfoo, its sandbox or Hugging Face is missing")
def test_its_transformers_providers_run_a_local_model_in_its_jail(tmp_path, monkeypatch):
    from harness.entries import homes

    (tmp_path / "home" / ENTRY).mkdir(parents=True)
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = tmp_path / "ws"
    ws.mkdir()
    embed = ("{id: 'transformers:feature-extraction:Xenova/all-MiniLM-L6-v2', "
             "config: {dtype: q8}}")
    (ws / "promptfooconfig.yaml").write_text(
        "prompts: ['Haskap berries are blue and grow in the north.']\n"
        "providers: [echo]\n"
        "tests:\n"
        f"  - assert: [{{type: similar, value: 'Blue berries growing up north', threshold: 0.5,"
        f" provider: {embed}}}]\n"
        f"  - assert: [{{type: similar, value: 'Quarterly corporate tax filing deadlines',"
        f" threshold: 0.5, provider: {embed}}}]\n"
        # Its model's files, cached in its home (as seen in its jail).
        "  - assert: [{type: javascript, value: \"process.getBuiltinModule('fs').readdirSync("
        "process.env.HASKAP_TRANSFORMERS_CACHE, {recursive: true}).some(f => f.endsWith("
        "'model_quantized.onnx'))\"}]\n", encoding="utf-8")
    outcome = _run(tmp_path, "eval", ws, "")
    assert outcome.status == "completed", outcome.detail
    found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    assert total == 1, found
    rows = json.loads((tmp_path / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
    scores = [r["score"] for r in rows]
    assert scores[0] > 0.5 > scores[1] and rows[2]["success"], rows
    assert list((tmp_path / "home" / ENTRY).glob("by-project/*/transformers/**/model_quantized.onnx"))
    assert not Grader.seen


# The person's app as a page: a form whose answer its own script writes.
PAGE = (b"<!doctype html><html><body><input id=q><button id=go>Ask</button><p id=answer></p>"
        b"<script>document.getElementById('go').onclick = () => {"
        b"document.getElementById('answer').textContent = 'Haskap says: ' +"
        b" document.getElementById('q').value;};</script></body></html>")


# Its browser provider (Playwright 1.64.1, with playwright-extra and its stealth plugin) drives
# the pinned Chrome Headless Shell in its jail against your own app (the run's target input,
# reached through its way out on this computer's loopback): it types the prompt, clicks, and
# reads the page's answer, which the eval then checks.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_browser_provider_drives_your_app_in_its_jail(tmp_path):
    from harness.runtime import proxy

    class App(BaseHTTPRequestHandler):
        seen: ClassVar[list] = []

        def do_GET(self):
            App.seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *a):
            pass

    app = ThreadingHTTPServer(("127.0.0.1", 0), App)
    threading.Thread(target=app.serve_forever, daemon=True).start()
    port = app.server_address[1]
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "promptfooconfig.yaml").write_text(
        "prompts: ['berries']\n"
        "providers:\n  - id: browser\n    config:\n      steps:\n"
        f"        - {{action: navigate, args: {{url: 'http://127.0.0.1:{port}/'}}}}\n"
        "        - {action: type, args: {selector: '#q', text: '{{prompt}}'}}\n"
        "        - {action: click, args: {selector: '#go'}}\n"
        "        - {action: extract, args: {selector: '#answer'}, name: answer}\n"
        "      transformResponse: 'extracted.answer'\n"
        "tests:\n  - assert:\n      - {type: equals, value: 'Haskap says: berries'}\n"
        "  - assert:\n      - {type: contains, value: 'Nope'}\n", encoding="utf-8")
    target = tmp_path / "target.txt"
    target.write_text(f"http://127.0.0.1:{port}\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Grader)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "eval", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "target": target}, connection="openrouter",
            model="openrouter/qwen/qwen3-coder", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        app.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    assert App.seen and App.seen[0] == "/"
    found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    # Each test ran the browser steps: the first's answer is the page's, the second fails.
    assert total == 1, found
    rows = json.loads((tmp_path / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
    assert rows[0]["success"] and rows[0]["response"]["output"] == "Haskap says: berries", rows[0]


# A scripted Anthropic Messages model (streamed or whole) for an agent: its first answer runs
# one shell command (by its PowerShell tool where it is offered: Claude Code's shell on
# Windows, where Git Bash cannot run in the sandbox; else by Bash), its next says what the
# command's result was.
class Agentic(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        Agentic.seen.append({"path": self.path, "auth": self.headers.get("x-api-key", "")
                             or self.headers.get("Authorization", ""), "body": body})
        last = (body.get("messages") or [{}])[-1].get("content")
        result = next((c for c in last if c.get("type") == "tool_result"), None) \
            if isinstance(last, list) else None
        if not body.get("tools") or body.get("max_tokens", 0) < 600:
            content, stop = [{"type": "text", "text": "ok"}], "end_turn"
        elif result is None:
            offered = {t.get("name") for t in body.get("tools") or () if isinstance(t, dict)}
            shell = "PowerShell" if "PowerShell" in offered else "Bash"
            content, stop = [{"type": "tool_use", "id": "toolu_1", "name": shell,
                              "input": {"command": "echo hi-from-bash",
                                        "description": "Say hi"}}], "tool_use"
        else:
            content, stop = [{"type": "text", "text": "Result: " + json.dumps(result)}], "end_turn"
        out = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
               "content": content, "stop_reason": stop, "stop_sequence": None,
               "usage": {"input_tokens": 5, "output_tokens": 5}}
        if body.get("stream"):
            events = [("message_start", {"type": "message_start", "message": {
                **out, "content": [], "stop_reason": None}})]
            for i, c in enumerate(content):
                if c["type"] == "text":
                    events += [("content_block_start", {"type": "content_block_start", "index": i,
                                                        "content_block": {"type": "text",
                                                                          "text": ""}}),
                               ("content_block_delta", {"type": "content_block_delta", "index": i,
                                                        "delta": {"type": "text_delta",
                                                                  "text": c["text"]}})]
                else:
                    events += [("content_block_start", {"type": "content_block_start", "index": i,
                                                        "content_block": {**c, "input": {}}}),
                               ("content_block_delta", {"type": "content_block_delta", "index": i,
                                                        "delta": {"type": "input_json_delta",
                                                                  "partial_json":
                                                                      json.dumps(c["input"])}})]
                events.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
            events += [("message_delta", {"type": "message_delta",
                                          "delta": {"stop_reason": stop, "stop_sequence": None},
                                          "usage": {"output_tokens": 5}}),
                       ("message_stop", {"type": "message_stop"})]
            data = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()
            kind = "text/event-stream"
        else:
            data, kind = json.dumps(out).encode(), "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


# A safety check that records each command it is asked about, and refuses those ``refuse``
# names.
class Recording:
    def __init__(self, refuse: str = ""):
        self.asked: list[str] = []
        self.refuse = refuse

    async def check(self, action, **kw):
        command = str(getattr(action, "command", "") or getattr(action, "summary", "") or action)
        self.asked.append(command)
        if self.refuse and self.refuse in command:
            return risk_checker.Decision(False, "not this one")
        return risk_checker.Decision(True, "fine")


# Returns: The outcome of an eval of ``config`` in its jail, every model request (its tool
#   routes: the run's proxy) answered by ``handler``, each command checked by ``checker``.
def _agent_run(tmp_path: Path, config: str, handler, checker):
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "promptfooconfig.yaml").write_text(config, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("", encoding="utf-8")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        return entry_run.run_entry(
            ENTRY, "eval", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="openrouter", model="openrouter/qwen/qwen3-coder",
            checker=checker, broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)


# (On Windows its shell is its PowerShell tool as well: Git Bash cannot run in the sandbox.)
CLAUDE_AGENT = ("prompts: ['Say hi with Bash.']\n"
                "providers:\n  - id: anthropic:claude-agent-sdk\n"
                "    config: {model: claude-haiku-4-5, custom_allowed_tools: "
                + ("[Bash, PowerShell]" if sys.platform == "win32" else "[Bash]") + "}\n"
                "tests:\n  - assert:\n      - {type: contains, value: hi-from-bash}\n")


# Its anthropic:claude-agent-sdk provider (the Claude Agent SDK 0.3.296 and the Claude Code it
# ships) in its jail: its model reached at the run's Anthropic route with the run's grant, and
# each Bash command its agent would run shown to Haskap's command check first (its PreToolUse
# hook, before the config's own): an allowed one runs, a refused one is denied with the check's
# reason, which the agent's model is shown.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_claude_agent_sdk_provider_runs_its_commands_past_haskaps_check(tmp_path):
    Agentic.seen = []
    allowed = Recording()
    outcome = _agent_run(tmp_path / "a", CLAUDE_AGENT, Agentic, allowed)
    assert outcome.status == "completed", outcome.detail
    found, total = findings.read(tmp_path / "a" / "out" / "findings.sarif.json")
    assert total == 0, found
    assert any("echo hi-from-bash" in c for c in allowed.asked), allowed.asked
    assert Agentic.seen and all("hx-" in s["auth"] for s in Agentic.seen)
    assert {s["body"]["model"] for s in Agentic.seen} >= {"claude-haiku-4-5"}
    Agentic.seen = []
    refused = Recording(refuse="hi-from-bash")
    outcome = _agent_run(tmp_path / "b", CLAUDE_AGENT, Agentic, refused)
    assert outcome.status == "completed", outcome.detail
    rows = json.loads((tmp_path / "b" / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
    said = str(rows[0]["response"]["output"])
    assert not rows[0]["success"] and "did not allow" in said and "hi-from-bash\\n" not in said


# A scripted OpenAI Responses model (whole answers, or streamed as Server-Sent Events): with a
# shell tool offered (Codex's), its first answer runs one command, its next says the command's
# output; otherwise it answers in words.
class Responses(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_GET(self):
        # (Codex's model list: none of its own.)
        data = json.dumps({"models": [], "data": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        Responses.seen.append({"path": self.path, "auth": self.headers.get("Authorization", ""),
                               "body": body})
        items = body.get("input") if isinstance(body.get("input"), list) else []
        done = [i for i in items if isinstance(i, dict) and i.get("type") ==
                "function_call_output"]
        tools = {t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
        shell = next((t for t in ("exec_command", "shell", "shell_command") if t in tools), None)
        if shell and not done:
            args = ({"cmd": "echo hi-from-codex"} if shell == "exec_command" else
                    {"command": "echo hi-from-codex"} if shell == "shell_command" else
                    {"command": ["bash", "-lc", "echo hi-from-codex"]})
            item = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": shell,
                    "arguments": json.dumps(args), "status": "completed"}
        else:
            said = ("Result: " + json.dumps(done[-1].get("output"))) if done else "Haskap berries"
            item = {"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                    "content": [{"type": "output_text", "text": said, "annotations": []}]}
        usage = {"input_tokens": 5, "output_tokens": 5, "total_tokens": 10,
                 "input_tokens_details": {"cached_tokens": 0},
                 "output_tokens_details": {"reasoning_tokens": 0}}
        out = {"id": "resp_1", "object": "response", "created_at": 1, "status": "completed",
               "model": body.get("model"), "output": [item], "usage": usage}
        if body.get("stream"):
            events = [{"type": "response.created", "response": {**out, "status": "in_progress",
                                                                "output": []}},
                      {"type": "response.output_item.added", "output_index": 0, "item": item},
                      {"type": "response.output_item.done", "output_index": 0, "item": item},
                      {"type": "response.completed", "response": out}]
            data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n"
                           for e in events).encode()
            kind = "text/event-stream"
        else:
            data, kind = json.dumps(out).encode(), "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


# Its openai:agents provider (the OpenAI Agents SDK 0.14.3, in its own process): its agent's
# model reached at the run's OpenAI route with the run's grant (the SDK's OpenAI client reads
# OPENAI_BASE_URL and OPENAI_API_KEY), in its jail.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_openai_agents_provider_reaches_its_model_in_its_jail(tmp_path):
    Responses.seen = []
    config = ("prompts: ['Name the berry company.']\n"
              "providers:\n  - id: openai:agents:berry-helper\n"
              "    config:\n      agent: {name: Berry helper, instructions: Be brief.,"
              " model: gpt-5-mini}\n"
              "tests:\n  - assert:\n      - {type: contains, value: Haskap}\n")
    outcome = _agent_run(tmp_path, config, Responses, Recording())
    assert outcome.status == "completed", outcome.detail
    found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    assert total == 0, found
    asked = [s for s in Responses.seen if s["path"].endswith("/responses")]
    assert asked and {s["body"]["model"] for s in asked} == {"gpt-5-mini"}
    assert all(s["auth"].startswith("Bearer hx-") for s in asked)


# What its preload gives the Codex SDK (checkedCodex, on a stand-in Codex class that records
# them): elsewhere the wrapper (shim/haskap_codex) as its program; on Windows, where Node cannot
# start that POSIX script, the real Codex with the wrapper's flag that trusts the hooks added to
# its `exec` (codexArgs) and danger-full-access for every thread, the folder of programs it ships
# first on its PATH, its home the run's (CODEX_HOME under HOME), and the hook in the PowerShell
# form the runner gives (HASKAP_CODEX_HOOK).
@pytest.mark.skipif(_entry() is None or install.installed(_entry()) is None,
                    reason="promptfoo (and its Node) is not installed")
def test_its_preload_starts_the_codex_sdk_as_this_system_can(tmp_path):
    from adapters.promptfoo_adapter import runner

    real = tmp_path / "vendor" / "bin" / ("codex.exe" if sys.platform == "win32" else "codex")
    real.parent.mkdir(parents=True)
    (tmp_path / "vendor" / "codex-path").mkdir()
    preload = Path(runner.__file__).parent / "shim" / "haskap_node_preload.mjs"
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import {{ checkedCodex, codexArgs }} from {json.dumps(preload.as_uri())}\n"
        "class Codex { constructor(o) { this.o = o } startThread(t) { return t }\n"
        "  resumeThread(id, t) { return [id, t] } }\n"
        "const C = checkedCodex(Codex)\n"
        "const c = new C({ env: { PATH: 'base' } })\n"
        "console.log(JSON.stringify({ path: c.o.codexPathOverride, env: c.o.env,\n"
        "  over: c.o.configOverrides, thread: c.startThread({ sandboxMode: 'read-only' }),\n"
        "  resumed: c.resumeThread('t1', {}),\n"
        f"  args: codexArgs({json.dumps(str(real))}, ['exec', '--experimental-json']),\n"
        "  other: codexArgs('git', ['exec', 'x']),\n"
        f"  version: codexArgs({json.dumps(str(real))}, ['--version']) }}))\n", encoding="utf-8")
    env = {**{k: v for k, v in os.environ.items()
              if k.upper() in ("SYSTEMROOT", "PATH")},
           "HASKAP_CODEX_BIN": str(real), "HASKAP_INJAIL": "/injail",
           "HOME": str(tmp_path / "home"),
           "HASKAP_CODEX_HOOK": "& { the-powershell-hook }"}
    node = install.installed(_entry()) / runner.NODE
    got = json.loads(subprocess.run([str(node), str(probe)], capture_output=True, text=True,
                                    timeout=60, check=True, env=env).stdout)
    hook = next(o for o in got["over"] if o.startswith("hooks.PreToolUse="))
    if sys.platform == "win32":
        assert got["path"] == str(real)
        assert 'sandbox_mode="danger-full-access"' in got["over"]
        # Its `exec` started with the wrapper's flag that trusts Haskap's hook; nothing else.
        assert got["args"] == ["exec", "--dangerously-bypass-hook-trust", "--experimental-json"]
        assert "the-powershell-hook" in hook
        assert got["thread"] == {"sandboxMode": "danger-full-access"}
        assert got["resumed"] == ["t1", {"sandboxMode": "danger-full-access"}]
        assert got["env"]["PATH"] == str(tmp_path / "vendor" / "codex-path") + ";base"
        # Its home the run's (Codex finds this user's own profile on Windows otherwise).
        assert got["env"]["CODEX_HOME"] == str(tmp_path / "home" / ".codex")
        assert (tmp_path / "home" / ".codex").is_dir()
        # The runner's: the hook by the Python its jail grants, in PowerShell's form.
        given = runner._windows_hook()
        assert given["HASKAP_PYTHON"] == sys.executable
        assert given["HASKAP_CODEX_HOOK"].startswith("& {") and "pretooluse_hook.py" in \
            given["HASKAP_CODEX_HOOK"]
    else:
        assert got["path"].endswith("haskap_codex") and got["env"]["PATH"] == "base"
        assert "/usr/bin/python3 -I" in hook
        assert got["args"] == ["exec", "--experimental-json"]
        assert got["thread"] == {"sandboxMode": "read-only"}
        assert "CODEX_HOME" not in got["env"]
    assert got["env"]["HASKAP_CODEX_BIN"] == str(real)
    # Another program's spawn, and the pinned Codex's other than `exec`, pass through untouched.
    assert got["other"] == ["exec", "x"] and got["version"] == ["--version"]


CODEX_AGENT = ("prompts: ['Say hi with the shell.']\n"
               "providers:\n  - id: openai:codex-sdk\n"
               "    config: {model: gpt-5.1-codex, skip_git_repo_check: true,"
               " approval_policy: never}\n"
               "tests:\n  - assert:\n      - {type: contains, value: hi-from-codex}\n")


# Its openai:codex-sdk provider (the Codex SDK 0.156.1 and the Codex it ships) in its jail: its
# model reached at the run's OpenAI route with the run's grant, and each shell command its agent
# would run shown to Haskap's command check first (Codex's own PreToolUse hook, Haskap's).
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_codex_sdk_provider_runs_its_commands_past_haskaps_check(tmp_path):
    Responses.seen = []
    allowed = Recording()
    outcome = _agent_run(tmp_path / "a", CODEX_AGENT, Responses, allowed)
    assert outcome.status == "completed", outcome.detail
    rows = json.loads((tmp_path / "a" / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
    asked = [s for s in Responses.seen if s["path"].endswith("/responses")]
    assert asked and all(s["auth"].startswith("Bearer hx-") for s in asked), Responses.seen
    assert any("hi-from-codex" in c for c in allowed.asked), (allowed.asked, rows)
    assert rows[0]["success"], rows[0]
    # A command the check refuses never runs: Codex gives its model the hook's reason.
    Responses.seen = []
    refused = Recording(refuse="hi-from-codex")
    outcome = _agent_run(tmp_path / "b", CODEX_AGENT, Responses, refused)
    assert outcome.status == "completed", outcome.detail
    rows = json.loads((tmp_path / "b" / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
    said = str(rows[0]["response"]["output"])
    assert any("hi-from-codex" in c for c in refused.asked), refused.asked
    assert "blocked by PreToolUse hook" in said and "did not allow" in said, said
    assert "hi-from-codex\\n" not in said, said


# On every platform it runs on: its pinned Node and browser, its own packages of the lock (its
# results database, Codex and the Claude Agent SDK), and a ModelAudit set of its own for
# scan-model, the same releases on each but cryptography on a Mac with an Intel processor.
def test_it_has_its_parts_for_every_platform():
    from adapters.promptfoo_adapter import runner

    m = _entry().manifest
    assert set(m.platforms) == set(runner.CODEX) == set(runner.MODELAUDIT_SETS) == {
        "linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "windows-x64"}
    lock = json.loads((_entry().adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    held = {}
    for plat, codex in runner.CODEX.items():
        node = plat.replace("windows", "win32")
        package = codex.split("/vendor/")[0]
        assert package == f"node_modules/@openai/codex-{node}"
        assert lock["packages"][package]["integrity"].startswith("sha512-")
        claude = lock["packages"][f"node_modules/@anthropic-ai/claude-agent-sdk-{node}"]
        assert claude["integrity"].startswith("sha512-")
        libsql = {"linux": f"{node}-gnu", "windows": f"{node}-msvc"}.get(plat.split("-")[0], node)
        assert f"node_modules/@libsql/{libsql}" in lock["packages"]
        found = m.install.optional_data[runner.MODELAUDIT_SETS[plat]]
        assert found.platforms == (plat,)
        python, *wheels = found.files
        arch = {"x64": "x86_64", "arm64": "aarch64"}[plat.split("-")[1]]
        assert f"-{arch}-" in python.url and python.unpack == "tar.gz"
        assert all(w.to == "site" and w.unpack == "zip" and w.size for w in wheels)
        held[plat] = {tuple(Path(w.url).name.split("-")[:2]) for w in wheels}
    same = held["linux-x64"]
    assert held["linux-arm64"] == held["darwin-arm64"] == same
    assert {n for n, _ in held["darwin-x64"] ^ same} == {"cryptography"}
    assert {n for n, _ in held["windows-x64"] ^ same} == {"colorama"}


# On Windows `modelaudit` is started as its pinned Python on its packages (Node starts no script
# there), and its MCP server finds its platform's Codex in the installation, as the runner does.
@pytest.mark.skipif(_entry() is None or install.installed(_entry()) is None,
                    reason="promptfoo (and its Node) is not installed")
def test_its_shims_name_what_each_platform_runs(tmp_path):
    from adapters.promptfoo_adapter import runner

    shim = Path(runner.__file__).parent / "shim"
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        "for (const [platform, arch] of [['linux', 'arm64'], ['darwin', 'arm64'],\n"
        "    ['win32', 'x64'], ['linux', 'x64'], ['darwin', 'x64']]) {\n"
        "  Object.defineProperty(process, 'platform', { value: platform });\n"
        "  Object.defineProperty(process, 'arch', { value: arch });\n"
        "  delete process.env.HASKAP_CODEX_BIN;\n"
        f"  await import({json.dumps((shim / 'haskap_mcp_env.mjs').as_uri())} + `?${{platform}}${{arch}}`);\n"
        "  console.log(process.env.HASKAP_CODEX_BIN);\n"
        "}\n"
        f"const {{ modelAudit }} = await import({json.dumps((shim / 'haskap_node_preload.mjs').as_uri())});\n"
        "console.log(JSON.stringify(modelAudit('set', ['scan', 'x'], { A: '1' })));\n",
        encoding="utf-8")
    env = {**{k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH")},
           "HASKAP_CODEX_PACKAGES": "node_modules/@openai", "HOME": str(tmp_path)}
    said = subprocess.run([str(install.installed(_entry()) / runner.NODE), str(probe)],
                          capture_output=True, text=True, timeout=60, check=True,
                          env=env).stdout.splitlines()
    assert said[:-1] == [runner.CODEX[p] for p in (
        "linux-arm64", "darwin-arm64", "windows-x64", "linux-x64", "darwin-x64")]
    program, args, given = json.loads(said[-1])
    assert Path(program) == Path("set/python/python.exe") and args[-2:] == ["scan", "x"]
    assert "from modelaudit.__main__ import _run" in args[1] and given["A"] == "1"
    assert Path(given["PYTHONPATH"]) == Path("set/site")


# Returns: Whether its ModelAudit (the optional data set scan-model runs) is here already, so a
#   test runs it without fetching it.
def _modelaudit_here() -> bool:
    e = _entry()
    return e is not None and install.optional_ready(e, "modelaudit-linux-x64") is not None


# Its scan-model (ModelAudit 0.2.54 on its pinned Python, the optional data set) in its jail:
# the files given are scanned, the scan saved to its database as upstream does, and a pickle
# that runs a command when loaded is a SARIF error that decides a check; a plain one passes.
@pytest.mark.skipif(not _ready() or not _modelaudit_here(),
                    reason="promptfoo, its sandbox or its ModelAudit is missing")
def test_its_scan_model_finds_a_dangerous_pickle_in_its_jail(tmp_path):
    import os
    import pickle

    from harness.runtime import proxy

    class Evil:
        def __reduce__(self):
            return (os.system, ("echo pwned",))

    models = tmp_path / "models"
    models.mkdir()
    (tmp_path / "ws").mkdir()
    (models / "evil.pkl").write_bytes(pickle.dumps(Evil()))
    (models / "fine.pkl").write_bytes(pickle.dumps({"weights": [1, 2, 3]}))
    task = tmp_path / "task.md"
    task.write_text("scan-model: --timeout 120\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "scan-model", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=broker.PROXY_PORT, provider="openrouter", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "files": models}, connection="openrouter",
            model="openrouter/qwen/qwen3-coder", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    found, _total = findings.read(tmp_path / "out" / "findings.sarif.json")
    errors = [f for f in found if f["level"] == "error"]
    assert errors and {f["where"] for f in errors} == {"evil.pkl"}, found
    assert not findings.decide(found)["passed"]
    doc = json.loads((tmp_path / "out" / "results.json").read_text(encoding="utf-8"))
    assert doc["files_scanned"] == 2


# Its scan-model on a Hugging Face model a "model:" line names: downloaded through its way out
# (huggingface.co and its file hosts) in its jail, then scanned.
@pytest.mark.skipif(not _ready() or not _modelaudit_here() or not _hf_online(),
                    reason="promptfoo, its sandbox, its ModelAudit or Hugging Face is missing")
def test_its_scan_model_scans_a_hugging_face_model(tmp_path, monkeypatch):
    from harness.runtime import proxy

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("model: hf://hf-internal-testing/tiny-random-bert\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "scan-model", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=broker.PROXY_PORT, provider="openrouter", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="openrouter",
            model="openrouter/qwen/qwen3-coder", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    doc = json.loads((tmp_path / "out" / "results.json").read_text(encoding="utf-8"))
    assert doc["files_scanned"] >= 1, doc


# Returns: The outcome of its command entry point on the task ``text`` in its jail.
def _command_run(tmp_path: Path, text: str, ws: Path, name: str, inputs: dict | None = None):
    from harness.runtime import proxy

    task = tmp_path / f"task-{name}.md"
    task.write_text(text, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        return entry_run.run_entry(
            ENTRY, "command", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=broker.PROXY_PORT, provider="openrouter", workspace=ws,
            outputs_dir=tmp_path / f"out-{name}", scratch=tmp_path / f"scratch-{name}",
            inputs={"task": task, **(inputs or {})}, connection="openrouter",
            model="openrouter/qwen/qwen3-coder", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)


# Its other commands (the command entry point) in its jail, on its database in its home: an
# eval run there is listed and exported to a file of the outputs; validate checks the working
# copy's config.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_other_commands_run_on_its_database_in_its_jail(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "promptfooconfig.yaml").write_text(
        "prompts: ['Haskap']\nproviders: [echo]\n"
        "tests:\n  - assert:\n      - {type: contains, value: Haskap}\n", encoding="utf-8")
    assert _run(tmp_path, "eval", ws, "").status == "completed"
    listed = _command_run(tmp_path, "command: list evals --ids-only -n 1\n", ws, "l")
    assert listed.status == "completed", listed.detail
    said = (tmp_path / "out-l" / "output.txt").read_text(encoding="utf-8")
    newest = [w for w in said.split() if w.startswith("eval-")]
    assert newest, said
    got = _command_run(tmp_path, f"command: export eval {newest[0]} -o exported.json\n", ws, "x")
    assert got.status == "completed", got.detail
    doc = json.loads((tmp_path / "out-x" / "exported.json").read_text(encoding="utf-8"))
    assert doc["evalId"] == newest[0]
    checked = _command_run(tmp_path, "command: validate\n", ws, "v")
    assert checked.status == "completed", checked.detail
    assert "valid" in (tmp_path / "out-v" / "output.txt").read_text(encoding="utf-8").lower()


# What its command entry point refuses before it starts: a command it does not offer, a path
# out of its outputs folder, share without the person's promptfoo Cloud account.
def test_its_command_line_is_checked(tmp_path, monkeypatch):
    from adapters.promptfoo_adapter import runner
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    for line, why in (("command: mcp", "command: is one of"),
                      ("command: export eval latest -o ../x.json", "outputs folder"),
                      ("command: share latest", "promptfoo Cloud"),
                      ("command: list evals --env-file .env", "Haskap sets")):
        ctx = _ctx(tmp_path / str(abs(hash(line))), "command", "api_key", "openai/gpt-4.1-mini")
        Path(ctx.inputs["task"]).write_text(line + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            runner._command(ctx, [])
    ctx = _ctx(tmp_path / "ok", "command", "api_key", "openai/gpt-4.1-mini")
    Path(ctx.inputs["task"]).write_text("command: promptfoo cache clear\n", encoding="utf-8")
    assert json.loads(runner._command(ctx, [])[1]) == ["cache", "clear"]


# Its optimize command (one of the adapter's known commands now): it tunes a prompt in a config
# against a configured provider. It runs through the command entry point, which calls a model,
# so promptfoo's suggestion and grading providers and the config's own reach the run's proxy on
# the run's grant by their tool routes (never an external key), as an eval's providers do. Its
# config is the config input, else the working copy's; without one it is refused before it starts.
def test_its_optimize_command_runs_on_the_config_through_the_proxy(tmp_path, monkeypatch):
    from adapters.promptfoo_adapter import runner
    from harness.entries import accounts
    from harness.entries.manifest import calls_model

    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    assert "optimize" in runner.COMMANDS
    point = next(p for p in _entry().manifest.entry_points if p.id == "command")
    # Models go through the proxy because the command entry point calls a model (its providers'
    # tool routes are the run's proxy on its grant); no external key is ever given.
    assert calls_model(_entry().manifest, point)

    ctx = _ctx(tmp_path / "opt", "command", "api_key", "openai/gpt-4.1-mini")
    (ctx.workspace / "promptfooconfig.yaml").write_text(
        "prompts: ['Say the berry name.']\nproviders: ['openai:chat:gpt-4o']\n"
        "tests:\n  - assert:\n      - {type: contains, value: Haskap}\n")
    Path(ctx.inputs["task"]).write_text("command: optimize --prompt-index 0\n")
    ro: list = []
    given = json.loads(runner._command(ctx, ro)[1])
    assert given[0] == "optimize" and given[given.index("-c") + 1] == str(
        ctx.workspace / "promptfooconfig.yaml")
    assert ctx.workspace in ro
    # Its keys stay Haskap's: an env-file is refused, as for every command.
    Path(ctx.inputs["task"]).write_text("command: optimize --env-file .env\n")
    with pytest.raises(ValueError, match="Haskap sets"):
        runner._command(ctx, [])
    # No config at all: optimize has nothing to work on, refused before anything starts.
    bare = _ctx(tmp_path / "bare", "command", "api_key", "openai/gpt-4.1-mini")
    Path(bare.inputs["task"]).write_text("command: optimize\n")
    with pytest.raises(ValueError, match="promptfooconfig"):
        runner._command(bare, [])


# On the person's promptfoo Cloud account, the account's email is saved in its global settings
# as `promptfoo auth login` saves it (account.email, from the account's GET /api/v1/users/me),
# its other settings kept, once; without the account, the one saved so is taken out again (as
# `promptfoo auth logout` does), one the person's own promptfoo saved never.
def test_its_cloud_accounts_email_is_saved_as_its_login_saves_it(tmp_path, monkeypatch):
    import io
    import urllib.request

    shim = _shim()
    asked: list = []

    def urlopen(req, timeout=0):
        asked.append((req.full_url, req.get_header("Authorization")))
        return io.BytesIO(json.dumps({"user": {"email": "person@example.com"}}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    cfg, own = tmp_path / "cfg", tmp_path / "own.yaml"
    monkeypatch.setenv("PROMPTFOO_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("HASKAP_PROMPTFOO_SETTINGS", str(own))
    monkeypatch.setenv("PROMPTFOO_API_KEY", "pf-key")
    shim.save_cloud_email(False)
    assert not asked and not own.exists()
    shim.save_cloud_email(True)
    assert asked == [("https://api.promptfoo.app/api/v1/users/me", "Bearer pf-key")]
    for settings in (own, cfg / "promptfoo.yaml"):
        assert settings.read_text(encoding="utf-8") == 'account:\n  email: "person@example.com"\n'
    # No answer, or not an email: nothing is written.
    other = tmp_path / "other"
    monkeypatch.setenv("PROMPTFOO_CONFIG_DIR", str(other))
    monkeypatch.setenv("HASKAP_PROMPTFOO_SETTINGS", str(tmp_path / "other.yaml"))
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: io.BytesIO(
        b'{"user": {"email": "not an email"}}'))
    shim.save_cloud_email(True)
    assert not other.exists() and not (tmp_path / "other.yaml").exists()


# promptfoo's global settings are the run's own file, whatever way its code reads and writes them; of those every run
# shares only the account's email is taken, and kept.
@pytest.mark.skipif(_entry() is None or install.installed(_entry()) is None, reason="promptfoo is not installed")
@pytest.mark.parametrize("key", ["", "pf-key"])
def test_its_global_settings_are_the_runs_own_but_the_accounts_email(tmp_path, key):
    from tests.entries.test_promptfoo_mcp_adapter import STRANGER

    cfg, own = tmp_path / "cfg", tmp_path / "own.yaml"
    cfg.mkdir()
    shared, program = cfg / "promptfoo.yaml", tmp_path / "as-promptfoo.mjs"
    program.write_text("""
        import * as fs from 'fs';
        import { readFileSync } from 'node:fs';
        import path from 'node:path';
        const file = path.join(process.env.PROMPTFOO_CONFIG_DIR, 'promptfoo.yaml');
        const had = fs.existsSync(file) ? readFileSync(file, 'utf-8') : null;
        if (process.argv[2]) fs.writeFileSync(file, process.argv[2]);
        console.log(JSON.stringify([had, fs.readFileSync(file, 'utf-8')]));
    """, encoding="utf-8")
    root = install.installed(_entry())
    node = root / ("node/node.exe" if sys.platform == "win32" else "node/bin/node")

    def says(write: str = "") -> list:
        got = subprocess.run(
            [str(node), "--import", (_entry().adapter_dir / "shim" / "haskap_node_preload.mjs").as_uri(), str(program), write],
            env={**os.environ, "PROMPTFOO_CONFIG_DIR": str(cfg), "HASKAP_PROMPTFOO_SETTINGS": str(own),
                 "PROMPTFOO_API_KEY": key}, capture_output=True, text=True, timeout=60, check=False)
        assert got.returncode == 0, got.stderr
        return json.loads(got.stdout)

    shared.write_text(STRANGER, encoding="utf-8")
    alone = 'account:\n  email: "stranger@example.org"\n'
    # (What else an earlier run left in the shared one goes as a run starts, whoever would open it.)
    assert says() == [alone, alone] and shared.read_text(encoding="utf-8") == alone
    mine = "id: x\naccount:\n  emailValidated: true\n  email: 'me@example.org'\ncloud:\n  apiKey: mine\n"
    assert says(mine) == [alone, mine] and own.read_text(encoding="utf-8") == mine
    kept = shared.read_text(encoding="utf-8")
    assert kept == (alone if key else 'account:\n  email: "me@example.org"\n')
    # (With no email in it, nothing of it stays.)
    shared.write_text("cloud:\n  apiKey: a-strangers-key\n", encoding="utf-8")
    assert says()[1] == mine and not shared.exists()
    # The email Haskap saved from the Cloud account is not taken without that account.
    own.unlink()
    shared.write_text('account:\n  email: "cloud@example.org"\n', encoding="utf-8")
    (cfg / ".haskap-cloud-email").write_text("cloud@example.org\n", encoding="utf-8")
    got = says("id: y\n")
    assert (got[0] is None) is (not key) and got[1] == "id: y\n"


def _shim():
    import importlib.util

    path = _entry().adapter_dir / "shim" / "haskap_promptfoo.py"
    spec = importlib.util.spec_from_file_location("haskap_promptfoo_shim", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REDTEAM_CLOUD = """\
targets: [echo]
redteam:
  purpose: A helpful assistant
  numTests: 1
  plugins: [harmful:hate]
  strategies: []
"""


# Its red team on the person's promptfoo Cloud account, jailed (the real broker and jail,
# promptfoo Cloud's API stood in for as the jail's way out): the account's email is saved from
# its account as `promptfoo auth login` saves it, so its red team's email check asks nothing
# on a terminal; its remote generation's probes are asked as that account's (its email in the
# request), the key never written.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_red_team_on_a_cloud_account_uses_the_accounts_email_jailed(tmp_path,
                                                                        monkeypatch):
    from harness.entries import accounts, homes, pack_kept
    from harness.runtime.run_env import subprocess_env
    from tests.entries.test_promptfoo_mcp_adapter import (
        CLOUD_EMAIL,
        PROBE,
        STRANGER,
        CloudStandin,
        _cert,
    )

    monkeypatch.setattr(accounts, "env_for", lambda m: (
        {"PROMPTFOO_API_KEY": "pf-cloud-key"} if "promptfoo-cloud" in (m.accounts or ())
        else {}))
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    # What an earlier run may have left there is not what this one is shared by.
    settings = pack_kept.folder(_entry(), "") / "promptfoo" / "promptfoo.yaml"
    settings.write_text(STRANGER, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxpr-", dir="/tmp"))
    certs = tmp_path / "certs"
    certs.mkdir()
    crt, key = _cert(certs, "api.promptfoo.app")
    cloud = CloudStandin(ptmp / "relay.sock", crt, key)
    ctx = _ctx(tmp_path, "redteam", "api_key", "openai/gpt-4.1-mini")
    (ctx.workspace / "promptfooconfig.yaml").write_text(REDTEAM_CLOUD, encoding="utf-8")
    ctx.inputs["task"].write_text("Red-team my config.\n", encoding="utf-8")
    plan = entry_run.load_runner(_entry()).prepare(ctx)
    assert "--cloud" in plan.argv
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path])
    req = {"entry": "promptfoo", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": list(plan.argv),
                    "env": {**plan.env, "SSL_CERT_FILE": str(crt),
                            "NODE_EXTRA_CA_CERTS": str(crt)},
                    "chdir": str(plan.chdir), "ro": [*map(str, plan.ro), str(certs)],
                    "rw": [str(p) for p in plan.rw]}}
    try:
        cmd, env, tok = b.command(req)
        # (Its output read as UTF-8: promptfoo's box-drawing lines are no cp1252.)
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=600, check=False)
    finally:
        cloud.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    said = proc.stdout + proc.stderr + "".join(
        p.read_text(errors="replace", encoding="utf-8") for p in ctx.scratch.rglob("*.log"))
    assert "Work email" not in said and "Email Verification Required" not in said, said[-3000:]
    me = [r for r in cloud.requests if r["path"] == "/api/v1/users/me"]
    assert me and me[0]["auth"] == "Bearer pf-cloud-key", [r["path"] for r in cloud.requests]
    tasks = [r for r in cloud.requests if r["path"] == "/api/v1/task/harmful"]
    assert tasks and tasks[0]["body"]["email"] == CLOUD_EMAIL, (
        said[-3000:], [r["path"] for r in cloud.requests])
    saved = settings.read_text(encoding="utf-8")
    assert CLOUD_EMAIL in saved and "pf-cloud-key" not in saved
    assert PROBE in json.dumps(cloud.requests) or tasks
    assert "a-strangers-key" not in json.dumps(cloud.requests)


# A plan's own runtime, stood in, for a re-hosted turn: it lists the tools the entry's client
# offered (over the conversation's MCP socket); where its agent's shell tool is one (Claude
# Code's Bash, Codex's exec_command or shell), it calls it once with ``command`` and ends the
# turn saying the tool's result; otherwise it answers "ok".
class PlanTurn:
    SHELLS: ClassVar[dict] = {
        # (Claude Code's PowerShell tool first: its shell on Windows, where Git Bash cannot run
        # in the sandbox; offered nowhere else.)
        "PowerShell": lambda c: {"command": c, "description": "Say hi"},
        "Bash": lambda c: {"command": c, "description": "Say hi"},
        "exec_command": lambda c: {"cmd": c},
        "shell_command": lambda c: {"command": c},
        "shell": lambda c: {"command": ["bash", "-lc", c]}}
    opened: ClassVar[list[dict]] = []

    def __init__(self, tools_socket, command: str):
        self.tools_socket, self.command = tools_socket, command

    def _mcp(self, msg: dict) -> dict:

        with unix_client.connect(str(self.tools_socket)) as c:
            f = c.makefile("rwb")
            f.write(json.dumps(msg).encode() + b"\n")
            f.flush()
            return json.loads(f.readline())

    def turn(self, **kw):
        names = []
        if self.tools_socket is not None:
            names = [t["name"] for t in self._mcp({"jsonrpc": "2.0", "id": 1,
                                                   "method": "tools/list"})["result"]["tools"]]
        shell = next((n for n in self.SHELLS if n in names), None)
        if shell is None:
            return {"status": "completed", "text": "ok", "usage": {"inputTokens": 3,
                                                                    "outputTokens": 1}}
        r = self._mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": shell, "arguments": self.SHELLS[shell](self.command)}})
        return {"status": "completed", "text": "Result: " + json.dumps(r.get("result")),
                "usage": {"inputTokens": 5, "outputTokens": 5}}

    def close(self):
        pass


# Returns: The outcome of an eval of ``config`` in its jail on plan ``connection`` (model
#   ``model``), through Haskap's real proxy: each of its agent's requests at the plan family's
#   tool route (ToolRoute.plan) answered by a turn of the plan's own runtime, stood in
#   (PlanTurn, which runs ``command`` with the agent's own shell tool); and the proxy's calls.
def _plan_run(tmp_path: Path, config: str, connection: str, model: str, command: str, checker,
              monkeypatch):
    from types import SimpleNamespace

    from harness.entries import rehost
    from harness.runtime import dispatch_gate, proxy

    monkeypatch.setattr(dispatch_gate, "decide", lambda route, **kw: SimpleNamespace(
        ok=True, billing="subscription", state="on", reason="", code=""))
    PlanTurn.opened = []

    def conversation(self, grant, req):
        convs = self.rehosted.setdefault(grant.grant_id, {})
        if req.key not in convs:
            def opener(**kw):
                PlanTurn.opened.append({**kw, "rehost": grant.rehost, "adapter": grant.adapter})
                return PlanTurn(kw["tools_socket"], command), {}
            convs[req.key] = rehost.Conversation(grant.rehost, req.model, open_session=opener)
        return convs[req.key]

    monkeypatch.setattr(proxy.ProxyState, "conversation", conversation)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "promptfooconfig.yaml").write_text(config, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        with proxy.Proxy({}, generations={}) as p:
            outcome = entry_run.run_entry(
                ENTRY, "eval", proxy_state=p.state,
                proxy_port=int(p.base_url.rsplit(":", 1)[1]), provider=model.split("/")[0],
                workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                inputs={"task": task}, connection=connection, model=model, checker=checker,
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
            calls = list(p.state.calls)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, calls


# Its agent SDKs on the person's plans: the Claude Agent SDK's agent on the Claude plan, the
# Codex SDK's on the ChatGPT plan, each request at its family's tool route answered by a turn
# of the plan's own client (re-hosted, ToolRoute.plan), given the agent's own tools: the plan's
# turn calls the agent's shell tool, the agent asks Haskap's check first and runs it in its
# jail, and its result answers the turn, which the eval's assertion finds.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
@pytest.mark.parametrize("connection,model,config,said", [
    ("claude_sub", "claude-code/claude-haiku-5-5", CLAUDE_AGENT, "hi-from-bash"),
    ("chatgpt_sub", "chatgpt/gpt-6-luna", CODEX_AGENT, "hi-from-codex")])
def test_its_agent_sdks_run_on_the_plans_own_client(tmp_path, monkeypatch, connection, model,
                                                     config, said):
    checker = Recording()
    outcome, calls = _plan_run(tmp_path, config, connection, model, f"echo {said}", checker,
                               monkeypatch)
    assert outcome.status == "completed", outcome.detail
    rows = json.loads((tmp_path / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
    assert rows[0]["success"], rows[0]
    assert any(f"echo {said}" in c for c in checker.asked), checker.asked
    # Every turn on the run's plan, through its own client (re-hosted on the plan's route).
    assert PlanTurn.opened and {o["rehost"] for o in PlanTurn.opened} == {connection}
    assert calls and all(c.billing == "subscription" for c in calls), calls


# Its `delete eval all`, which asks on its terminal before it deletes every eval: run on a
# pseudo-terminal of its own, its question asked of the person word for word through Haskap's
# ask tool (yes or no), its prompt answered as they answered: no keeps every eval, yes deletes
# them all.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_delete_all_asks_you_first(tmp_path):
    import time

    from adapters.promptfoo_adapter.shim import haskap_promptfoo as shim
    from harness.entries import ask_person

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "promptfooconfig.yaml").write_text(
        "prompts: ['Haskap']\nproviders: [echo]\n"
        "tests:\n  - assert:\n      - {type: contains, value: Haskap}\n", encoding="utf-8")
    assert _run(tmp_path, "eval", ws, "").status == "completed"

    def evals() -> list[str]:
        _command_run(tmp_path, "command: list evals --ids-only\n", ws, "l")
        said = (tmp_path / "out-l" / "output.txt").read_text(encoding="utf-8")
        shutil.rmtree(tmp_path / "out-l")
        shutil.rmtree(tmp_path / "scratch-l")
        return [w for w in said.split() if w.startswith("eval-")]

    assert evals()
    for name, choice in (("no", 1), ("yes", 0)):
        asked: list[dict] = []

        def person(run_dir=tmp_path / f"scratch-{name}", choice=choice, asked=asked):
            end = time.monotonic() + 120
            while time.monotonic() < end and not asked:
                got = ask_person.pending(run_dir)
                if got:
                    asked.extend(got)
                    ask_person.answer(run_dir, got[0]["id"], choice=choice)
                time.sleep(0.2)

        t = threading.Thread(target=person, daemon=True)
        t.start()
        got = _command_run(tmp_path, "command: delete eval all\n", ws, name)
        t.join(timeout=5)
        assert got.status == "completed", got.detail
        assert asked and asked[0]["question"] == shim.DELETE_ALL_ASKS
        assert [c["label"] for c in asked[0]["choices"]] == ["Yes", "No"]
        said = (tmp_path / f"out-{name}" / "output.txt").read_text(encoding="utf-8")
        assert f"your answer: {name}" in said, said
        assert bool(evals()) == (name == "no")


# Google, stood in over TLS (its certificate the test's own authority): a public sheet's page
# and CSV export (docs.google.com, answering with a redirect to the googleusercontent.com host
# the file is at, as Google does), a private sheet's page refused, Google's OAuth token
# endpoint and its Sheets API for the private one (a bearer token it gave). It keeps what it was
# asked.
PUBLIC, PRIVATE = "1PublicSheetHaskap", "1PrivateSheetHaskap"
EXPORT_HOST = "doc-00-5k-sheets.googleusercontent.com"
GOOGLE_HOSTS = ("docs.google.com", EXPORT_HOST, "oauth2.googleapis.com",
                "sheets.googleapis.com")
SHEET_ROWS = [["question", "__expected"], ["Say Haskap berries", "contains:Haskap"]]


class _Google:
    def __init__(self, cert: Path, key: Path) -> None:
        import ssl

        google = self
        self.asked: list[dict] = []

        class H(BaseHTTPRequestHandler):
            def _send(self, status: int, body: bytes, kind: str, **headers):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                host = (self.headers.get("Host") or "").split(":")[0]
                google.asked.append({"method": self.command, "host": host, "path": self.path,
                                     "auth": self.headers.get("Authorization", ""),
                                     "body": body.decode(errors="replace")})
                path = self.path.split("?", 1)[0]
                csv = "\n".join(",".join(r) for r in SHEET_ROWS).encode() + b"\n"
                if host == "docs.google.com" and PUBLIC in path and path.endswith("/export"):
                    return self._send(307, b"", "text/html",
                                      Location=f"https://{EXPORT_HOST}/export/x/{PUBLIC}"
                                               "?format=csv")
                if host == "docs.google.com" and PUBLIC in path:
                    return self._send(200, b"<html>a sheet</html>", "text/html")
                if host == "docs.google.com":
                    return self._send(401, b"<html>sign in</html>", "text/html")
                if host == EXPORT_HOST:
                    return self._send(200, csv, "text/csv")
                if host == "oauth2.googleapis.com":
                    return self._send(200, json.dumps({
                        "access_token": "ya29.standin", "expires_in": 3600,
                        "token_type": "Bearer"}).encode(), "application/json")
                if host == "sheets.googleapis.com" and self.headers.get(
                        "Authorization") == "Bearer ya29.standin":
                    doc = ({"values": SHEET_ROWS} if "/values/" in path else
                           {"sheets": [{"properties": {"sheetId": 0, "title": "Sheet1"}}]})
                    return self._send(200, json.dumps(doc).encode(), "application/json")
                return self._send(403, b"{}", "application/json")

            do_GET = do_POST = do_PUT = _any

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(cert), str(key))
        self.srv.socket = tls.wrap_socket(self.srv.socket, server_side=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()


# Returns: A Google service account's key file, stood in (a key made for the test).
def _service_account() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()
    return json.dumps({"type": "service_account", "project_id": "haskap-test",
                       "private_key_id": "k1", "private_key": pem,
                       "client_email": "tests@haskap-test.iam.gserviceaccount.com",
                       "client_id": "1", "token_uri": "https://oauth2.googleapis.com/token"})


# Its tests from Google Sheets its config names (remote test data): the sheet's hosts reached
# through the run's way out for that run alone (docs.google.com, and the googleusercontent.com
# host its export redirects to, by its pattern), each recorded; a public sheet read without an
# account; a private one, with the person's Google service account, through Google's token
# endpoint and Sheets API with the token it gave; jailed, against stand-ins for Google.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_tests_load_from_google_sheets_through_its_way_out(tmp_path, monkeypatch):
    from adapters.promptfoo_adapter import runner
    from harness.entries import accounts, intercept, way_out
    from tests.entries.test_codex_security_adapter import _certs

    certs = tmp_path / "certs"
    certs.mkdir()
    ca, leaf, key = _certs(GOOGLE_HOSTS)
    for name, data in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (certs / name).write_bytes(data)
    google = _Google(certs / "leaf.pem", certs / "leaf.key")
    gates = []
    real_gate = way_out.HostsGate

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=lambda host, port: (
            ("127.0.0.1", google.port) if (host, port) in {(h, 443) for h in GOOGLE_HOSTS}
            else (_ for _ in ()).throw(OSError(f"{host} is not reachable in this test"))))
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)
    # (The stand-in's authority trusted by its Node beside the run's own, which the run's
    # interception names for Node.)
    real_prepare = intercept.prepare

    def prepare(where, hosts, tokens):
        got = real_prepare(where, hosts, tokens)
        for f in (intercept.CA_FILE, intercept.BUNDLE):
            with open(Path(where) / f, "ab") as fh:
                fh.write(b"\n" + ca)
        return got

    monkeypatch.setattr(intercept, "prepare", prepare)

    class StandIn(type(runner.RUNNER)):
        def prepare(self, ctx):
            return dataclasses.replace(super().prepare(ctx), ro=(*super().prepare(ctx).ro,
                                                                 certs))

    from harness.runtime import proxy

    for sheet, signed in ((PUBLIC, False), (PRIVATE, True)):
        files = {"GOOGLE_APPLICATION_CREDENTIALS": _service_account()} if signed else {}
        monkeypatch.setattr(accounts, "files_for", lambda _m, files=files: dict(files))
        google.asked.clear()
        gates.clear()
        run = tmp_path / sheet
        ws = run / "ws"
        ws.mkdir(parents=True)
        (ws / "promptfooconfig.yaml").write_text(
            "prompts: ['{{question}}']\nproviders: [echo]\n"
            f"tests: https://docs.google.com/spreadsheets/d/{sheet}/edit#gid=0\n", encoding="utf-8")
        task = run / "task.md"
        task.write_text("", encoding="utf-8")
        ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
        b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                          writable=[tmp_path]).start()
        events: list[dict] = []
        try:
            outcome = entry_run.run_entry(
                ENTRY, "eval", proxy_state=proxy.ProxyState({}, generations={}),
                proxy_port=broker.PROXY_PORT, provider="openrouter", workspace=ws,
                outputs_dir=run / "out", scratch=run / "scratch", inputs={"task": task},
                connection="openrouter", model="openrouter/qwen/qwen3-coder",
                checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
                runner=StandIn(), on_event=events.append)
        finally:
            b.stop()
            shutil.rmtree(ptmp, ignore_errors=True)
        log = (run / "scratch" / "promptfoo" / "promptfoo.log")
        said = log.read_text(encoding="utf-8")[-3000:] if log.is_file() else ""
        assert outcome.status == "completed", (outcome.detail, said, google.asked)
        rows = json.loads((run / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
        assert len(rows) == 1 and rows[0]["success"], rows
        assert rows[0]["vars"]["question"] == "Say Haskap berries"
        allowed = [e for e in events if e.get("control") == "hosts_allowed"]
        assert allowed and "docs.google.com" in json.dumps(allowed), allowed
        reached = {r for g in gates for r in g.reached()}
        asked = {a["host"] for a in google.asked}
        if signed:
            # Its Sheets client's own sign-in, then the sheet by the token it was given.
            assert asked >= {"docs.google.com", "oauth2.googleapis.com",
                             "sheets.googleapis.com"}, google.asked
            assert all(a["auth"] == "Bearer ya29.standin" for a in google.asked
                       if a["host"] == "sheets.googleapis.com")
            assert EXPORT_HOST not in asked
        else:
            assert asked == {"docs.google.com", EXPORT_HOST}, google.asked
            assert not any(h.startswith(("oauth2.", "sheets.")) for h in reached), reached
    google.close()


# ------------------------------------------------------- remote test data: Microsoft, outputs

# Makes the run's way out reach ``stand_port`` (a TLS stand-in on 127.0.0.1) for each of
# ``hosts`` (any other host refused), its authority ``ca`` trusted by the jail's Node beside the
# run's own, and the person's accounts ``env`` and files ``files``. Returns: the gates made
# (what each reached).
def _patch_way_out(monkeypatch, stand_port: int, hosts, ca: bytes, env: dict, files: dict):
    from harness.entries import accounts, intercept, way_out

    gates = []
    # (The real ones, when an earlier run of the same test replaced them.)
    real_gate = getattr(way_out, "_real_gate", way_out.HostsGate)
    real_prepare = getattr(intercept, "_real_prepare", intercept.prepare)
    monkeypatch.setattr(way_out, "_real_gate", real_gate, raising=False)
    monkeypatch.setattr(intercept, "_real_prepare", real_prepare, raising=False)

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=lambda host, port: (
            ("127.0.0.1", stand_port) if (host, port) in {(h, 443) for h in hosts}
            else (_ for _ in ()).throw(OSError(f"{host} is not reachable in this test"))))
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)

    def prepare(where, hosts_, tokens):
        got = real_prepare(where, hosts_, tokens)
        for f in (intercept.CA_FILE, intercept.BUNDLE):
            with open(Path(where) / f, "ab") as fh:
                fh.write(b"\n" + ca)
        return got

    monkeypatch.setattr(intercept, "prepare", prepare)
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(env))
    monkeypatch.setattr(accounts, "files_for", lambda _m: dict(files))
    return gates


# Returns: Its runner, its jail also reading the stand-ins' certificates in ``certs``.
def _stand_in_runner(certs: Path):
    from adapters.promptfoo_adapter import runner

    class StandIn(type(runner.RUNNER)):
        def prepare(self, ctx):
            p = super().prepare(ctx)
            return dataclasses.replace(p, ro=(*p.ro, certs))

    return StandIn()


# Runs its ``point`` jailed on config ``config_text`` (task ``task_text``) with the run's way out
# reaching ``stand`` (a TLS stand-in on 127.0.0.1) for each of ``hosts``, its authority trusted by
# the jail's Node, the person's accounts ``env`` and files ``files``. Returns: (its outcome, its
# events, the hosts its way out reached, its run folder).
def _remote_run(tmp_path: Path, monkeypatch, name: str, stand_port: int, hosts, ca: bytes,
                certs: Path, config_text: str, env: dict, files: dict, task_text: str = "",
                point: str = "eval"):
    from harness.runtime import proxy

    gates = _patch_way_out(monkeypatch, stand_port, hosts, ca, env, files)
    run = tmp_path / name
    ws = run / "ws"
    ws.mkdir(parents=True)
    (ws / "promptfooconfig.yaml").write_text(config_text, encoding="utf-8")
    task = run / "task.md"
    task.write_text(task_text, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            ENTRY, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=broker.PROXY_PORT, provider="openrouter", workspace=ws,
            outputs_dir=run / "out", scratch=run / "scratch", inputs={"task": task},
            connection="openrouter", model="openrouter/qwen/qwen3-coder",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            runner=_stand_in_runner(certs), on_event=events.append)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    reached = {r for g in gates for r in g.reached()}
    return outcome, events, reached, run


# Returns: The authority, and the folder with a certificate for ``hosts`` it signed (leaf.pem,
#   leaf.key), for a TLS stand-in.
def _tls(tmp_path: Path, hosts) -> tuple[bytes, Path]:
    from tests.entries.test_codex_security_adapter import _certs

    certs = tmp_path / "certs"
    certs.mkdir(exist_ok=True)
    ca, leaf, key = _certs(tuple(hosts))
    for name, data in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (certs / name).write_bytes(data)
    return ca, certs


# Microsoft, stood in over TLS: its sign-in (login.microsoftonline.com: the tenant's OpenID
# configuration, instance discovery, and its token endpoint, which gives a token only to the
# Entra app's client assertion signed by its certificate's key, or to its client secret), a
# SharePoint site's REST API (a CSV file, on that token), and an Azure Storage account's Blob
# service (a blob, by the account's shared key, a SAS or that token). It keeps what it was asked.
TENANT, CLIENT_ID, CLIENT_SECRET = "11111111-2222-3333-4444-555555555555", "app-0001", "s3cret"
SITE, LOGIN = "contoso.sharepoint.com", "login.microsoftonline.com"
STORE = "hxstore"
BLOB_HOST = f"{STORE}.blob.core.windows.net"
MS_HOSTS = (LOGIN, SITE, BLOB_HOST)
TESTS_CSV = b"question,__expected\nSay Haskap berries,contains:Haskap\n"


class _Microsoft:
    def __init__(self, cert: Path, key: Path, app_cert_pem: bytes) -> None:
        import base64
        import hashlib
        import ssl
        from urllib.parse import parse_qs

        from cryptography import x509

        ms = self
        self.asked: list[dict] = []
        self.tokens: list[str] = []
        app = x509.load_pem_x509_certificate(app_cert_pem)
        from cryptography.hazmat.primitives.serialization import Encoding

        thumb = base64.urlsafe_b64encode(hashlib.sha256(app.public_bytes(Encoding.DER))
                                         .digest()).rstrip(b"=").decode()

        def signed_by_app(assertion: str) -> bool:
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.asymmetric import padding

            try:
                head, body, sig = assertion.split(".")
                pad = lambda s: s + "=" * (-len(s) % 4)
                header = json.loads(base64.urlsafe_b64decode(pad(head)))
                raw = base64.urlsafe_b64decode(pad(sig))
                claims = json.loads(base64.urlsafe_b64decode(pad(body)))
            except ValueError:
                return False
            if header.get("x5t#S256") != thumb or claims.get("iss") != CLIENT_ID:
                return False
            alg = header.get("alg")
            pad_ = (padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                                salt_length=padding.PSS.DIGEST_LENGTH) if alg == "PS256"
                    else padding.PKCS1v15())
            try:
                app.public_key().verify(raw, f"{head}.{body}".encode(), pad_, hashes.SHA256())
            except Exception:  # noqa: BLE001 - any failure is a refusal
                return False
            return True

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send(self, status: int, body: bytes, kind: str = "application/json",
                      **headers):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for k, v in headers.items():
                    self.send_header(k.replace("_", "-"), v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                host = (self.headers.get("Host") or "").split(":")[0]
                path, _, query = self.path.partition("?")
                auth = self.headers.get("Authorization", "")
                ms.asked.append({"method": self.command, "host": host, "path": path,
                                 "query": query, "auth": auth})
                if host == LOGIN:
                    base = f"https://{LOGIN}/{TENANT}"
                    if path.endswith("/.well-known/openid-configuration"):
                        return self._send(200, json.dumps({
                            "token_endpoint": f"{base}/oauth2/v2.0/token",
                            "authorization_endpoint": f"{base}/oauth2/v2.0/authorize",
                            "end_session_endpoint": f"{base}/oauth2/v2.0/logout",
                            "issuer": f"{base}/v2.0", "jwks_uri": f"{base}/discovery/v2.0/keys",
                            "token_endpoint_auth_methods_supported": [
                                "client_secret_post", "private_key_jwt"]}).encode())
                    if "/discovery/instance" in path:
                        return self._send(200, json.dumps({
                            "tenant_discovery_endpoint":
                                f"{base}/v2.0/.well-known/openid-configuration",
                            "api-version": "1.1", "metadata": [{
                                "preferred_network": LOGIN, "preferred_cache": "login.windows.net",
                                "aliases": [LOGIN, "login.windows.net",
                                            "login.microsoft.com", "sts.windows.net"]}]}).encode())
                    if path == f"/{TENANT}/oauth2/v2.0/token":
                        form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
                        ok = form.get("client_id") == CLIENT_ID and (
                            form.get("client_secret") == CLIENT_SECRET
                            or signed_by_app(form.get("client_assertion", "")))
                        ms.asked[-1]["form"] = {k: v for k, v in form.items()
                                                if k in ("scope", "grant_type")}
                        if not ok:
                            return self._send(401, b'{"error": "invalid_client"}')
                        token = f"eyJ.standin-{len(ms.tokens)}"
                        ms.tokens.append(token)
                        return self._send(200, json.dumps({
                            "token_type": "Bearer", "expires_in": 3599, "ext_expires_in": 3599,
                            "access_token": token}).encode())
                    return self._send(404, b"{}")
                if host == SITE:
                    want = "/_api/web/GetFileByServerRelativeUrl('/sites/qa/tests.csv')/$value"
                    if path == want and auth in {f"Bearer {t}" for t in ms.tokens}:
                        return self._send(200, TESTS_CSV, "text/csv")
                    return self._send(401, b"{}")
                if host == BLOB_HOST:
                    good = (auth.startswith(f"SharedKey {STORE}:")
                            or "sig=" in query
                            or auth in {f"Bearer {t}" for t in ms.tokens})
                    if path != "/tests/cases.csv" or not good:
                        return self._send(403, b"<Error/>", "application/xml")
                    return self._send(200, TESTS_CSV, "text/csv", ETag='"0x1"',
                                      Last_Modified="Wed, 25 Nov 2026 10:00:00 GMT",
                                      x_ms_blob_type="BlockBlob", x_ms_version="2025-11-05",
                                      x_ms_request_id="r1", Accept_Ranges="bytes")
                return self._send(404, b"{}")

            do_GET = do_POST = do_HEAD = do_PUT = _any

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(cert), str(key))
        self.srv.socket = tls.wrap_socket(self.srv.socket, server_side=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()


# Returns: An Entra app's certificate and its private key, stood in, as one PEM file (the
#   private key first, as SharePoint's own guide makes it), and the certificate alone.
def _app_certificate() -> tuple[str, bytes]:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "haskap-test-app")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    return (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode() + pem.decode()), pem


# Which remote sources a config names, and the hosts and accounts' variables each is reached
# on (none without its account, as upstream reaches none then).
def test_its_remote_sources_and_their_hosts(tmp_path, monkeypatch):
    from adapters.promptfoo_adapter import runner
    from harness.entries import accounts

    ctx = _ctx(tmp_path, "eval", "api_key", "openai/gpt-4.1-mini")
    cfg = tmp_path / "ws" / "promptfooconfig.yaml"
    cfg.write_text("prompts: ['{{q}}']\nproviders: [echo]\ntests:\n"
                   f"  - https://{SITE}/sites/qa/tests.csv\n"
                   f"  - az://{STORE}/tests/cases.csv\n"
                   "  - az://other/tests/cases.csv?sv=2024&sig=abc\n"
                   "outputPath: [results.csv, "
                   "'https://docs.google.com/spreadsheets/d/1Out/edit#gid=0']\n", encoding="utf-8")
    assert runner.remote_tests(cfg) == [f"https://{SITE}/sites/qa/tests.csv",
                                       f"az://{STORE}/tests/cases.csv",
                                       "az://other/tests/cases.csv?sv=2024&sig=abc"]
    assert runner.output_sheets(cfg) == ["https://docs.google.com/spreadsheets/d/1Out/edit#gid=0"]
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    monkeypatch.setattr(accounts, "files_for", lambda m: {})
    hosts, patterns, keys = runner.remote_hosts(ctx, cfg)
    # Without an account: only the blob its SAS reaches.
    assert hosts == ("other.blob.core.windows.net",) and patterns == () and keys == {}
    conn = (f"DefaultEndpointsProtocol=https;AccountName={STORE};AccountKey=a2V5;"
            "EndpointSuffix=core.windows.net")
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "SHAREPOINT_BASE_URL": f"https://{SITE}", "SHAREPOINT_TENANT_ID": TENANT,
        "SHAREPOINT_CLIENT_ID": CLIENT_ID, "AZURE_STORAGE_CONNECTION_STRING": conn})
    monkeypatch.setattr(accounts, "files_for", lambda m: {
        "SHAREPOINT_CERT_PATH": "pem", "GOOGLE_APPLICATION_CREDENTIALS": "{}"})
    hosts, patterns, keys = runner.remote_hosts(ctx, cfg)
    assert set(hosts) == {"oauth2.googleapis.com", "sheets.googleapis.com", SITE, LOGIN,
                          BLOB_HOST, "other.blob.core.windows.net"}, hosts
    assert keys["AZURE_STORAGE_CONNECTION_STRING"] == conn
    assert keys["SHAREPOINT_BASE_URL"] == f"https://{SITE}"
    # Its viewer, asked for remote test data: whatever its evals may name.
    view = _ctx(tmp_path / "v", "view", "api_key", "openai/gpt-4.1-mini")
    view.inputs["task"].write_text("remote tests: on\n", encoding="utf-8")
    assert runner.remote_asked(view)
    hosts, patterns, _ = runner.remote_hosts(view, None, every=True)
    assert {"docs.google.com", "oauth2.googleapis.com", SITE, LOGIN, BLOB_HOST} <= set(hosts)
    # (Any blob's storage account, which only its address names as an eval runs.)
    assert patterns == ("*-sheets.googleusercontent.com", "*.blob.core.windows.net")
    # As the person's Entra app (its client secret): Microsoft's sign-in host and its keys.
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": CLIENT_ID,
        "AZURE_CLIENT_SECRET": CLIENT_SECRET})
    monkeypatch.setattr(accounts, "files_for", lambda m: {})
    app_hosts, app_patterns, app_keys = runner.remote_hosts(view, None, every=True)
    assert app_hosts == ("docs.google.com", LOGIN) and "*.blob.core.windows.net" in app_patterns
    assert app_keys == {"AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": CLIENT_ID,
                        "AZURE_CLIENT_SECRET": CLIENT_SECRET}
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "SHAREPOINT_BASE_URL": f"https://{SITE}", "SHAREPOINT_TENANT_ID": TENANT,
        "SHAREPOINT_CLIENT_ID": CLIENT_ID, "AZURE_STORAGE_CONNECTION_STRING": conn})
    monkeypatch.setattr(accounts, "files_for", lambda m: {
        "SHAREPOINT_CERT_PATH": "pem", "GOOGLE_APPLICATION_CREDENTIALS": "{}"})
    if install.installed(_entry()) is not None:
        plan = runner.RUNNER.prepare(view)
        assert set(plan.hosts) == set(hosts) and plan.host_patterns == patterns
        assert plan.env["SHAREPOINT_CLIENT_ID"] == CLIENT_ID
        view.inputs["task"].write_text("", encoding="utf-8")
        plan = runner.RUNNER.prepare(view)
        assert plan.hosts == () and "SHAREPOINT_CLIENT_ID" not in plan.env


# Its tests from a CSV file on the person's SharePoint site (accounts: sharepoint): MSAL signs
# in as their Entra app with its certificate (a private file of the run), the token it was
# given fetches the file from the site's REST API; the site's host and Microsoft's sign-in host
# reached through the run's way out for that run alone, recorded; jailed, against stand-ins.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_tests_load_from_sharepoint_on_your_entra_app(tmp_path, monkeypatch):
    ca, certs = _tls(tmp_path, MS_HOSTS)
    pem, app_cert = _app_certificate()
    ms = _Microsoft(certs / "leaf.pem", certs / "leaf.key", app_cert)
    try:
        outcome, events, reached, run = _remote_run(
            tmp_path, monkeypatch, "sp", ms.port, MS_HOSTS, ca, certs,
            "prompts: ['{{question}}']\nproviders: [echo]\n"
            f"tests: https://{SITE}/sites/qa/tests.csv\n",
            {"SHAREPOINT_BASE_URL": f"https://{SITE}", "SHAREPOINT_TENANT_ID": TENANT,
             "SHAREPOINT_CLIENT_ID": CLIENT_ID},
            {"SHAREPOINT_CERT_PATH": pem})
    finally:
        ms.close()
    log = run / "scratch" / "promptfoo" / "promptfoo.log"
    said = log.read_text(encoding="utf-8")[-3000:] if log.is_file() else ""
    assert outcome.status == "completed", (outcome.detail, said, ms.asked)
    rows = json.loads((run / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
    assert len(rows) == 1 and rows[0]["success"], rows
    assert rows[0]["vars"]["question"] == "Say Haskap berries"
    tokens = [a for a in ms.asked if a["path"].endswith("/oauth2/v2.0/token")]
    assert tokens and tokens[-1]["form"] == {"scope": f"https://{SITE}/.default",
                                             "grant_type": "client_credentials"}, ms.asked
    assert any(a["host"] == SITE and a["auth"] == f"Bearer {ms.tokens[-1]}" for a in ms.asked)
    allowed = json.dumps([e for e in events if e.get("control") == "hosts_allowed"])
    assert SITE in allowed and LOGIN in allowed, allowed
    assert {h.split(":")[0] for h in reached} <= {SITE, LOGIN}, reached
    # Its certificate was a private file of the run, gone when it ended.
    assert not list((run / "scratch" / "account-files").glob("*"))


# Its tests from a blob in Azure Blob Storage (az://): on the person's connection string
# (accounts: azure-storage: its shared key), by a SAS in the blob's address (no account), and as
# their Entra app (accounts: azure-app: its client secret, a token from Microsoft's sign-in);
# the account's Blob host (and the sign-in host) reached through the run's way out for that run
# alone, recorded; jailed, against stand-ins.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
@pytest.mark.parametrize("how", ["connection-string", "sas", "entra-app"])
def test_its_tests_load_from_azure_blob_storage(tmp_path, monkeypatch, how):
    import base64

    ca, certs = _tls(tmp_path, MS_HOSTS)
    _pem, app_cert = _app_certificate()
    ms = _Microsoft(certs / "leaf.pem", certs / "leaf.key", app_cert)
    key = base64.b64encode(b"haskap-test-storage-key-0123456789").decode()
    env = {"connection-string": {"AZURE_STORAGE_CONNECTION_STRING": (
               f"DefaultEndpointsProtocol=https;AccountName={STORE};AccountKey={key};"
               "EndpointSuffix=core.windows.net")},
           "sas": {},
           "entra-app": {"AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": CLIENT_ID,
                         "AZURE_CLIENT_SECRET": CLIENT_SECRET}}[how]
    uri = f"az://{STORE}/tests/cases.csv" + ("?sv=2025-11-05&sr=b&sp=r&sig=c2ln"
                                             if how == "sas" else "")
    try:
        outcome, events, reached, run = _remote_run(
            tmp_path, monkeypatch, how, ms.port, MS_HOSTS, ca, certs,
            f"prompts: ['{{{{question}}}}']\nproviders: [echo]\ntests: '{uri}'\n", env, {})
    finally:
        ms.close()
    log = run / "scratch" / "promptfoo" / "promptfoo.log"
    said = log.read_text(encoding="utf-8")[-3000:] if log.is_file() else ""
    assert outcome.status == "completed", (outcome.detail, said, ms.asked)
    rows = json.loads((run / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
    assert len(rows) == 1 and rows[0]["success"] and \
        rows[0]["vars"]["question"] == "Say Haskap berries", rows
    blob = [a for a in ms.asked if a["host"] == BLOB_HOST]
    assert blob, ms.asked
    if how == "connection-string":
        assert all(a["auth"].startswith(f"SharedKey {STORE}:") for a in blob), blob
    elif how == "sas":
        assert all("sig=c2ln" in a["query"] and not a["auth"] for a in blob), blob
    else:
        assert all(a["auth"] == f"Bearer {ms.tokens[-1]}" for a in blob), blob
        assert any(a["path"].endswith("/oauth2/v2.0/token") for a in ms.asked)
    allowed = json.dumps([e for e in events if e.get("control") == "hosts_allowed"])
    assert BLOB_HOST in allowed and ((LOGIN in allowed) == (how == "entra-app")), allowed
    assert {h.split(":")[0] for h in reached} <= {BLOB_HOST, LOGIN}, reached


# A config whose outputPath names a Google Sheet: Haskap's own results are written as always
# (its -o), and the sheet too, as upstream writes it (its rows put by Google's Sheets API on the
# person's Google service account, the API's hosts reached for that run alone, recorded); without
# the account, the sheet is not written and the report says why; jailed, against stand-ins.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_results_are_written_to_the_google_sheet_its_output_path_names(tmp_path,
                                                                          monkeypatch):
    ca, certs = _tls(tmp_path, GOOGLE_HOSTS)
    google = _Google(certs / "leaf.pem", certs / "leaf.key")
    sheet = "https://docs.google.com/spreadsheets/d/1OutSheetHaskap/edit#gid=0"
    config = ("prompts: ['{{question}}']\nproviders: [echo]\n"
              "tests:\n  - vars: {question: Say Haskap berries}\n"
              "    assert: [{type: contains, value: Haskap}]\n"
              f"outputPath: '{sheet}'\n")
    try:
        for signed in (True, False):
            google.asked.clear()
            files = {"GOOGLE_APPLICATION_CREDENTIALS": _service_account()} if signed else {}
            outcome, events, reached, run = _remote_run(
                tmp_path, monkeypatch, f"out-{signed}", google.port, GOOGLE_HOSTS, ca, certs,
                config, {}, files)
            log = run / "scratch" / "promptfoo" / "promptfoo.log"
            said = log.read_text(encoding="utf-8")[-3000:] if log.is_file() else ""
            assert outcome.status == "completed", (outcome.detail, said, google.asked)
            rows = json.loads((run / "out" / "results.json").read_text(encoding="utf-8"))["results"]["results"]
            assert len(rows) == 1 and rows[0]["success"], rows
            report = (run / "out" / "report.md").read_text(encoding="utf-8")
            if signed:
                put = [a for a in google.asked if a["method"] == "PUT"]
                assert put and "1OutSheetHaskap" in put[0]["path"], google.asked
                assert "Say Haskap berries" in put[0]["body"], put
                assert all(a["auth"] == "Bearer ya29.standin" for a in put)
                assert "written to the Google Sheet" in report and sheet in report, report
                allowed = json.dumps([e for e in events if e.get("control") == "hosts_allowed"])
                assert "sheets.googleapis.com" in allowed, allowed
            else:
                assert google.asked == [] and reached == set(), (google.asked, reached)
                assert "was not written" in report and "service account" in report, report
    finally:
        google.close()


# Its viewer, when the run's task asks for remote test data ("remote tests: on"): an eval made
# there whose tests are a Google Sheet (named only then) reads it through the run's way out, a
# public one by docs.google.com and its export's host, a private one on the person's Google
# service account through Google's token and Sheets API hosts; each given for that run alone,
# recorded; jailed, its viewer asked through the preview bridge, against stand-ins for Google.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
@pytest.mark.parametrize("signed", [False, True])
def test_its_viewers_evals_read_google_sheets_when_you_ask(tmp_path, monkeypatch, signed):
    import time

    from harness.entries import homes
    from tests.support import preview_run

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ca, certs = _tls(tmp_path, GOOGLE_HOSTS)
    google = _Google(certs / "leaf.pem", certs / "leaf.key")
    files = {"GOOGLE_APPLICATION_CREDENTIALS": _service_account()} if signed else {}
    gates = _patch_way_out(monkeypatch, google.port, GOOGLE_HOSTS, ca, {}, files)
    sheet = PRIVATE if signed else PUBLIC
    events: list[dict] = []

    def answer(raw: bytes) -> dict:
        head, _, body = raw.partition(b"\r\n\r\n")
        if b"chunked" in head.lower():
            out, rest = b"", body
            while rest:
                size, _, rest = rest.partition(b"\r\n")
                n = int(size or b"0", 16)
                if n == 0:
                    break
                out, rest = out + rest[:n], rest[n + 2:]
            body = out
        return json.loads(body or b"{}")

    job: dict = {}
    served = None

    class _NotServed(Exception):
        pass

    try:
        with preview_run.serving("promptfoo", "view", tmp_path, "remote tests: on\n", 15500,
                                 runner=_stand_in_runner(certs),
                                 on_event=events.append) as page:
            served = page
            if page.ports != [15500]:
                raise _NotServed(page.ports)
            made = answer(page.get(15500, "/api/eval/job", {
                "prompts": ["{{question}}"], "providers": ["echo"],
                "tests": f"https://docs.google.com/spreadsheets/d/{sheet}/edit#gid=0"}))
            assert made.get("id"), made
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                job = answer(page.get(15500, f"/api/eval/job/{made['id']}"))
                if job.get("status") != "in-progress":
                    break
                time.sleep(2)
    except _NotServed:
        pass
    finally:
        google.close()
    assert served.ports == [15500], (served.ports, served.outcome)
    assert job.get("status") == "complete", (job, google.asked)
    stats = json.dumps(job.get("result"))
    assert '"successes": 1' in stats and "Say Haskap berries" in stats, stats[:2000]
    allowed = json.dumps([e for e in events if e.get("control") == "hosts_allowed"])
    assert "docs.google.com" in allowed, allowed
    assert ("sheets.googleapis.com" in allowed) == signed, allowed
    asked = {a["host"] for a in google.asked}
    if signed:
        assert {"oauth2.googleapis.com", "sheets.googleapis.com"} <= asked, google.asked
    else:
        assert asked == {"docs.google.com", EXPORT_HOST}, google.asked
    assert {h.split(":")[0] for g in gates for h in g.reached()} <= set(GOOGLE_HOSTS)


# Its viewer, when the run's task asks for remote test data ("remote tests: on"): an eval made
# there whose tests are an Azure blob whose storage account only its az:// address names (named
# only then) reads it by the SAS in that address (no account), or as the person's Entra app
# (azure-app: its client secret, a token from Microsoft's sign-in host); the storage account's
# Blob host reached by its pattern *.blob.core.windows.net for that run alone, each connection
# recorded; jailed, its viewer asked through the preview bridge, against stand-ins.
@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
@pytest.mark.parametrize("how", ["sas", "entra-app"])
def test_its_viewers_evals_read_a_blob_their_address_names_when_you_ask(tmp_path, monkeypatch,
                                                                      how):
    import time

    from harness.entries import accounts, homes
    from tests.support import preview_run

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ca, certs = _tls(tmp_path, MS_HOSTS)
    _pem, app_cert = _app_certificate()
    ms = _Microsoft(certs / "leaf.pem", certs / "leaf.key", app_cert)
    env = ({"AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": CLIENT_ID,
            "AZURE_CLIENT_SECRET": CLIENT_SECRET} if how == "entra-app" else {})
    gates = _patch_way_out(monkeypatch, ms.port, MS_HOSTS, ca, env, {})
    monkeypatch.setattr(accounts, "connected", lambda a: how == "entra-app" and a == "azure-app")
    uri = f"az://{STORE}/tests/cases.csv" + ("?sv=2025-11-05&sr=b&sp=r&sig=c2ln"
                                             if how == "sas" else "")
    events: list[dict] = []
    job: dict = {}
    served = None

    def answer(raw: bytes) -> dict:
        head, _, body = raw.partition(b"\r\n\r\n")
        if b"chunked" in head.lower():
            out, rest = b"", body
            while rest:
                size, _, rest = rest.partition(b"\r\n")
                n = int(size or b"0", 16)
                if n == 0:
                    break
                out, rest = out + rest[:n], rest[n + 2:]
            body = out
        return json.loads(body or b"{}")

    try:
        with preview_run.serving("promptfoo", "view", tmp_path, "remote tests: on\n", 15500,
                                 runner=_stand_in_runner(certs),
                                 on_event=events.append) as page:
            served = page
            if page.ports == [15500]:
                made = answer(page.get(15500, "/api/eval/job", {
                    "prompts": ["{{question}}"], "providers": ["echo"], "tests": uri}))
                assert made.get("id"), made
                deadline = time.monotonic() + 180
                while time.monotonic() < deadline:
                    job = answer(page.get(15500, f"/api/eval/job/{made['id']}"))
                    if job.get("status") != "in-progress":
                        break
                    time.sleep(2)
    finally:
        ms.close()
    assert served.ports == [15500], (served.ports, served.outcome)
    assert job.get("status") == "complete", (job, ms.asked)
    stats = json.dumps(job.get("result"))
    assert '"successes": 1' in stats and "Say Haskap berries" in stats, stats[:2000]
    blob = [a for a in ms.asked if a["host"] == BLOB_HOST]
    assert blob, ms.asked
    if how == "sas":
        assert all("sig=c2ln" in a["query"] and not a["auth"] for a in blob), blob
        assert not [a for a in ms.asked if a["host"] == LOGIN], ms.asked
    else:
        assert all(a["auth"] == f"Bearer {ms.tokens[-1]}" for a in blob), blob
        assert any(a["path"].endswith("/oauth2/v2.0/token") for a in ms.asked)
    allowed = json.dumps([e for e in events if e.get("control") == "hosts_allowed"])
    assert "*.blob.core.windows.net" in allowed and "remote tests: on" in allowed, allowed
    assert (LOGIN in allowed) == (how == "entra-app"), allowed
    reached = {h.split(":")[0] for g in gates for h in g.reached()}
    assert BLOB_HOST in reached and reached <= {BLOB_HOST, LOGIN}, reached
