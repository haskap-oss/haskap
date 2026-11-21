# tests/entries/test_podcastfy_adapter.py
# Purpose: Checks the Podcastfy entry ("Turn my notes into a podcast"): its manifest (its 0.4.3
#   release commit, Apache-2.0 with its NOTICE, pages only through Haskap's fetch, every
#   program it starts checked at the kernel), its lockfile (wheels by hash; numpy 2 for Kokoro;
#   LangSmith before its public-prompt refusal), the task's settings and refusals, the
#   environment it is given (its model through LiteLLM's litellm_proxy at the proxy, its voice
#   and prompts on loopback, no *_API_KEY but the grant token), the shim's LangSmith answers
#   (only the pinned prompts); and, where it is installed, that its pinned prompts are prompt
#   templates only, and the real jail making a podcast from notes against a scripted model:
#   Kokoro reads both hosts, FFmpeg joins them, every program checked at the kernel.
# Used by: pytest (scripts/run_tests.py collects it). Live (a page through Haskap's fetch too):
#   scripts/live_entry.py podcastfy claude-code/<model> make-podcast.

from __future__ import annotations

import json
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

ENTRY = "podcastfy"
ROOT = Path(__file__).resolve().parents[2]
SHIM = ROOT / "adapters" / "podcastfy_adapter" / "shim"
SCRIPT = ("<Person1>Welcome to Berry Talk! Today: the haskap berry.</Person1>"
          "<Person2>It survives winters down to minus forty six degrees?</Person2>"
          "<Person1>It does, and it ripens two weeks before strawberries.</Person1>"
          "<Person2>Then it is the first berry of summer.</Person2>")


def _entry():
    return registry.get(ENTRY)


def _mod():
    from adapters.podcastfy_adapter import runner

    return runner


def _installed() -> Path | None:
    return install.installed(_entry())


def _ctx(tmp_path: Path, text: str, *, search_token: str = "") -> RunContext:
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=_installed() or tmp_path / "install",
                      workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs={"task": task},
                      connection="api_key", model="openai/gpt-4.1-mini",
                      proxy_port=broker.PROXY_PORT, proxy_token="hx-grant-token",
                      search_token=search_token)


# ------------------------------------------------------------------ manifest and lockfile


def test_its_manifest_pins_its_release_and_reads_pages_through_haskap():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "cc3b30c08312074accdfb1e7b4769a660919652a"
    assert (m.upstream.licence, m.upstream.licence_files) == ("Apache-2.0", ("LICENSE",
                                                                            "NOTICE"))
    assert e.source_refusal() == ""
    assert (m.kind, m.shelf, m.group) == ("own-client", "content", "audio")
    assert m.network.fetch == "haskap" and m.network.search == "none"
    # YouTube transcripts and Edge voices through the public-web way out.
    assert m.network.hosts == () and m.network.web == "public"
    assert m.controls["risky_commands"] == "execve-audit"
    assert m.models.env.base_url == "LITELLM_PROXY_API_BASE"
    data = {d.to: d for d in m.install.data}
    for p in _mod().PROMPTS:
        assert data[f"prompts/{p}.json"].url == f"https://api.smith.langchain.com/commits/{p}"
    kokoro = {d.to: d.sha256 for d in registry.get("kokoro-onnx").manifest.install.data}
    assert all(data[k].sha256 == v for k, v in kokoro.items())
    from harness.runtime import toolchains

    # FFmpeg: the PyPI wheel Haskap pins for its own FFmpeg, its two programs in ffmpeg/bin.
    ff = data["ffmpeg/bin"]
    assert ff.url.startswith("https://files.pythonhosted.org/")
    assert (ff.sha256, ff.member) == (toolchains.declared()["ffmpeg"]["sha256"],
                                      toolchains.declared()["ffmpeg"]["member"])
    assert {"ffmpeg", "ffprobe"} <= set(ff.only)


def test_its_prompts_are_the_ones_its_config_names():
    cfg = (_entry().source_dir / "podcastfy" / "config.yaml").read_text()
    for p in _mod().PROMPTS:
        owner_repo, commit = p.rsplit("/", 1)
        assert f'"{owner_repo}"' in cfg and f'"{commit}"' in cfg


