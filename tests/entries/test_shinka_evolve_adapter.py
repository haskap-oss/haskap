# tests/entries/test_shinka_evolve_adapter.py
# Purpose: ShinkaEvolve ("Improve a measured result") through its adapter: its manifest and
#   controls (its programs checked at the kernel, R1), its pinned source unchanged, its
#   lockfile hash-pinned (Hydra the one override, said why), the task's settings, the launch
#   (its one model the run's at the proxy as its own local OpenAI-compatible connection with
#   the grant token, no embeddings, its prices offline, its own cost cap), and a real run of
#   the pinned ShinkaEvolve in its own jail against a scripted Chat Completions stand-in
#   reached only through Haskap's relay: it evolves the person's program against their
#   evaluator, keeps the better one in the workspace with its score, and Haskap's measure
#   check re-measures that score with the same evaluator.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where
#   ShinkaEvolve is not installed, or there is no sandbox or exec check.

from __future__ import annotations

import base64
import json
import re
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import risk_checker
from tests.support import grant_probe, https_stand_in
from tests.support.sources import assert_source

ENTRY = "shinka-evolve"
ROOT = Path(__file__).resolve().parents[2]
INITIAL = ("# EVOLVE-BLOCK-START\ndef value():\n    return 1\n# EVOLVE-BLOCK-END\n")
BETTER = INITIAL.replace("return 1", "return 5")
EVALUATE = '''import argparse, importlib.util, json, os
ap = argparse.ArgumentParser()
ap.add_argument("--program_path", default="initial.py")
ap.add_argument("--results_dir", default="results")
a = ap.parse_args()
spec = importlib.util.spec_from_file_location("program", a.program_path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
score = float(m.value())
os.makedirs(a.results_dir, exist_ok=True)
json.dump({"combined_score": score, "public": {"value": score}, "private": {}},
          open(os.path.join(a.results_dir, "metrics.json"), "w"))
json.dump({"correct": True, "error": None}, open(os.path.join(a.results_dir, "correct.json"), "w"))
print(score)
'''
# Each evaluation (where the program its model wrote runs) also looks for the run's grant
# everywhere a program in the jail could (tests/support/grant_probe.py), into $HOME.
EVALUATE += (
    "import contextlib, io\n_buf = io.StringIO()\nwith contextlib.redirect_stdout(_buf):\n"
    f"    exec({grant_probe.code()!r})\n"
    "open(os.path.join(os.environ['HOME'], 'grant-probe.txt'), 'a').write(_buf.getvalue())\n")
# One answer for every patch type ShinkaEvolve may ask for: a SEARCH/REPLACE diff and a
# whole program.
ANSWER = ("<NAME>\nbigger_value\n</NAME>\n<DESCRIPTION>\nReturn a bigger value.\n"
          "</DESCRIPTION>\n<DIFF>\n<<<<<<< SEARCH\n    return 1\n=======\n    return 5\n"
          ">>>>>>> REPLACE\n</DIFF>\n\n```python\n" + BETTER + "```\n")


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _runner():
    return entry_run.load_runner(_entry())


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works, _exec_check_works

    e = _entry()
    return (e is not None and install.installed(e) is not None and _bwrap_works()
            and _exec_check_works())


def test_its_manifest_checks_every_program_it_runs():
    e = _entry()
    if e is None:
        pytest.skip("ShinkaEvolve is not listed")
    m = e.manifest
    assert m.upstream.licence == "Apache-2.0" and m.upstream.tag == "v0.0.8"
    assert m.controls["risky_commands"] == "execve-audit" and m.risk.tier == "R1"
    assert m.install.method == "pip-venv" and m.install.source_use == "path"
    assert_source(e)
    lock = (ROOT / "adapters" / "shinka_evolve_adapter" / "requirements.lock").read_text(encoding="utf-8")
    pins = [ln for ln in lock.splitlines() if "==" in ln and not ln.startswith(" ")]
    assert pins and all("--hash=sha256:" in lock.split(p, 1)[1].split("\n", 2)[1]
                        for p in pins[:5])
    assert "hydra-core==1.4.0rc3" in lock and "antlr4" not in lock
    # Its optional wandb (so a run can log to the person's own W&B account) is declared and
    # locked; its egress is gated on the account (test_the_wandb_account_is_wired...).
    reqs_in = (ROOT / "adapters" / "shinka_evolve_adapter" / "requirements.in").read_text()
    assert "wandb" in reqs_in and "wandb==" in lock


