# tests/entries/test_auto_editor_skills.py
# Purpose: auto-editor's agent mode (its five skills, with auto-editor, its yt-dlp and its
#   speech model as their commands), and its download of a video a task names by its address: the
#   run reaches the web for that alone, and a run that names none has no network.
# Used by: pytest. The jailed tests are skipped where auto-editor, its optional data, Codex or the
#   sandbox is missing; nothing is downloaded from the internet.

from __future__ import annotations

import http.server
import shutil
import socket
import tempfile
import threading
from pathlib import Path

import pytest

from harness.entries import install, manifest, packs, registry, way_out
from tests.support import pack_run

ID = "auto-editor"
# A documentation address and name that stand for a site (tests/entries/test_web_way_out.py).
SITE, NAME = "203.0.113.10", "site.haskap-stand-in.org"


def _entry():
    return registry.get(ID)


def _here(*sets: str) -> bool:
    e = _entry()
    return pack_run.ready(ID) and all(install.optional_ready(e, s) is not None for s in sets)


LINK = f"link-{install.platform_key()}"


# The site: auto-editor's own example clip, by plain HTTP, the run's address check pointed at it.
@pytest.fixture
def site(monkeypatch):
    from harness.runtime import browser_gate

    clip = (_entry().source_dir / "example.mp4").read_bytes()
    asked: list[str] = []

    class Pages(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.do_GET(body=False)

        def do_GET(self, body=True):
            asked.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(clip)))
            self.end_headers()
            if body:
                self.wfile.write(clip)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host in (SITE, NAME) and port in browser_gate.PORTS:
            return ((socket.AF_INET, ("127.0.0.1", server.server_address[1])),), ""
        return real(host, port, local=False)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    yield asked
    server.shutdown()
    server.server_close()


def test_it_gives_every_skill_auto_editor_publishes():
    e = _entry()
    published = {p.parent.name for p in (e.source_dir / "skills").glob("*/SKILL.md")}
    assert {s.name for s in e.manifest.pack.skills} == published and len(published) == 5
    assert packs.problems(e) == []


def test_only_its_edit_and_a_named_address_have_the_web(monkeypatch):
    m = _entry().manifest
    assert m.network.web == "none"
    assert {p.id for p in m.entry_points if p.web} == {"cut-silence", "edit"}
    assert manifest.agent_web(m)
    # On a Mac, whose jail cannot send every connection to the way out, its host has none.
    monkeypatch.setattr(manifest.sys, "platform", "darwin")
    assert not manifest.agent_web(m)
    assert not manifest.agent_web(registry.get("guarddog").manifest)


# Returns: The launch of a cut of ``task`` with nothing fetched (``folder`` its link tools).
def _plan(tmp_path, monkeypatch, task):
    from adapters._shared import scanner
    from harness.entries.contract import RunContext
    from tests.entries.test_auto_editor_adapter import _runner

    folder = tmp_path / "link"
    (folder / "yt-dlp").mkdir(parents=True, exist_ok=True)
    (folder / "yt-dlp" / "yt-dlp_linux").write_text("")
    monkeypatch.setattr(install, "optional_ready", lambda e, n: folder)
    monkeypatch.setattr(scanner, "program", lambda c: "/x/auto-editor")
    e, ws = _entry(), tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "in.mp4").write_bytes(b"x")
    (tmp_path / "t.md").write_text(task)
    return _runner().RUNNER.prepare(RunContext(
        entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path, workspace=ws,
        outputs_dir=tmp_path / "o", scratch=tmp_path / "s", inputs={"task": tmp_path / "t.md"},
        connection="api_key", model="", proxy_port=0, proxy_token=""))


@pytest.mark.skipif(LINK not in _entry().manifest.install.optional_data,
                    reason="not pinned for this platform")
