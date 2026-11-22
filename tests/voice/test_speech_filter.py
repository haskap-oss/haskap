# tests/voice/test_speech_filter.py
# Purpose: Checks the two voice filters of Settings: "Leave out sounds that aren't words" (every example in Settings, the tags Whisper and whisper.cpp are known to write and the ones the pinned Whisper base wrote here for quiet noise, and real speech left exactly as it was) and "Leave out lines the model makes up in silence" (a stock line left out only when it is the whole transcript of a quiet clip, loops made one); both on by default, each saved, and applied to every path that turns speech into text (the microphone's route, a call, Test your setup), and which switch changed what the model wrote.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is downloaded or loaded: the confined run is a stand-in that answers with the text a
# test gives it, and the clips are made here (tests/voice/clips.py).

from __future__ import annotations

import base64
import io
import json

import pytest

from harness.voice import choices, route, runtime, speech, speech_filter, transcribe
from tests.voice import clips

# ---------------------------------------------------------------- sounds that aren't words

# Every row of Settings' table (what the model writes, what gets typed).
SETTINGS_SOUNDS = [
    ("[BLANK_AUDIO]", ""),
    ("[Music] ♪ ♪", ""),
    ("[ Silence ]  [inaudible]  (no speech)", ""),
    ("(keyboard clicking) Fix the build.", "Fix the build."),
    ("*sighs* Okay, run it again.", "Okay, run it again."),
    (">> Can you check the logs?", "Can you check the logs?"),
    ("【音楽】  （拍手）", ""),
    ("<|endoftext|>  <|nospeech|>", ""),
]

# What Whisper (and whisper.cpp, and other exports) are known to write for what is not speech,
# and what the pinned Whisper base wrote here for quiet noise in nine languages.
RESEARCHED_SOUNDS = [
    # Captions in brackets, any case, with spaces inside, several in a row.
    ("[MUSIC]", ""), ("[Music playing]", ""), ("[music]", ""), ("(Music)", ""),
    ("[Applause] [Laughter]", ""), ("(applause)", ""), ("[NOISE]", ""), ("[inaudible]", ""),
    ("(inaudible)", ""), ("[ Silence ]", ""), ("[silence]", ""), ("(silence)", ""),
    ("[speaking Spanish]", ""), ("(speaking in foreign language)", ""), ("[no speech]", ""),
    ("[Ambient]", ""), ("[clippers]", ""), ("[clippers buzzing]", ""), ("[wind blowing]", ""),
    ("[Tap]", ""), ("(crickets chirping)", ""), ("(Ruido de la pared)", ""), ("(cris)", ""),
    ("[ Музыка ]", ""), ("(МУЗЫКА)", ""), ("(Musik)", ""), ("(rires)", ""),
    # CJK: full-width and CJK brackets, a single ideograph caption, Korean captions.
    ("【音楽】", ""), ("（拍手）", ""), ("［笑］", ""), ("〔拍手〕", ""), ("〖音乐〗", ""),
    ("(音楽)", ""), ("[音楽]", ""), ("(笑)", ""), ("(字幕)", ""), ("( 字幕:J Chong )", ""),
    ("(박수)", ""), ("(끝)", ""), ("[끝]", ""), ("(놀람)", ""), ("「♪」", ""), ("『♪～』", ""),
    ("これは（拍手）です", "これはです"),
    # A caption the model never closed, at the end.
    ("( 字幕:郭文貴 字幕:郭文貴 字幕:郭文貴 字幕:郭文", ""), ("Okay [Music", "Okay"),
    # Between asterisks, tight or spaced (German subtitles mark music so).
    ("*music*", ""), ("*sighs*", ""), ("*Musik*", ""), ("* Erinnersprache *", ""),
    ("*laughs* That's funny.", "That's funny."),
    # The model's own tokens: OpenAI's, timestamps, whisper.cpp's.
    ("<|endoftext|>", ""), ("<|nospeech|>", ""), ("<|en|>", ""), ("<|startoftranscript|>", ""),
    ("<|notimestamps|>", ""), ("<|0.00|> Hello there.<|2.00|>", "Hello there."),
    ("<|en|><|transcribe|> Ship it.", "Ship it."), ("[_BEG_] hello [_TT_123]", "hello"),
    ("[_SOT_][_EOT_]", ""), ("[00:00.000 --> 00:02.000] Hello", "Hello"),
    # Music notes, every kind, with the Japanese wave dash; lyrics between them stay.
    ("♪", ""), ("♪ ♪ ♪", ""), ("♫", ""), ("♬", ""), ("🎵", ""), ("🎶", ""), ("♩", ""),
    ("♪～ ♪～", ""), ("🎵 la la 🎶", "la la"), ("♪ Never gonna give you up ♪", "Never gonna give you up"),
    # Speaker marks: the TV captions' >> and the dialogue dash.
    (">>", ""), (">> Yes. >> No.", "Yes. No."), (">>> Okay.", "Okay."),
    ("- How are you? - Fine.", "How are you? Fine."), ("- Ship it.", "Ship it."),
    # Leftover marks and spaces tidied.
    ("Hello, (laughs). Bye", "Hello. Bye"), ("Hello [Music], world", "Hello, world"),
    ("[Music]. Hello", "Hello"), ("Invite the Reviewer (laughs)", "Invite the Reviewer"),
    ("[Music] Make me a platformer", "Make me a platformer"), ("... [silence] ...", ""),
    ("( )", ""), ("[ ]", ""), ("(…)", ""), ("[♪]", ""),
    # Words in brackets are never said aloud: a description goes too.
    ("I said (quietly) yes", "I said yes"),
]

