# tests/entries/test_videolingo_transcription.py
# Purpose: Checks VideoLingo's MAI-Transcribe through OpenRouter (recognition: mai, mai:
#   openrouter, or unnamed with no Azure Speech account connected): the task's settings, the
#   accounts it needs (none: it is paid by the person's OpenRouter API key through Haskap's
#   proxy), its config.yaml (mai_provider openrouter, its key the run's grant token), its
#   manifest (openrouter.ai stood in for, network.transcription); and, where it is installed,
#   a run in its real jail through Haskap's real proxy against a stand-in OpenRouter: its own
#   request to https://openrouter.ai/api/v1/audio/transcriptions reaches the stand-in with the
#   person's key (never a grant), the jail only ever held grant tokens, and the cost OpenRouter
#   reports is charged and recorded.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: OpenRouter is a stand-in on loopback.

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

from harness.entries import broker, install, registry
from harness.entries import run as entry_run
from tests.entries.test_videolingo_adapter import ENTRY, Checker, _ctx

KEY = "sk-or-standin-openrouter-key-never-real-0000"
OPENAI = "sk-standin-openai-key-never-real-000000"
MODEL = "microsoft/mai-transcribe-2"
COST = 0.0000830


def _mod():
    from adapters.videolingo_adapter import runner

    return runner


def test_a_task_picks_where_mai_transcribe_runs():
    mod = _mod()
    got = mod.parse_task("only: transcribe\nrecognition: mai\nmai: OpenRouter\n")
    assert (got["recognition"], got["mai"]) == ("mai", "openrouter")
    # mai: alone means MAI-Transcribe.
    assert mod.parse_task("only: transcribe\nmai: azure\n")["recognition"] == "mai"
    assert mod.parse_task("only: transcribe\nrecognition: mai\n")["mai"] == ""
    with pytest.raises(ValueError, match="azure .* or openrouter"):
        mod.parse_task("only: transcribe\nmai: elsewhere\n")
    with pytest.raises(ValueError, match="recognition: mai"):
        mod.parse_task("only: transcribe\nrecognition: local\nmai: openrouter\n")


def test_through_openrouter_it_needs_no_account_and_holds_only_the_grant(tmp_path, monkeypatch):
    from harness.entries import accounts

    mod = _mod()
    ctx = _ctx(tmp_path, "")
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    # Unnamed, with no Azure Speech account: through OpenRouter, on no account of its own.
    settings = mod.parse_task("only: transcribe\nrecognition: mai\n")
    assert mod.account_keys(ctx, settings) == {}
    assert mod.mai_provider({**settings, "keys": {}}) == "openrouter"
    # Named azure without the account: the account to connect is named.
    with pytest.raises(ValueError, match="Azure"):
        mod.account_keys(ctx, mod.parse_task("only: transcribe\nmai: azure\n"))
    # Unnamed with the account connected: Azure, as before.
    monkeypatch.setattr(accounts, "env_for", lambda m: {"AZURE_SPEECH_KEY": "az",
                                                        "AZURE_SPEECH_REGION": "eastus"})
    keys = mod.account_keys(ctx, settings)
    assert keys == {"AZURE_SPEECH_KEY": "az", "AZURE_SPEECH_REGION": "eastus"}
    assert mod.mai_provider({**settings, "keys": keys}) == "azure"
    # Named openrouter with the account connected: OpenRouter, and Azure's key is not given.
    named = mod.parse_task("only: transcribe\nmai: openrouter\n")
    assert "AZURE_SPEECH_KEY" not in mod.account_keys(ctx, named)
    cfg = yaml.safe_load(mod.config_yaml(registry.get(ENTRY).source_dir, ctx, "m",
                                         {**named, "keys": {}}, Path("/i")))
    assert (cfg["whisper"]["runtime"], cfg["whisper"]["mai_provider"],
            cfg["whisper"]["mai_openrouter_api_key"], cfg["whisper"]["mai_api_key"]) == (
        "mai", "openrouter", "hx-grant-token", "")
    # Its page: OpenRouter offered on the grant, first when no Azure account is connected.
    page = {**mod.parse_task("", page=True), "page": True, "keys": {}}
    cfg = yaml.safe_load(mod.config_yaml(registry.get(ENTRY).source_dir, _ctx(tmp_path, ""),
                                         "m", page, Path("/i")))
    assert (cfg["whisper"]["mai_provider"], cfg["whisper"]["mai_openrouter_api_key"]) == (
        "openrouter", "hx-grant-token")


def test_its_manifest_stands_in_for_openrouter_and_declares_transcription():
    m = registry.get(ENTRY).manifest
    assert "openrouter.ai" in m.models.intercept
    assert m.network.transcription is True and m.network.speech is True


# ------------------------------------------------------------------ installed: the jail


