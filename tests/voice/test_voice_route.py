# tests/voice/test_voice_route.py
# Purpose: Checks POST /api/voice/transcribe on the real UI server: the owner's session, the same-site rule, the size limit, one clip at a time, and the answers; and the page's voice.js.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The server is the real one with the owner signed in (tests.support.owner_auth_world). Where
# voice input is installed the clips run through the real engine; elsewhere the route answers
# 503 with the install command, which is checked instead. voice.js is checked with the pinned
# Node: its syntax, and that the WAV it writes is one the server reads.

from __future__ import annotations

import base64
import http.client
import json
import shutil
import subprocess
import sys

import pytest

from harness.paths import harness_root
from harness.voice import route, runtime, transcribe
from tests.support import owner_auth_world
from tests.support.owner_auth_world import call
from tests.voice import clips

auth = owner_auth_world.auth
PATH = "/api/voice/transcribe"
VOICE_JS = harness_root() / "harness/ui/page/voice.js"


# Sends a raw POST to the route.
# Returns: (status, decoded JSON body).
def _raw(w, body: bytes, *, session: str = "", ctype: str = "application/json",
         length: int | None = None, origin: str = ""):
    conn = http.client.HTTPConnection("127.0.0.1", w.port, timeout=120)
    headers = {"Content-Type": ctype, "Content-Length": str(len(body) if length is None else length)}
    if session:
        headers["X-Haskap-Session"] = session
    if origin:
        headers["Origin"] = origin
    conn.request("POST", PATH, body=body, headers=headers)
    resp = conn.getresponse()
    out = resp.status, json.loads(resp.read() or b"{}")
    conn.close()
    return out


# Returns: The JSON body of a transcription request for data.
def _clip_body(data: bytes, **extra) -> dict:
    return {"op": "transcribe", "audio": base64.b64encode(data).decode(), **extra}


# Without the owner's session the route refuses, and says nothing else.
def test_the_route_needs_the_owners_session(auth):
    auth.enroll()
    st, body, _ = call(auth.base, PATH, method="POST", body=_clip_body(clips.wav(clips.tone(1))))
    assert st == 401 and body.get("locked")
    st, _ = _raw(auth, b'{"op": "status"}', session="x" * 43)
    assert st == 401


# A write that does not look like the page's own fetch is refused before the body is read:
# another content type, another site, another port on loopback, an opaque origin.
def test_the_route_refuses_cross_site_writes(auth):
    auth.enroll()
    session = auth.sign_in()
    body = json.dumps({"op": "status"}).encode()
    assert _raw(auth, body, session=session, ctype="text/plain")[0] == 403
    assert _raw(auth, body, session=session, origin="https://evil.example")[0] == 403
    assert _raw(auth, body, session=session, origin="http://127.0.0.1:1")[0] == 403
    assert _raw(auth, body, session=session, origin="null")[0] == 403
    assert _raw(auth, body, session=session, origin=auth.base)[0] == 200


# Too large a request is refused from its Content-Length before it is read; empty, unreadable
# and unknown requests are 400; one clip at a time (429); a provider is not built (501).
def test_the_route_limits_and_refusals(auth):
    auth.enroll()
    session = auth.sign_in()
    st, body = _raw(auth, b"{}", session=session, length=route.MAX_UPLOAD + 1)
    assert st == 413 and "too long" in body["error"]
    assert _raw(auth, b"", session=session)[0] == 400
    assert _raw(auth, b"not json", session=session)[0] == 400
    assert _raw(auth, b'["a list"]', session=session)[0] == 400
    assert _raw(auth, b'{"op": "delete"}', session=session)[0] == 400
    assert _raw(auth, b'{"audio": "***"}', session=session)[0] == 400
    assert _raw(auth, json.dumps(_clip_body(b"")).encode(), session=session)[0] == 400
    st, body = _raw(auth, json.dumps(_clip_body(b"RIFF....WAVEjunk")).encode(), session=session)
    assert st == 415 and body["reason"] == "refused"
    clip = json.dumps(_clip_body(clips.wav(clips.tone(1)), source="provider")).encode()
    st, body = _raw(auth, clip, session=session)
    assert st == 501 and body["reason"] == "not_built"
    assert route._BUSY.acquire(blocking=False)
    try:
        st, body = _raw(auth, json.dumps(_clip_body(clips.wav(clips.tone(1)))).encode(),
                        session=session)
        assert st == 429
    finally:
        route._BUSY.release()