def test_a_task_names_its_settings_first():
    from adapters.shinka_evolve_adapter import runner as r

    assert r.parse_task("generations: 3\nmax_cost: 0.2\nMake value() bigger.") == (
        "Make value() bigger.", {"generations": 3, "max_cost": 0.2, "set": [], "config": "",
                                 "resume": False, "jobs": {}, "models": [], "bandit": "",
                                 "embedding": r.EMBEDDING, "debug": False})
    assert r.parse_task("Make it bigger.")[1] == {**r.DEFAULTS, "set": [], "config": "",
                                                  "resume": False, "jobs": {}, "models": [],
                                                  "bandit": "", "embedding": r.EMBEDDING,
                                                  "debug": False}
    assert r.parse_task("resume: on\nGo on.")[1]["resume"] is True
    # No upper cap on generations or cost: Haskap's own spending limit and request bound hold
    # the ceiling, so a long evolution (hundreds of generations) is allowed.
    assert r.parse_task("generations: 500\nmax_cost: 200\nGo.")[1]["generations"] == 500
    assert r.parse_task("generations: 500\nmax_cost: 200\nGo.")[1]["max_cost"] == 200
    with pytest.raises(ValueError):
        r.parse_task("generations: 0\nGo.")
    # Its own settings and configuration file; its models and costs are the run's.
    desc, s = r.parse_task("set: evo.num_islands=4\nset: db.archive_size=20\n"
                           "config: shinka.yaml\nMake it bigger.")
    assert desc == "Make it bigger." and s["config"] == "shinka.yaml"
    assert s["set"] == ["evo.num_islands=4", "db.archive_size=20"]
    with pytest.raises(ValueError, match="the run's"):
        r.parse_task("set: evo.llm_models=[\"gpt-x\"]\nx")
    # Its concurrency: its own unless a line sets it.
    assert r.parse_task("evaluation_jobs: 3\nproposal_jobs: 2\ndb_workers: 1\nGo.")[1][
        "jobs"] == {"evaluation_jobs": 3, "proposal_jobs": 2, "db_workers": 1}
    with pytest.raises(ValueError, match="evaluation_jobs"):
        r.parse_task("evaluation_jobs: 0\nx")
    # An ensemble of models (comma- or space-separated, kept in order, duplicates dropped) and the
    # bandit that selects among them; its one model and its own default without the lines.
    d, s = r.parse_task("models: alpha-1, beta/two  gamma-3\nbandit: Thompson\nGo.")
    assert d == "Go." and s["models"] == ["alpha-1", "beta/two", "gamma-3"]
    assert s["bandit"] == "thompson"
    assert r.parse_task("Go.")[1]["models"] == [] and r.parse_task("Go.")[1]["bandit"] == ""
    with pytest.raises(ValueError, match="bandit"):
        r.parse_task("bandit: greedy\nx")


# Its other models, its embeddings, its log and a run to resume by its name, each a line.
def test_a_task_names_its_other_models_and_modes(tmp_path, monkeypatch):
    from adapters.shinka_evolve_adapter import runner as r
    from harness.entries import homes

    if _entry() is None:
        pytest.skip("ShinkaEvolve is not listed")
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    plan = _runner().prepare(_ctx(
        tmp_path, "models: claude-haiku-5-5\nmeta_models: big-one\nnovelty_models: small-one\n"
        "prompt_models: big-one\nembedding: off\nmax_cost: none\ndebug: on\n"
        "evaluation_jobs: 200\nset: job.extra_cmd_args={\"seed\": 3}\nMake it bigger."))
    url = f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert {f"--meta=local/big-one@{url}", f"--novelty=local/small-one@{url}",
            f"--prompt=local/big-one@{url}", "--debug", "--jobs=evaluation_jobs=200"} \
        <= set(plan.argv)
    argv = list(plan.argv)
    assert argv[argv.index("--embedding") + 1] == "none"
    assert argv[argv.index("--max-cost") + 1] == "none"
    # Each is on the run's own connection, checked and bounded with it.
    assert plan.role_models == {"big-one": "big-one", "small-one": "small-one"}
    ctx = _ctx(tmp_path, "resume: 20261227-103000\nGo on.")
    old = r.results_of(ctx, ctx.workspace) / "20261227-103000"
    (old.parent / "20261228-000000").mkdir(parents=True)
    with pytest.raises(ValueError, match="no run 20261227-103000"):
        _runner().prepare(ctx)
    old.mkdir()
    argv = list(_runner().prepare(ctx).argv)
    assert argv[argv.index("--results") + 1] == str(old)