class _OpenRouter(BaseHTTPRequestHandler):
    seen: ClassVar[list] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _OpenRouter.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                 "headers": dict(self.headers), "body": body})
        out = json.dumps({
            "text": "Haskap berries are blue.", "language": "en", "duration": 3.0,
            "words": [{"word": w, "start": 0.2 + 0.5 * i, "end": 0.6 + 0.5 * i}
                      for i, w in enumerate(("Haskap", "berries", "are", "blue."))],
            "usage": {"seconds": 3.0, "cost": COST}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works
    from tests.entries.test_web_way_out import _netjail_ready

    return install.installed(registry.get(ENTRY)) is not None and _bwrap_works() \
        and _netjail_ready()


@pytest.mark.skipif(not _ready(), reason="VideoLingo is not installed here, or no sandbox")
def test_its_openrouter_transcription_goes_through_the_proxy_in_its_jail(tmp_path, monkeypatch):
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod

    home = install.installed(registry.get(ENTRY))
    ws = tmp_path / "ws"
    ws.mkdir()
    # Three seconds of a tone: what is said is the stand-in's to say.
    subprocess.run([str(home / "ffmpeg" / "bin" / "ffmpeg"), "-loglevel", "error", "-y", "-f",
                    "lavfi", "-i", "sine=frequency=440:duration=3", "-ar", "16000", "-ac", "1",
                    str(ws / "haskap.wav")], check=True)
    task = tmp_path / "task.md"
    task.write_text("only: transcribe\nsource: en\nrecognition: mai\nmai: openrouter\n")
    _OpenRouter.seen = []
    up = ThreadingHTTPServer(("127.0.0.1", 0), _OpenRouter)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openrouter",
                        f"http://127.0.0.1:{up.server_address[1]}/api/v1")
    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={}, envelope_usd=5.5)
    led.prices = prices.snapshot_for(["openai/gpt-4.1-mini"])
    led.admit(call_id="call-v", stage="build", role="entry", model="openai/gpt-4.1-mini")
    p = proxy_mod.Proxy({"OPENAI_API_KEY": OPENAI, "OPENROUTER_API_KEY": KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-v", ledger=led).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxv-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "subtitle-video", proxy_state=p.state,
            proxy_port=int(p.base_url.rsplit(":", 1)[1]), provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-4.1-mini",
            checker=Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            call_id="call-v")
    finally:
        b.stop()
        p.stop()
        up.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    src = (tmp_path / "out" / "src.srt").read_text().lower()
    assert "haskap" in src and "blue" in src, src
    # Its own request, as it sends it, reached the stand-in with the person's key, never a grant.
    assert len(_OpenRouter.seen) == 1, _OpenRouter.seen
    seen = _OpenRouter.seen[0]
    assert seen["path"] == "/api/v1/audio/transcriptions" and seen["auth"] == f"Bearer {KEY}"
    body = seen["body"]
    assert body["model"] == MODEL and body["input_audio"]["format"] == "wav"
    assert (body["response_format"], body["timestamp_granularities"], body["language"]) == (
        "verbose_json", ["word"], "en")
    assert body["provider"]["options"]["azure"]["enhancedMode"]["modelOptions"] == {
        "transcribeStyle": "clean"}
    assert "hx-" not in json.dumps(seen)
    # The jail held grant tokens only: its config's key is a grant, the person's keys nowhere.
    cfg = yaml.safe_load((tmp_path / "scratch" / "videolingo" / "config.yaml").read_text())
    assert cfg["whisper"]["mai_provider"] == "openrouter"
    assert cfg["whisper"]["mai_openrouter_api_key"].startswith("hx-")
    for f in (tmp_path / "scratch").rglob("*"):
        if f.is_file() and not f.is_symlink() and f.stat().st_size < 50_000_000:
            data = f.read_bytes()
            assert KEY.encode() not in data and OPENAI.encode() not in data, f
    # Measured, reserved at its worst case and charged what OpenRouter reported, on the run's
    # call.
    rows = [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]
    rec = next(r for r in rows if r.get("route") == "/audio/transcriptions")
    # On the run's grant on OpenRouter (its intercepted openrouter.ai's), which may transcribe.
    grant = next(g for g in p.state._grants.values() if g.grant_id == rec["grant_id"])
    assert (grant.adapter, grant.transcription, grant.entry_id) == ("openrouter", True, ENTRY)
    assert (rec["status"], rec["provider"], rec["model"]) == (200, "openrouter",
                                                              f"openrouter/{MODEL}")
    assert rec["call_id"] == "call-v" and rec["role"] == f"entry:{ENTRY}"
    assert rec["calculated_usd"] == pytest.approx(COST)
    assert 3 * 0.10 / 3600 - 1e-9 <= rec["reserved_usd"] <= 4 * 0.10 / 3600 + 1e-9
    assert rec["exceeded"] is False
    assert rec["usage"]["prompt"] == 3      # usage.seconds, as OpenRouter reported it
    assert led.outstanding["call-v"] == pytest.approx(COST)