# Status says whether voice input is ready and the limits; a silent clip is empty text where it
# is installed, and the install command where it is not.
@pytest.mark.skipif(sys.platform == "win32", reason="no voice build is pinned for Windows (its speech engine, eSpeak NG and Japanese reader are per platform)")
def test_the_route_answers_status_and_a_clip(auth):
    auth.enroll()
    session = auth.sign_in()
    st, body = _raw(auth, b'{"op": "status"}', session=session)
    assert st == 200 and body["local"] is True and body["provider"] == "not built"
    assert body["max_seconds"] == transcribe.MAX_SECONDS and body["rate"] == 16000
    st, got = _raw(auth, json.dumps(_clip_body(clips.wav(clips.silence(1)))).encode(),
                   session=session)
    if runtime.find() is None:
        assert body["state"] == "not_installed" and st == 503
        assert "./setup.sh install voice" in got["error"]
    else:
        assert body["state"] == "ready" and st == 200 and got["text"] == "" and got["silent"]


# Where installed, real speech sent as the page sends it comes back as its words.
@pytest.mark.skipif(runtime.find() is None, reason="voice input is not installed here")
def test_the_route_turns_speech_into_text(auth):
    auth.enroll()
    session = auth.sign_in()
    data = runtime.find().check.read_bytes()
    st, got = _raw(auth, json.dumps(_clip_body(data)).encode(), session=session)
    assert st == 200 and "nightfall" in got["text"].lower(), got


# Returns: The Node to run voice.js with, or None.
def _node() -> str | None:
    from harness.runtime import toolchains

    pinned = toolchains.node()
    return shutil.which("node") or (str(pinned["bin"] / "node") if pinned else None)


# voice.js parses, and the WAV it writes (after resampling 48 kHz to 16 kHz) is one the server
# reads: 16-bit mono 16 kHz, the samples' level kept.
def test_voice_js_writes_a_wav_the_server_reads(tmp_path):
    node = _node()
    if not node:
        pytest.skip("Node is not installed here")
    assert subprocess.run([node, "--check", str(VOICE_JS)], capture_output=True,
                          timeout=60, check=False).returncode == 0
    script = tmp_path / "run.js"
    script.write_text(
        "const vm = require('vm'), fs = require('fs');\n"
        "const ctx = {window: {}, document: {}, performance: {now: () => 0}, btoa: s => "
        "Buffer.from(s, 'binary').toString('base64'), Float32Array, Uint8Array, ArrayBuffer,"
        " DataView, Math, String,\n"
        # (The page's T with no catalogue: the English, its {placeholders} filled.)
        " T: (s, v) => v ? s.replace(/\\{(\\w+)\\}/g, (m, k) => k in v ? String(v[k]) : m) : s};\n"
        "vm.createContext(ctx); vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);\n"
        "const v = ctx.window.HaskapVoice; const n = 48000, c = new Float32Array(n);\n"
        "for (let i = 0; i < n; i++) c[i] = 0.25 * Math.sin(2 * Math.PI * 220 * i / 48000);\n"
        "const s = v._resample([c.subarray(0, 20000), c.subarray(20000)], 48000);\n"
        "process.stdout.write(Buffer.from(v._wav(s)).toString('base64'));\n", encoding="utf-8")
    done = subprocess.run([node, str(script), str(VOICE_JS)], capture_output=True, text=True,
                          timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    clip = transcribe.read_wav(base64.b64decode(done.stdout))
    assert clip.rate == 16000 and len(clip.samples) == 16000
    peak = max(abs(x) for x in clip.samples)
    assert 0.23 * 32767 < peak < 0.26 * 32767
    assert transcribe.chunks(clip) == [[0, 16000]]


def test_a_voice_request_nested_past_the_parser_is_a_bad_request():
    import io

    deep = b"[" * 100000 + b"]" * 100000
    status, body = route.answer(len(deep), io.BytesIO(deep))
    assert status == 400 and body["kind"] == "voice"
