# harness/voice/speech_driver.py
# Purpose: The confined speech worker of a voice call: says sentences aloud with Kokoro, or hears when someone starts and stops talking with Silero VAD, both on the pinned sherpa-onnx engine, for as long as the call lasts.
# Used by: harness.voice.worker (copied with speakable.py into the worker's scratch folder as
#   haskap_speech_driver.py and run as [python, -I, -S, -B, haskap_speech_driver.py] through
#   harness.runtime.confine: Landlock, seccomp with no network), for harness.voice.speech.
#
# It imports nothing of Haskap's: the standard library, speakable (beside it) and sherpa_onnx
# from the engine folder named in its first request. It talks in lines: each request is one
# JSON line on stdin; each answer one line on stdout, MARK followed by JSON. The first request
# is {"op": "load", "engine", "limits": [cpu s, memory MB, file MB], "tts": {model, voices,
# tokens, lexicon, threads} | null, "vad": {model} | null}; it lowers its own limits, loads what
# was named and answers {"op": "loaded", "rate", "speakers"} (or {"op": "failed", "error"}, then
# exits). Then:
#   {"op": "say", "id", "text", "sid", "speed", "lang"}  -> one {"op": "audio", "id", "n",
#       "shown", "lang" (the language it was said in), "rate", "pcm": base64 16-bit mono} per
#       sentence, as each is made, then
#       {"op": "said", "id", "cancelled"}; {"op": "cancel", "id"} (read while it speaks) stops it
#       after the sentence being made. lang is the person's language, which a sentence in Latin
#       letters may be in (speakable.language_of). A sentence in a language read through eSpeak
#       NG (tts.espeak: {language: eSpeak NG voice}) is asked of the caller as {"op":
#       "phonemize", "id", "n", "lang": the eSpeak NG voice, "text"}; the caller answers
#       {"op": "phonemes", "id", "n", "ps"} (eSpeak NG's IPA; "" when it has none) and the
#       sentence is said from those phonemes (or left out when there are none). This driver
#       never loads eSpeak NG (GPL): the caller asks its own program for them
#       (harness.voice.espeak_phonemizer). A sentence in Japanese is said from the phonemes of
#       misaki's Japanese reader (cutlet: MeCab through fugashi with UniDic), loaded here from
#       tts.japanese (its packages' folders) at the first Japanese sentence; without it, or
#       when it does not load, a Japanese sentence is said as before (its kanji in Mandarin).
#       A sentence in German, Korean, Arabic or Indonesian is said by Supertonic (tts.supertonic: its files,
#       "by_lang" {language: speaker}, "langs"), loaded here at the first sentence that needs
#       it, with the first voice of that language; a member whose voice is Supertonic's
#       ("engine": "supertonic", "voice_lang") has its English sentences and its own language's
#       said by Supertonic with its own speaker. Without Supertonic (or when it does not load)
#       a German sentence is said as English is, and a Korean one as before. A sentence in
#       Hebrew is said by the Hebrew voice (tts.hebrew: kokoro-hebrew-nc's files, renikud's
#       code folder and the voice's style), from the phonemes renikud's G2P gives it, loaded here
#       at the first Hebrew sentence; without it a Hebrew sentence is left out (no other voice
#       reads Hebrew letters).
#   {"op": "hear", "pcm": base64 16-bit mono at 16 kHz} -> {"op": "heard", "speech": bool (a
#       voice now), "segments": [base64 16-bit, each a whole utterance that ended]}
#   {"op": "reset"} -> {"op": "reset"} (what was heard so far is forgotten)
#   {"op": "quit"} or the end of stdin ends it.

from __future__ import annotations

import array
import base64
import json
import os
import queue
import sys
import threading

MARK = "HASKAP_SPEECH "
# What Silero VAD reads at a time, in samples at 16 kHz.
RATE = 16000


