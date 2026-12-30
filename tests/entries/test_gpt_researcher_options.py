# tests/entries/test_gpt_researcher_options.py
# Purpose: GPT Researcher's own options as lines of the task: its configuration's settings, the
#   pages it is told to read, the search engines and the passage picker on the person's accounts
#   (their keys never in the jail), and its agents' plan shown to the person; run jailed against a
#   scripted model and stand-ins for those services.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where GPT Researcher
#   is not installed or bubblewrap cannot start a sandbox.

from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from harness.entries import accounts, ask_person, broker, intercept, registry
from harness.entries import run as entry_run
from harness.runtime import proxy
from tests.entries import test_gpt_researcher_adapter as gptr
from tests.support.https_stand_in import AVAILABLE, serving

KEY, JEV = "stand-in-serper-key-" + "5" * 16, "stand-in-jev-key-" + "6" * 16
PAGE = "https://berries.example.com/haskap"
FOUND = "https://found.example.org/hardiness"
# A section of a plan that is longer than a question to the person may be.
TOO_LONG = "Cold" + " and colder" * 600
ready = pytest.mark.skipif(not gptr._ready() or not AVAILABLE,
                           reason="GPT Researcher is not installed here, or no sandbox or openssl")


def test_its_configuration_is_read_from_the_tasks_lines():
    r = gptr._runner()
    q, s = r.settings_of("language: french\nwords: 900\ncitations: MLA\ndepth: 3\ncurate: on\n"
                         "setting: similarity_threshold=0.5\nsetting: LLM_KWARGS={\"top_p\": 0.9}\n"
                         "context: jev\nurl: https://a.example.org/x, https://b.example.org\n"
                         "also-search: on\nsearch-with: Serper, haskap\ntone: casual\nWhy?")
    assert q == "Why?" and s["tone"] == "casual" and s["also-search"] is True
    assert s["config"] == {"LANGUAGE": "french", "TOTAL_WORDS": "900", "REPORT_FORMAT": "MLA",
                           "DEEP_RESEARCH_DEPTH": "3", "CURATE_SOURCES": "true",
                           "SIMILARITY_THRESHOLD": "0.5", "LLM_KWARGS": '{"top_p": 0.9}'}
    assert s["url"] == ("https://a.example.org/x", "https://b.example.org")
    assert s["search-with"] == ("serper", "haskap")
    for bad, why in (("words: many", "a whole number"), ("setting: NOPE=1", "has no setting NOPE"),
                     ("setting: RETRIEVER=tavily", "Haskap sets"), ("curate: maybe", "on or off"),
                     ("setting: LLM_KWARGS=[1]", "a JSON object"),
                     ("url: http://a.example.org", "https:// address"),
                     ("url: https://127.0.0.1/x", "https:// address"),
                     ("search-with: bing", "search-with: takes haskap")):
        with pytest.raises(ValueError, match=why):
            r.settings_of(f"{bad}\nWhy?")


# Every setting its pinned source has is either a line's to set or one Haskap sets, and every
# engine is a retriever of its own whose account's service is where its key goes.
def test_nothing_of_its_configuration_or_engines_is_out_of_step():
    r = gptr._runner()
    known = r.config_defaults()
    assert len(known) > 40 and set(r.CONFIG.values()) | set(r.CONFIG_SET) <= set(known)
    e = registry.get("gpt-researcher")
    source = (e.source_dir / "gpt_researcher" / "actions" / "retriever.py").read_text("utf-8")
    for name, (account, env, host) in {**r.ENGINES, "jev": r.JEV}.items():
        assert account in e.manifest.accounts and account in e.manifest.pack.accounts_apart
        got = accounts.ACCOUNTS[account]
        assert env in [f.env for f in got.fields], name
        assert name == "jev" or f'"{name}"' in source, name
        assert host in intercept.SERVICES[account].hosts, name


def test_a_plan_waits_for_the_accounts_its_lines_need():
    r = gptr._runner()
    assert [a for a, _why in r.accounts_needed("sections: 2\nreview: on\nsearch-with: serper\nQ")] \
        == ["serper"]
    assert [a for a, _why in r.accounts_needed("context: jev\nsearch-with: brave, haskap\nQ")] \
        == ["jcode-typesafe", "brave-search"]


# Returns: (a handler standing in for Serper, Jev and the person's page, [what it was asked]).
def _services():
    seen: list[tuple[str, str, dict, dict]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a) -> None:
            pass

        def _say(self, body: bytes, ctype: str, code: int = 200) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            seen.append((self.headers["Host"], self.path, dict(self.headers), {}))
            text = "".join(f"<p>Row {i}: the haskap is hardy to about -46 C, says the page.</p>"
                           for i in range(200))
            self._say(f"<html><head><title>Haskap</title></head><body>{text}</body></html>".encode(),
                      "text/html; charset=utf-8")

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            host = self.headers["Host"].split(":")[0]
            seen.append((host, urlsplit(self.path).path, dict(self.headers), body))
            out = {"organic": [{"title": "Hardiness", "link": FOUND,
                                "snippet": "Haskap flowers stand -7 C."}]} \
                if host == "google.serper.dev" else \
                {"answers": {"usefulness": {"score": 3}}, "usage": {"input_tokens": 3}}
            self._say(json.dumps(out).encode(), "application/json")

    return Handler, seen