# Real speech: left exactly as it was.
REAL_SPEECH = [
    "Pin httpx to 0.28", "Верни", "Fix the build.", "Call me at (555) 123-4567.",
    "Option (a) or (b)", "Step (1) then step (2).", "Rename foo(bar) to baz", "Check file(s) now",
    "x * y * z", "2*3*4 is 24", "C# and F# code", "a well-known problem", "Wait... what?",
    "It's 5 - 3 = 2", "-5 degrees outside", "Use the [x] key", "これは「本」です",
    "Hello * music * there", "I'm fine, thanks!", "Thank you.", "you",
    "so so so so so", "No, no, no, no, no.", "Merci beaucoup", "ご視聴ありがとうございました",
    "The meeting is at 3:30.", "Push to main, then deploy.",
]


@pytest.mark.parametrize("raw,typed", SETTINGS_SOUNDS + RESEARCHED_SOUNDS)
def test_sounds_are_left_out(raw, typed):
    assert speech_filter.sounds_removed(raw) == typed
    assert transcribe.speech_only(raw) == typed


@pytest.mark.parametrize("text", REAL_SPEECH)
def test_real_speech_is_untouched(text):
    assert speech_filter.sounds_removed(text) == text
    # Loud, the made-up filter leaves it too (no loop of six here).
    assert speech_filter.made_up_removed(text, quiet=False) == text


# A caption longer than TAG_CHARS is kept as words (it may be speech the model bracketed).
def test_a_long_bracket_is_kept():
    long = "(" + "a long aside that somebody really did say out loud" + ")"
    assert len(long) - 2 > speech_filter.TAG_CHARS
    assert speech_filter.sounds_removed(f"Okay {long} done") == f"Okay {long} done"


# ---------------------------------------------------------------- lines made up in silence

# Every row of Settings' table: what the model writes on a quiet clip, and what gets typed.
SETTINGS_MADE_UP = [
    ("Thank you for watching!", ""),
    ("Subtitles by the Amara.org community", ""),
    ("ご視聴ありがとうございました", ""),
    ("you", ""),
    ("so so so so so so so so", "so"),
]

# Documented hallucinations on silence, in many languages, and what the pinned Whisper base wrote
# here for quiet noise.
RESEARCHED_MADE_UP = [
    "Thank you.", "Thank you", "THANK YOU!", "Thanks for watching!", "Thank you for watching.",
    "Thank you so much for watching!", "Please subscribe", "Please subscribe to my channel.",
    "Like and subscribe.", "I'll see you in the next video.", "Bye.", "Bye-bye.", "you", "You",
    "Thank you. Thank you.", "Thanks for watching! Bye.", "Transcribed by https://otter.ai",
    "Transcription by CastingWords", "Subtitles by the Amara.org community",
    "A new video was uploaded on the channel.",
    "ご視聴ありがとうございました。", "ありがとうございました", "チャンネル登録よろしくお願いします",
    "字幕由Amara.org社区提供", "字幕by索兰娅", "谢谢观看", "請不吝點贊 訂閱 轉發 打賞支持明鏡與點點欄目",
    "優優獨播劇場——YoYo Television Series Exclusive", "字幕志愿者 杨茜茜",
    "시청해주셔서 감사합니다", "구독과 좋아요 부탁드립니다", "MBC 뉴스 이덕영입니다.", "'끝'",
    "Продолжение следует...", "Субтитры сделал DimaTorzok", "Субтитры создавал DimaTorzok",
    "Редактор субтитров А.Синецкая Корректор А.Егорова", "Спасибо за просмотр!",
    "Untertitel der Amara.org-Community", "Untertitel im Auftrag des ZDF, 2017",
    "Vielen Dank fürs Zuschauen!", "und",
    "Sous-titres réalisés par la communauté d'Amara.org", "Sous-titrage ST' 501",
    "Merci d'avoir regardé cette vidéo !", "Je vous invite à vous en faire une autre vidéo.",
    "Subtítulos realizados por la comunidad de Amara.org", "¡Gracias por ver!", "y",
    "Sottotitoli creati dalla comunità Amara.org", "Legendas pela comunidade Amara.org",
    "Ondertiteling door de Amara.org gemeenschap", "Napisy stworzone przez społeczność Amara.org",
]


