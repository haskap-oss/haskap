# harness/voice/speech.py
# Purpose: The voice call's speech on this computer: the pinned Kokoro voices and Silero VAD, installed on the first call, Haskap's own voice (a setting), and the engine a call speaks and listens with.
# Used by: harness.voice.call (the engine: say, hear, transcribe), harness.voice.call_route
#   (whether speech is ready, the install, Haskap's voice and a sample of each voice),
#   tests/voice/.
#
# config/toolchains.yaml pins it (voice.speech): the Kokoro files and the VAD's, each by its
# Hugging Face revision, size and sha256, and the voices a call gives its members (each a
# Kokoro voice with a short name: Ember, Juniper, Slate, ...). It is installed the first time
# the person starts a call (or uses Listen) and says yes to the download, whose size they are
# shown (harness.voice.call_route.ready), in the background, into install_root()/voice-speech-
# <digest>/ (model/, vad/, runtime.json, the marker), where digest covers the pins and LAYOUT:
# each file downloaded beside the destination (or copied from an earlier folder holding the
# same bytes) and checked by size and sha256; then the confined speech driver says a check
# sentence and hears it again with the VAD; only then is the marker written and the folder
# renamed into place. It runs on voice input's own engine (harness.voice.runtime), which the same
# download brings first when it is missing, and the stage's tools (harness.voice.stage) last.
# Nothing updates itself, and no voice is downloaded while someone talks.
#
# Each member's voice is a setting {member, source, voice} in <config_dir>/voice.json (beside
# the speech model chosen for voice input): Haskap's is voice.haskap_voice, a guest's
# voice.member_voices[<id>]; the first local voice no other member has when unset. A call gives
# every member a voice no other member has (assign), whichever source it is from.

from __future__ import annotations

import array
import base64
import contextlib
import hashlib
import io
import json
import platform
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import wave
import zipfile
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import file_lock, private_json, toolchains
from harness.ui.words import tr
from harness.voice import runtime

PREFIX = "voice-speech-"
LOCAL = "local"
LAYOUT = 1
MODEL = "model"
VAD = "vad"
SMART_TURN = "smart_turn"
PARTS = ("model", "voices", "tokens", "lexicon")
# The model's parts for another language read by the engine itself, each fetched when pinned:
# Chinese's lexicon (beside the English one) and its rule FSTs (phone numbers, dates, numbers
# said as Chinese words).
LEXICONS = ("lexicon_zh",)
RULES = ("rules_phone_zh", "rules_date_zh", "rules_number_zh")
# eSpeak NG, for the languages Kokoro reads from its phonemes (voice.speech.phonemizer): its
# folder in the speech folder, and the wheel's file and the GPL text fetched into it.
PHONEMIZER = "phonemizer"
COPYING = "COPYING"
# Japanese's reader (voice.speech.japanese): its folder in the speech folder, one folder per
# package beside it, and the sentence the installed reader must say.
JAPANESE = "japanese"
JAPANESE_CHECK = "こんにちは、これは通話のテストです。"
# The sentence the installed eSpeak NG must give phonemes for.
PHONEMIZER_CHECK = ("es", "Hola, esto es Haskap en una llamada.")
# What Settings' Listen says in each language a voice speaks ({name}: the voice's name).
SAMPLES = {
    "en": "Hello, I'm {name}. This is how I sound on a call.",
    "zh": "你好，我是{name}。这是我在通话中的声音。",
    "es": "Hola, soy {name}. Así sueno en una llamada.",
    "fr": "Bonjour, je suis {name}. Voici ma voix pendant un appel.",
    "hi": "नमस्ते, मैं {name} हूँ। कॉल पर मेरी आवाज़ ऐसी लगती है।",
    "it": "Ciao, sono {name}. Questa è la mia voce durante una chiamata.",
    "pt": "Olá, eu sou {name}. É assim que eu soo numa chamada.",
    "ja": "こんにちは、{name}です。通話ではこんな声で話します。",
    "de": "Hallo, ich bin {name}. So klinge ich in einem Anruf.",
    "ko": "안녕하세요, 저는 {name}입니다. 통화에서는 이런 목소리로 말해요.",
}
CHECK_SENTENCE = "Hello, this is Haskap on a call."
# The sample rate the listener reads and voice input transcribes.
RATE = 16000
# The default end-of-turn threshold when the Smart Turn pin names none: a pause counts as the
# end of the turn when the model's P(complete) is at least this.
SMART_TURN_THRESHOLD = 0.5
# The languages Smart Turn v3 was trained on (upstream's README, pipecat-ai/smart-turn: "Support
#   for 23 languages"), by their codes as harness.runtime.language names them. In another
#   language it still scores each pause, less surely.
TURN_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("ar", "Arabic"), ("bn", "Bengali"), ("zh", "Chinese"), ("da", "Danish"), ("nl", "Dutch"),
    ("en", "English"), ("fi", "Finnish"), ("fr", "French"), ("de", "German"), ("hi", "Hindi"),
    ("id", "Indonesian"), ("it", "Italian"), ("ja", "Japanese"), ("ko", "Korean"),
    ("mr", "Marathi"), ("no", "Norwegian"), ("pl", "Polish"), ("pt", "Portuguese"),
    ("ru", "Russian"), ("es", "Spanish"), ("tr", "Turkish"), ("uk", "Ukrainian"),
    ("vi", "Vietnamese"),
)


# A voice a call can give a member: its id, short name, Kokoro speaker number and how it sounds.
@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    speaker: int
    kokoro: str
    sounds: str = ""
    # Which voice source says it (VoiceSource.id): "local", the Kokoro voices on this computer.
    source: str = LOCAL
    # The language it speaks ("en", "zh"): a sentence in another language is said by a voice
    # of that language (speech_driver), when there is one.
    lang: str = "en"
    # Which model says it: "kokoro", "supertonic" (German, Korean, Arabic and Indonesian,
    # harness.voice.supertonic; speaker is then its number in Supertonic's voice.bin) or
    # "hebrew" (harness.voice.hebrew: kokoro-hebrew-nc's one voice).
    engine: str = "kokoro"
    # Its name as its sample says it, when not as written (a Korean voice's in Hangul).
    said: str = ""

    def row(self) -> dict:
        return {"id": self.id, "name": self.name, "sounds": self.sounds, "source": self.source}


# A voice source: what says a member's words on a call. "local" is the Kokoro voices here
#   (LocalEngine.say); another (a realtime session of a plan's own client, such as ChatGPT's
#   voice through Codex's app-server) registers itself in SOURCES and gives its own voices,
#   named apart from every local voice (OTHER_NAMES). Any member's voice may be one of its
#   voices (the setting {member, source, voice}); a call opens the source of each member's
#   voice once (open) and asks it to say that member's replies.
class VoiceSource:
    id = ""
    name = ""

    # Returns: The voices it offers (each Voice with source == self.id).
    def voices(self) -> list[Voice]:
        return []

    # Returns: Why it cannot be used now ("" when it can): not signed in, not installed, ...;
    #   its English, kept with its saying (harness.runtime.language.kept) when it is to be said
    #   in the person's language: the call's notice and the voices route show it with
    #   language.shown, and code that tests it reads the English.
    def refusal(self) -> str:
        return ""

    # Returns: A speaker for one call: an object with say(text, voice, cancel), yielding
    #   (shown sentence, rate, 16-bit mono PCM) as each part is made and stopping once cancel is
    #   set, and close().
    def open(self):
        raise NotImplementedError


