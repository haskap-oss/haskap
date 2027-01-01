# tests/entries/test_senders.py
# Purpose: Checks Haskap's senders on this computer (harness.entries.senders) and the one for
#   browser-use's browser_feedback (adapters/browser_use_adapter/sender.py): the run's ask
#   socket hands a send to its sender, which asks the person through the same service; a run
#   has only its own entry's and pack's senders; the pack's MCP server is given the ask socket
#   and a call limit past the longest question; its in-jail browser_feedback says what it
#   would send to Haskap (upstream's checks first) and answers what Haskap said; and, for real
#   through the broker with a stand-in for the Browser Use team's PostHog: what is sent is
#   scrubbed as upstream scrubs it (and the person's account key replaced), the person is
#   asked with exactly that, nothing leaves on their no, and on their yes upstream's own
#   `browser-use feedback` sends exactly it from a jail whose way out reached eu.i.posthog.com
#   alone; end to end, the pinned Codex's browser_feedback call in the pack's run.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import gzip
import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from adapters._shared.injail import unix_client
from harness.entries import ask_person, broker, install, packs, registry, senders
from harness.runtime import winsock_unix
from tests.support.desktop_bus import until
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
KEY = "bu_" + "standin" * 5


def _pack() -> registry.Entry:
    e = registry.get("browser-use")
    assert e is not None
    return e


def _sender_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "haskap_test_bu_sender", _pack().adapter_dir / senders.FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Returns: Haskap's answer to ``doc`` on the ask socket at ``path``.
def _say(path: Path, doc: dict) -> dict:
    with unix_client.connect(str(path)) as s:
        s.sendall(json.dumps(doc).encode() + b"\n")
        data = b""
        while b"\n" not in data:
            chunk = s.recv(1 << 16)
            if not chunk:
                break
            data += chunk
    return json.loads(data.split(b"\n", 1)[0])


# The person, answering each question of the run in ``run_dir`` with ``choice``; what they
# were asked is kept in ``asked``.
def _person(run_dir: Path, choice: int, asked: list[str], done: threading.Event):
    def go() -> None:
        seen: set[str] = set()
        while not done.is_set():
            for q in ask_person.pending(run_dir):
                if q["id"] not in seen:
                    seen.add(q["id"])
                    asked.append(q["question"])
                    ask_person.answer(run_dir, q["id"], choice=choice)
            done.wait(0.1)

    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


# ------------------------------------------------------------------ the service

def test_the_ask_socket_hands_a_send_to_its_sender_which_asks_the_person(tmp_path):
    def sender(req, ask):
        got = ask(f"Send {req['what']}?", ["Send it", "Don't send it"])
        return {"sent": got.get("choice") == 0, "text": "sent" if got.get("choice") == 0
                else "not sent"}

    asked: list[str] = []
    done = threading.Event()
    with ask_person.serve(tmp_path, entry_id="x", senders={"s": sender}) as svc:
        _person(tmp_path, 0, asked, done)
        assert _say(svc.path, {"op": "send", "sender": "s", "what": "this"}) == {
            "sent": True, "text": "sent"}
        # A sender the run has not: nothing sent, no question.
        got = _say(svc.path, {"op": "send", "sender": "other"})
        assert got["sent"] is False and "nothing was sent" in got["text"]
        events = svc.drain()
    done.set()
    assert asked == ["Send this?"]
    # Its question is the run's like any other (recorded, the run held while it waits), and
    # takes only its choices.
    assert [e["status"] for e in events] == ["asked", "answered"]
    assert ask_person.ended(tmp_path)[0]["other"] is False