# A first program in any language ShinkaEvolve knows is taken.
def test_a_first_program_may_be_in_each_of_its_languages(tmp_path):
    from adapters.shinka_evolve_adapter.shim import haskap_shinka_run as shim

    if _entry() is None:
        pytest.skip("ShinkaEvolve is not listed")
    source = (_entry().source_dir / "shinka" / "cli" / "run.py").read_text(encoding="utf-8")
    theirs = source.split("INITIAL_EXTENSION_PRIORITY: list[str] = [")[1].split("]")[0]
    assert tuple(re.findall(r'"([^"]+)"', theirs)) == shim.EXTENSIONS
    ctx = _ctx(tmp_path, "Make it faster.")
    (ctx.workspace / "initial.py").rename(ctx.workspace / "initial.f90")
    assert _runner().prepare(ctx)


def _ctx(tmp_path: Path, text: str) -> RunContext:
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws" / "initial.py").write_text(INITIAL, encoding="utf-8")
    (tmp_path / "ws" / "evaluate.py").write_text(EVALUATE, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=tmp_path / "install", workspace=tmp_path / "ws",
                      outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                      inputs={"task": task}, connection="claude_sub",
                      model="claude-code/claude-haiku-5-5", proxy_port=broker.PROXY_PORT,
                      proxy_token="hx-grant-token")


def test_its_launch_points_its_model_at_the_proxy_with_its_own_caps(tmp_path):
    if _entry() is None:
        pytest.skip("ShinkaEvolve is not listed")
    plan = _runner().prepare(_ctx(tmp_path, "generations: 2\nMake value() bigger."))
    argv = list(plan.argv)
    model = argv[argv.index("--model") + 1]
    assert model == f"local/claude-haiku-5-5@http://127.0.0.1:{broker.PROXY_PORT}"
    assert argv[argv.index("--generations") + 1] == "2"
    assert argv[argv.index("--max-cost") + 1] == "1"
    assert plan.env["LOCAL_OPENAI_API_KEY"] == "hx-grant-token"
    assert plan.env["SHINKA_PRICING_MODE"] == "offline"
    assert not any(k.endswith("_API_KEY") and k != "LOCAL_OPENAI_API_KEY" for k in plan.env)
    # Its own concurrency by default (nothing pinned to one at a time); a task's lines set it.
    assert not any(a.startswith("--jobs") for a in argv)
    plan = _runner().prepare(_ctx(tmp_path / "j", "proposal_jobs: 3\nMake value() bigger."))
    assert "--jobs=proposal_jobs=3" in plan.argv
    from adapters.shinka_evolve_adapter.shim import haskap_shinka_run as shim

    assert set(shim.JOBS_FLAGS) == {"evaluation_jobs", "proposal_jobs", "db_workers"}
    ctx = _ctx(tmp_path / "b", "Make it bigger.")
    (ctx.workspace / "evaluate.py").unlink()
    with pytest.raises(ValueError, match="evaluate.py"):
        _runner().prepare(ctx)


# A "models:" line evolves with an ensemble: the whole ensemble launched as its own local
# connections at the proxy, a bandit selecting among them, every model other than the run's own
# registered in the run's grant role models (run.py checks the connection serves each, the run's
# spending limit and request bound still holding), never an external key.
def test_an_ensemble_of_models_each_maps_through_role_models(tmp_path, monkeypatch):
    if _entry() is None:
        pytest.skip("ShinkaEvolve is not listed")
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    url = f"http://127.0.0.1:{broker.PROXY_PORT}"
    plan = _runner().prepare(_ctx(
        tmp_path, "models: claude-haiku-5-5, other-model\nbandit: thompson\nMake it bigger."))
    argv = list(plan.argv)
    assert [a for a in argv if a.startswith("--ensemble=")] == [
        f"--ensemble=local/claude-haiku-5-5@{url}", f"--ensemble=local/other-model@{url}"]
    assert argv[argv.index("--bandit") + 1] == "thompson"
    # The run's own model (claude-haiku-5-5) needs no role-model entry; every other does, itself.
    assert plan.role_models == {"other-model": "other-model"}
    # Without a "models:" line: its one model, no bandit line, no role models (as before).
    plan = _runner().prepare(_ctx(tmp_path / "one", "Make it bigger."))
    assert [a for a in plan.argv if a.startswith("--ensemble=")] == [
        f"--ensemble=local/claude-haiku-5-5@{url}"]
    assert "--bandit" not in plan.argv and plan.role_models == {}