@pytest.mark.parametrize("raw,typed", SETTINGS_MADE_UP)
def test_settings_examples_on_a_quiet_clip(raw, typed):
    assert speech_filter.made_up_removed(raw, quiet=True) == typed


@pytest.mark.parametrize("raw", RESEARCHED_MADE_UP + list(speech_filter.STOCK_LINES))
def test_a_stock_line_goes_only_on_a_quiet_clip(raw):
    # As the transcript arrives: through the sounds filter first, as both are on.
    on = {"sounds": True, "made_up": True}
    assert speech_filter.apply(raw, quiet=True, switches=on) == ""
    # Said out loud, it is typed.
    assert speech_filter.apply(raw, quiet=False, switches=on) == speech_filter.sounds_removed(raw)
    assert speech_filter.apply(raw, quiet=False, switches=on) != ""


# Only the whole transcript: a stock line after real words stays, quiet or not.
@pytest.mark.parametrize("raw", ["Fix the build. Thank you.", "Thank you for the fix.",
                                 "you know what", "Subscribe the webhook to the channel.",
                                 "Thanks, merge it.", "Bye for now, see you at three."])
def test_more_than_a_stock_line_stays(raw):
    assert speech_filter.made_up_removed(raw, quiet=True) == raw


@pytest.mark.parametrize("raw,typed", [
    ("so so so so so so", "so"), ("so so so so so", "so so so so so"),
    ("No, no, no, no, no, no.", "No."), ("the the the the the the the cat", "the cat"),
    ("Okay okay OKAY okay okay okay, run it", "Okay, run it"),
    ("A-b-b-b-b-b-b-b-b-b-b-b-b-b-b-b-b-b-", "A-b-"), ("well-known", "well-known"),
    ("go go go go go go go go go go go go go go go go go go go go", "go"),
])
def test_loops_become_one(raw, typed):
    assert speech_filter.loops_collapsed(raw) == typed
    assert speech_filter.made_up_removed(raw, quiet=False) == typed


# Quiet: less than QUIET_SECONDS of frames at or above QUIET_RMS.
def test_what_quiet_means():
    f = 0.03
    assert speech_filter.quiet([], f) and speech_filter.quiet([599.0] * 300, f)
    assert speech_filter.quiet([5000.0] * 4 + [50.0] * 100, f)  # 0.12 s loud
    assert not speech_filter.quiet([5000.0] * 5 + [50.0] * 100, f)  # 0.15 s loud
    assert not speech_filter.quiet([600.0] * 10, f)


# ---------------------------------------------------------------- the switches, every path

def _quiet_clip() -> bytes:
    # Noise above the silence level (so it reaches the engine) but never near speech.
    return clips.wav(clips.noise(3.0, amp=300))


def _loud_clip() -> bytes:
    return clips.wav(clips.tone(1.5, amp=8000))


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """A stand-in confined run answering with engine["text"]; voice input "installed"."""
    from harness.runtime import confined_driver as confined

    home = tmp_path / "voice-engine"
    m = runtime.Model(name="Whisper base", encoder=home / "e", decoder=home / "d",
                      tokens=home / "t", id=choices.DEFAULT_ID)
    rt = runtime.Runtime(home=home, engine=home / "engine", model=m, check=home / "c.wav")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(runtime, "find", lambda: rt)
    state = {"text": "", "rt": rt}
    monkeypatch.setattr(confined, "request", lambda req, **kw: {
        "ok": True, "text": state["text"], "language": "en"})
    return state


# Both on by default; each saved on its own in voice.json, with the file's other settings kept.
def test_the_switches_default_on_and_save(engine):
    assert speech_filter.settings() == {"sounds": True, "made_up": True}
    choices.mark_failed("x", "kept")
    speech_filter.set_setting("sounds", False)
    assert speech_filter.settings() == {"sounds": False, "made_up": True}
    assert choices.saved()["leave_out_sounds"] is False and choices.saved()["failed"]["model"] == "x"
    speech_filter.set_setting("made_up", False)
    assert speech_filter.settings() == {"sounds": False, "made_up": False}
    with pytest.raises(ValueError):
        speech_filter.set_setting("other", True)


