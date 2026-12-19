# harness/voice/espeak_phonemizer.py
# Purpose: A separate program, licensed GPL-3.0-or-later, that turns a sentence into the phonemes eSpeak NG gives it (IPA, multi-letter phonemes tied with "^", punctuation kept), for the voice call's speech in languages Kokoro reads through eSpeak NG (Spanish, French, Hindi, Italian, Brazilian Portuguese).
# Used by: harness.voice.speech (copied into its own scratch folder as haskap_espeak_phonemizer.py
#   and run by harness.voice.worker, confined: Landlock, seccomp with no network), which hands
#   what it answers to the speech driver.
#
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 the Haskap authors.
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of
# the License, or (at your option) any later version. This program is distributed in the hope
# that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for
# more details. You should have received a copy of the GNU General Public License along with
# this program (the COPYING file installed beside eSpeak NG); if not, see
# <https://www.gnu.org/licenses/>.
#
# It is its own program because eSpeak NG (libespeak-ng, GPL-3.0-or-later) is loaded here and
# nowhere else: Haskap (Apache-2.0) talks to it only in lines on its stdin and stdout. It
# imports nothing of Haskap's, only the standard library and, through ctypes, libespeak-ng from
# the folder named in its first request. Each request is one JSON line; each answer one line,
# MARK followed by JSON:
#   {"op": "load", "engine": <folder holding libespeak-ng and espeak-ng-data>, "limits": [cpu s,
#       memory MB, file MB]} -> {"op": "loaded", "version"} or {"op": "failed", "error"}
#   {"op": "phonemes", "id", "lang": eSpeak NG voice ("es", "fr-fr", "hi", "it", "pt-br"),
#       "text"} -> {"op": "phonemes", "id", "ps"}
#   {"op": "quit"} or the end of stdin ends it.
# It asks eSpeak NG as the phonemizer package (BSD-3-Clause, bootphon/phonemizer) does for
# Kokoro's own pipeline (hexgrad/misaki's EspeakG2P: with stress, tie "^", language switches
# removed, punctuation kept): espeak_TextToPhonemes in IPA with a tie, a clause at a time, for
# the text between punctuation marks, the marks put back after.

from __future__ import annotations

import ctypes
import glob
import json
import os
import re
import sys

MARK = "HASKAP_ESPEAK "
# The punctuation kept as it is (phonemizer's default marks).
PUNCT = re.compile(r'(\s*[;:,.!?¡¿—…"«»“”(){}\[\]।॥]+\s*)')
# A language switch eSpeak NG marks inside its phonemes ("(en)", "(es)").
SWITCH = re.compile(r"\([a-z]{2,3}(?:-[a-z0-9]+)?\)")
# espeak_AUDIO_OUTPUT AUDIO_OUTPUT_SYNCHRONOUS; espeakCHARS_UTF8; IPA (bit 1) with a tie
# (bit 7) of "^" (bits 8-23).
SYNCHRONOUS, UTF8 = 0x02, 1
IPA_TIED = 0x02 | 0x80 | (ord("^") << 8)


