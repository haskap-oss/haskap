# harness/voice/call_route.py
# Purpose: Answers the page's voice call requests: start, follow and leave a conversation's call, the microphone's pieces (barge-in), typing during it, muting, inviting and removing members, the shared stage, the person's answer to an action a member asked for or to an action they said (Yes or No on the stage), each clip to play; and Haskap's voice (the setting voice.haskap_voice, with a sample to listen to).
# Used by: harness.ui.server (do_GET and _do_post hand these paths here after the Host check, the
#   same-site rule and the owner's session, like every other read and write); page/voice_call.js,
#   tests/voice/.
#
# GET  /api/voice/call?c=<conversation>&after=<seq>   the call and its events after seq
#                                                    (404 {"call": null, "speech"} with none);
#                                                    &work=full: what the running turn does
#                                                    with its diffs and output (the Chat panel's
#                                                    Timeline), else in brief (the tiles)
# GET  /api/voice/call/clip?c=<conversation>&n=<clip> a clip to play (audio/wav)
# GET  /api/voice/call/file?c=<conversation>          the Library picture on the stage now
# GET  /api/voice/voices                              the voices, Haskap's, and whether speech
#                                                    is ready ({"voices", "haskap_voice":
#                                                    {source, voice}, "chosen", "sources",
#                                                    "speech"})
# POST /api/voice/call {op, c, ...} (JSON, read here up to MAX_BODY):
#   start        start the call. On the first one the voices are not here yet: 409 {"kind":
#                "voices_needed", "speech"} (its "total" bytes shown to the person), then start
#                again with "download": true once they say yes, and 202 {"speech"} while they
#                install
#   leave        end it; the conversation goes on as chat
#   audio        {pcm: base64 16-bit mono at 16 kHz, playing, played} -> {speech, barge}
#   typed        {text}: typed during the call, answered aloud
#   mute         {on}
#   invite       {guest};  remove {guest}
#   stage_tools  the stage is shown: its tools install unless they are (harness.voice.stage)
#   unshare      the person stops what is shown (Haskap alone shows things)
#   page         {slide}: the person pages the deck shown
#   ink          {key, elements, png}: the ink layer key as the page draws it now (Haskap's
#                ink laid out on its anchors, and the person's own), kept for the chat
#   decide       {request, approve}: the person's answer to an action a member asked for
#   confirm      {id, yes}: Yes or No pressed for the action the person said, which Haskap
#                said back (harness.voice.call_actions); answered as if said (202)
# POST /api/voice/voices {op: "haskap_voice", voice, source ("local")} saves Haskap's voice;
#                       {op: "member_voice", member, voice, source} a guest's;
#                       {op: "listen", voice} -> {"audio": a WAV, base64} (without the voices,
#                       409 and "download" as start)

from __future__ import annotations

import base64
import binascii
import json
import re

from harness.runtime.language import shown
from harness.ui.words import tr

# The largest request: a few seconds of microphone, base64-encoded, and the JSON around it.
MAX_BODY = 512 * 1024


# ``download``: the person said yes to downloading what calls need, whose size they were shown.
# Returns: None when the speech a call needs is ready, else (status, body): 202 while it
#   installs (started here once they said yes), 409 with "kind" "voices_needed" while they have
#   not (or the download failed: "speech" says which, and yes tries again), 409 without it when
#   calls cannot run on this computer.
def ready(download: bool = False) -> tuple[int, dict] | None:
    from harness.voice import speech

    st = speech.state()
    if st["state"] == "ready":
        return None
    wanting = st["state"] in ("not_installed", "failed")
    if wanting and download:
        speech.start_install()
        st = speech.state()
        if st["state"] == "ready":
            return None
        wanting = st["state"] == "failed"
    if st["state"] == "installing":
        return 202, {"speech": st}
    return 409, {"error": st.get("detail") or tr("Voice calls cannot start here."), "speech": st,
                 **({"kind": "voices_needed"} if wanting else {})}


def _guests():
    from harness.catalog import agent_trash

    return agent_trash.guests()


def _cid(raw) -> str:
    import re

    cid = str(raw or "")
    return cid if re.fullmatch(r"planner-[0-9a-f]{16}", cid) else ""


