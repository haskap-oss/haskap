# tests/entries/test_frontend_slides_sharing.py
# Purpose: Checks Frontend Slides' last phase in a run: its own, unmodified scripts/export-pdf.sh
#   makes a PDF with the pinned Playwright and browser, and its own scripts/deploy.sh puts a deck
#   on the person's Vercel account through Haskap (adapters/frontend_slides_adapter/sender.py),
#   against a stand-in for Vercel's API: only on the person's yes, exactly the files they were
#   shown, asked again before it replaces a site they have, and with their token never in the jail.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pypdf
import pytest

from harness.entries import accounts, packs, registry, senders
from tests.entries.test_senders import _person
from tests.support import pack_run

ID = "frontend-slides"
SENDER = "frontend-slides-vercel"
TOKEN = "vcp_standin" + "0" * 13
SCRIPTS = "plugins/frontend-slides/skills/frontend-slides/scripts"
DECK = """<!doctype html><html><head><style>body{margin:0}.slide{position:absolute;width:1920px;
height:1080px;visibility:hidden}.slide.active{visibility:visible}</style></head><body>
<section class="slide active"><h1>Haskap one</h1><img src="assets/dot.svg"></section>
<section class="slide"><h1>Haskap two</h1></section></body></html>"""
FILES = {"talk.html": DECK, "assets/dot.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
         ".env": "SECRET=1\n"}


# A stand-in for Vercel's API: takes files and deployments for TOKEN, and knows ``projects``.
class _Vercel:
    def __init__(self, projects=()) -> None:
        me = self
        self.projects, self.files, self.made, self.paths = set(projects), {}, [], []

        class H(BaseHTTPRequestHandler):
            def answer(self, status, doc):
                raw = json.dumps(doc).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def go(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = self.path.split("?")[0]
                me.paths.append(f"{self.command} {self.path}")
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return self.answer(403, {"error": {"message": "Not authorized"}})
                if path.startswith("/v9/projects/"):
                    there = path.rsplit("/", 1)[1] in me.projects
                    return self.answer(200 if there else 404, {} if there else
                                       {"error": {"message": "Project not found"}})
                if path == "/v2/files":
                    sha = self.headers["x-vercel-digest"]
                    assert hashlib.sha1(body, usedforsecurity=False).hexdigest() == sha
                    me.files[sha] = body
                    return self.answer(200, {})
                if path == "/v13/deployments":
                    me.made.append(json.loads(body))
                    return self.answer(200, {"id": "dpl_1", "url": "talk-x1.vercel.app",
                                             "readyState": "QUEUED"})
                return self.answer(200, {"readyState": "READY", "alias": [
                    "talk-git-main-someone.vercel.app", "talk.vercel.app"]})

            do_GET = do_POST = go

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    # Returns: The files of the last deployment, {place: bytes}.
    def deck(self) -> dict[str, bytes]:
        return {f["file"]: self.files[f["sha"]] for f in self.made[-1]["files"]}


@pytest.fixture
def vercel(monkeypatch, tmp_path):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"VERCEL_TOKEN": TOKEN})
    v = _Vercel()
    yield v
    v.srv.shutdown()


# Returns: The adapter's sender, loaded as harness.entries.senders does, asking ``url`` as Vercel.
def _sender(url: str):
    spec = importlib.util.spec_from_file_location(
        "haskap_test_fs_sender", registry.get(ID).adapter_dir / senders.FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.API, mod.EVERY_S = url, 0.01
    return mod


# Hands ``files`` to ``mod`` in pieces and asks for them as project ``name``, the person choosing
#   ``choices`` one after another. Returns: (the answer, what they were asked, the events).
def _share(mod, files: dict, choices: list[int], name: str = "talk"):
    asked, events, left = [], [], list(choices)

    def ask(question, _choices):
        asked.append(question)
        return {"answered": True, "choice": left.pop(0)}

    ctx = SimpleNamespace(ask=ask, emit=events.append, entry=registry.get(ID))
    for path, data in files.items():
        for part in (data[:5], data[5:]):
            got = mod.vercel({"do": "file", "deck": "a" * 32, "path": path,
                              "data": base64.b64encode(part).decode()}, ctx)
            if not got["sent"]:
                return got, asked, events
    return mod.vercel({"do": "deploy", "deck": "a" * 32, "name": name}, ctx), asked, events


GIVEN = {"index.html": b"<h1>Hello</h1>", "assets/a.png": bytes(range(200))}


def test_a_deck_goes_online_only_on_the_persons_yes_and_byte_for_byte(vercel):
    mod = _sender(vercel.url)
    got, asked, events = _share(mod, GIVEN, [1])
    assert got == {"sent": False, "text": "The person chose not to: nothing was put online."}
    assert vercel.paths == [] and "- assets/a.png" in asked[0] and '"talk"' in asked[0]
    got, asked, events = _share(mod, GIVEN, [0])
    assert got == {"sent": True, "text": "https://talk.vercel.app"} and len(asked) == 1
    assert vercel.deck() == GIVEN and vercel.made[0]["target"] == "production"
    assert events[-1]["control"] == "hosts_reached"
    assert not list((mod.paths.data_dir() / "sending").iterdir())


# A file that is not usual in a deck cannot hide among those only counted, nor behind a made-up
# line, and settings with keys never go online.
def test_an_unusual_file_is_named_first_and_the_files_are_counted(vercel):
    mod = _sender(vercel.url)
    many = {**GIVEN, **{f"assets/{n:02}.png": b"x" for n in range(40)}, "z/passwords.txt": b"p"}
    _got, asked, _ = _share(mod, many, [1])
    listed = [ln for ln in asked[0].splitlines() if ln.startswith("- ")]
    assert listed[0].startswith("- z/passwords.txt") and "43 files" in asked[0]
    assert listed[-1] == "- and 18 more"
    for bad in ("a\n- b.png", ".env", ".env.local/a.txt"):
        got, asked, _ = _share(mod, {**GIVEN, bad: b"12345678"}, [0])
        assert not got["sent"] and asked == [] and vercel.made == []


def test_a_site_the_person_has_is_replaced_only_on_a_second_yes(vercel):
    vercel.projects.add("talk")
    mod = _sender(vercel.url)
    got, asked, _ = _share(mod, GIVEN, [0, 1])
    assert not got["sent"] and "already has a project" in asked[1] and vercel.made == []
    got, _asked, _ = _share(mod, GIVEN, [0, 0])
    assert got["sent"] and len(vercel.made) == 1


def test_what_is_no_deck_is_refused_before_anything_is_asked(vercel, monkeypatch):
    mod = _sender(vercel.url)
    for files, name in (({"../x": b"1"}, "talk"), ({"/etc/x": b"1"}, "talk"),
                        ({"a.txt": b"1"}, "talk"), (GIVEN, "../talk"), (GIVEN, "a---b")):
        got, asked, _ = _share(mod, files, [], name)
        assert not got["sent"] and "nothing was sent" in got["text"] and asked == []
        mod._DECKS.clear()
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    got, asked, _ = _share(mod, GIVEN, [])
    assert got["text"] == mod.NOT_CONNECTED and asked == [] and vercel.paths == []


def test_a_token_vercel_does_not_take_is_said_plainly(vercel, monkeypatch):
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"VERCEL_TOKEN": "old",
                                                         "VERCEL_TEAM_ID": "team_1"})
    got, _asked, _ = _share(_sender(vercel.url), GIVEN, [0])
    assert not got["sent"] and "connect the account again" in got["text"]
    assert vercel.paths == ["GET /v9/projects/talk?teamId=team_1"]