# What a sender asks after it answered (jcode's talk key, pressed later) waits for the person though the tool that had
# it sent is gone, when it says so; any other question is taken back with its tool.
def test_a_question_that_lasts_outlives_the_tool_that_began_it(tmp_path):
    entry, later, got = registry.get("codex"), threading.Event(), {}

    def sender(req, ask):
        ctx = senders.Context(entry, ask=ask, broker_path="/x", tmp=tmp_path, folder=tmp_path / "s")

        def work():
            later.wait(10)
            got["bound"] = ctx.ask("Now?", ["Yes", "No"])["answered"]
            got["lasts"] = ctx.ask("Later?", ["Yes", "No"], lasts=True).get("choice")

        got["thread"] = threading.Thread(target=work, daemon=True)
        got["thread"].start()
        return {"sent": True, "text": "begun"}

    with ask_person.serve(tmp_path, entry_id="x", senders={"s": sender}) as svc:
        assert _say(svc.path, {"op": "send", "sender": "s"})["text"] == "begun"
        later.set()
        until(lambda: [q["question"] for q in ask_person.pending(tmp_path)] == ["Later?"])
        ask_person.answer(tmp_path, ask_person.pending(tmp_path)[0]["id"], choice=0)
        got.pop("thread").join(10)
    assert got == {"bound": False, "lasts": 0}


def test_a_run_has_only_its_own_entrys_and_packs_senders(tmp_path):
    got = senders.for_run((_pack(), registry.get("codex")), broker_path="/x", tmp=tmp_path,
                          folder=tmp_path / "s")
    assert set(got) == {"browser-use-feedback", "browser-use-chrome"}
    assert senders.for_run((registry.get("codex"), None), broker_path="/x", tmp=tmp_path,
                           folder=tmp_path / "s") == {}


def test_its_server_is_given_the_ask_socket_and_time_for_the_question(tmp_path, monkeypatch):
    from adapters._shared import ask_tool

    inst = tmp_path / "inst"
    # (Its environment's Python where this computer's venv has it: Scripts\python.exe on Windows.)
    python = install.venv_python(inst / "venv")
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    srv = packs.mcp_servers(_pack())["browser"]
    assert "browser_feedback" in srv["tools"]
    assert srv["env"][ask_person.SOCKET_ENV] == ask_person.SOCKET_INSIDE
    assert srv["tool_timeout_s"] == ask_tool.tool_timeout_s() > ask_person.question_max_s()
    # Codex is told so (its limit on one call), and passes the socket's variable as set.
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "haskap_test_senders_codex", HERE / "adapters" / "codex_adapter" / "runner.py")
    codex = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(codex)
    from types import SimpleNamespace

    over, _hooks, _code = codex._mcp(SimpleNamespace(pack="browser-use", workspace=tmp_path,
                                                     web_grant="", ask_grant=""), "HOOK")
    assert f"mcp_servers.browser.tool_timeout_sec={ask_tool.tool_timeout_s()}" in over
    assert f'mcp_servers.browser.env.{ask_person.SOCKET_ENV}="{ask_person.SOCKET_INSIDE}"' in over


def test_its_question_says_exactly_what_would_be_sent():
    mod = _sender_module()
    q = mod.question({"message": "goto_url hangs on <email>", "category": "docs",
                      "properties": {"version": "1.0.5", "source": "cli",
                                     "message": "goto_url hangs on <email>",
                                     "category": "docs", "os": "Linux"}})
    assert "eu.i.posthog.com" in q and "Category: docs" in q
    assert "goto_url hangs on <email>" in q and "version: 1.0.5, source: cli, os: Linux" in q


def test_the_persons_account_values_are_replaced_as_upstream_replaces_its_keys(monkeypatch):
    from harness.entries import accounts

    mod = _sender_module()
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"BROWSER_USE_API_KEY": KEY})
    assert mod.without_accounts(_pack(), f"it said {KEY} was refused") == \
        "it said <credential> was refused"


# ------------------------------------------------------------------ the real jails

def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(_pack()) is not None and _bwrap_works()