def test_an_address_is_given_to_auto_editor_and_none_means_no_network(tmp_path, monkeypatch):
    plan = _plan(tmp_path, monkeypatch, "margin: 0.1s\n")
    assert plan.offline and str(tmp_path / "ws/in.mp4") in plan.argv
    assert "--yt-dlp-location" not in plan.argv and "HTTPS_PROXY" not in plan.env
    plan = _plan(tmp_path, monkeypatch, f"url: https://{NAME}/a.mp4\nurl: https://{NAME}/b\n")
    assert not plan.offline and str(tmp_path / "ws/in.mp4") not in plan.argv
    assert plan.argv.count(f"https://{NAME}/a.mp4") == plan.argv.count(f"https://{NAME}/b") == 1
    assert plan.argv[-1] == "-f bestvideo+bestaudio/best"
    assert plan.env["HTTPS_PROXY"] == "http://127.0.0.1:18080"
    # The person's own yt-dlp options are kept, and one that would run a program is refused.
    plan = _plan(tmp_path, monkeypatch, f"url: https://{NAME}/a\n"
                 "auto-editor: --yt-dlp-extras '-f worst --no-playlist'\n")
    assert plan.argv[-1] == "-f worst --no-playlist"
    for bad in ("--exec id", "--exe=id", "--netrc-cmd id", "--config-locations /x"):
        with pytest.raises(ValueError, match="does not run"):
            _plan(tmp_path, monkeypatch, f"url: https://{NAME}/a\n"
                  f"auto-editor: --yt-dlp-extras '{bad}'\n")
    with pytest.raises(ValueError, match="address"):
        _plan(tmp_path, monkeypatch, "url: file:///etc/passwd\n")


# Returns: (the outcome, the outputs folder, its connections) of a real cut of ``task``.
def _cut(tmp_path, task, files=()):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_auto_editor_adapter import _Checker

    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    for f in files:
        shutil.copyfile(f, ws / "in.mp4")
    (tmp_path / "task.md").write_text(task)
    ptmp = Path(tempfile.mkdtemp(prefix="hxa-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    checker = _Checker()
    checker.run_dir = tmp_path
    try:
        outcome = entry_run.run_entry(
            ID, "cut-silence", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=0,
            provider="", workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": tmp_path / "task.md"}, connection="api_key", model="",
            checker=checker, broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, tmp_path / "out", way_out.rows(tmp_path)


@pytest.mark.skipif(not _here(LINK), reason="auto-editor, its yt-dlp or the sandbox is missing")
def test_jailed_a_video_named_by_its_address_is_downloaded_and_cut(tmp_path, site):
    outcome, out, rows = _cut(tmp_path / "a", f"url: http://{NAME}/talk.mp4\n")
    clip = _entry().source_dir / "example.mp4"
    assert outcome.status == "completed", outcome
    assert 0 < (out / "edited.mp4").stat().st_size < clip.stat().st_size
    assert "/talk.mp4" in site and rows and {r["allowed"] for r in rows} == {True}
    assert all(NAME in r["target"] or SITE in r["target"] for r in rows), rows
    # A task that names none reaches nothing.
    site.clear()
    outcome, out, rows = _cut(tmp_path / "b", "margin: 0.1s\n", [clip])
    assert outcome.status == "completed" and (out / "edited.mp4").is_file()
    assert not site and not rows


@pytest.mark.skipif(not _here(LINK, "whisper-base"),
                    reason="auto-editor, its optional data, Codex or the sandbox is missing")
def test_jailed_its_skills_commands_edit_download_and_transcribe(tmp_path, monkeypatch, site):
    clip = (_entry().source_dir / "example.mp4").read_bytes()
    said, ws, outcome, checker = pack_run.commands(tmp_path, monkeypatch, ID, "edit", [
        "auto-editor info in.mp4 --json",
        "auto-editor in.mp4 --edit audio:-19dB --margin 0.2s --no-open -o cut.mp4 --progress none",
        "auto-editor in.mp4 --export premiere --no-open -o cut.xml --progress none",
        f"auto-editor http://{SITE}/talk.mp4 --no-open -o link.mp4 --progress none",
        "auto-editor whisper in.mp4 $AUTO_EDITOR_WHISPER/ggml-base.bin --format srt -o in.srt",
        "yt-dlp --version"], files={"in.mp4": clip}, wait_ms=240_000)
    assert "streams" in said[0] or "video" in said[0], (outcome, said)
    for name in ("cut.mp4", "link.mp4"):
        assert (ws / name).is_file(), (name, said)
        assert 0 < (ws / name).stat().st_size < len(clip), (name, said)
    assert "<xmeml" in (ws / "cut.xml").read_text("utf-8", "replace"), said[2]
    assert "/talk.mp4" in site
    assert (ws / "in.srt").is_file(), said[4]
    assert "2026.12.12" in said[5], said[5]
    assert any(c.startswith("auto-editor in.mp4") for c in checker.asked)
