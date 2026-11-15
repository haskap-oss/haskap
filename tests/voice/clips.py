# tests/voice/clips.py
# Purpose: Makes the small WAV clips the voice input tests send: silence, tones, noise, any format.
# Used by: tests/voice/test_voice_transcribe.py, tests/voice/test_voice_route.py.
#
# Everything is synthesized here (the standard library's wave module); the only speech clip the
# tests use is the pinned check clip the installer downloaded, read from the installed folder.

from __future__ import annotations

import array
import io
import math
import random
import wave


# Returns: A WAV file of the given 16-bit samples (interleaved when channels is 2).
def wav(samples, *, rate: int = 16000, channels: int = 1, width: int = 2) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        if width == 2:
            w.writeframes(array.array("h", samples).tobytes())
        else:
            w.writeframes(bytes(samples))
    return b.getvalue()


# Returns: seconds of silence as samples.
def silence(seconds: float, rate: int = 16000) -> list[int]:
    return [0] * int(seconds * rate)


# Returns: seconds of a sine tone at freq Hz and amplitude amp (of 32767) as samples.
def tone(seconds: float, *, freq: float = 440.0, amp: float = 8000, rate: int = 16000) -> list[int]:
    return [int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(int(seconds * rate))]


# Returns: seconds of quiet random noise (peak amp), below the silence level when amp is small.
def noise(seconds: float, *, amp: int = 40, rate: int = 16000, seed: int = 7) -> list[int]:
    r = random.Random(seed)
    return [r.randint(-amp, amp) for _ in range(int(seconds * rate))]


# Returns: The 16-bit mono samples of a WAV file.
def samples_of(data: bytes) -> list[int]:
    with wave.open(io.BytesIO(data), "rb") as w:
        a = array.array("h")
        a.frombytes(w.readframes(w.getnframes()))
    return list(a)
