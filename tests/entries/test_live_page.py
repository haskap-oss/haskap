# tests/entries/test_live_page.py
# Purpose: A project's own page for a person at work (adapters/_shared/page.py and its
#   injail/live_page.py), against a small server standing in for a project's: its page is given
#   the bar only when it is opened in a tab of its own, everything else (frames, uploads, a
#   stream, a WebSocket) passes as it is; "Edit files" reads and writes only the working copy's
#   files that match, never through a link and never over one changed since; Done ends the work
#   with 0, the server's own end is this one's, and a stop ends both; its words are in the
#   person's language.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where there is no Linux.

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from adapters._shared import page

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="a page of its own opens on Linux only")

# A project's server: a page (chunked), an upload it gives back, a stream, an echoing WebSocket
# (only its upgrade and raw bytes: the page must not read them), and an end with status 7.
SERVER = r'''
import os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == "/ws":
            self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                             b"Connection: Upgrade\r\n\r\n")
            while data := self.connection.recv(100):
                self.wfile.write(data.upper())
            self.close_connection = True
            return
        if self.path == "/end":
            os._exit(7)
        self.send_response(200)
        if self.path == "/stream":
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"data: one\n\n")
            time.sleep(3)
            self.wfile.write(b"data: two\n\n")
            self.close_connection = True
            return
        self.send_header("Content-Type", "text/html")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        host = self.headers.get("Host", "")
        for part in ("<html><head><title>x</title>", "</head><body>" + host, "</body></html>"):
            self.wfile.write(f"{len(part):x}\r\n{part}\r\n".encode())
        self.wfile.write(b"0\r\n\r\n")
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[::-1])
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''
WORDS = {"lang": "en", "dir": "ltr", "not_here": "not one of them", "not_saved": "not saved:"}


# Returns: A loopback port nothing listens on now.
def _free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# A page in front of SERVER, on the working copy ``ws``.
class Shown:
    def __init__(self, tmp: Path, ws: Path, edit=("*.md", ".rc*")):
        (tmp / "server.py").write_text(SERVER, encoding="utf-8")
        (tmp / "words.json").write_text(json.dumps(WORDS), encoding="utf-8")
        self.port, self.inner = _free(), _free()
        self.proc = subprocess.Popen(
            ["/usr/bin/python3", "-I", str(page.SCRIPT), "--port", str(self.port), "--inner",
             str(self.inner), "--name", "Stand-in", "--words", str(tmp / "words.json"),
             "--open", "/", *(a for p in edit for a in ("--edit", p)), "--",
             "/usr/bin/python3", "-I", str(tmp / "server.py"), str(self.inner)],
            cwd=ws, stdout=subprocess.PIPE, text=True)
        assert self.proc.stdout.readline() == "Haskap: Stand-in starts its page\n"
        assert self.proc.stdout.readline() == "Haskap: Stand-in opens its page\n"

    # Returns: (status, body) of ``path``, with ``headers``, a POST of ``body`` when given.
    def ask(self, path: str, body: bytes | None = None, **headers) -> tuple[int, bytes]:
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body, headers={
            k.replace("_", "-"): v for k, v in headers.items()})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    # Returns: (status, answer) of saving ``text`` to ``path``.
    def save(self, path: str, text: str, mark: str) -> tuple[int, dict]:
        code, got = self.ask("/__haskap/file", json.dumps(
            {"path": path, "text": text, "mark": mark}).encode(), X_Haskap="1")
        return code, json.loads(got)


@pytest.fixture
def shown(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    s = Shown(tmp_path, ws)
    yield s, ws
    s.proc.terminate()
    s.proc.wait(20)


def test_only_a_page_of_its_own_tab_is_given_the_bar(shown):
    s, _ws = shown
    code, got = s.ask("/", Sec_Fetch_Dest="document")
    assert code == 200 and got.count(b'/__haskap/bar.js') == 1
    assert got.index(b"bar.js") < got.index(b"</head>")
    # (Its server is asked with the address the browser used, so its own links hold.)
    assert f"127.0.0.1:{s.port}".encode() in got
    assert b"bar.js" not in s.ask("/", Sec_Fetch_Dest="iframe")[1]
    code, bar = s.ask("/__haskap/bar.js")
    assert code == 200 and b"HASKAP_GIVEN\"" not in bar and b'"name": "Stand-in"' in bar


def test_what_is_not_a_page_passes_as_it_is(shown):
    s, _ws = shown
    big = b"abc" * 200000
    assert s.ask("/up", big) == (200, big[::-1])
    # A stream arrives as it is said, not at its end.
    with socket.create_connection(("127.0.0.1", s.port), 10) as c:
        c.sendall(b"GET /stream HTTP/1.1\r\nHost: x\r\n\r\n")
        t, got = time.monotonic(), b""
        while b"data: one" not in got:
            got += c.recv(1000)
        assert time.monotonic() - t < 2 and b"data: two" not in got
    with socket.create_connection(("127.0.0.1", s.port), 10) as c:
        c.sendall(b"GET /ws HTTP/1.1\r\nHost: x\r\nConnection: keep-alive, Upgrade\r\n"
                  b"Upgrade: websocket\r\n\r\n")
        got = b""
        while b"\r\n\r\n" not in got:
            got += c.recv(1000)
        assert b" 101 " in got and b"Connection: Upgrade" in got
        c.sendall(b"hello")
        assert c.recv(100) == b"HELLO"


def test_the_files_it_edits_are_the_working_copys_own(shown, tmp_path):
    s, ws = shown
    (ws / "deck.md").write_bytes(b"# One\r\n")
    (ws / "deck.md").chmod(0o640)
    (ws / "sub").mkdir()
    (ws / "sub" / "b.md").write_text("b", encoding="utf-8")
    (ws / ".rc.yml").write_text("r", encoding="utf-8")
    (ws / ".hidden.md").write_text("h", encoding="utf-8")
    (ws / "code.py").write_text("p", encoding="utf-8")
    for d in (".git", "node_modules"):
        (ws / d).mkdir()
        (ws / d / "c.md").write_text("c", encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("secret", encoding="utf-8")
    (ws / "link.md").symlink_to(outside)
    (ws / "away").symlink_to(tmp_path)
    assert json.loads(s.ask("/__haskap/files")[1]) == {"files": [".rc.yml", "deck.md", "sub/b.md"]}
    for bad in ("../outside.md", str(outside), "link.md", "away/outside.md", "code.py",
                ".git/c.md", "node_modules/c.md", ".hidden.md", "", "sub/../deck.md"):
        code, got = s.ask("/__haskap/file?path=" + bad)
        assert code == 404 and b"not one of them" in got, bad
        assert s.save(bad, "x", "")[0] == 400, bad
    assert outside.read_text(encoding="utf-8") == "secret"
    code, got = s.ask("/__haskap/file?path=deck.md")
    got = json.loads(got)
    assert code == 200 and got["text"] == "# One\r\n"
    code, new = s.save("deck.md", "# Two\r\n", got["mark"])
    assert code == 200 and (ws / "deck.md").read_bytes() == b"# Two\r\n"
    assert (ws / "deck.md").stat().st_mode & 0o777 == 0o640
    # One changed since it was read, and a new one of a name that is taken, are not written over.
    (ws / "deck.md").write_text("# Someone else's", encoding="utf-8")
    assert s.save("deck.md", "mine", new["mark"])[0] == 409
    assert s.save("deck.md", "", "")[0] == 409
    assert (ws / "deck.md").read_text(encoding="utf-8") == "# Someone else's"
    assert s.save("more/new.md", "n", "")[0] == 200
    assert (ws / "more" / "new.md").read_text(encoding="utf-8") == "n"
    # Another site's page cannot send the header a change needs without being told it may.
    assert s.ask("/__haskap/file", b'{"path":"deck.md","text":"x","mark":""}')[0] == 404
    assert s.ask("/__haskap/done", b"")[0] == 404 and s.proc.poll() is None


def test_done_ends_it_as_complete_and_its_servers_end_is_its_own(tmp_path):
    (tmp_path / "ws").mkdir()
    s = Shown(tmp_path, tmp_path / "ws")
    assert s.ask("/__haskap/done", b"", X_Haskap="1") == (200, b'{"ok": true}')
    assert s.proc.wait(20) == 0 and "Stand-in is done" in s.proc.stdout.read()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", s.inner), 2)
    s = Shown(tmp_path, tmp_path / "ws", edit=())
    # (With no file to edit there is no "Edit files".)
    assert s.ask("/__haskap/edit")[0] == 404 and s.ask("/__haskap/files")[0] == 404
    with pytest.raises(OSError):
        s.ask("/end")
    assert s.proc.wait(20) == 7
    s = Shown(tmp_path, tmp_path / "ws")
    s.proc.send_signal(signal.SIGTERM)
    assert s.proc.wait(20) not in (0, None)
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", s.inner), 2)


# A working copy with links in it that lead to the person's own folders (a project can carry them, and an earlier
# step leave them): what an entry puts there before its page opens is written through none of them.
@pytest.mark.skipif(sys.platform == "win32", reason="these pages open on Linux only")
def test_a_projects_first_files_are_written_through_no_link(tmp_path):
    from types import SimpleNamespace

    from adapters.bernstein_adapter import runner as bernstein
    from adapters.d2_adapter import runner as d2
    from adapters.motion_canvas_adapter import runner as motion
    from adapters.strudel_adapter import runner as strudel

    ws, mine, scratch = tmp_path / "ws", tmp_path / "mine", tmp_path / "scratch"
    for d in (ws / "own", mine / "skill", scratch):
        d.mkdir(parents=True)
    (mine / "package.json").write_text("mine", encoding="utf-8")
    ctx = SimpleNamespace(workspace=ws, scratch=scratch)
    for name, start in (("diagram.d2", lambda: d2.watched(ws, "")), ("pattern.js", lambda: strudel.pattern(ws, "")),
                        ("slides.md", lambda: page.first(ws, "slides.md", b"# One"))):
        (ws / name).symlink_to(mine / name)
        with pytest.raises(ValueError, match=f"{name} in the working copy is a link"):
            start()
        (ws / name).unlink()
        start()
        assert (ws / name).read_bytes()
    # Motion Canvas's starter project, into a folder with a link in the place of one of its files.
    starter = tmp_path / "starter"
    (starter / "src").mkdir(parents=True)
    for name in ("package.json", "gitignore", "src/project.ts"):
        (starter / name).write_text(f"its {name}", encoding="utf-8")
    (ws / "motion").mkdir()
    (ws / "motion" / "package.json").symlink_to(mine / "package.json")
    motion.begin(starter, ws, ws / "motion")
    assert sorted(p.relative_to(ws).as_posix() for p in (ws / "motion").rglob("*")) == [
        "motion/package.json", "motion/src", "motion/src/project.ts"]
    assert (ws / "motion" / "package.json").read_text(encoding="utf-8") == "its package.json"
    # What stands there only for the run.
    (ws / "away").symlink_to(mine)
    with pytest.raises(ValueError, match="link out of the working copy"):
        page.make(ctx, ws / "away" / "node_modules", to=scratch)
    page.passing(ctx, ws / "away" / "preview")
    assert not page._MADE
    page.make(ctx, ws / "vite.config.mts", "x")
    (ws / "vite.config.mts").unlink()
    os.mkfifo(ws / "vite.config.mts")
    ending = threading.Thread(target=page.ended, args=(ctx,), daemon=True)
    ending.start()
    ending.join(5)
    assert not ending.is_alive()
    # Bernstein's copy of the project's skills, which its sandbox reads.
    (ws / "own" / "skills" / "a").mkdir(parents=True)
    (ws / ".codex").symlink_to("own")
    (ws / ".agents").mkdir()
    (ws / ".agents" / "skills").symlink_to(mine)
    bernstein.project_skills(ws, scratch / "project-skills")
    assert [p.name for p in (scratch / "project-skills").iterdir()] == ["a"]
    assert sorted(p.name for p in mine.iterdir()) == ["package.json", "skill"]
    assert (mine / "package.json").read_text(encoding="utf-8") == "mine"


def test_its_words_are_in_the_persons_language(monkeypatch):
    from harness.runtime import language

    english = page.words()
    assert english["done"] == "Done" and english["dir"] == "ltr"
    for code, *_ in language.LANGUAGES:
        monkeypatch.setattr(language, "current", lambda c=code: c)
        said = page.words()
        assert said["lang"] == code and said["dir"] == ("rtl" if code in ("ar", "he") else "ltr")
        if code != "en":
            same = [k for k in english if k not in ("dir",) and said[k] == english[k]]
            assert same == [], (code, same)


def test_the_page_scripts_are_sound():
    import shutil

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not here")
    html = (page.INJAIL / "page_edit.html").read_text(encoding="utf-8")
    script = html.split("<script>")[1].split("</script>")[0]
    for text in (script, (page.INJAIL / "page_bar.js").read_text(encoding="utf-8")):
        assert text.count('"HASKAP_GIVEN"') == 1
        got = subprocess.run([node, "--check", "-"], input=text, capture_output=True, text=True, check=False,
                             env={**os.environ, "NODE_OPTIONS": ""})
        assert got.returncode == 0, got.stderr