# Its optional Weights & Biases logging: off unless the person connected their W&B account; on it,
# their key is given to the run (never logged) and its logging turned on.
def test_the_wandb_account_is_wired_into_the_run_when_connected(tmp_path, monkeypatch):
    if _entry() is None:
        pytest.skip("ShinkaEvolve is not listed")
    from harness.entries import accounts, homes

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(accounts, "config_dir", lambda: tmp_path / "config")
    plan = _runner().prepare(_ctx(tmp_path / "off", "Make it bigger."))
    assert plan.env["WANDB_MODE"] == "disabled" and "WANDB_API_KEY" not in plan.env
    assert "--wandb" not in plan.argv
    # Without the account there is no way out to W&B's host.
    assert plan.host_patterns == ()
    assert "HTTPS_PROXY" not in plan.env
    accounts.save("wandb", {"WANDB_API_KEY": "wandb-standin-key", "WANDB_ENTITY": "my-team"})
    plan = _runner().prepare(_ctx(tmp_path / "on", "Make it bigger."))
    assert plan.env["WANDB_API_KEY"] == "wandb-standin-key"
    assert plan.env["WANDB_ENTITY"] == "my-team" and plan.env["WANDB_MODE"] == "online"
    # Through the run's one way out, the jail's only route to W&B, its model still direct; and
    # kept, as the grant is, from the programs its model writes.
    way = f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert plan.env["HTTPS_PROXY"] == way and "127.0.0.1" in plan.env["NO_PROXY"]
    assert "WANDB_API_KEY" in plan.env["HASKAP_CLIENT_ONLY"].split(",")
    assert "--wandb" in plan.argv
    # With the account connected, W&B's host is reachable for that run alone, and the pattern
    # it asks for is the one the account declares (harness.entries.way_out.ACCOUNT_PATTERNS).
    from adapters.shinka_evolve_adapter import runner as shinka_runner
    from harness.entries import way_out

    assert plan.host_patterns == shinka_runner.WANDB_HOSTS
    assert shinka_runner.WANDB_HOSTS == way_out.ACCOUNT_PATTERNS["wandb"]