# Answers the GETs. Returns: (status, body) for JSON, or (status, bytes, content type) for a clip
#   or a picture; None when path is not one of these.
def get(path: str, query: dict, state=None):
    from harness.voice import call, speech

    one = lambda k: (query.get(k) or [""])[0]
    if path == "/api/voice/voices":
        mine = speech.haskap_voice()
        return 200, {"voices": [v.row() for v in speech.voices()],
                     # Haskap's voice as it is used now ({source, voice}) and as saved.
                     "haskap_voice": {"source": mine.source, "voice": mine.id} if mine else None,
                     "chosen": speech.haskap_choice(),
                     # Each guest's own voice setting, when one is saved ({member, source, voice}).
                     "members": [speech.member_choice(g.id) for g in _guests()
                                 if speech.member_choice(g.id)["voice"]],
                     "sources": [{"id": src.id, "name": src.name, "why": shown(src.refusal()),
                                  "voices": [v.row() for v in src.voices()]}
                                 for src in speech.SOURCES.values()],
                     "speech": speech.state(),
                     # German, Korean, Arabic and Indonesian voices (Supertonic), which wait for the person's yes
                     # to their licence (harness.voice.supertonic).
                     "supertonic": supertonic_state(),
                     # The Hebrew voice, which waits for the person's word that their use is
                     # non-commercial (harness.voice.hebrew).
                     "hebrew": hebrew_state()}
    if path not in ("/api/voice/call", "/api/voice/call/clip", "/api/voice/call/file"):
        return None
    c = call.get(_cid(one("c")))
    if c is None:
        return 404, {"call": None, "speech": speech.state(), "kind": "no_call",
                     "error": tr("There is no call in this conversation now.")}
    if path == "/api/voice/call":
        from harness.voice import stage

        try:
            after = int(one("after") or 0)
        except ValueError:
            after = 0
        return 200, {**c.view(after, work=one("work")), "stage_tools": stage.state()}
    if path == "/api/voice/call/clip":
        try:
            got = c.clip(int(one("n") or 0))
        except ValueError:
            got = None
        if got is None:
            return 404, {"error": tr("That clip is gone.")}
        return 200, speech.wav(got[1], got[0]), "audio/wav"
    from harness.voice import call_tools

    st = c.stage or {}
    if st.get("kind") != "file" or not st.get("image"):
        return 404, {"error": tr("No picture is on the stage.")}
    f = call_tools.library_file(state or c.state, str(st.get("file") or ""))
    ctype = call_tools.IMAGES.get(str((f or {}).get("label") or ""))
    if f is None or ctype is None:
        return 404, {"error": tr("That picture is not in the Library any more.")}
    try:
        from pathlib import Path

        data = Path(f["path"]).read_bytes()
    except OSError:
        return 404, {"error": tr("That picture cannot be read.")}
    return 200, data, ctype


# Returns: What a call in German, Korean, Arabic, Indonesian or Hebrew (lang) says when there are
#   no voices of that language here yet (Supertonic, whose licence is accepted in Settings,
#   Voice; the Hebrew voice, turned on there with the person's word that their use is
#   non-commercial); "" otherwise.
def voices_hint(lang: str) -> str:
    from harness.voice import hebrew, speakable, supertonic

    code = str(lang or "")[:2]
    if code == "he":
        if not hebrew.pin() or hebrew.find() is not None:
            return ""
        return tr("Hebrew replies are not said aloud yet. Its voice is for non-commercial use "
                  "only: to turn it on, confirm that in Settings, Voice & look.")
    if code not in speakable.SUPERTONIC or not supertonic.pin() or supertonic.find() is not None:
        return ""
    if code == "de":
        return tr("German replies are said with the English voices. For German voices, read and "
                  "accept Supertonic 3’s licence in Settings, Voice & look.")
    if code == "id":
        return tr("Indonesian replies are said with the English voices. For Indonesian voices, "
                  "read and accept Supertonic 3’s licence in Settings, Voice & look.")
    if code == "ar":
        return tr("Arabic replies are not said aloud yet. For Arabic voices, read and accept "
                  "Supertonic 3’s licence in Settings, Voice & look.")
    return tr("Korean replies are not said aloud yet. For Korean voices, read and accept "
              "Supertonic 3’s licence in Settings, Voice & look.")