def test_its_lockfile_is_hash_pinned_with_kokoros_numpy_and_langsmith_before_0_8():
    lock = (_entry().adapter_dir / "requirements.lock").read_text()
    pins = dict(ln.split(" ")[0].split("==") for ln in lock.splitlines()
                if ln and not ln[0].isspace() and "==" in ln)
    assert pins["kokoro-onnx"] == "0.6.1" and pins["numpy"].startswith("2.")
    major, minor = (int(x) for x in pins["langsmith"].split(".")[:2])
    assert (major, minor) < (0, 8)
    assert lock.count("--hash=sha256:") >= len(pins)
    assert "streamlit" not in pins and "torch" not in pins


# ------------------------------------------------------------------ task and environment


def test_a_task_gives_its_pages_settings_and_notes():
    got = _mod().parse_task("url: https://example.org/a\nlanguage: Spanish\nlength: long\n"
                            "name: Berry Talk\nSome notes.\n")
    assert got["urls"] == ["https://example.org/a"] and got["notes"] == "Some notes."
    assert got["voices"] == ["ef_dora", "em_alex"] and got["longform"] is True
    conv = _mod().conversation(got)
    assert conv["output_language"] == "Spanish" and conv["podcast_name"] == "Berry Talk"
    tts = conv["text_to_speech"]
    assert tts["default_tts_model"] == "openai"
    assert tts["openai"]["default_voices"] == {"question": "ef_dora", "answer": "em_alex"}


# Its topic search (Gemini with Google Search grounding, through Haskap's Gemini route by the
# interception of its hard-coded Google address) and its pictures (given inline to the run's
# model) are its own.
def test_its_topic_search_and_pictures_are_its_own(tmp_path):
    import sys

    m = _mod()
    got = m.parse_task("topic: haskap berries in Canada\n")
    assert got["topic"] == "haskap berries in Canada"
    man = registry.load_one("podcastfy").manifest
    assert man.models.intercept == ("generativelanguage.googleapis.com",
                                    "texttospeech.googleapis.com")
    assert man.network.gemini is True
    shim_dir = str(m.HERE / "shim")
    sys.path.insert(0, shim_dir)
    try:
        import haskap_podcastfy_run as shim
    finally:
        sys.path.remove(shim_dir)
    pic = tmp_path / "berry.png"
    pic.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    assert shim.inline_picture(pic).startswith("data:image/png;base64,iVBORw0KGg")


# Edge voices (its own free default, Microsoft's read-aloud service), by default its own two or
# the two named; a YouTube link is its own transcriber's, needing no Haskap fetch.
def test_edge_voices_and_youtube_links_are_its_own():
    m = _mod()
    got = m.parse_task("voices: edge\nurl: https://www.youtube.com/watch?v=abc\nnotes\n")
    assert (got["tts"], got["voices"]) == ("edge", list(m.EDGE_VOICES))
    tts = m.conversation(got)["text_to_speech"]
    assert tts["default_tts_model"] == "edge" and "openai" not in tts
    assert tts["edge"]["default_voices"] == {"question": "en-US-JennyNeural",
                                             "answer": "en-US-EricNeural"}
    named = m.parse_task("voices: edge en-GB-SoniaNeural, en-GB-RyanNeural\nnotes\n")
    assert named["voices"] == ["en-GB-SoniaNeural", "en-GB-RyanNeural"]
    assert m.parse_task("notes\n")["tts"] == "openai"
    eleven = m.parse_task("voices: elevenlabs\nnotes\n")
    assert (eleven["tts"], eleven["voices"]) == ("elevenlabs", list(m.ELEVENLABS_VOICES))
    conv = m.conversation(eleven)["text_to_speech"]
    assert conv["default_tts_model"] == "elevenlabs"
    assert conv["elevenlabs"]["default_voices"] == {"question": "Chris", "answer": "Jessica"}
    assert registry.load_one("podcastfy").manifest.accounts == ("elevenlabs",)
    assert m.is_youtube("https://youtu.be/abc") and m.is_youtube(
        "https://m.youtube.com/watch?v=x") and not m.is_youtube("https://example.org/watch")