# The voice sources besides "local", by id (none is built yet; see VoiceSource).
SOURCES: dict[str, VoiceSource] = {}
# The voice names another source uses (ChatGPT's own voices through Codex's realtime voice):
#   no local voice takes one, so no two members of a call are named alike whichever source
#   Haskap's voice is from.
OTHER_NAMES = ("Juniper", "Maple", "Spruce", "Ember", "Vale", "Breeze", "Arbor", "Sol", "Cove")


# Returns: The voice.speech section of config/toolchains.yaml ({} when none).
def declared() -> dict:
    return runtime.declared().get("speech") or {}


# Returns: The pinned voices, in their order (a voice whose pin is incomplete is left out):
#   Kokoro's, then Supertonic's German, Korean, Arabic and Indonesian ones (voice.speech.supertonic) when they can
#   be used now (accepted and installed, harness.voice.supertonic), then the Hebrew one
#   (voice.speech.hebrew) when the person said their use is non-commercial and it is installed
#   (harness.voice.hebrew); or always with usable=False.
def voices(decl: dict | None = None, usable: bool = True) -> list[Voice]:
    from harness.voice import hebrew, supertonic

    decl = declared() if decl is None else decl
    out = []
    st = supertonic.pin(decl)
    more = [(v, "supertonic") for v in (st.get("voices") or [])] \
        if st and (not usable or supertonic.find() is not None) else []
    he = hebrew.pin(decl)
    more += [(v, "hebrew") for v in (he.get("voices") or [])] \
        if he and (not usable or hebrew.find() is not None) else []
    for v, engine in [(v, "kokoro") for v in decl.get("voices") or []] + more:
        if isinstance(v, dict) and v.get("id") and v.get("name") and isinstance(
                v.get("speaker"), int) and all(o.id != v["id"] for o in out):
            out.append(Voice(id=str(v["id"]), name=str(v["name"]), speaker=int(v["speaker"]),
                             kokoro=str(v.get("kokoro") or ""), sounds=str(v.get("sounds") or ""),
                             lang=str(v.get("lang") or "en"), engine=engine,
                             said=str(v.get("said") or "")))
    return out


# Returns: The pinned voice of that id, or None.
def voice(vid: str) -> Voice | None:
    return next((v for v in voices() if v.id == vid), None)


# Returns: Whether a model pin (its source, revision and the named file) is complete.
def _complete(pin: dict, part: str) -> bool:
    f = (pin.get("files") or {}).get(part)
    return bool(isinstance(f, dict) and f.get("path") and f.get("size") and f.get("sha256")
                and pin.get("source") and pin.get("revision"))


# Returns: The Smart Turn pin (voice.speech.smart_turn) when it is complete, else {} (when it is
#   not pinned, or the model is not yet downloaded, the call falls back to pure-VAD end-of-turn).
def smart_turn(decl: dict | None = None) -> dict:
    pin = (declared() if decl is None else decl).get(SMART_TURN) or {}
    return pin if _complete(pin, "model") else {}


# Returns: This computer's key in the pins of wheels built per computer ("linux-x86_64",
#   "win32-amd64"): sys.platform and the machine.
def here() -> str:
    return f"{sys.platform}-{platform.machine().lower()}"


# Returns: The files to fetch: [(folder, name, url, size, sha256)]. The Smart Turn model is
#   included when it is pinned (optional); the speech model and the VAD are required. ``where``:
#   the computer whose wheels are counted (here(), default).
# Errors: ValueError when a required pin is incomplete.
def wanted(decl: dict | None = None, where: str | None = None) -> list[tuple[str, str, str, int, str]]:
    decl = declared() if decl is None else decl
    out = []
    extra = tuple(p for p in (*LEXICONS, *RULES) if _complete(decl, p))
    for folder, pin, parts in ((MODEL, decl, (*PARTS, "licence", *extra)),
                               (VAD, decl.get("vad") or {}, ("model",))):
        files = pin.get("files") or {}
        for part in parts:
            f = files.get(part)
            if not isinstance(f, dict) or not f.get("path") or not f.get("size") \
                    or not f.get("sha256") or not pin.get("source") or not pin.get("revision"):
                raise ValueError(f"voice.speech does not pin its {folder} {part} by path, size "
                                 "and sha256")
            out.append((folder, Path(str(f["path"])).name,
                        runtime.file_url(pin, str(f["path"])), int(f["size"]),
                        str(f["sha256"]).lower()))
    st = smart_turn(decl)
    if st:
        f = st["files"]["model"]
        out.append((SMART_TURN, Path(str(f["path"])).name,
                    runtime.file_url(st, str(f["path"])), int(f["size"]),
                    str(f["sha256"]).lower()))
    wheel, copying = phonemizer_files(decl, where)
    if wheel:
        for f in (wheel, copying):
            out.append((PHONEMIZER, _url_name(f["url"]), str(f["url"]), int(f["size"]),
                        str(f["sha256"]).lower()))
    for f in japanese_files(decl, where):
        out.append((JAPANESE, _url_name(f["url"]), str(f["url"]), int(f["size"]),
                    str(f["sha256"]).lower()))
    return out


# Returns: The packages of Japanese's reader for this computer, each {name, url, size, sha256,
#   keep: [paths or folders/ kept], strip: the archive's leading folder}, when voice.speech
#   .japanese pins every one of them completely for this computer; else [] (Japanese is then
#   said as before: its kanji with the Mandarin voices). ``where``: the computer (here(), default).
def japanese_files(decl: dict | None = None, where: str | None = None) -> list[dict]:
    pin = (declared() if decl is None else decl).get(JAPANESE) or {}
    key = where or here()
    out = []
    for pkg in pin.get("packages") or []:
        if not isinstance(pkg, dict):
            return []
        f = (pkg.get("wheels") or {}).get(key) if pkg.get("wheels") else pkg
        if not (isinstance(f, dict) and f.get("url") and f.get("size") and f.get("sha256")
                and pkg.get("name") and pkg.get("keep")):
            return []
        out.append({"name": str(pkg["name"]), "url": str(f["url"]), "size": int(f["size"]),
                    "sha256": str(f["sha256"]), "keep": [str(k) for k in pkg["keep"]],
                    "strip": str(pkg.get("strip") or "")})
    return out


# Returns: The last part of a URL's path (a wheel's file name).
def _url_name(url) -> str:
    return str(url).rstrip("/").rsplit("/", 1)[-1] or "file"


# Returns: (wheel, copying): the pins of eSpeak NG's wheel for this computer and of its GPL text,
#   when voice.speech.phonemizer pins both completely and a wheel is built for this computer;
#   else ({}, {}) (its languages are then said with the English voices). ``where``: the computer
#   (here(), default).
def phonemizer_files(decl: dict | None = None, where: str | None = None) -> tuple[dict, dict]:
    pin = (declared() if decl is None else decl).get(PHONEMIZER) or {}
    wheel = (pin.get("wheels") or {}).get(where or here()) or {}
    copying = pin.get("copying") or {}

    def whole(f):
        return isinstance(f, dict) and f.get("url") and f.get("size") and f.get("sha256")
    if not (whole(wheel) and whole(copying) and pin.get("keep")):
        return {}, {}
    return wheel, copying