# Returns: Where the Hebrew voice stands (harness.voice.hebrew.state).
def hebrew_state() -> dict:
    from harness.voice import hebrew

    return hebrew.state()


# Answers Settings' Hebrew voice: "hebrew_accept" ({"sha256": of the statement shown}: recorded,
#   then the voice is downloaded in the background) and "hebrew_off" (the record and the
#   download removed). Returns: (status, body).
def _hebrew(op: str, body: dict) -> tuple[int, dict]:
    from harness.voice import hebrew

    if op == "hebrew_off":
        hebrew.turn_off()
        return 200, {"hebrew": hebrew.state()}
    try:
        hebrew.accept(str(body.get("sha256") or ""))
    except hebrew.NotAccepted as exc:
        return 409 if hebrew.pin() else 404, {"error": str(exc)}
    return 202, {"hebrew": hebrew.start_install()}


# Returns: Where German, Korean, Arabic and Indonesian voices stand (harness.voice.supertonic.state).
def supertonic_state() -> dict:
    from harness.voice import supertonic

    return supertonic.state()


# Answers Settings' German, Korean, Arabic and Indonesian voices: "supertonic_terms" (the licence's text, read from
#   its pinned address: {"name", "sha256", "text"}), "supertonic_accept" ({"sha256": of the text
#   shown}: recorded, then the voices are downloaded in the background) and "supertonic_off"
#   (the record and the download removed). Returns: (status, body).
def _supertonic(op: str, body: dict) -> tuple[int, dict]:
    from harness.voice import supertonic

    if op == "supertonic_off":
        supertonic.turn_off()
        return 200, {"supertonic": supertonic.state()}
    p = supertonic.pin()
    if not p:
        return 404, {"error": tr("This Haskap pins no German, Korean, Arabic or Indonesian voices.")}
    try:
        if op == "supertonic_terms":
            return 200, {"name": str(p["terms"].get("name") or ""),
                         "sha256": p["terms"]["sha256"], "text": supertonic.terms_text(p)}
        supertonic.accept(str(body.get("sha256") or ""))
    except supertonic.NotAccepted as exc:
        return 409, {"error": str(exc)}
    return 202, {"supertonic": supertonic.start_install()}