def _limit(limits) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: a jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

    try:
        cpu, mem, fsize = (int(x) for x in limits)
    except (TypeError, ValueError):
        cpu, mem, fsize = 3600, 3072, 16
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    for which, value in ((resource.RLIMIT_AS, mem * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, fsize * 1024 * 1024),
                         (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass


_OUT = threading.Lock()


def _answer(obj: dict) -> None:
    with _OUT:
        sys.stdout.write(MARK + json.dumps(obj) + "\n")
        sys.stdout.flush()


# Returns: floats in -1..1 as 16-bit little-endian PCM bytes.
def _pcm(samples) -> bytes:
    out = array.array("h", (int(max(-1.0, min(1.0, x)) * 32767) for x in samples))
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


# Returns: 16-bit little-endian PCM bytes (base64) as floats in -1..1.
def _floats(b64: str) -> list[float]:
    pcm = array.array("h")
    pcm.frombytes(base64.b64decode(b64))
    if sys.byteorder != "little":
        pcm.byteswap()
    return [x / 32768.0 for x in pcm]


class Speaker:
    def __init__(self, sherpa_onnx, cfg: dict):
        self.sherpa = sherpa_onnx
        # (Its lexicons, English's first, separated by commas as the engine takes them; and the
        # rule FSTs that say a Chinese sentence's numbers, dates and phone numbers as words.)
        self.tts = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                    model=str(cfg["model"]), voices=str(cfg["voices"]),
                    tokens=str(cfg["tokens"]), lexicon=str(cfg["lexicon"])),
                num_threads=max(1, min(4, int(cfg.get("threads") or 2))), debug=False),
            rule_fsts=str(cfg.get("rule_fsts") or "")))
        # (The English words the lexicon knows, for speakable's rewriting of the others.)
        with open(str(cfg["lexicon"]).split(",")[0], encoding="utf-8") as fh:
            self.known = {line.split(" ", 1)[0] for line in fh if line.strip()}
        # The speaker of each other language the lexicons cover ({"zh": 47}).
        self.by_lang = {str(k): int(v) for k, v in (cfg.get("voices_by_lang") or {}).items()}
        # The languages read through eSpeak NG, each with its eSpeak NG voice ({"es": "es"}).
        self.espeak = {str(k): str(v) for k, v in (cfg.get("espeak") or {}).items()}
        # The caller's answers to "phonemize", put here by the request reader.
        self.phonemes: queue.Queue = queue.Queue()
        # Japanese's reader: its packages' folders, and the reader once loaded.
        self.japanese = [str(p) for p in cfg.get("japanese") or []]
        self.cutlet = None
        # German, Korean, Arabic and Indonesian's model (Supertonic): what to load, and the model once loaded.
        self.st_cfg = cfg.get("supertonic") or None
        self.st = None
        # Hebrew's voice: what to load, and (G2P, model session, styles, vocabulary) once loaded.
        self.he_cfg = cfg.get("hebrew") or None
        self.he = None

    # Returns: (renikud's G2P, the model's session, its voice's styles, its vocabulary), loaded
    #   the first time (None when it is not here or does not load: then never tried again).
    def _hebrew(self):
        if self.he is not None or not self.he_cfg:
            return self.he
        c = self.he_cfg
        try:
            import numpy as np
            import onnxruntime as ort

            if str(c["code"]) not in sys.path:
                sys.path.append(str(c["code"]))
            from renikud_onnx import G2P

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = max(1, min(4, int(c.get("threads") or 2)))
            with open(str(c["config"]), encoding="utf-8") as fh:
                vocab = json.load(fh)["vocab"]
            styles = np.load(str(c["voices"]))[str(c.get("style") or "he_shaul")]
            self.he = (G2P(str(c["g2p"])), ort.InferenceSession(str(c["model"]), opts), styles,
                       vocab)
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 - Hebrew is then left out
            self.he_cfg = None
            sys.stderr.write(f"haskap speech: the Hebrew voice did not load: "
                             f"{type(exc).__name__}: {str(exc)[:300]}\n")
        return self.he

    # Returns: The Hebrew voice's samples (24 kHz) for a sentence, or None when it cannot say it.
    def _say_hebrew(self, said: str, speed: float):
        he = self._hebrew()
        if he is None:
            return None
        import numpy as np

        g2p, sess, styles, vocab = he
        ids = [vocab[ch] for ch in g2p.phonemize(said) if ch in vocab][:510]
        if not ids:
            return None
        style = styles[len(ids)].reshape(1, -1).astype(np.float32)
        wav = sess.run(None, {"input_ids": np.array([[0, *ids, 0]], dtype=np.int64),
                              "style": style,
                              "speed": np.array([speed], dtype=np.float32)})[0]
        return np.asarray(wav, dtype=np.float32).reshape(-1)

    # Returns: Supertonic's model, loaded the first time (None when it is not here or does not
    #   load: then never tried again).
    def _supertonic(self):
        if self.st is not None or not self.st_cfg:
            return self.st
        c = self.st_cfg
        try:
            self.st = self.sherpa.OfflineTts(self.sherpa.OfflineTtsConfig(
                model=self.sherpa.OfflineTtsModelConfig(
                    supertonic=self.sherpa.OfflineTtsSupertonicModelConfig(
                        **{k: str(c[k]) for k in (
                            "duration_predictor", "text_encoder", "vector_estimator", "vocoder",
                            "tts_json", "unicode_indexer", "voice_style")}),
                    num_threads=max(1, min(4, int(c.get("threads") or 2))), debug=False)))
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 - German is then said as English is
            self.st_cfg = None
            sys.stderr.write(f"haskap speech: Supertonic did not load: "
                             f"{type(exc).__name__}: {str(exc)[:300]}\n")
        return self.st

    # Returns: The languages Supertonic says here ([] when it is not given).
    def _st_langs(self) -> list:
        return [str(x) for x in (self.st_cfg or {}).get("langs") or []]

    # Returns: The phonemes misaki's Japanese reader gives a sentence (Kokoro's symbols), or None
    #   when the reader is not here or does not load (then never tried again).
    def _japanese(self, said: str):
        if not self.japanese:
            return None
        try:
            if self.cutlet is None:
                # (After this script's folder, which holds mojimoji's stand-in.)
                for p in self.japanese:
                    if p not in sys.path:
                        sys.path.append(p)
                from misaki.cutlet import Cutlet

                self.cutlet = Cutlet()
            return str(self.cutlet(said)[0] or "") or None
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 - Japanese is then said as before
            self.japanese = []
            sys.stderr.write(f"haskap speech: Japanese's reader did not load: "
                             f"{type(exc).__name__}: {str(exc)[:300]}\n")
            return None

    # Returns: eSpeak NG's phonemes for a sentence, as the caller answers (None when it does not
    #   answer in time or has none).
    def _phonemes(self, rid: str, n: int, lang: str, said: str):
        _answer({"op": "phonemize", "id": rid, "n": n, "lang": lang, "text": said})
        while True:
            try:
                got = self.phonemes.get(timeout=30)
            except queue.Empty:
                return None
            if got.get("id") == rid and got.get("n") == n:
                return str(got.get("ps") or "") or None

    def say(self, req: dict, cancelled) -> None:
        # Beside this script (-I leaves its folder off the path).
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import speakable

        rid = str(req.get("id") or "")
        g = self.sherpa.GenerationConfig()
        sid = int(req.get("sid") or 0)
        g.sid = sid
        g.speed = max(0.6, min(1.6, float(req.get("speed") or 1.0)))
        stopped = False
        hint = str(req.get("lang") or "")
        # (A member with a Supertonic voice: its speaker, and the languages it says itself.)
        own_st = req.get("engine") == "supertonic"
        own = {"en", str(req.get("voice_lang") or "")} if own_st else set()
        for n, (shown, said, lang) in enumerate(speakable.prepare_in(
                str(req.get("text") or ""), self.known, hint, without=[
                    x for x in speakable.SUPERTONIC if x not in self._st_langs()])):
            if rid in cancelled:
                stopped = True
                break
            if lang == "he":
                samples = self._say_hebrew(said, g.speed)
                if rid in cancelled:
                    stopped = True
                    break
                if samples is not None and len(samples):
                    _answer({"op": "audio", "id": rid, "n": n, "shown": shown, "lang": lang,
                             "rate": 24000,
                             "pcm": base64.b64encode(_pcm(samples)).decode()})
                continue
            if lang in self._st_langs() or (own_st and lang in own and self.st_cfg):
                st = self._supertonic()
                if st is not None:
                    g2 = self.sherpa.GenerationConfig()
                    g2.sid = sid if own_st and lang in own else int(
                        self.st_cfg["by_lang"].get(lang, sid))
                    g2.speed = g.speed
                    g2.num_steps = 8
                    g2.extra["lang"] = lang
                    audio = st.generate(said, g2)
                    if rid in cancelled:
                        stopped = True
                        break
                    if len(audio.samples):
                        _answer({"op": "audio", "id": rid, "n": n, "shown": shown, "lang": lang,
                                 "rate": int(audio.sample_rate),
                                 "pcm": base64.b64encode(_pcm(audio.samples)).decode()})
                    continue
                if lang != "en":
                    # (Supertonic did not load: said as English is.)
                    lang, said = "en", speakable.english(shown, self.known)
            # (A sentence in another language is said by a voice of that language, with its
            # sounds: Chinese read by the engine's own lexicon, Japanese from misaki's reader's
            # phonemes, the languages of self.espeak from eSpeak NG's in Kokoro's symbols.)
            ps = None
            if lang == "ja":
                ps = self._japanese(said)
                if ps is None:
                    lang = "zh" if speakable._HAN.search(said) else "en"
            g.sid = self.by_lang.get(lang, sid)
            if ps is not None:
                g.tokens = [list(ps)]
                audio = self.tts.generate("", g)
                g.tokens = []
            elif lang in self.espeak:
                ps = self._phonemes(rid, n, self.espeak[lang], said)
                if rid in cancelled:
                    stopped = True
                    break
                if not ps:
                    continue
                g.tokens = [list(speakable.kokoro_phonemes(ps))]
                audio = self.tts.generate("", g)
                g.tokens = []
            else:
                audio = self.tts.generate(said, g)
            if rid in cancelled:
                stopped = True
                break
            if len(audio.samples):
                _answer({"op": "audio", "id": rid, "n": n, "shown": shown, "lang": lang,
                         "rate": int(audio.sample_rate),
                         "pcm": base64.b64encode(_pcm(audio.samples)).decode()})
        cancelled.discard(rid)
        _answer({"op": "said", "id": rid, "cancelled": stopped})