# Returns: The sha256 of the pins (voice.speech and LAYOUT; not voice.speech.supertonic or
#   voice.speech.hebrew, each installed into a folder of its own once the person said yes,
#   harness.voice.supertonic and harness.voice.hebrew).
def digest(decl: dict | None = None) -> str:
    decl = declared() if decl is None else decl
    decl = {k: v for k, v in decl.items() if k not in ("supertonic", "hebrew")}
    return hashlib.sha256(json.dumps({"layout": LAYOUT, "speech": decl},
                                     sort_keys=True).encode()).hexdigest()


# Returns: The folder the speech is installed in.
def home_dir(decl: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(decl)[:12]}"


# The installed speech: its folder and each file the driver loads. smart_turn is the Smart Turn
#   model file when one is pinned and present (None otherwise: the call falls back to pure-VAD
#   end-of-turn).
@dataclass(frozen=True)
class Installed:
    home: Path
    model: Path
    voices: Path
    tokens: Path
    lexicon: Path
    vad: Path
    smart_turn: Path | None = None
    # The other languages' lexicons and rule FSTs that are pinned (LEXICONS, RULES).
    lexicons: tuple[Path, ...] = ()
    rule_fsts: tuple[Path, ...] = ()
    # eSpeak NG's folder (libespeak-ng and espeak-ng-data) when it is installed and passed its
    # check, else None: read only by its own program (harness.voice.espeak_phonemizer).
    phonemizer: Path | None = None
    # Japanese's reader: the folder of each of its packages, put on the speech driver's path
    #   (() when it is not installed or did not pass its check).
    japanese: tuple[Path, ...] = ()

    def files(self) -> list[Path]:
        return [self.model, self.voices, self.tokens, self.lexicon, self.vad,
                *([self.smart_turn] if self.smart_turn is not None else []),
                *self.lexicons, *self.rule_fsts, *self.japanese]


# Returns: Where the Smart Turn model is in a speech folder when one is pinned and the file is
#   there, else None.
def _smart_turn_path(home: Path, decl: dict) -> Path | None:
    st = smart_turn(decl)
    if not st:
        return None
    path = home / SMART_TURN / Path(str(st["files"]["model"]["path"])).name
    return path if path.is_file() else None


# Returns: {"lexicons", "rule_fsts"}: where the pinned other languages' parts are in a speech
#   folder.
def _more_parts(home: Path, decl: dict) -> dict:
    files = decl.get("files") or {}

    def where(parts):
        return tuple(home / MODEL / Path(str(files[p]["path"])).name for p in parts
                     if _complete(decl, p))
    lib = home / PHONEMIZER / "espeak"
    ja = tuple(home / JAPANESE / f["name"] for f in japanese_files(decl))
    return {"lexicons": where(LEXICONS), "rule_fsts": where(RULES),
            "phonemizer": lib if phonemizer_files(decl)[0] and (lib / "espeak-ng-data").is_dir()
            else None,
            "japanese": ja if ja and (home / JAPANESE / "misaki" / "misaki" / "cutlet.py").is_file()
            and all(p.is_dir() for p in ja) else ()}


# Returns: {language: Kokoro speaker number} of the first pinned Kokoro voice of each language
#   but English: who says a sentence in that language (speech_driver).
def _voices_by_lang() -> dict:
    out: dict[str, int] = {}
    for v in voices():
        if v.lang != "en" and v.engine == "kokoro":
            out.setdefault(v.lang, v.speaker)
    return out


# Returns: What the speech driver loads of Supertonic (its files, {language: speaker number}
#   of the first voice of each of its languages, and those languages), or None when it is not
#   given (st None).
def _supertonic_cfg(st) -> dict | None:
    from harness.voice import supertonic

    if st is None:
        return None
    by_lang: dict[str, int] = {}
    for v in voices(usable=False):
        if v.engine == "supertonic":
            by_lang.setdefault(v.lang, v.speaker)
    langs = [str(x) for x in supertonic.pin().get("languages") or [] if x in by_lang]
    return {**{k: str(f) for k, f in st.files.items()}, "by_lang": by_lang, "langs": langs,
            "threads": 2}


# Returns: What the speech driver loads of the Hebrew voice (its files, renikud's code folder and
#   its voice's style), or None when it is not given (he None).
def _hebrew_cfg(he) -> dict | None:
    if he is None:
        return None
    v = next((x for x in (declared().get("hebrew") or {}).get("voices") or []
              if isinstance(x, dict)), {})
    return {**{k: str(f) for k, f in he.files.items()}, "code": str(he.code),
            "style": str(v.get("style") or "he_shaul"), "threads": 2}


# Returns: {language: eSpeak NG voice} for each language read through eSpeak NG that a pinned
#   voice speaks, when eSpeak NG is installed (inst.phonemizer); {} otherwise.
def _espeak_languages(inst: Installed) -> dict:
    from harness.voice import speakable

    if inst.phonemizer is None:
        return {}
    have = {v.lang for v in voices()}
    return {lang: ev for lang, ev in speakable.ESPEAK.items() if lang in have}


# Returns: The installed speech of the pins, or None (files only; nothing runs).
def find() -> Installed | None:
    decl = declared()
    if not decl:
        return None
    home = home_dir(decl)
    try:
        if (home / toolchains.MARKER).read_text(encoding="utf-8").strip() != digest(decl):
            return None
    except OSError:
        return None
    files = decl.get("files") or {}
    vad = ((decl.get("vad") or {}).get("files") or {}).get("model") or {}
    return Installed(home=home, vad=home / VAD / Path(str(vad.get("path"))).name,
                     smart_turn=_smart_turn_path(home, decl), **_more_parts(home, decl),
                     **{p: home / MODEL / Path(str(files[p]["path"])).name for p in PARTS})


# ---------------------------------------------------------------- installing it

_INSTALL: dict = {}
_LOCK = threading.Lock()


# Returns: What the first call still downloads here, in bytes: voice input's engine and model when
#   they are missing, the voices, the stage's tools when they are missing.
# Errors: ValueError when the voices' pins are not complete.
def to_download(decl: dict | None = None) -> int:
    from harness.voice import choices, stage

    total = sum(f[3] for f in wanted(decl))
    if runtime.find() is None:
        total += choices.engine_size()
    if stage.find() is None:
        total += stage.size()
    return total


