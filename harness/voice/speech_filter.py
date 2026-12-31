# harness/voice/speech_filter.py
# Purpose: What voice input leaves out of the text a speech model wrote: sounds that aren't words (tags such as "[Music]", "*sighs*", "【音楽】", the model's own tokens, music notes, speaker marks) and lines the model makes up in silence (a stock subtitle line that is the whole transcript of a quiet clip, a word repeated in a loop). Each is a switch in Settings, on by default.
# Used by: harness.voice.transcribe (every clip's text, so the microphone, calls and Test your setup alike),
#   harness.voice.route (the two switches and what Settings shows), tests/voice/test_speech_filter.py,
#   tests/voice/test_speech_only.py.
#
# The switches are settings in <config_dir>/voice.json: "leave_out_sounds" and
# "leave_out_made_up", each on when unset. With "Leave out sounds that aren't words" off the text
# is exactly what the model wrote.
#
# What counts as a sound, which lines are made up, and where both were seen:
# harness/platform/shared/native/src/voice/speech_filter.rs.

from __future__ import annotations

from harness.platform import native

_RULES = native.part("speech_filter")

SOUNDS = "leave_out_sounds"
MADE_UP = "leave_out_made_up"
# The longest text inside a bracket that is taken as a caption (a longer one is kept as words).
TAG_CHARS = _RULES.TAG_CHARS
# A frame (transcribe.FRAME_SECONDS) at least this loud (RMS of 16-bit samples, about -35 dBFS)
# may be someone talking; quiet room noise and a browser's noise suppression stay well under it.
QUIET_RMS = 600.0
# A clip with less than this many seconds of such frames is quiet.
QUIET_SECONDS = 0.15

# Returns: text with every sound that isn't a word left out (see the file's header), tidied; ""
#   when no letter or digit is left. Text with nothing to leave out comes back as it was.
def sounds_removed(text: str) -> str:
    return _RULES.sounds_removed(str(text or ""))


# Whisper's stock lines on silence and noise. A transcript that is one of these, or a run of them, on a
# quiet clip, is left out.
STOCK_LINES = _RULES.STOCK_LINES


# Returns: Whether text is wholly a stock line made up in silence, or a run of them, or a credit.
def stock_line(text: str) -> bool:
    return _RULES.stock_line(str(text or ""))


# Returns: text with each run of six or more of the same word in a row (by its letters and
#   digits) made one: the run's first word, with the marks after its last ("No, no, no, no, no,
#   no." gives "No.").
def loops_collapsed(text: str) -> str:
    return _RULES.loops_collapsed(str(text or ""))


# Returns: Whether a clip of these frame levels (transcribe.frame_levels: the RMS of each
#   frame_seconds frame) is quiet: less than QUIET_SECONDS of it at or above QUIET_RMS.
def quiet(levels, frame_seconds: float) -> bool:
    return sum(1 for x in levels if x >= QUIET_RMS) * frame_seconds < QUIET_SECONDS


# Returns: text with the lines made up in silence left out: loops made one, then "" when what is
#   left is wholly a stock line (or a run of them, or a credit) and the clip was quiet.
def made_up_removed(text: str, *, quiet: bool) -> str:
    text = loops_collapsed(text)
    return "" if quiet and stock_line(text) else text


# ---------------------------------------------------------------- the switches

# Returns: {"sounds": bool, "made_up": bool}: the two switches (each on when unset).
def settings() -> dict:
    from harness.voice import choices

    doc = choices.saved()
    return {"sounds": doc.get(SOUNDS) is not False, "made_up": doc.get(MADE_UP) is not False}


# Saves one switch: which is "sounds" or "made_up". Errors: ValueError for another name.
def set_setting(which: str, on: bool) -> None:
    from harness.runtime import private_json
    from harness.voice import choices

    key = {"sounds": SOUNDS, "made_up": MADE_UP}.get(which)
    if key is None:
        raise ValueError(f"There is no voice filter called {which!r}.")
    with private_json.locked("voice.lock"):
        doc = choices.saved()
        private_json.write_json(choices.settings_file(), {**doc, "version": 1, key: bool(on)})


# What Settings shows under each switch: what the model writes (on a quiet clip, for the second).
EXAMPLES = {
    "sounds": ("[BLANK_AUDIO]", "[Music] ♪ ♪", "[ Silence ]  [inaudible]  (no speech)",
               "(keyboard clicking) Fix the build.", "*sighs* Okay, run it again.",
               ">> Can you check the logs?", "【音楽】  （拍手）", "<|endoftext|>  <|nospeech|>"),
    "made_up": ("Thank you for watching!", "Subtitles by the Amara.org community",
                "ご視聴ありがとうございました", "you", "so so so so so so so so"),
}


# Returns: What Settings shows: the switches (settings()) and "examples": {"sounds" | "made_up":
#   [{"raw", "typed"}]}, each typed as the filter itself gives it (the second on a quiet clip).
def overview() -> dict:
    return {**settings(), "examples": {
        "sounds": [{"raw": x, "typed": sounds_removed(x)} for x in EXAMPLES["sounds"]],
        "made_up": [{"raw": x, "typed": made_up_removed(x, quiet=True)}
                    for x in EXAMPLES["made_up"]]}}


# Returns: text as voice input types it: with the switches (settings() when None) applied; quiet
#   says whether the clip was quiet (quiet()). With both off, text exactly as the model wrote it.
def apply(text: str, *, quiet: bool, switches: dict | None = None) -> str:
    return applied(text, quiet=quiet, switches=switches)[0]


# Returns: (text as apply gives it, the switches that changed it, in order: "sounds", "made_up").
#   Test your setup shows them beside what the model wrote.
def applied(text: str, *, quiet: bool, switches: dict | None = None) -> tuple[str, list]:
    on = settings() if switches is None else switches
    text, changed = str(text or ""), []
    if on.get("sounds", True):
        after = sounds_removed(text)
        if after != text.strip():
            changed.append("sounds")
        text = after
    if on.get("made_up", True):
        after = made_up_removed(text, quiet=quiet)
        if after != text:
            changed.append("made_up")
        text = after
    return text, changed