# Its in-jail browser_feedback (the pack's shim, in its own environment): upstream's checks
# first, then what it would send said to Haskap's ask socket, and Haskap's words answered.
@pytest.mark.skipif(not _ready(), reason="Browser Use MCP is not installed here")
def test_its_tool_says_what_it_would_send_to_haskap_and_answers_its_words(tmp_path):
    got: list[dict] = []
    sock = tmp_path / "ask.sock"
    srv = winsock_unix.unix_listen(str(sock), 4)

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                got.append(json.loads(conn.makefile("rb").readline()))
                conn.sendall(b'{"sent": true, "text": "Reported. Thanks."}\n')

    threading.Thread(target=serve, daemon=True).start()
    e = _pack()
    script = (
        "import sys; sys.argv = ['x', sys.argv[1]]\n"
        f"sys.path[:0] = [{str(e.source_dir)!r}, {str(e.adapter_dir / 'shim')!r}]\n"
        "import haskap_browser_use_mcp as h\n"
        f"h.feedback_through_haskap({str(sock)!r})\n"
        "from browser_use.telemetry import feedback\n"
        "print(feedback.mcp_call({'message': ''}))\n"
        "for _ in range(4): print(feedback.mcp_call({'message': 'goto_url hangs',"
        " 'category': 'docs'}))\n")
    # (-B: nothing written beside the pinned source it imports.)
    python = install.venv_python(install.installed(e) / "venv")
    out = subprocess.run([str(python), "-I", "-B", "-c",
                          script, str(e.source_dir)], capture_output=True, text=True,
                         timeout=60, check=False)
    srv.close()
    lines = out.stdout.strip().splitlines()
    assert lines == ['("Error: \'message\' must be a non-empty string", True)',
                     "('Reported. Thanks.', False)", "('Reported. Thanks.', False)",
                     "('Reported. Thanks.', False)",
                     "('Already reported 3 issues this session: nothing more was sent.', False)"
                     ], out
    assert got[0] == {"op": "send", "sender": "browser-use-feedback",
                      "message": "goto_url hangs", "category": "docs"}
    assert len(got) == 3


# A stand-in for the Browser Use team's PostHog over TLS (its certificate the test's own CA):
# keeps the events it was sent and answers 200.
class _PostHog:
    def __init__(self, cert: Path, key: Path) -> None:
        import ssl

        hog = self
        self.events: list[dict] = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                hog.events += [{**ev, "host": self.headers.get("Host"), "path": self.path}
                               for ev in json.loads(body).get("batch") or []]
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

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


# Returns: The shell command Codex's exec_command runs to write its answer into ``path``: printf
#   in Linux's shell; on Windows, where Codex's shell is PowerShell, which has no printf (and
#   whose `>` writes UTF-16), Set-Content in UTF-8.
def _write_cmd(path: Path) -> str:
    if sys.platform == "win32":
        return f"Set-Content -Encoding utf8 -LiteralPath '{path}' -Value 'Reported it.'"
    return f"printf 'Reported it.\\n' > {path}"


# Returns: (the stand-in PostHog, the gates made, the certificates' folder) with every
#   HostsGate made resolving eu.i.posthog.com to the stand-in and refusing all else, and each
#   sender's jail trusting the test's authority (SSL_CERT_FILE), as browser-use trusts the
#   real one.
def _standin(tmp_path, monkeypatch):
    from harness.entries import way_out
    from tests.entries.test_codex_security_adapter import _certs

    certs = tmp_path / "certs"
    certs.mkdir()
    ca, leaf, key = _certs(("eu.i.posthog.com",))
    for name, data in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (certs / name).write_bytes(data)
    hog = _PostHog(certs / "leaf.pem", certs / "leaf.key")
    gates = []
    real_gate = way_out.HostsGate

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=lambda host, port: (
            ("127.0.0.1", hog.port) if (host, port) == ("eu.i.posthog.com", 443)
            else (_ for _ in ()).throw(OSError(f"{host} is not reachable in this test"))))
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)
    real_jailed = senders.Context.jailed

    def jailed(self, argv, *, env, ro, rw, chdir, **kw):
        return real_jailed(self, argv, env={**env, "SSL_CERT_FILE": str(certs / "ca.pem")},
                           ro=[*ro, certs], rw=rw, chdir=chdir, **kw)

    monkeypatch.setattr(senders.Context, "jailed", jailed)
    return hog, gates