# Returns: Where the speech stands: {"state": "ready" | "installing" | "not_installed" |
#   "failed" | "no_engine" (voice input's engine cannot run on this computer) | "not_pinned",
#   "detail" (in words), "done", "total" (bytes: what the first call downloads, to_download)}.
def state() -> dict:
    decl = declared()
    try:
        total = sum(f[3] for f in wanted(decl)) if decl else 0
    except ValueError:
        decl = {}
    if not decl:
        return {"state": "not_pinned", "detail": tr("This Haskap pins no voices for calls."),
                "done": 0, "total": 0}
    if find() is not None:
        return {"state": "ready", "detail": tr("Voices: ready."), "done": total, "total": total}
    with _LOCK:
        st = dict(_INSTALL)
    if st.get("state") in ("installing", "failed"):
        return {"detail": (tr("Installing the voices…") if st["state"] == "installing"
                           else st.get("error") or tr("The voices could not be installed.")),
                "total": total, **st}
    if runtime.find() is None and runtime.cannot_run():
        return {"state": "no_engine", "done": 0, "total": total,
                "detail": tr("Voice input cannot run here: {why}.", why=runtime.cannot_run())}
    total = to_download(decl)
    return {"state": "not_installed", "done": 0, "total": total,
            "detail": tr("The voices are not installed yet (about {mb} MB, installed the "
                         "first time you start a call).", mb=total // (1 << 20))}


# Returns: An earlier speech folder's copy of a file with this name, size and sha256, or None.
def _earlier_copy(folder: str, name: str, size: int, sha256: str, skip: Path) -> Path | None:
    root = toolchains.install_root()
    for home in sorted(root.glob(f"{PREFIX}*")) if root.is_dir() else []:
        f = home / folder / name
        if home != skip and f.is_file() and f.stat().st_size == size \
                and runtime.sha256_file(f) == sha256:
            return f
    return None


# Installs the pinned speech unless it is installed already.
# Inputs: progress(done_bytes) is called as the files arrive.
# Returns: A line for the person.
# Errors: harness.runtime.toolchain_install.InstallError when voice input's engine is not
#   installed, a file is not the pinned one, or the self-check does not hear the check sentence
#   (nothing is installed then). OSError and URLError propagate.
def install(progress=None) -> str:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import install as voice_install

    decl = declared()
    try:
        files = wanted(decl)
    except ValueError as exc:
        raise InstallError(f"refused: {exc}") from None
    if find() is not None:
        return f"The voices are installed at {home_dir(decl)}"
    rt = runtime.find()
    if rt is None:
        raise InstallError(f"refused: voice input is not installed; {runtime.install_clause()}")
    dest = home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    done = 0
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".voice-speech-") as tmp:
        home = Path(tmp) / "home"
        for folder, name, url, size, sha256 in files:
            (home / folder).mkdir(parents=True, exist_ok=True)
            earlier = _earlier_copy(folder, name, size, sha256, dest)
            if earlier is not None:
                shutil.copyfile(earlier, home / folder / name)
            else:
                base = done
                voice_install.fetch(url, home / folder / name, size, sha256,
                                    progress=(lambda got, b=base: progress(b + got))
                                    if progress else None)
            done += size
            if progress:
                progress(done)
        info = {"format": 1, "digest": digest(decl), "versions": rt.versions,
                "model": {k: decl.get(k) for k in ("name", "licence", "source", "revision")},
                "vad": {k: (decl.get("vad") or {}).get(k)
                        for k in ("name", "licence", "source", "revision")}}
        st = smart_turn(decl)
        if st:
            info["smart_turn"] = {k: st.get(k) for k in ("name", "licence", "source", "revision")}
        if phonemizer_files(decl)[0]:
            info["phonemizer"] = {k: (decl.get(PHONEMIZER) or {}).get(k)
                                  for k in ("name", "licence", "source")}
            info["phonemizer"].update(_unpack_phonemizer(home, decl))
        if japanese_files(decl):
            info["japanese"] = {k: (decl.get(JAPANESE) or {}).get(k) for k in ("name", "licence")}
            info["japanese"].update(_unpack_japanese(home, decl))
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        inst = _installed_at(home, decl)
        heard = self_check(rt, inst)
        info["check"] = {"said": CHECK_SENTENCE, "seconds": heard}
        # The Smart Turn model is checked too when it can run here (onnxruntime present), but its
        # failure never blocks the install: the call falls back to pure-VAD end-of-turn.
        if st:
            info["smart_turn"] = {**info["smart_turn"], **smart_turn_check(rt, inst)}
        # eSpeak NG is checked too; when it gives no phonemes it is taken out (its languages
        # are then said with the English voices), never failing the install.
        if inst.phonemizer is not None:
            got = phonemizer_check(rt, inst)
            info["phonemizer"] = {**info.get("phonemizer", {}), **got}
            if not got.get("available"):
                file_lock.rmtree(home / PHONEMIZER / "espeak", ignore_errors=True)
        # Japanese's reader too: when the check sentence is not said it is taken out.
        if inst.japanese:
            got = japanese_check(rt, inst)
            info["japanese"] = {**info.get("japanese", {}), **got}
            if not got.get("available"):
                file_lock.rmtree(home / JAPANESE, ignore_errors=True)
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest(decl) + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return f"The voices are installed at {dest}"


# Unpacks an archive (a wheel or a .tar.gz) into dest: only its regular files whose path, after
#   strip, is one of keep or under one of keep's folders (ending "/"), and none that skip refuses.
# Returns: How many files were unpacked.
# Errors: InstallError when a member's path leaves dest.
def _unpack(src: Path, dest: Path, keep: list[str], strip: str = "", skip=None) -> int:
    from harness.runtime.toolchain_install import InstallError

    def wanted(name: str):
        if strip:
            if not name.startswith(strip):
                return None
            name = name[len(strip):]
        if not any(name == k or (k.endswith("/") and name.startswith(k)) for k in keep):
            return None
        rel = Path(name)
        if rel.is_absolute() or ".." in rel.parts or not rel.parts:
            raise InstallError(f"refused: {src.name} holds {name!r}")
        return None if skip is not None and skip(rel) else rel

    def write(rel: Path, fh) -> None:
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as to:
            shutil.copyfileobj(fh, to)

    n = 0
    if src.name.endswith(".whl") or zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as z:
            for m in z.infolist():
                # (A symbolic link stored in the archive is never kept.)
                if m.is_dir() or (m.external_attr >> 16) & 0o170000 == 0o120000:
                    continue
                rel = wanted(m.filename)
                if rel is not None:
                    with z.open(m) as fh:
                        write(rel, fh)
                    n += 1
    else:
        with tarfile.open(src, "r:*") as tf:
            for m in tf:
                if not m.isreg():
                    continue
                rel = wanted(m.name)
                if rel is not None:
                    fh = tf.extractfile(m)
                    if fh is not None:
                        write(rel, fh)
                        n += 1
    return n


# Unpacks eSpeak NG's wheel (fetched into home/phonemizer/) into home/phonemizer/espeak/: only
#   its regular files under the pinned folder (keep: libespeak-ng, espeak-ng.dll on Windows, and
#   espeak-ng-data; no Python),
#   then removes the wheel; the GPL text stays beside it (home/phonemizer/COPYING).
# Returns: {"files": how many were unpacked}.
# Errors: InstallError when the wheel holds no libespeak-ng and espeak-ng-data, or a member's
#   path leaves the folder.
def _unpack_phonemizer(home: Path, decl: dict) -> dict:
    from harness.runtime.toolchain_install import InstallError

    wheel, _copying = phonemizer_files(decl)
    keep = str((decl.get(PHONEMIZER) or {}).get("keep") or "").strip("/") + "/"
    src = home / PHONEMIZER / _url_name(wheel["url"])
    dest = home / PHONEMIZER / "espeak"
    n = _unpack(src, dest / ".unpacked", [keep], skip=lambda rel: rel.suffix == ".py")
    # (The kept folder's own contents, without the folder itself.)
    inner = dest / ".unpacked" / keep.strip("/")
    if inner.is_dir():
        for child in inner.iterdir():
            shutil.move(str(child), str(dest / child.name))
    file_lock.rmtree(dest / ".unpacked", ignore_errors=True)
    src.unlink()
    if not any(p.name.startswith("libespeak-ng") or p.name == "espeak-ng.dll"
               for p in dest.glob("*")) \
            or not (dest / "espeak-ng-data").is_dir():
        raise InstallError("refused: eSpeak NG's wheel holds no libespeak-ng and espeak-ng-data")
    return {"files": n}


# Unpacks each package of Japanese's reader (fetched into home/japanese/) into a folder of its
#   own, home/japanese/<name>/, keeping only its pinned paths, then removes the archives.
# Returns: {"files": how many were unpacked}.
# Errors: InstallError when a package keeps nothing or a member's path leaves its folder.
def _unpack_japanese(home: Path, decl: dict) -> dict:
    from harness.runtime.toolchain_install import InstallError

    n = 0
    for f in japanese_files(decl):
        src = home / JAPANESE / _url_name(f["url"])
        got = _unpack(src, home / JAPANESE / f["name"], f["keep"], f["strip"])
        src.unlink()
        if not got:
            raise InstallError(f"refused: {src.name} holds none of the files pinned")
        n += got
    return {"files": n}


def _installed_at(home: Path, decl: dict) -> Installed:
    files = decl.get("files") or {}
    vad = ((decl.get("vad") or {}).get("files") or {}).get("model") or {}
    return Installed(home=home, vad=home / VAD / Path(str(vad.get("path"))).name,
                     smart_turn=_smart_turn_path(home, decl), **_more_parts(home, decl),
                     **{p: home / MODEL / Path(str(files[p]["path"])).name for p in PARTS})


# Says CHECK_SENTENCE with Haskap's default voice and hears it again with the VAD, both in the
#   confined driver.
# Returns: The seconds of speech the VAD heard.
# Errors: InstallError when it says nothing or the VAD hears no speech in it.
def self_check(rt: runtime.Runtime, inst: Installed) -> float:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice.worker import WorkerError

    first = (voices() or [Voice("x", "x", 0, "")])[0]
    try:
        speaker = Speaker(rt, inst)
        try:
            clips = list(speaker.say(CHECK_SENTENCE, first, threading.Event()))
        finally:
            speaker.close()
        listener = Listener(rt, inst)
        try:
            pcm = b"".join(resample(c[2], c[1]) for c in clips)
            silence = b"\0\0" * RATE
            got = listener.hear(silence + pcm + silence)
        finally:
            listener.close()
    except WorkerError as exc:
        raise InstallError(f"refused: the voices could not be checked: {exc}") from None
    heard = sum(len(s) for s in got["segments"]) / 2 / RATE
    if not clips or heard < 0.5:
        raise InstallError("refused: the voices' self-check did not hear the check sentence")
    return round(heard, 2)


# Runs the Smart Turn model once on 8 s of silence (which is a complete turn), confined, and
#   returns {"heard": prob} when it ran, {"available": False, "why"} otherwise. It never raises:
#   the model may not be downloaded yet, or inference may fail, and then Smart Turn simply is not
#   used (the call falls back to pure-VAD end-of-turn). A low score on silence is reported but not
#   refused.
def smart_turn_check(rt: runtime.Runtime, inst: Installed) -> dict:
    if inst.smart_turn is None:
        return {"available": False, "why": "the model is not installed"}
    try:
        st = SmartTurn(rt, inst)
        try:
            prob = st.turn(b"\0\0" * (8 * RATE))
        finally:
            st.close()
    except Exception as exc:  # noqa: BLE001 - Smart Turn is optional; its failure never blocks
        return {"available": False, "why": str(exc)[:200]}
    return {"available": True, "heard": round(prob, 3)}


# Asks the installed eSpeak NG, in its own confined program, for PHONEMIZER_CHECK's phonemes.
#   Returns {"available": True, "heard": phonemes} when it gave some, {"available": False,
#   "why"} otherwise. It never raises.
def phonemizer_check(rt: runtime.Runtime, inst: Installed) -> dict:
    from harness.voice import speakable

    try:
        ph = Phonemizer(inst)
        try:
            ps = ph.phonemes(speakable.ESPEAK[PHONEMIZER_CHECK[0]], PHONEMIZER_CHECK[1])
        finally:
            ph.close()
    except Exception as exc:  # noqa: BLE001 - eSpeak NG is optional; its failure never blocks
        return {"available": False, "why": str(exc)[:200]}
    if not ps.strip():
        return {"available": False, "why": "it gave no phonemes"}
    return {"available": True, "heard": ps[:200]}


# Says JAPANESE_CHECK with the first Japanese voice, through the installed reader, in the confined
#   driver. Returns {"available": True, "seconds"} when every sentence was said in Japanese (read
#   by the reader, as the driver answers), {"available": False, "why"} otherwise. It never raises.
def japanese_check(rt: runtime.Runtime, inst: Installed) -> dict:
    v = next((x for x in voices() if x.lang == "ja"), None)
    if v is None:
        return {"available": False, "why": "no Japanese voice is pinned"}
    try:
        speaker = Speaker(rt, inst)
        try:
            clips = list(speaker.say(JAPANESE_CHECK, v, threading.Event(), lang="ja"))
            langs = list(speaker.said_langs)
            why = speaker.worker.said()[-300:]
        finally:
            speaker.close()
    except Exception as exc:  # noqa: BLE001 - Japanese is optional; its failure never blocks
        return {"available": False, "why": str(exc)[:200]}
    seconds = sum(len(c[2]) / 2 / max(1, c[1]) for c in clips)
    # (Said by the reader, not as before: every sentence in Japanese.)
    if seconds < 1.0 or not langs or any(x != "ja" for x in langs):
        return {"available": False, "why": why.strip() or "the check sentence was not read as "
                "Japanese"}
    return {"available": True, "seconds": round(seconds, 2)}


# Installs voice input's engine and default model through the speech models' own download
#   (harness.voice.choices, which Settings shows and can cancel), after one that is under way.
# Inputs: progress(done_bytes). Returns: The bytes it downloaded (0 when it was here already).
# Errors: InstallError when it failed or was cancelled.
def _engine_first(progress) -> int:
    from harness.runtime.toolchain_install import InstallError
    from harness.voice import choices

    size, mine = choices.engine_size(), next(c.id for c in choices.catalogue() if c.default)
    began = False
    while runtime.find() is None:
        going = choices.installs()
        st = going.get(mine) or {}
        if st.get("state") == "installing":
            began = True
            progress(int(st.get("done") or 0))
        elif not any(v.get("state") == "installing" for v in going.values()):
            if runtime.find() is not None:
                break
            if began:
                raise InstallError(st.get("error") or tr("The download was cancelled."))
            # (Refused when another model's download began this moment: waited for, then.)
            with contextlib.suppress(choices.ChoiceError):
                choices.start_download(mine)
                began = True
        time.sleep(0.3)
    return size if began else 0


# Starts installing what calls need in the background: voice input's engine when it is missing,
#   the voices, then the stage's tools (which install when the stage is first shown instead, when
#   they fail here: a call works without them). Returns: its state.
def start_install() -> dict:
    total = 0
    try:
        total = to_download()
    except ValueError:
        pass
    with _LOCK:
        if _INSTALL.get("state") == "installing":
            return dict(_INSTALL)
        _INSTALL.clear()
        _INSTALL.update(state="installing", done=0, total=total, error="")

    def seen(n: int) -> None:
        with _LOCK:
            _INSTALL["done"] = min(n, total)

    def work() -> None:
        from harness.voice import choices, stage

        try:
            first = _engine_first(seen)
            install(progress=lambda n: seen(first + n))
            first += sum(f[3] for f in wanted())
            with contextlib.suppress(Exception):
                stage.install(progress=lambda n: seen(first + n))
        except Exception as exc:  # noqa: BLE001 - every failure is shown to the person
            with _LOCK:
                _INSTALL.update(state="failed", done=0, error=choices._plain(exc))
            return
        with _LOCK:
            _INSTALL.clear()

    threading.Thread(target=work, name="voice-speech-install", daemon=True).start()
    with _LOCK:
        return dict(_INSTALL)


# ---------------------------------------------------------------- each member's voice
#
# Each member's voice is a setting {member, source, voice}: Haskap's is voice.haskap_voice
# ({"source", "voice"} in voice.json, as Settings' "Haskap's voice" saves it); a guest's is
# voice.member_voices[<guest id>] ({"source", "voice"}), for when a guest's voice can be chosen
# too. A member with no setting (or one whose source cannot be used now) gets the first local
# voice no other member has. No two members of a call share a voice, whatever its source: every
# voice of every source has its own id and name (OTHER_NAMES).

# Returns: {"source", "voice"} from a raw setting ("voice" "" when it is not one).
def _choice_of(raw) -> dict:
    if isinstance(raw, dict):
        return {"source": str(raw.get("source") or LOCAL), "voice": str(raw.get("voice") or "")}
    return {"source": LOCAL, "voice": ""}


# Returns: Member mid's voice setting as {"member", "source", "voice"} ("voice" "" when unset).
def member_choice(mid: str) -> dict:
    from harness.voice import choices

    doc = choices.saved()
    if mid == "haskap":
        raw = doc.get("haskap_voice")
    else:
        raw = (doc.get("member_voices") or {}).get(mid) if isinstance(
            doc.get("member_voices"), dict) else None
    return {"member": mid, **_choice_of(raw)}


# Returns: The setting voice.haskap_voice as {"source", "voice"}.
def haskap_choice() -> dict:
    got = member_choice("haskap")
    return {"source": got["source"], "voice": got["voice"]}


# Returns: The voice a setting names when its source offers it and can be used now, else None.
def chosen_voice(choice: dict) -> Voice | None:
    if choice.get("source", LOCAL) == LOCAL:
        return voice(str(choice.get("voice") or ""))
    src = SOURCES.get(str(choice.get("source")))
    if src is None or src.refusal():
        return None
    return next((v for v in src.voices() if v.id == choice.get("voice")), None)


# Returns: Haskap's voice: the one voice.haskap_voice names when it can be used now, else the
#   first local voice (None when none is pinned).
def haskap_voice() -> Voice | None:
    return chosen_voice(haskap_choice()) or (voices() or [None])[0]


# Saves member mid's voice ({source, voice}): Haskap's as voice.haskap_voice, a guest's in
#   voice.member_voices. Errors: ValueError when the source does not offer that voice.
def set_member_voice(mid: str, vid: str, source: str = LOCAL) -> Voice:
    from harness.voice import choices

    if source == LOCAL:
        v = voice(vid)
    else:
        src = SOURCES.get(source)
        v = next((x for x in src.voices() if x.id == vid), None) if src else None
    if v is None:
        raise ValueError(f"{vid!r} is not one of the voices.")
    with private_json.locked("voice.lock"):
        doc = choices.saved()
        pick = {"source": v.source, "voice": v.id}
        if mid == "haskap":
            doc["haskap_voice"] = pick
        else:
            others = doc.get("member_voices") if isinstance(doc.get("member_voices"), dict) else {}
            doc["member_voices"] = {**others, mid: pick}
        private_json.write_json(choices.settings_file(), {**doc, "version": 1})
    return v


# Saves Haskap's voice as voice.haskap_voice. Errors: ValueError (set_member_voice).
def set_haskap_voice(vid: str, source: str = LOCAL) -> Voice:
    return set_member_voice("haskap", vid, source)


# Returns: {member id: Voice} for members (ids in order, Haskap's "haskap" among them): each
#   keeps the voice it has in taken (kept for the call), else gets the voice its setting names
#   (Haskap first) when no member has it, else the first local voice no member has. No two
#   members share one while voices last (then local voices are reused in order).
def assign(members: list[str], taken: dict[str, str] | None = None) -> dict[str, Voice]:
    pinned = voices()
    if not pinned:
        return {}
    out: dict[str, Voice] = {}
    used = lambda: {v.id for v in out.values()}  # the ids taken so far
    known = {v.id: v for v in pinned}
    for src in SOURCES.values():
        if not src.refusal():
            known.update({v.id: v for v in src.voices()})
    for m in members:
        had = known.get((taken or {}).get(m, ""))
        if had is not None and had.id not in used():
            out[m] = had
    for m in sorted(members, key=lambda x: x != "haskap"):
        if m in out:
            continue
        want = chosen_voice(member_choice(m))
        if want is None and m == "haskap":
            want = pinned[0]
        if want is not None and want.id not in used():
            out[m] = want
    for m in members:
        if m in out:
            continue
        free = [v for v in pinned if v.id not in used()]
        out[m] = free[0] if free else pinned[len(out) % len(pinned)]
    return out


# ---------------------------------------------------------------- audio

# Returns: 16-bit little-endian mono PCM at rate as 16-bit PCM at RATE (each output sample the
#   mean of its span).
def resample(pcm: bytes, rate: int) -> bytes:
    a = array.array("h")
    a.frombytes(pcm[:len(pcm) - len(pcm) % 2])
    if sys.byteorder != "little":
        a.byteswap()
    if rate == RATE or not a:
        out = a
    else:
        ratio = rate / RATE
        n = int(len(a) / ratio)
        out = array.array("h", [0] * n)
        for i in range(n):
            lo = int(i * ratio)
            hi = max(lo + 1, int((i + 1) * ratio))
            span = a[lo:hi]
            out[i] = int(sum(span) / len(span)) if span else 0
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


# Returns: 16-bit little-endian mono PCM at rate as a WAV file's bytes.
def wav(pcm: bytes, rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


# ---------------------------------------------------------------- speaking and listening

# Kokoro in its own confined driver: says a text sentence by sentence.
class Speaker:
    # supertonic: German, Korean, Arabic and Indonesian's installed model
    #   (harness.voice.supertonic.Installed); the one installed and accepted when not given
    #   (False: none). hebrew: the Hebrew voice's (harness.voice.hebrew.Installed), the same way.
    def __init__(self, rt: runtime.Runtime, inst: Installed, supertonic=None, hebrew=None):
        from harness.voice import hebrew as he_mod
        from harness.voice import supertonic as st_mod
        from harness.voice.worker import Worker

        st = st_mod.find() if supertonic is None else (supertonic or None)
        he = he_mod.find() if hebrew is None else (hebrew or None)
        more = int(st_mod.pin().get("memory_mb") or 0) if st is not None else 0
        more += int(he_mod.pin().get("memory_mb") or 0) if he is not None else 0
        self.mu = threading.Lock()
        self.worker = Worker("speech", engine=rt.engine,
                             shown=[inst.home, *inst.files(),
                                    *([st.home, *st.paths()] if st is not None else []),
                                    *([he.home, *he.paths()] if he is not None else [])],
                             tts={"model": str(inst.model), "voices": str(inst.voices),
                                  "tokens": str(inst.tokens),
                                  # (English's lexicon, then each other language's: the engine
                                  # takes them as one list, separated by commas.)
                                  "lexicon": ",".join(str(x) for x in (inst.lexicon,
                                                                       *inst.lexicons)),
                                  "rule_fsts": ",".join(str(x) for x in inst.rule_fsts),
                                  # A sentence in another language: said by a voice of it.
                                  "voices_by_lang": _voices_by_lang(),
                                  # The languages said from eSpeak NG's phonemes, which this
                                  # Speaker asks eSpeak NG's own program for (Phonemizer).
                                  "espeak": _espeak_languages(inst),
                                  # Japanese's reader: its packages' folders, read in the driver.
                                  "japanese": [str(p) for p in inst.japanese],
                                  # German, Korean, Arabic and Indonesian (Supertonic), loaded at the first
                                  # sentence that needs it; None when not installed.
                                  "supertonic": _supertonic_cfg(st),
                                  # Hebrew (kokoro-hebrew-nc), loaded the same way.
                                  "hebrew": _hebrew_cfg(he),
                                  "threads": 2},
                             memory_mb=int(declared().get("memory_mb") or 3072) + more,
                             # (mojimoji's two conversions, as Japanese's reader imports them.)
                             aux=(("speakable.py", "speakable.py"),
                                  ("kana_width.py", "mojimoji.py")))
        self.worker.start()
        self.inst = inst
        # The language each sentence of the last say was said in, as the driver answers.
        self.said_langs: list[str] = []
        # eSpeak NG's program, started at the first sentence that needs it.
        self.phonemizer: Phonemizer | None = None
        self.phonemizer_failed = False

    # Returns: eSpeak NG's phonemes for text in its voice lang, "" when it cannot give them.
    def _phonemes(self, lang: str, text: str) -> str:
        if self.phonemizer is None and not self.phonemizer_failed:
            try:
                self.phonemizer = Phonemizer(self.inst)
            except Exception:  # noqa: BLE001 - the sentence is then left out
                self.phonemizer_failed = True
        if self.phonemizer is None:
            return ""
        try:
            return self.phonemizer.phonemes(lang, text)
        except Exception:  # noqa: BLE001 - this sentence is then left out
            return ""

    # Yields: (shown sentence, rate, 16-bit PCM) for each sentence of text, as each is made;
    #   stops (and tells the driver) once cancel is set.
    #   lang is the language its sentences in Latin letters may be in (speakable.language_of):
    #   the person's (Settings, Language) when None.
    def say(self, text: str, v: Voice, cancel: threading.Event, speed: float = 1.0,
            lang: str | None = None):
        from harness.voice.worker import WorkerError

        if lang is None:
            lang = _person_language()
        rid = f"s{time.monotonic_ns()}"
        with self.mu:
            self.said_langs = []
            self.worker.send({"op": "say", "id": rid, "text": text, "sid": v.speaker,
                              "engine": v.engine, "voice_lang": v.lang, "speed": speed,
                              "lang": lang})
            told = False
            while True:
                if cancel.is_set() and not told:
                    self.worker.send({"op": "cancel", "id": rid})
                    told = True
                got = self.worker.get(0.1)
                if got is None:
                    if not self.worker.alive():
                        raise WorkerError("the speech engine stopped: " + self.worker.said())
                    continue
                if got.get("id") != rid:
                    continue
                if got.get("op") == "said":
                    return
                if got.get("op") == "phonemize":
                    self.worker.send({"op": "phonemes", "id": rid, "n": got.get("n"),
                                      "ps": "" if cancel.is_set() else self._phonemes(
                                          str(got.get("lang") or ""),
                                          str(got.get("text") or ""))})
                    continue
                if got.get("op") == "error":
                    raise WorkerError(f"the voice could not speak: {got.get('error')}")
                if got.get("op") == "audio" and not cancel.is_set():
                    self.said_langs.append(str(got.get("lang") or ""))
                    yield (str(got.get("shown") or ""), int(got.get("rate") or 24000),
                           base64.b64decode(str(got.get("pcm") or "")))

    def close(self) -> None:
        self.worker.close()
        if self.phonemizer is not None:
            with contextlib.suppress(Exception):
                self.phonemizer.close()


# Returns: The person's language (harness.runtime.language.current), "" when it cannot be read.
def _person_language() -> str:
    try:
        from harness.runtime import language

        return language.current()
    except Exception:  # noqa: BLE001 - English is said as before
        return ""


# eSpeak NG (GPL-3.0-or-later) in its own confined program, harness.voice.espeak_phonemizer:
#   the phonemes of a sentence in a language Kokoro reads through eSpeak NG. Nothing of Haskap's
#   loads libespeak-ng; this only sends it lines and reads its answers.
class Phonemizer:
    def __init__(self, inst: Installed):
        from harness.voice.worker import Worker, WorkerError

        if inst.phonemizer is None:
            raise WorkerError("eSpeak NG is not installed")
        self.mu = threading.Lock()
        self.worker = Worker("espeak", engine=inst.phonemizer, shown=[inst.phonemizer],
                             memory_mb=512, driver="espeak_phonemizer.py", aux=(),
                             mark="HASKAP_ESPEAK ")
        self.worker.start()

    # Returns: eSpeak NG's phonemes (IPA, tied with "^", punctuation kept) for text in its voice
    #   lang ("es", "fr-fr", ...). Errors: WorkerError when it stopped, did not answer or failed.
    def phonemes(self, lang: str, text: str) -> str:
        from harness.voice.worker import WorkerError

        rid = f"p{time.monotonic_ns()}"
        with self.mu:
            self.worker.send({"op": "phonemes", "id": rid, "lang": lang, "text": text})
            while True:
                got = self.worker.get(10.0)
                if got is None:
                    raise WorkerError("eSpeak NG did not answer: " + self.worker.said())
                if got.get("id") != rid:
                    continue
                if got.get("op") == "phonemes":
                    return str(got.get("ps") or "")
                raise WorkerError(str(got.get("error") or "no answer"))

    def close(self) -> None:
        self.worker.close()


# Silero VAD in its own confined driver: hears when someone starts and stops talking.
class Listener:
    def __init__(self, rt: runtime.Runtime, inst: Installed):
        from harness.voice.worker import Worker

        self.mu = threading.Lock()
        self.worker = Worker("listen", engine=rt.engine, shown=[inst.home, inst.vad],
                             vad={"model": str(inst.vad), "min_silence": 0.6,
                                  "min_speech": 0.25},
                             memory_mb=1024)
        self.worker.start()

    # Returns: {"speech": a voice now, "segments": [16-bit PCM at RATE of each utterance that
    #   ended]} for pcm (16-bit at RATE).
    # Errors: WorkerError when the driver stopped or did not answer.
    def hear(self, pcm: bytes) -> dict:
        from harness.voice.worker import WorkerError

        with self.mu:
            self.worker.send({"op": "hear", "pcm": base64.b64encode(pcm).decode()})
            while True:
                got = self.worker.get(10.0)
                if got is None:
                    raise WorkerError("the speech engine did not answer: " + self.worker.said())
                if got.get("op") == "heard":
                    return {"speech": bool(got.get("speech")),
                            "segments": [base64.b64decode(s) for s in got.get("segments") or []]}
                if got.get("op") == "error":
                    raise WorkerError(str(got.get("error") or "no answer"))

    def reset(self) -> None:
        with self.mu:
            self.worker.send({"op": "reset"})
            self.worker.get(5.0)

    def close(self) -> None:
        self.worker.close()


# Pipecat Smart Turn v3 in its own confined driver (onnxruntime, numpy, the melspec frontend):
#   scores how likely a pause is the end of the person's turn. Its driver and frontend are
#   copied beside the worker; onnxruntime and numpy load from the voice engine folder (rt.engine).
class SmartTurn:
    def __init__(self, rt: runtime.Runtime, inst: Installed):
        from harness.voice.worker import Worker

        if inst.smart_turn is None:
            from harness.voice.worker import WorkerError

            raise WorkerError("Smart Turn is not installed")
        self.mu = threading.Lock()
        self.worker = Worker("smartturn", engine=rt.engine,
                             shown=[inst.home, inst.smart_turn],
                             smart_turn={"model": str(inst.smart_turn), "threads": 4},
                             memory_mb=int(smart_turn().get("memory_mb") or 2048),
                             driver="smart_turn_driver.py",
                             aux=(("melspec.py", "melspec.py"),),
                             mark="HASKAP_SMART_TURN ")
        self.worker.start()

    # Returns: P(the turn is complete) for pcm (16-bit mono at RATE, the person's trailing
    #   speech). Errors: WorkerError when the driver stopped or did not answer.
    def turn(self, pcm: bytes) -> float:
        from harness.voice.worker import WorkerError

        rid = f"t{time.monotonic_ns()}"
        with self.mu:
            self.worker.send({"op": "turn", "id": rid,
                              "pcm": base64.b64encode(pcm).decode()})
            while True:
                got = self.worker.get(10.0)
                if got is None:
                    raise WorkerError("Smart Turn did not answer: " + self.worker.said())
                if got.get("id") != rid:
                    continue
                if got.get("op") == "turn":
                    return float(got.get("prob") or 0.0)
                if got.get("op") == "error":
                    raise WorkerError(str(got.get("error") or "no answer"))

    def close(self) -> None:
        self.worker.close()


# The engine a call speaks, hears and transcribes with on this computer: a Speaker and a Listener
#   started for the call, and voice input's transcription (harness.voice.transcribe) for what was
#   said. Errors: worker.WorkerError when the speech is not installed or does not start.
class LocalEngine:
    def __init__(self):
        from harness.voice.worker import WorkerError

        rt, inst = runtime.find(), find()
        if rt is None or inst is None:
            raise WorkerError(state()["detail"])
        self.rt, self.inst = rt, inst
        self.speaker = Speaker(rt, inst)
        # Whether German, Korean, Arabic and Indonesian (Supertonic) and Hebrew were installed
        # when the speaker started: once one is installed during the call, the next reply starts
        # a speaker with it.
        self.with_extra = self._extra_ready()
        # The person's language (a Whisper code from their browser, "" lets the model tell):
        # short or noisy clips are otherwise often heard as another language.
        self.language = ""
        try:
            self.listener = Listener(rt, inst)
        except BaseException:
            self.speaker.close()
            raise
        # Smart Turn (semantic end-of-turn) augments the VAD so a mid-sentence pause does not cut
        # the person off. onnxruntime installs wherever the voice call runs; when the model is not
        # downloaded yet or Smart Turn cannot start here, self.smart_turn is None and the call uses
        # pure-VAD end-of-turn. A start failure never fails the call.
        self.smart_turn = None
        self.turn_threshold = float(smart_turn().get("threshold") or SMART_TURN_THRESHOLD)
        if inst.smart_turn is not None:
            try:
                self.smart_turn = SmartTurn(rt, inst)
            except Exception:  # noqa: BLE001 - Smart Turn is optional; fall back to pure VAD
                self.smart_turn = None

    # Returns: (whether Supertonic is installed, whether the Hebrew voice is).
    @staticmethod
    def _extra_ready() -> tuple[bool, bool]:
        from harness.voice import hebrew, supertonic

        out = []
        for mod in (supertonic, hebrew):
            try:
                out.append(mod.find() is not None)
            except Exception:  # noqa: BLE001 - said without it, as before
                out.append(False)
        return out[0], out[1]

    def say(self, text: str, v: Voice, cancel: threading.Event):
        now = self._extra_ready()
        if any(b and not a for a, b in zip(self.with_extra, now, strict=True)):
            old, self.speaker = self.speaker, Speaker(self.rt, self.inst)
            self.with_extra = now
            with contextlib.suppress(Exception):
                old.close()
        return self.speaker.say(text, v, cancel)

    def hear(self, pcm: bytes) -> dict:
        return self.listener.hear(pcm)

    # Returns: P(the person's turn is complete) for their trailing speech pcm (16-bit at RATE),
    #   or None when Smart Turn is not available or fails (the call then keeps its pure-VAD
    #   end-of-turn). A single failure retires it for this call (it will not be retried).
    def endofturn(self, pcm: bytes) -> float | None:
        if self.smart_turn is None:
            return None
        try:
            return self.smart_turn.turn(pcm)
        except Exception:  # noqa: BLE001 - a failed end-of-turn check falls back to the VAD
            with contextlib.suppress(Exception):
                self.smart_turn.close()
            self.smart_turn = None
            return None

    def reset(self) -> None:
        self.listener.reset()

    # Returns: The words in pcm (16-bit at RATE), "" when none.
    def transcribe(self, pcm: bytes) -> str:
        from harness.voice import transcribe

        if len(pcm) < RATE * 2 * transcribe.MIN_SECONDS:
            return ""
        try:
            return str(transcribe.transcribe(wav(pcm, RATE), language=self.language).get("text")
                       or "").strip()
        except transcribe.VoiceError:
            return ""

    def close(self) -> None:
        self.speaker.close()
        self.listener.close()
        if self.smart_turn is not None:
            with contextlib.suppress(Exception):
                self.smart_turn.close()


# Says text with voice v once (Settings' Listen), in a driver of its own.
# Returns: (rate, 16-bit PCM). Errors: worker.WorkerError when the speech is not installed or
#   does not start.
def sample(v: Voice, text: str = "") -> tuple[int, bytes]:
    from harness.voice.worker import WorkerError

    rt, inst = runtime.find(), find()
    if rt is None or inst is None:
        raise WorkerError(state()["detail"])
    speaker = Speaker(rt, inst)
    try:
        # (In the voice's own language, which it is said in.)
        words = SAMPLES.get(v.lang, SAMPLES["en"]).format(name=v.said or v.name)
        clips = list(speaker.say(text or words, v, threading.Event(),
                                 lang=v.lang if not text else None))
    finally:
        speaker.close()
    rate = clips[0][1] if clips else 24000
    return rate, b"".join(c[2] for c in clips)