# The scripted model: Chat Completions, every request kept.
class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        ScriptedModel.seen.append({"path": self.path, "body": body,
                                   "auth": self.headers.get("Authorization", "")})
        if self.path.endswith("/embeddings"):
            # Its novelty search's embeddings, as Haskap's proxy answers them.
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            out = {"object": "list", "model": body["model"],
                   "usage": {"prompt_tokens": 5, "total_tokens": 5},
                   "data": [{"object": "embedding", "index": i,
                             # The evolved program far from the initial one.
                             "embedding": [float(t.count("return 5")),
                                           float(t.count("return 1")), 0.5]}
                            for i, t in enumerate(texts)]}
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        out = {"id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
               "choices": [{"index": 0, "finish_reason": "stop",
                            "message": {"role": "assistant", "content": ANSWER}}],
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


@pytest.mark.skipif(not _ready(), reason="ShinkaEvolve is not installed, no sandbox or "
                                         "no exec check")
def test_it_evolves_the_program_in_its_jail_and_the_score_is_measured_again(tmp_path,
                                                                            monkeypatch):
    from harness.checks import remeasure
    from harness.entries import homes
    from harness.runtime import proxy

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "initial.py").write_text(INITIAL, encoding="utf-8")
    (ws / "evaluate.py").write_text(EVALUATE, encoding="utf-8")
    task = tmp_path / "task.md"
    # Two proposals and two evaluations at a time (its concurrency, as a task sets it); its own
    # Thompson bandit selecting among its models (here the run's one model) generation by generation.
    task.write_text("generations: 3\nmax_cost: 0.1\nevaluation_jobs: 2\nproposal_jobs: 2\n"
                    "bandit: thompson\nMake value() return a bigger number.\n",
                    encoding="utf-8")
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxsh-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "evolve", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="openrouter",
            model="openrouter/qwen/qwen3-coder", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    log = (tmp_path / "scratch" / "shinka" / "shinka.log").read_text(encoding="utf-8")
    assert "Max evaluation jobs: 2" in log and "Max proposal jobs: 2" in log, log[-2000:]
    # The bandit selection ran (shinka built and saved its Thompson sampler's state): the task's
    # "bandit:" line flowed through to evo.llm_dynamic_selection.
    assert list((tmp_path / "home" / ENTRY / "by-project" / "no-project" / "evolutions").rglob("bandit_state.pkl"))
    best = json.loads((tmp_path / "out" / "best.json").read_text(encoding="utf-8"))
    assert best["combined_score"] == 5.0 and best["program"] == "evolved.py"
    assert (ws / "evolved.py").read_text(encoding="utf-8").strip() == BETTER.strip()
    assert (ws / "initial.py").read_text(encoding="utf-8") == INITIAL
    assert ScriptedModel.seen and all("hx-" in s["auth"] for s in ScriptedModel.seen)
    chats = [s for s in ScriptedModel.seen if not s["path"].endswith("/embeddings")]
    assert {s["body"]["model"] for s in chats} == {"qwen/qwen3-coder"}
    # Its novelty search's embeddings, its own default model, at the same proxy.
    embeds = [s for s in ScriptedModel.seen if s["path"].endswith("/embeddings")]
    assert embeds and {s["body"]["model"] for s in embeds} == {"text-embedding-3-small"}
    # Its own figures of the evolution.
    drawn = {p.stem for p in (tmp_path / "out" / "figures").glob("*.png")}
    assert drawn == {"family-tree", "score", "score-by-cost", "score-by-time", "costs",
                     "model-calls", "timeline", "workers"}, drawn
    # No evaluation of a program its model wrote could find the run's grant anywhere.
    probes = (tmp_path / "scratch" / "grant-probe.txt").read_text(encoding="utf-8").splitlines()
    assert probes and {grant_probe.found(p) for p in probes} == {"none"}, probes
    # Haskap's measure check would read the claim from best.json and run the evaluator on
    # a fresh copy: the same number.
    claim = remeasure.claimed({"output": "best", "key": "combined_score"},
                              {"best": tmp_path / "out" / "best.json"}, "")
    assert claim == 5.0