class Listener:
    def __init__(self, sherpa_onnx, cfg: dict):
        c = sherpa_onnx.VadModelConfig()
        c.silero_vad.model = str(cfg["model"])
        c.silero_vad.threshold = float(cfg.get("threshold") or 0.5)
        c.silero_vad.min_silence_duration = float(cfg.get("min_silence") or 0.5)
        c.silero_vad.min_speech_duration = float(cfg.get("min_speech") or 0.25)
        c.silero_vad.max_speech_duration = float(cfg.get("max_speech") or 25.0)
        c.sample_rate = RATE
        self.window = int(c.silero_vad.window_size) or 512
        self.vad = sherpa_onnx.VoiceActivityDetector(c, buffer_size_in_seconds=40)
        self.left: list[float] = []

    def hear(self, req: dict) -> None:
        self.left.extend(_floats(str(req.get("pcm") or "")))
        segments = []
        while len(self.left) >= self.window:
            self.vad.accept_waveform(self.left[:self.window])
            del self.left[:self.window]
            while not self.vad.empty():
                segments.append(base64.b64encode(_pcm(self.vad.front.samples)).decode())
                self.vad.pop()
        _answer({"op": "heard", "speech": bool(self.vad.is_speech_detected()),
                 "segments": segments})

    def reset(self) -> None:
        self.vad.reset()
        self.left = []
        _answer({"op": "reset"})


