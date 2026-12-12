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

import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import risk_checker
from tests.support import grant_probe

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
    from tests.entries.test_run_entry import _bwrap_works

    e = _entry()
    return (e is not None and install.installed(e) is not None and _bwrap_works()
            and support._exec_check_here())


def test_its_manifest_checks_every_program_it_runs():
    e = _entry()
    if e is None:
        pytest.skip("ShinkaEvolve is not listed")
    m = e.manifest
    assert m.upstream.licence == "Apache-2.0" and m.upstream.tag == "v0.0.8"
    assert m.controls["risky_commands"] == "execve-audit" and m.risk.tier == "R1"
    assert m.install.method == "pip-venv" and m.install.source_use == "path"
    assert e.source_refusal() == ""
    lock = (ROOT / "adapters" / "shinka_evolve_adapter" / "requirements.lock").read_text(encoding="utf-8")
    pins = [ln for ln in lock.splitlines() if "==" in ln and not ln.startswith(" ")]
    assert pins and all("--hash=sha256:" in lock.split(p, 1)[1].split("\n", 2)[1]
                        for p in pins[:5])
    assert "hydra-core==1.4.0rc3" in lock and "antlr4" not in lock and "wandb" not in lock


def test_a_task_names_its_settings_first():
    from adapters.shinka_evolve_adapter import runner as r

    assert r.parse_task("generations: 3\nmax_cost: 0.2\nMake value() bigger.") == (
        "Make value() bigger.", {"generations": 3, "max_cost": 0.2, "set": [], "config": "",
                                 "resume": False, "jobs": {}})
    assert r.parse_task("Make it bigger.")[1] == {**r.DEFAULTS, "set": [], "config": "",
                                                  "resume": False, "jobs": {}}
    assert r.parse_task("resume: on\nGo on.")[1]["resume"] is True
    # Its own settings and configuration file; its models and costs are the run's.
    desc, s = r.parse_task("set: evo.num_islands=4\nset: db.archive_size=20\n"
                           "config: shinka.yaml\nMake it bigger.")
    assert desc == "Make it bigger." and s["config"] == "shinka.yaml"
    assert s["set"] == ["evo.num_islands=4", "db.archive_size=20"]
    with pytest.raises(ValueError, match="the run's"):
        r.parse_task("set: evo.llm_models=[\"gpt-x\"]\nx")
    with pytest.raises(ValueError, match="generations"):
        r.parse_task("generations: 500\nx")
    # Its concurrency: its own unless a line sets it.
    assert r.parse_task("evaluation_jobs: 3\nproposal_jobs: 2\ndb_workers: 1\nGo.")[1][
        "jobs"] == {"evaluation_jobs": 3, "proposal_jobs": 2, "db_workers": 1}
    with pytest.raises(ValueError, match="evaluation_jobs"):
        r.parse_task("evaluation_jobs: 0\nx")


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
def test_it_evolves_the_program_in_its_jail_and_the_score_is_measured_again(tmp_path):
    from harness.checks import remeasure
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "initial.py").write_text(INITIAL, encoding="utf-8")
    (ws / "evaluate.py").write_text(EVALUATE, encoding="utf-8")
    task = tmp_path / "task.md"
    # Two proposals and two evaluations at a time (its concurrency, as a task sets it).
    task.write_text("generations: 3\nmax_cost: 0.1\nevaluation_jobs: 2\nproposal_jobs: 2\n"
                    "Make value() return a bigger number.\n", encoding="utf-8")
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
    # No evaluation of a program its model wrote could find the run's grant anywhere.
    probes = (tmp_path / "scratch" / "grant-probe.txt").read_text(encoding="utf-8").splitlines()
    assert probes and {grant_probe.found(p) for p in probes} == {"none"}, probes
    # Haskap's measure check would read the claim from best.json and run the evaluator on
    # a fresh copy: the same number.
    claim = remeasure.claimed({"output": "best", "key": "combined_score"},
                              {"best": tmp_path / "out" / "best.json"}, "")
    assert claim == 5.0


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
        kept = list((tmp_path / "home" / ENTRY / "results").glob("*/*"))
        assert len(kept) == 1 and any(kept[0].rglob("*.sqlite")), kept
        shutil.rmtree(tmp_path / "out", ignore_errors=True)
        shutil.rmtree(tmp_path / "scratch", ignore_errors=True)
        again = run("resume: on\ngenerations: 3\nmax_cost: 0.1\nKeep improving value().\n")
        assert again.status == "completed", again.detail
        assert list((tmp_path / "home" / ENTRY / "results").glob("*/*")) == kept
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