def _limit(limits) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: a jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

    try:
        cpu, mem, fsize = (int(x) for x in limits)
    except (TypeError, ValueError):
        cpu, mem, fsize = 3600, 512, 16
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    for which, value in ((resource.RLIMIT_AS, mem * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, fsize * 1024 * 1024),
                         (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass


def _answer(obj: dict) -> None:
    # (ASCII, \\u escapes for the rest: a pipe on Windows is in its ANSI code page.)
    sys.stdout.write(MARK + json.dumps(obj) + "\n")
    sys.stdout.flush()


# espeak_VOICE: what espeak_SetVoiceByProperties matches a voice by (its language here).
class _Voice(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("languages", ctypes.c_char_p),
                ("identifier", ctypes.c_char_p), ("gender", ctypes.c_ubyte),
                ("age", ctypes.c_ubyte), ("variant", ctypes.c_ubyte), ("xx1", ctypes.c_ubyte),
                ("score", ctypes.c_int), ("spare", ctypes.c_void_p)]


class Espeak:
    def __init__(self, folder: str):
        libs = sorted(glob.glob(os.path.join(folder, "libespeak-ng.so*"))
                      + glob.glob(os.path.join(folder, "libespeak-ng*.dylib"))
                      + glob.glob(os.path.join(folder, "espeak-ng.dll")),
                      key=len)
        if not libs:
            raise OSError(f"no libespeak-ng in {folder}")
        self.lib = ctypes.cdll.LoadLibrary(libs[0])
        self.lib.espeak_Initialize.restype = ctypes.c_int
        self.lib.espeak_Initialize.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p,
                                               ctypes.c_int]
        self.lib.espeak_SetVoiceByName.restype = ctypes.c_int
        self.lib.espeak_SetVoiceByName.argtypes = [ctypes.c_char_p]
        self.lib.espeak_SetVoiceByProperties.restype = ctypes.c_int
        self.lib.espeak_SetVoiceByProperties.argtypes = [ctypes.POINTER(_Voice)]
        self.lib.espeak_TextToPhonemes.restype = ctypes.c_char_p
        self.lib.espeak_TextToPhonemes.argtypes = [ctypes.POINTER(ctypes.c_char_p), ctypes.c_int,
                                                   ctypes.c_int]
        # (The folder holding espeak-ng-data.)
        if self.lib.espeak_Initialize(SYNCHRONOUS, 0, folder.encode(), 0) <= 0:
            raise OSError("eSpeak NG did not start")
        self.voice = ""
        self.version = ""
        try:
            info = self.lib.espeak_Info
            info.restype = ctypes.c_char_p
            info.argtypes = [ctypes.c_void_p]
            self.version = (info(None) or b"").decode()
        except AttributeError:
            pass

    def _clause_phonemes(self, text: str) -> str:
        buf = ctypes.c_char_p(text.encode("utf-8"))
        ptr = ctypes.pointer(buf)
        out = []
        while ptr.contents.value:
            got = self.lib.espeak_TextToPhonemes(ptr, UTF8, IPA_TIED)
            if got:
                out.append(got.decode("utf-8", "replace"))
        line = " ".join(out).replace("\n", " ")
        line = SWITCH.sub("", line)
        return " ".join(w for w in line.split(" ") if w)

    def phonemes(self, lang: str, text: str) -> str:
        if lang != self.voice:
            # (By its name, else by the language it speaks: "fr-fr" is the voice "fr"'s.)
            if self.lib.espeak_SetVoiceByName(lang.encode()) != 0 and \
                    self.lib.espeak_SetVoiceByProperties(
                        ctypes.byref(_Voice(languages=lang.encode()))) != 0:
                raise ValueError(f"eSpeak NG has no voice {lang!r}")
            self.voice = lang
        out = []
        for part in PUNCT.split(text):
            if not part:
                continue
            if PUNCT.fullmatch(part):
                # (A mark keeps the space after it, and none before.)
                mark = part.strip()
                out.append(mark + (" " if part[-1:].isspace() else ""))
            elif part.strip():
                out.append(self._clause_phonemes(part.strip()))
        return "".join(out).strip()


def main() -> int:
    try:
        req = json.loads(sys.stdin.readline())
    except ValueError:
        _answer({"op": "failed", "error": "the first request was not JSON"})
        return 1
    _limit(req.get("limits"))
    try:
        espeak = Espeak(str(req["engine"]))
    except Exception as exc:  # noqa: BLE001 - a library that does not load is the answer
        _answer({"op": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
        return 1
    _answer({"op": "loaded", "version": espeak.version})
    for line in sys.stdin:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        op = r.get("op") if isinstance(r, dict) else ""
        if op == "quit":
            return 0
        try:
            if op != "phonemes":
                raise ValueError(f"no {op!r} here")
            _answer({"op": "phonemes", "id": r.get("id"),
                     "ps": espeak.phonemes(str(r.get("lang") or ""), str(r.get("text") or ""))})
        except Exception as exc:  # noqa: BLE001 - every failure is an answer line
            _answer({"op": "error", "id": r.get("id"),
                     "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