# OpenAI's own voices are its "openai" provider at Haskap's speech route (paid by an OpenAI API
# key, harness.runtime.speech): its two voices and model by default, or the ones named.
def test_openai_voices_are_its_openai_provider_at_the_speech_route():
    m = _mod()
    got = m.parse_task("voices: openai\nnotes\n")
    assert (got["tts"], got["voices"], got["openai_model"]) == (
        "openai", ["echo", "shimmer"], "tts-1-hd")
    tts = m.conversation(got)["text_to_speech"]["openai"]
    assert tts == {"default_voices": {"question": "echo", "answer": "shimmer"},
                   "model": "tts-1-hd"}
    named = m.parse_task("voices: openai alloy, nova, gpt-4o-mini-tts\nnotes\n")
    assert (named["voices"], named["openai_model"]) == (["alloy", "nova"], "gpt-4o-mini-tts")
    # Kokoro's voices keep Kokoro.
    assert m.conversation(m.parse_task("notes\n"))["text_to_speech"]["openai"]["model"] == \
        "kokoro"
    net = registry.load_one("podcastfy").manifest.network
    assert net.speech is True and net.gemini is True
    with pytest.raises(ValueError, match="two of OpenAI's voices"):
        m.parse_task("voices: openai af_heart, echo\nnotes\n")


# Google's voices are its "gemini" and "geminimulti" providers (Google Cloud Text-to-Speech,
# through Haskap's route for it on the Gemini key, harness.runtime.cloud_tts).
def test_google_voices_are_its_cloud_text_to_speech_providers():
    m = _mod()
    got = m.parse_task("voices: google\nnotes\n")
    tts = m.conversation(got)["text_to_speech"]
    assert tts["default_tts_model"] == "gemini" and tts["gemini"] == {
        "default_voices": {"question": "en-US-Journey-D", "answer": "en-US-Journey-O"}}
    named = m.parse_task("voices: google en-GB-Studio-B, en-GB-Studio-C\nnotes\n")
    assert named["voices"] == ["en-GB-Studio-B", "en-GB-Studio-C"]
    multi = m.conversation(m.parse_task("voices: google-multi\nnotes\n"))["text_to_speech"]
    assert multi["default_tts_model"] == "geminimulti" and multi["geminimulti"] == {
        "default_voices": {"question": "R", "answer": "S"}, "model": "en-US-Studio-MultiSpeaker"}
    assert "texttospeech.googleapis.com" in registry.load_one("podcastfy").manifest.models.intercept
    with pytest.raises(ValueError, match="two of Google's voices"):
        m.parse_task("voices: google echo\nnotes\n")


@pytest.mark.parametrize("text, why", [
    ("url: file:///etc/passwd\n", "not a web page"),
    ("voices: edge alloy, echo\nnotes\n", "two Edge voices"),
    ("language: Klingon\nnotes\n", "Kokoro does not read"),
    ("voices: alloy, echo\nnotes\n", "two Kokoro voices"),
    ("length: medium\nnotes\n", "short or long"),
])
def test_a_task_it_cannot_do_is_refused(text, why):
    with pytest.raises(ValueError, match=why):
        _mod().parse_task(text)