# Runs entry point ``point`` on ``task`` with the stand-ins, the person answering its questions
#   with ``answers``. Returns: (its Outcome, its report, what the jail held, what the services were
#   asked, what the model was asked, the questions).
def _run(tmp_path, monkeypatch, point: str, task: str, model, answers=()):
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"SERPER_API_KEY": KEY,
                                                         "TYPESAFE_API_KEY": JEV})
    run = tmp_path / "run"
    (run / "ws").mkdir(parents=True)
    (run / "task.md").write_text(task, encoding="utf-8")
    gptr.ScriptedModel.seen = []
    monkeypatch.setattr(gptr, "answer_for", model)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), gptr.ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxg-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    asked: list[str] = []
    done, left, told = threading.Event(), list(answers), set()

    # The person at the run's page.
    def person() -> None:
        while not done.wait(0.2):
            for q in ask_person.pending(run / "scratch"):
                # (One it answered stays listed until the run has taken the answer.)
                if q["id"] in told:
                    continue
                told.add(q["id"])
                asked.append(q["question"])
                ask_person.answer(run / "scratch", q["id"], **left.pop(0))

    if answers:
        threading.Thread(target=person, daemon=True).start()
    handler, seen = _services()
    hosts = ("google.serper.dev", "api.typesafe.ai", "berries.example.com")
    try:
        with serving(monkeypatch, tmp_path / "tls", hosts, handler) as ca:
            monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", str(ca))
            load = entry_run.load_runner

            # Its own plan, its command started by one that writes down what the jail holds.
            def looking(entry):
                runner = load(entry)

                class Looking:
                    def __getattr__(self, name):
                        return getattr(runner, name)

                    def prepare(self, ctx):
                        plan = runner.prepare(ctx)
                        return dataclasses.replace(plan, argv=(
                            "/bin/sh", "-c", 'env > "$0"; exec "$@"',
                            str(ctx.scratch / "held.txt"), *(str(a) for a in plan.argv)))

                return Looking()

            monkeypatch.setattr(entry_run, "load_runner", looking)
            outcome = entry_run.run_entry(
                "gpt-researcher", point, proxy_state=proxy.ProxyState({}, generations={}),
                proxy_port=srv.server_address[1], provider="openai", workspace=run / "ws",
                outputs_dir=run / "out", scratch=run / "scratch", inputs={"task": run / "task.md"},
                connection="api_key", model="openai/gpt-4.1-mini", checker=gptr.Checker(),
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        done.set()
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    for p in run.rglob("*"):
        if p.is_file() and not p.is_symlink():
            assert KEY.encode() not in p.read_bytes() and JEV.encode() not in p.read_bytes(), p
    report = next((o for o in outcome.outputs if o.name == "report"), None)
    held = next((run / "scratch").rglob("held.txt")).read_text("utf-8")
    return (outcome, report.path.read_text("utf-8") if report else "", held, seen,
            json.dumps([s["body"] for s in gptr.ScriptedModel.seen]), asked)


@ready
def test_it_reads_the_persons_pages_and_searches_with_their_engine(tmp_path, monkeypatch):
    report = f"# Hardiness\n\nIt is hardy to -46 C ([page]({PAGE}), [other]({FOUND})).\n"

    plain = gptr.answer_for

    def model(prompt: str) -> str:
        got = plain(prompt)
        return report if got == gptr.REPORT else got

    outcome, text, held, seen, asked, _q = _run(
        tmp_path, monkeypatch, "research",
        f"url: {PAGE}\nalso-search: on\nsearch-with: serper\ncontext: jev\nlanguage: french\n"
        "words: 900\ntone: casual\npdf: off\ndocx: off\nHow cold-hardy is the haskap?\n", model)
    assert outcome.status == "completed", (outcome, [s[:2] for s in seen])
    assert PAGE in text and "2 of the" in outcome.detail, outcome.detail
    # The page and the engine's find were read, and its settings reached its prompts.
    assert "hardy to about -46 C, says the page" in asked and "flowers stand -7 C" in asked
    assert "french" in asked and "900" in asked and "Casual" in asked
    # Each service was asked with the person's key, put in on the way out: the jail held none.
    keys = {(h, next((v for k, v in heads.items() if k.lower() in ("x-api-key", "authorization")),
                     "")) for h, _p, heads, _b in seen if not h.startswith("berries")}
    assert keys == {("google.serper.dev", KEY), ("api.typesafe.ai", f"Bearer {JEV}")}
    assert "SERPER_API_KEY=" in held and "TYPESAFE_API_KEY=" in held


@ready
def test_its_agents_show_the_person_their_plan(tmp_path, monkeypatch):
    plans: list[str] = []
    plain = gptr.answer_for

    # What each of its agents is told (its prompts, multi_agents/agents/).
    def model(prompt: str) -> str:
        low = prompt.lower()
        if "plan the sections" in low or "sections headers" in low or "max_sections" in low:
            plans.append(prompt)
            return json.dumps({"title": "Haskap", "date": "27/12/2026",
                               "sections": [TOO_LONG if "shorter" not in low else "Winter's cold"]})
        if "you are a diligent fact checker" in low:
            return "None"
        if "table_of_contents" in low:
            return json.dumps({"table_of_contents": "- Cold", "introduction": "Hardy [1].",
                               "conclusion": "Very hardy.", "sources": [f"- [Found]({FOUND})"]})
        return plain(prompt)

    outcome, text, _held, seen, _asked, questions = _run(
        tmp_path, monkeypatch, "multi-agent",
        "sections: 1\nreview: on\nsearch-with: serper\nformats: markdown\ntone: simple\n"
        "How cold-hardy is the haskap?\n", model, [{"text": "Make it shorter"}, {"choice": 0}])
    assert outcome.status == "completed", (outcome, questions)
    assert "Hardy [1]." in text
    # It was asked twice: about its plan (as much of it as a question holds), then about the one
    # made on the person's words.
    assert len(questions) == 2 and "- Cold" in questions[0] and "[...]" in questions[0], questions
    assert "- Winter's cold" in questions[1] and "Make it shorter" in plans[1]
    assert seen and {h for h, *_ in seen} == {"google.serper.dev"}