# Weights & Biases as its client sees it (its API's GraphQL and file stream, and the storage the
# API sends files to), answering what a run's logging asks and keeping every request.
class ScriptedWandb(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: ClassVar[list[dict]] = []

    def _answer(self):
        size = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(size) if size else b""
        if self.headers.get("Content-Encoding") == "gzip":
            import gzip

            raw = gzip.decompress(raw)
        host = self.headers.get("Host", "").split(":")[0]
        ScriptedWandb.seen.append({"host": host, "method": self.command, "path": self.path,
                                   "auth": self.headers.get("Authorization", ""), "body": raw})
        out: dict = {}
        if self.path.endswith("/graphql"):
            asked = json.loads(raw)
            out = {"data": _wandb_graphql(asked.get("query", ""), asked.get("variables") or {})}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = _answer

    def log_message(self, *a):
        pass


# Returns: What W&B's API answers the GraphQL operation in ``query``, as the pinned client reads
#   it; a file's upload goes to Google Cloud Storage by a presigned URL, as W&B's does.
def _wandb_graphql(query: str, v: dict) -> dict:
    store = "https://storage.googleapis.com/wandb-stand-in/"
    if "upsertBucket" in query:
        project = {"id": "p1", "name": "shinka-evolve", "entity": {"id": "e1", "name": "my-team"}}
        return {"upsertBucket": {"inserted": True, "bucket": {
            "id": "b1", "name": v.get("name"), "displayName": v.get("displayName"),
            "description": "", "config": "{}", "sweepName": None, "project": project,
            "historyLineCount": 0}}}
    if "createRunFiles" in query:
        return {"createRunFiles": {"runID": "b1", "uploadHeaders": [], "files": [
            {"name": f, "uploadUrl": store + "run/" + f} for f in v.get("files") or []]}}
    if "createArtifactFiles" in query:
        specs = v["input"]["artifactFiles"]
        return {"createArtifactFiles": {"files": {"edges": [{"node": {
            "storagePath": s["name"], "uploadUrl": store + "artifact/" + s["name"],
            "uploadHeaders": [], "uploadMultipartUrls": None, "artifact": {"id": "a1"}}}
            for s in specs]}}}
    if "ArtifactManifest" in query:
        name = "createArtifactManifest" if "createArtifactManifest" in query \
            else "updateArtifactManifest"
        return {name: {"artifactManifest": {"id": "m1", "file": {
            "id": "f1", "uploadUrl": store + "manifest", "uploadHeaders": []}}}}
    if "createArtifact" in query:
        return {"createArtifact": {"artifact": {"id": "a1", "state": "PENDING",
                                                "artifactSequence": {"latestArtifact": None}}}}
    if "commitArtifact" in query:
        return {"commitArtifact": {"artifact": {"id": "a1", "digest": "d"}}}
    if "markRunFilesUploaded" in query:
        return {"markRunFilesUploaded": {"success": True}}
    if "viewer" in query:
        return {"viewer": {"id": "u1", "entity": "my-team", "username": "me", "email": "",
                           "admin": False, "flags": "{}", "teams": {"edges": []}}}
    if "serverInfo" in query:
        return {"serverInfo": {"features": []}}
    return {"model": None, "project": None}


# With the person's W&B account connected, a run in its real jail logs to it: its client signs
# in with their key, through the run's one way out, sends its scores to W&B's API and its table
# of programs to the storage the API names; nothing else is reached, and no program its model
# wrote can find their key.
@pytest.mark.skipif(not _ready() or not https_stand_in.AVAILABLE,
                    reason="ShinkaEvolve is not installed, no sandbox, no exec check or no openssl")
def test_a_run_logs_to_the_connected_wandb_account(tmp_path, monkeypatch):
    from harness.entries import accounts, homes, way_out
    from harness.runtime import proxy

    key = "a1b2c3d4" * 5
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(accounts, "config_dir", lambda: tmp_path / "config")
    accounts.save("wandb", {"WANDB_API_KEY": key, "WANDB_ENTITY": "my-team"})
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "initial.py").write_text(INITIAL)
    (ws / "evaluate.py").write_text(EVALUATE + (
        f"_buf = io.StringIO()\nwith contextlib.redirect_stdout(_buf):\n"
        f"    exec({grant_probe.code(key)!r})\n"
        "open(os.path.join(os.environ['HOME'], 'key-probe.txt'), 'a').write(_buf.getvalue())\n"))
    task = tmp_path / "task.md"
    task.write_text("generations: 2\nmax_cost: 0.1\nMake value() return a bigger number.\n")
    ScriptedWandb.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxsh-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        with https_stand_in.serving(monkeypatch, tmp_path / "wandb",
                                    way_out.ACCOUNT_PATTERNS["wandb"], ScriptedWandb):
            outcome = entry_run.run_entry(
                ENTRY, "evolve", proxy_state=proxy.ProxyState({}, generations={}),
                proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
                outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                inputs={"task": task}, connection="openrouter",
                model="openrouter/qwen/qwen3-coder", checker=Checker(), on_event=events.append,
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    log = (tmp_path / "scratch" / "shinka" / "shinka.log").read_text()
    assert outcome.status == "completed", (outcome.detail, log[-3000:])
    assert "W&B logging initialized" in log and "Failed to" not in log, log[-3000:]
    api = [s for s in ScriptedWandb.seen if s["host"] == "api.forge.coreweave.com"]
    signed = {base64.b64decode(s["auth"].split()[-1]).decode() for s in api if s["auth"]}
    assert signed == {f"api:{key}"}, signed
    # Its scores reached its run's file stream, and its table the storage W&B named.
    streamed = b"".join(s["body"] for s in api if s["path"].endswith("/file_stream"))
    assert b"wandb-history.jsonl" in streamed and b"5" in streamed
    stored = [s for s in ScriptedWandb.seen if s["host"] == "storage.googleapis.com"]
    tables = [json.loads(s["body"]) for s in stored if s["path"].endswith(".table.json")]
    assert tables and any(5.0 in row for row in tables[0]["data"]), [s["path"] for s in stored]
    refused = [e for e in events if e.get("control") == "gate_refused"]
    assert not refused, refused
    probes = (tmp_path / "scratch" / "key-probe.txt").read_text().splitlines()
    assert probes and {grant_probe.found(p) for p in probes} == {"none"}, probes


# Its results kept in its home: a jailed run's programs database is there for its viewer, and
# a second run with "resume: on" goes on from it.
@pytest.mark.skipif(not _ready(), reason="ShinkaEvolve is not installed, no sandbox or "
                                         "no exec check")
def test_its_results_are_kept_resumed_and_viewed(tmp_path, monkeypatch):
    from harness.entries import homes
    from harness.runtime import proxy

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "initial.py").write_text(INITIAL, encoding="utf-8")
    (ws / "evaluate.py").write_text(EVALUATE, encoding="utf-8")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def run(text):
        task = tmp_path / "task.md"
        task.write_text(text, encoding="utf-8")
        ptmp = Path(tempfile.mkdtemp(prefix="hxsh-", dir="/tmp"))
        b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                          writable=[tmp_path]).start()
        try:
            return entry_run.run_entry(
                ENTRY, "evolve", proxy_state=proxy.ProxyState({}, generations={}),
                proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
                outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                inputs={"task": task}, connection="openrouter",
                model="openrouter/qwen/qwen3-coder", checker=Checker(),
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
        finally:
            b.stop()
            shutil.rmtree(ptmp, ignore_errors=True)

    try:
        first = run("generations: 2\nmax_cost: 0.1\nMake value() return a bigger number.\n")
        assert first.status == "completed", first.detail
        kept = list((tmp_path / "home" / ENTRY / "by-project" / "no-project" / "evolutions").glob("*/*/"))
        assert len(kept) == 1 and any(kept[0].rglob("*.sqlite")), kept
        shutil.rmtree(tmp_path / "out", ignore_errors=True)
        shutil.rmtree(tmp_path / "scratch", ignore_errors=True)
        again = run("resume: on\ngenerations: 3\nmax_cost: 0.1\nKeep improving value().\n")
        assert again.status == "completed", again.detail
        assert list((tmp_path / "home" / ENTRY / "by-project" / "no-project" / "evolutions").glob("*/*/")) == kept
        log = (tmp_path / "scratch" / "shinka" / "shinka.log").read_text(encoding="utf-8")
        assert "RESUMING PREVIOUS" in log
    finally:
        srv.shutdown()


# Its own viewer (shinka_visualize) served in its jail over the results it kept.
@pytest.mark.skipif(not _ready(), reason="ShinkaEvolve is not installed, no sandbox or "
                                         "no exec check")
def test_its_viewer_is_served_in_its_jail_until_stopped(tmp_path, monkeypatch):
    from harness.entries import homes
    from tests.support import preview_run

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    with preview_run.serving(ENTRY, "view", tmp_path, "", 8000) as page:
        assert page.ports == [8000], page.ports
        got = page.get(8000, "/")
        assert got.startswith(b"HTTP/1.") and b" 200 " in got.split(b"\r\n", 1)[0], got[:200]


# Its log's lines, as its own logger writes them (its time, module and level first, wrapped at the
# terminal's width), are handed on as its steps' lines, and each one its manifest names lights a step.
def test_the_lines_of_its_own_log_light_its_steps(tmp_path, capfd):
    from adapters.shinka_evolve_adapter.shim import haskap_shinka_run as shim

    said = ["Starting initial program evaluation: /home/someone/results/ffde4bf9335788ac/gen_0/main.py",
            "Generating proposal for generation 1", "Generated patch type: diff",
            "Applying patch with language: python",
            "Proposal → Eval: gen 1 submitted for eval (cost: $0.0003). Running jobs: 1/4",
            "💾 DB ADD: Adding program to database for ProcessWithLogging(PID: 85) (gen 1)..."]
    log = "".join(f"2026-12-26 12:16:21 - shinka.core.async_runner - INFO - {x}\n"
                  for x in ("Max API costs: $0.05", *said))
    program = f"import sys; sys.stdout.reconfigure(encoding='utf-8'); print({log!r}, end='')"
    assert shim.logged([sys.executable, "-c", program], tmp_path / "shinka.log", 60) == 0
    assert (tmp_path / "shinka.log").read_text(encoding="utf-8") == log
    printed = capfd.readouterr().out.splitlines()
    assert printed == said
    rules = registry.get("shinka-evolve").manifest.signals.for_point("evolve")
    lit = {r.step for r in rules for x in printed if r.log and re.search(r.log, x)}
    assert lit == {"first", "parent", "mutator", "apply", "evaluator", "archive"}