@pytest.mark.skipif(_installed() is None, reason="Podcastfy is not installed")
def test_its_environment_routes_model_voice_and_prompts(tmp_path):
    with pytest.raises(ValueError, match="nothing to make a podcast of"):
        _mod().RUNNER.prepare(_ctx(tmp_path, "length: short\n"))
    with pytest.raises(ValueError, match="Haskap's fetch"):
        _mod().RUNNER.prepare(_ctx(tmp_path, "url: https://example.org/\n"))
    plan = _mod().RUNNER.prepare(_ctx(tmp_path, "url: https://example.org/\nnotes\n",
                                      search_token="hx-search-token"))
    env = plan.env
    assert env["LITELLM_PROXY_API_BASE"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert env["LITELLM_PROXY_API_KEY"] == "hx-grant-token"
    assert env["OPENAI_BASE_URL"] == "http://127.0.0.1:8880/v1"
    assert env["LANGSMITH_ENDPOINT"] == "http://127.0.0.1:8880"
    assert env["HASKAP_SEARCH_TOKEN"] == "hx-search-token" and env["HASKAP_FETCH_URL"]
    # No key but the grant token; its voice's placeholder is in its documented .env.
    assert [k for k in env if k.endswith("_API_KEY")] == ["LITELLM_PROXY_API_KEY"]
    work = tmp_path / "scratch" / "podcastfy"
    # Its Gemini client (topic search, pictures) is given a placeholder key: the in-jail
    # forwarder replaces whatever it sends with the run's grant (manifest intercept), and the
    # proxy adds the real Gemini key, so no key is ever in the run.
    assert (work / ".env").read_text() == (
        "OPENAI_API_KEY=kokoro\nGEMINI_API_KEY=haskap-intercepted\n")
    req = json.loads((work / "request.json").read_text())
    assert req["model"] == "litellm_proxy/gpt-4.1-mini"
    assert req["key_label"] == "LITELLM_PROXY_API_KEY"
    # It runs from a copy of its pinned source, which it writes its sound's files into.
    assert f"{work / 'src'}" in env["PYTHONPATH"]
    assert (work / "src" / "podcastfy" / "client.py").read_bytes() == (
        _entry().source_dir / "podcastfy" / "client.py").read_bytes()


def test_the_shim_serves_only_the_pinned_prompts(tmp_path):
    sys.path.insert(0, str(SHIM))
    try:
        import haskap_podcastfy_run as shim
    finally:
        sys.path.remove(str(SHIM))
    f = tmp_path / "souzatharsis" / "podcastfy_longform" / "acfdbc91.json"
    f.parent.mkdir(parents=True)
    f.write_text('{"manifest": {}}')
    assert shim.hub_answer(tmp_path, "/commits/souzatharsis/podcastfy_longform/acfdbc91") == (
        200, "application/json", b'{"manifest": {}}')
    assert shim.hub_answer(tmp_path, "/commits/souzatharsis/podcastfy_longform/acfdbc91"
                                     "?include_model=true")[0] == 200
    for path in ("/commits/someone/other/acfdbc91", "/commits/souzatharsis/../x/acfdbc91",
                 "/commits/souzatharsis/podcastfy_longform/latest", "/repos/x"):
        assert shim.hub_answer(tmp_path, path)[0] == 404, path


# ------------------------------------------------------------------ installed: prompts, jail


# Returns: Every LangChain class id a serialized LangChain object names.
def _ids(obj) -> set[tuple[str, ...]]:
    out = set()
    if isinstance(obj, dict):
        if obj.get("lc") == 1 and "id" in obj:
            out.add(tuple(obj["id"]))
        for v in obj.values():
            out |= _ids(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _ids(v)
    return out


@pytest.mark.skipif(_installed() is None, reason="Podcastfy is not installed")
def test_its_pinned_prompts_are_prompt_templates_only():
    # hub.pull deserializes what it is given: the pinned copies name prompt classes and nothing
    # that could carry a model, a base URL or headers.
    for p in _mod().PROMPTS:
        doc = json.loads((_installed() / "prompts" / f"{p}.json").read_text())
        ids = _ids(doc["manifest"])
        assert ids and all(i[:2] == ("langchain", "prompts") for i in ids), ids


class Checker:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        ScriptedModel.seen.append({"path": self.path, "body": body,
                                   "auth": self.headers.get("Authorization", "")})
        out = json.dumps({
            "id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": SCRIPT}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32}})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out.encode())

    def log_message(self, *a):
        pass


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="Podcastfy is not installed here, or no sandbox")
def test_it_makes_a_two_voice_podcast_from_notes_in_its_jail(tmp_path):
    from harness.runtime import execve_guard, proxy

    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("name: Berry Talk\nThe haskap berry survives winters down to about -46 C "
                    "and ripens about two weeks before strawberries.\n")
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "make-podcast", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-4.1-mini",
            checker=Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    out = tmp_path / "out"
    mp3 = (out / "podcast.mp3").read_bytes()
    assert len(mp3) > 20_000 and (mp3[:3] == b"ID3" or mp3[0] == 0xFF)
    assert "<Person1>" in (out / "transcript.txt").read_text()
    summary = json.loads((out / "podcast.json").read_text())
    assert summary["status"] == "made"
    assert [s["voice"] for s in summary["speech"]] == ["af_heart", "am_michael"] * 2
    # One request, its conversation, through the relay with the grant token, as the run's model.
    assert [s["path"] for s in ScriptedModel.seen] == ["/chat/completions"]
    assert ScriptedModel.seen[0]["auth"].startswith("Bearer hx-")
    assert ScriptedModel.seen[0]["body"]["model"] == "gpt-4.1-mini"
    assert "haskap" in json.dumps(ScriptedModel.seen[0]["body"]).lower()
    rows = execve_guard.read_record(tmp_path / execve_guard.RECORD_NAME)
    assert rows and all(r["decision"] == "allow" for r in rows), rows
    progs = {r["program"] for r in rows if Path(r["program"]).name in ("ffmpeg", "ffprobe")}
    assert progs and all("/podcastfy/" in p for p in progs), progs
    assert list(ws.iterdir()) == []