def main() -> int:
    first = sys.stdin.readline()
    try:
        req = json.loads(first)
    except ValueError:
        _answer({"op": "failed", "error": "the first request was not JSON"})
        return 1
    _limit(req.get("limits"))
    try:
        sys.path.append(str(req["engine"]))
        import sherpa_onnx

        speaker = Speaker(sherpa_onnx, req["tts"]) if req.get("tts") else None
        listener = Listener(sherpa_onnx, req["vad"]) if req.get("vad") else None
    except MemoryError:
        _answer({"op": "failed", "error": "it ran out of its memory limit while loading"})
        return 1
    except Exception as exc:  # noqa: BLE001 - a model that does not load is the answer
        _answer({"op": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
        return 1
    _answer({"op": "loaded", "rate": int(speaker.tts.sample_rate) if speaker else RATE,
             "speakers": int(speaker.tts.num_speakers) if speaker else 0})

    # Requests are read on their own thread, so a cancel reaches a sentence being made.
    todo: queue.Queue = queue.Queue()
    cancelled: set[str] = set()

    def read() -> None:
        for line in sys.stdin:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("op") == "cancel":
                cancelled.add(str(r.get("id") or ""))
                continue
            if isinstance(r, dict) and r.get("op") == "phonemes" and speaker is not None:
                speaker.phonemes.put(r)
                continue
            todo.put(r)
        todo.put({"op": "quit"})

    threading.Thread(target=read, daemon=True).start()
    while True:
        r = todo.get()
        op = r.get("op") if isinstance(r, dict) else ""
        try:
            if op == "quit":
                return 0
            if op == "say" and speaker is not None:
                speaker.say(r, cancelled)
            elif op == "hear" and listener is not None:
                listener.hear(r)
            elif op == "reset" and listener is not None:
                listener.reset()
            else:
                _answer({"op": "error", "error": f"no {op!r} here"})
        except MemoryError:
            _answer({"op": "error", "id": r.get("id"), "error": "it ran out of its memory limit"})
        except Exception as exc:  # noqa: BLE001 - every failure is an answer line
            _answer({"op": "error", "id": r.get("id"),
                     "error": f"{type(exc).__name__}: {str(exc)[:300]}"})


if __name__ == "__main__":
    sys.exit(main())