def test_its_brief_and_its_accounts_say_how_sharing_works(tmp_path):
    e = registry.get(ID)
    assert packs.problems(e) == [] and e.manifest.pack.accounts_apart == ("vercel",)
    text = packs.brief(e, tmp_path / "out")
    assert "export-pdf.sh" in text and "deploy.sh" in text


ready = pytest.mark.skipif(not pack_run.ready(ID), reason="the pack, Codex or bubblewrap is missing")


# Runs ``lines`` in the pack's run, the person answering ``choice`` to every question and Vercel
#   standing in at ``vercel``. Returns: (what each printed, its working copy, the questions).
def _jailed(tmp_path, monkeypatch, vercel, lines, choice=0):
    from tests.entries.test_browser_use_mcp_adapter import Checker

    real = senders.for_run

    def for_run(*a, **kw):
        made = real(*a, **kw)
        for handler in made.values():
            handler.__defaults__[0].__globals__.update(API=vercel.url, EVERY_S=0.01)
        return made

    monkeypatch.setattr(senders, "for_run", for_run)
    record, asked, done = tmp_path / "record", [], threading.Event()
    record.mkdir()
    _person(record, choice, asked, done)
    try:
        said, ws, outcome, _ = pack_run.commands(tmp_path, monkeypatch, ID, "slides", lines,
                                                 files=FILES, checker=Checker(record))
    finally:
        done.set()
    assert len(said) == len(lines), (outcome, said)
    return said, ws, asked


@ready
def test_jailed_its_own_export_script_makes_a_pdf(tmp_path, monkeypatch, vercel):
    at = registry.get(ID).source_dir / SCRIPTS
    said, ws, asked = _jailed(tmp_path, monkeypatch, vercel, [
        f"bash {at}/export-pdf.sh talk.html $PWD/talk.pdf 2>&1 | tail -40"])
    pdf = ws / "talk.pdf"
    assert pdf.is_file(), said[0]
    pages = pypdf.PdfReader(pdf).pages
    assert len(pages) == 2 and all(len(p.images) == 1 for p in pages) and asked == []


@ready
def test_jailed_its_own_deploy_script_shares_on_the_persons_yes(tmp_path, monkeypatch, vercel):
    at = registry.get(ID).source_dir / SCRIPTS
    said, _ws, asked = _jailed(tmp_path, monkeypatch, vercel, [
        "env; cat /proc/[0-9]*/environ 2>/dev/null | tr '\\0' '\\n' | grep -i vercel; echo looked",
        f"bash {at}/deploy.sh talk.html 2>&1"])
    assert "looked" in said[0] and TOKEN not in "".join(said) and "VERCEL_" not in said[0]
    assert "https://talk.vercel.app" in said[1], said[1]
    assert len(asked) == 1 and "- index.html" in asked[0] and "- assets/dot.svg" in asked[0]
    deck = vercel.deck()
    assert deck["index.html"].decode() == DECK and ".env" not in deck


@ready
def test_jailed_its_own_deploy_script_shares_nothing_on_a_no(tmp_path, monkeypatch, vercel):
    at = registry.get(ID).source_dir / SCRIPTS
    said, _ws, asked = _jailed(tmp_path, monkeypatch, vercel,
                               [f"bash {at}/deploy.sh talk.html 2>&1"], choice=1)
    assert "The person chose not to" in said[0] and len(asked) == 1 and vercel.paths == []