# A quiet clip and a loud clip saying the same stock line: left out only on the quiet one (and
# offered back); with the switch off, typed on both.
def test_the_same_words_quiet_and_loud(engine):
    engine["text"] = "Thank you."
    assert transcribe.quiet(transcribe.read_wav(_quiet_clip()))
    assert not transcribe.quiet(transcribe.read_wav(_loud_clip()))
    quiet = transcribe.transcribe(_quiet_clip())
    # Left out, but offered back ("unsure"), so the page can say so with Type it anyway.
    assert (quiet["text"], quiet["unsure"], quiet["left_out"]) == ("", "Thank you.", ["made_up"])
    loud = transcribe.transcribe(_loud_clip())
    assert (loud["text"], loud["unsure"], loud["left_out"]) == ("Thank you.", "", [])
    speech_filter.set_setting("made_up", False)
    assert transcribe.transcribe(_quiet_clip())["text"] == "Thank you."


# With "Leave out sounds" off the text is exactly what the model wrote.
def test_off_types_exactly_what_the_model_wrote(engine):
    engine["text"] = "[Music] ♪ Ship it ♪ >> *sighs*"
    assert transcribe.transcribe(_loud_clip())["text"] == "Ship it"
    speech_filter.set_setting("sounds", False)
    speech_filter.set_setting("made_up", False)
    assert transcribe.transcribe(_loud_clip())["text"] == "[Music] ♪ Ship it ♪ >> *sighs*"


def _call(body):
    raw = json.dumps(body).encode()
    return route.answer(len(raw), io.BytesIO(raw))


# The route: the switches and their examples in the status (typed by the filter itself, so
# Settings always says what it does); {"op": "filter"} saves one; the microphone's transcription
# goes through them.
def test_the_route_and_the_microphone(engine):
    code, body = _call({"op": "status"})
    f = body["filters"]
    assert code == 200 and f["sounds"] is True and f["made_up"] is True
    assert [(x["raw"], x["typed"]) for x in f["examples"]["sounds"]] == SETTINGS_SOUNDS
    assert [(x["raw"], x["typed"]) for x in f["examples"]["made_up"]] == SETTINGS_MADE_UP
    code, body = _call({"op": "filter", "filter": "made_up", "on": False})
    assert code == 200 and body["filters"]["made_up"] is False
    assert _call({"op": "filter", "filter": "nope", "on": True})[0] == 400
    _call({"op": "filter", "filter": "made_up", "on": True})
    engine["text"] = "[BLANK_AUDIO] Thanks for watching!"
    audio = base64.b64encode(_quiet_clip()).decode()
    code, body = _call({"op": "transcribe", "audio": audio})
    assert code == 200 and body["text"] == ""
    engine["text"] = "(keyboard clicking) Fix the build."
    code, body = _call({"op": "transcribe", "audio": base64.b64encode(_loud_clip()).decode()})
    assert code == 200 and body["text"] == "Fix the build."


# A call hears through the same transcription, so the filters apply there too.
def test_a_call_gets_the_filtered_text(engine):
    eng = speech.LocalEngine.__new__(speech.LocalEngine)
    eng.language = ""
    pcm = b"".join(int(x).to_bytes(2, "little", signed=True) for x in clips.noise(2.0, amp=300))
    engine["text"] = "Subtitles by the Amara.org community"
    assert eng.transcribe(pcm) == ""
    engine["text"] = "[Music] Mute the guest."
    loud = b"".join(int(x).to_bytes(2, "little", signed=True) for x in clips.tone(1.0, amp=8000))
    assert eng.transcribe(loud) == "Mute the guest."


# Test your setup shows which switch changed what the model wrote: none for plain speech (its
# question mark kept), "sounds" for a tag, "made_up" for a stock line on a quiet clip, and none
# when the switch is off.
def test_applied_names_the_switches_that_changed_it():
    on = {"sounds": True, "made_up": True}
    assert speech_filter.applied("Can you hear me?", quiet=True, switches=on) == (
        "Can you hear me?", [])
    assert speech_filter.applied(" Can you hear me? ", quiet=False, switches=on) == (
        "Can you hear me?", [])
    assert speech_filter.applied("[Music] Can you hear me?", quiet=False, switches=on) == (
        "Can you hear me?", ["sounds"])
    assert speech_filter.applied("Thank you.", quiet=True, switches=on) == ("", ["made_up"])
    assert speech_filter.applied("[BLANK_AUDIO] Thank you.", quiet=True, switches=on) == (
        "", ["sounds", "made_up"])
    assert speech_filter.applied("Thank you.", quiet=True,
                                 switches={"sounds": True, "made_up": False}) == ("Thank you.", [])
    assert speech_filter.apply("[Music] Can you hear me?", quiet=False, switches=on) == \
        "Can you hear me?"