# Answers POST /api/voice/call and /api/voice/voices: length bytes of JSON read from stream.
# Returns: (status, body).
def post(path: str, length: int, stream, state=None) -> tuple[int, dict]:
    from harness.haskap_agents.conversation import AgentError
    from harness.voice import call, speech
    from harness.voice.worker import WorkerError

    if length <= 0 or length > MAX_BODY:
        return 413 if length > 0 else 400, {"error": tr("The request could not be read.")}
    try:
        body = json.loads(stream.read(length))
        if not isinstance(body, dict):
            raise TypeError("not an object")
    except (ValueError, TypeError):
        return 400, {"error": tr("The request could not be read.")}
    op = str(body.get("op") or "")
    if path == "/api/voice/voices":
        if op in ("haskap_voice", "member_voice"):
            mid = "haskap" if op == "haskap_voice" else str(body.get("member") or "")
            if mid != "haskap" and mid not in {g.id for g in _guests()}:
                return 400, {"error": tr("Choose Haskap or one of the agents that join "
                                         "conversations.")}
            try:
                v = speech.set_member_voice(mid, str(body.get("voice") or ""),
                                            str(body.get("source") or speech.LOCAL))
            except ValueError as exc:
                return 400, {"error": str(exc)}
            pick = {"source": v.source, "voice": v.id}
            return 200, ({"haskap_voice": pick, "name": v.name} if mid == "haskap" else
                         {"member": mid, **pick, "name": v.name})
        if op in ("supertonic_terms", "supertonic_accept", "supertonic_off"):
            return _supertonic(op, body)
        if op in ("hebrew_accept", "hebrew_off"):
            return _hebrew(op, body)
        if op == "listen":
            v = speech.voice(str(body.get("voice") or ""))
            if v is None:
                return 400, {"error": tr("Choose one of the voices.")}
            wait = ready(body.get("download") is True)
            if wait is not None:
                return wait
            try:
                rate, pcm = speech.sample(v)
            except WorkerError as exc:
                return 500, {"error": tr("It could not be said: {error}", error=exc)}
            return 200, {"audio": base64.b64encode(speech.wav(pcm, rate)).decode(),
                         "voice": v.id}
        return 400, {"error": tr("Unknown request.")}
    cid = _cid(body.get("c"))
    if not cid:
        return 404, {"error": tr("No such conversation.")}
    if op == "start":
        if call.get(cid) is None:
            wait = ready(body.get("download") is True)
            if wait is not None:
                return wait
        try:
            from harness.runtime import language

            lang = str(body.get("language") or "").strip().lower() or language.speech_code()
            c = call.start(cid, state=state, language=lang if re.fullmatch(r"[a-z]{2,3}", lang) else "")
        except AgentError as exc:
            return 404, {"error": str(exc)}
        except WorkerError as exc:
            return 500, {"error": tr("The call could not start: {error}", error=exc)}
        hint = voices_hint(lang)
        return 200, {**c.view(0), **({"voices_hint": hint, "voices_lang": lang[:2]}
                                     if hint else {})}
    c = call.get(cid)
    if c is None:
        return 404, {"call": None, "kind": "no_call",
                     "error": tr("There is no call in this conversation now.")}
    if op == "leave":
        c.leave()
        return 200, {"ended": True}
    if op == "audio":
        try:
            pcm = base64.b64decode(str(body.get("pcm") or ""), validate=True)
        except (ValueError, binascii.Error):
            return 400, {"error": tr("The microphone's sound could not be read.")}
        try:
            return 200, c.hear(pcm, int(body.get("playing") or 0), int(body.get("played") or 0))
        except (WorkerError, ValueError, TypeError) as exc:
            return 500, {"error": tr("The call could not hear you: {error}", error=exc)}
    if op == "played":
        c.hear(b"", 0, int(body.get("played") or 0))
        return 200, {"ok": True}
    if op == "typed":
        text = str(body.get("text") or "").strip()
        if not text:
            return 400, {"error": tr("Type something.")}
        c.typed(text[:8000])
        return 202, {"accepted": True}
    if op == "mute":
        c.set_muted(body.get("on") is True)
        return 200, c.view(10 ** 9)
    if op == "invite":
        from harness.catalog import agent_trash
        from harness.haskap_agents import groupchat

        g = groupchat.find(str(body.get("guest") or ""))
        if g is None or agent_trash.guest_removed(g.id):
            return 400, {"error": tr("Choose one of the agents that join conversations.")}
        if not c.invite(g.id):
            return 409, {"error": tr("{name} could not join.", name=g.name)}
        return 200, c.view(10 ** 9)
    if op == "remove":
        from harness.haskap_agents import groupchat

        g = groupchat.find(str(body.get("guest") or ""))
        if g is None or not c.remove(g.id):
            return 409, {"error": tr("That member is not on the call.")}
        return 200, c.view(10 ** 9)
    if op == "stage_tools":
        # The stage was shown for the first time: its tools install (in the background).
        from harness.voice import stage

        return 200, {"stage_tools": stage.start_install()}
    if op == "unshare":
        c.stop_share()
        return 200, c.view(10 ** 9)
    if op == "page":
        try:
            n = int(body.get("slide") or 0)
        except (TypeError, ValueError):
            n = 0
        if not c.page(n, "You"):
            return 409, {"error": tr("No deck is shown.")}
        return 200, {"slide": c.slide}
    if op == "ink":
        try:
            c.set_ink(str(body.get("key") or ""), body.get("elements"), str(body.get("png") or ""))
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 200, {"ok": True}
    if op == "decide":
        return c.decide(str(body.get("request") or ""), body.get("approve") is True, state)
    if op == "confirm":
        if not c.confirm(str(body.get("id") or ""), body.get("yes") is True):
            return 409, {"error": tr("That was answered already.")}
        return 202, {"accepted": True}
    return 400, {"error": tr("Unknown request.")}