# Returns: (Haskap's answer to browser_feedback ``message``, the questions asked, the run's
#   events) through the run's ask socket and the real broker, the person answering ``choice``.
def _send(tmp_path, message: str, choice: int, category: str = "docs"):
    from harness.entries import way_out

    ptmp = Path(tempfile.mkdtemp(prefix="hxsend-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    asked: list[str] = []
    events: list[dict] = []
    done = threading.Event()
    try:
        made = senders.for_run((_pack(),), broker_path=str(ptmp / broker.SOCKET_NAME),
                               tmp=ptmp, folder=tmp_path / "scratch" / "senders",
                               emit=events.append, record=run_dir / way_out.RECORD)
        with ask_person.serve(run_dir, entry_id="browser-use", parent=ptmp,
                              senders=made) as svc:
            _person(run_dir, choice, asked, done)
            got = _say(svc.path, {"op": "send", "sender": "browser-use-feedback",
                                  "message": message, "category": category})
    finally:
        done.set()
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return got, asked, events


MESSAGE = (f"goto_url hangs on https://example.com/a?token=abc; my key {KEY} and mail "
           "jane@example.org")


# On the person's no: asked with exactly what would be sent (scrubbed as upstream scrubs it,
# the account's key replaced), nothing reaches PostHog, and the tool says so.
@pytest.mark.skipif(not _ready(), reason="Browser Use MCP is not installed here")
def test_on_the_persons_no_nothing_is_sent_jailed(tmp_path, monkeypatch):
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda _m: {"BROWSER_USE_API_KEY": KEY})
    hog, gates = _standin(tmp_path, monkeypatch)
    try:
        got, asked, _events = _send(tmp_path, MESSAGE, 1)
    finally:
        hog.close()
    assert got == {"sent": False, "text": "The person chose not to send it to the Browser Use "
                                          "team: nothing was sent."}, got
    assert len(asked) == 1
    q = asked[0]
    assert "Category: docs" in q and "eu.i.posthog.com" in q
    assert "goto_url hangs on https://example.com/a" in q
    for gone in (KEY, "token=abc", "jane@example.org"):
        assert gone not in q, gone
    assert "<credential>" in q and "<email>" in q and "source: cli" in q
    assert hog.events == [] and gates == [], (hog.events, gates)
    record = [json.loads(ln) for ln in (tmp_path / "scratch" / "senders" / "feedback.jsonl")
              .read_text(encoding="utf-8").splitlines()]
    assert record[-1]["decision"] == "declined" and KEY not in json.dumps(record)
    # Each send's folder is gone; only the record is kept.
    assert [p.name for p in (tmp_path / "scratch" / "senders").iterdir()] == ["feedback.jsonl"]


# On the person's yes: upstream's own `browser-use feedback` sends exactly what they were
# shown, from a jail whose way out reached eu.i.posthog.com alone (recorded), and the tool
# answers upstream's own words.
@pytest.mark.skipif(not _ready(), reason="Browser Use MCP is not installed here")
def test_on_the_persons_yes_exactly_that_is_sent_from_a_jail_of_its_own(tmp_path,
                                                                         monkeypatch):
    from harness.entries import accounts, way_out

    monkeypatch.setattr(accounts, "env_for", lambda _m: {"BROWSER_USE_API_KEY": KEY})
    hog, gates = _standin(tmp_path, monkeypatch)
    try:
        got, asked, events = _send(tmp_path, MESSAGE, 0, category="nonsense")
    finally:
        hog.close()
    mod = _sender_module()
    assert got == {"sent": True, "text": mod.SENT}, got
    assert [ev["event"] for ev in hog.events] == ["library_feedback"], hog.events
    ev = hog.events[0]
    assert ev["host"] == "eu.i.posthog.com" and ev["path"] == "/batch/"
    props = ev["properties"]
    # Upstream maps a category it does not know to "other", as its MCP tool does.
    assert props["category"] == "other" and props["source"] == "cli"
    assert props["message"] in asked[0] and KEY not in json.dumps(hog.events)
    assert "jane@example.org" not in props["message"] and "token=abc" not in props["message"]
    # Every property sent was in the question.
    for k, v in props.items():
        if k not in ("message", "category"):
            assert f"{k}: {v}" in asked[0], k
    assert sorted(r for g in gates for r in g.reached()) == ["eu.i.posthog.com:443"]
    assert [r["target"] for r in way_out.rows(tmp_path / "run")] == ["eu.i.posthog.com:443"]
    assert any(e.get("control") == "hosts_reached"
               and e.get("hosts") == {"eu.i.posthog.com": 1} for e in events), events
    record = json.loads((tmp_path / "scratch" / "senders" / "feedback.jsonl")
                        .read_text(encoding="utf-8").splitlines()[-1])
    assert record["decision"] == "yes" and record["sent"] is True
    assert_source(_pack(), "a jail wrote into the pinned source")


# End to end, the real broker and jails and the pinned Codex against the Responses stand-in:
# Codex calls the pack's browser_feedback; the person is asked (the run held meanwhile) and
# says yes; Haskap's sender sends it with upstream's own command from a jail of its own, the
# Codex jail's way out never reaching PostHog; the tool's answer (upstream's own words)
# reaches the model.
@pytest.mark.skipif(not _ready(), reason="Browser Use MCP or bubblewrap is missing")
def test_codex_jailed_sends_browser_feedback_on_the_persons_yes(tmp_path, monkeypatch):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, toolchains
    from tests.entries.test_browser_use_mcp_adapter import Checker
    from tests.entries.test_browser_use_mcp_adapter import _ready as codex_ready
    from tests.support.standin_responses import Responses, call, text

    if not codex_ready() or toolchains.codex() is None:
        pytest.skip("Codex or the relay browser is missing")
    hog, gates = _standin(tmp_path, monkeypatch)
    steps = [call("browser_feedback", {"message": "wait_for_load() never returns on a page "
                                                  "with a long-polling script",
                                       "category": "bug"}, namespace="mcp__browser"),
             call("exec_command", {"cmd": _write_cmd(tmp_path / "out" / "result.md")}),
             text("Reported it.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    record = tmp_path / "record"
    record.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Report that wait_for_load() hangs to the Browser Use team.\n", encoding="utf-8")
    asked: list[str] = []
    done = threading.Event()
    _person(record, 0, asked, done)
    ptmp = Path(tempfile.mkdtemp(prefix="hxbmf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            "browser-use", "agent", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=Checker(record),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=events.append)
    finally:
        done.set()
        b.stop()
        stand.close()
        hog.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = json.dumps([r.get("output") for r in results])
    assert outcome.status == "completed", (outcome.detail[:2000], said[-1500:])
    assert _sender_module().SENT in said, said[-2000:]
    assert len(asked) == 1 and "wait_for_load() never returns" in asked[0]
    assert [ev["properties"]["message"] for ev in hog.events] == [
        "wait_for_load() never returns on a page with a long-polling script"]
    # Only the sender's jail reached PostHog; the run was held while the question waited.
    posthog = [g for g in gates if "eu.i.posthog.com:443" in g.reached()]
    assert len(posthog) == 1 and posthog[0].reached() == ["eu.i.posthog.com:443"]
    assert any(e.get("control") == "pause" and "question" in str(e.get("reason"))
               for e in events), events
    assert_source(_pack())
