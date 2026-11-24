# harness/voice/melspec.py
# Purpose: The log-mel frontend of Smart Turn (the semantic end-of-turn model), in pure numpy: one 16 kHz mono waveform into the (1, 80, 800) log-mel the model reads.
# Used by: harness.voice.smart_turn_driver (copied beside it into the confined worker's scratch
#   folder and imported there), tests/voice/test_voice_smart_turn.py.
#
# It reimplements what Pipecat's reference does with transformers.WhisperFeatureExtractor, so the
# confined worker needs neither transformers nor librosa, only numpy (loaded from the voice
# engine folder, as sherpa_onnx is). The steps, proven against the reference in the feasibility
# spike (silence -> 0.987, a trailing 2 s 440 Hz tone -> 0.019):
#   * keep the last 8 s (SAMPLES = 128000), or left-pad with zeros to 8 s;
#   * normalise the waveform to zero mean and unit variance (silence, with no variance, is left
#     as zeros);
#   * STFT with a periodic Hann window, n_fft 400, hop 160, and take the power spectrum;
#   * 80 Slaney mel filters (0 to 8 kHz), log10, clamp each frame bank to its own max minus 8,
#     then (x + 4) / 4; drop the last STFT frame to land on exactly 800.
# numpy only; this module is imported inside the no-network Landlock/seccomp worker.

from __future__ import annotations

import numpy as np

SR = 16000
N_FFT = 400
HOP = 160
N_MELS = 80
SECONDS = 8
SAMPLES = SECONDS * SR          # 128000
FRAMES = SAMPLES // HOP         # 800


# Returns: The (N_MELS, 1 + N_FFT // 2) Slaney mel filterbank from fmin to fmax (0 to 8 kHz),
#   the same filters librosa builds with htk=False, norm="slaney" (what Whisper's feature
#   extractor uses).
def _mel_filters(sr: int = SR, n_fft: int = N_FFT, n_mels: int = N_MELS,
                 fmin: float = 0.0, fmax: float | None = None) -> np.ndarray:
    fmax = sr / 2 if fmax is None else fmax
    f_sp = 200.0 / 3
    min_log_hz = 1000.0
    min_log_mel = (min_log_hz - fmin) / f_sp
    logstep = np.log(6.4) / 27.0

    def hz_to_mel(hz: np.ndarray) -> np.ndarray:
        hz = np.asarray(hz, dtype=np.float64)
        lin = (hz - fmin) / f_sp
        # log branch only where hz >= min_log_hz; guard the other entries so log never sees 0.
        safe = np.where(hz >= min_log_hz, hz, min_log_hz)
        log = min_log_mel + np.log(safe / min_log_hz) / logstep
        return np.where(hz >= min_log_hz, log, lin)

    def mel_to_hz(mel: np.ndarray) -> np.ndarray:
        mel = np.asarray(mel, dtype=np.float64)
        lin = fmin + f_sp * mel
        log = min_log_hz * np.exp(logstep * (mel - min_log_mel))
        return np.where(mel >= min_log_mel, log, lin)

    mels = np.linspace(hz_to_mel(fmin), hz_to_mel(fmax), n_mels + 2)
    freqs = mel_to_hz(mels)
    fft_freqs = np.linspace(0, sr / 2, 1 + n_fft // 2)
    fdiff = np.diff(freqs)
    ramps = freqs[:, None] - fft_freqs[None, :]
    weights = np.zeros((n_mels, 1 + n_fft // 2), dtype=np.float64)
    for i in range(n_mels):
        lower = -ramps[i] / fdiff[i]
        upper = ramps[i + 2] / fdiff[i + 1]
        weights[i] = np.maximum(0.0, np.minimum(lower, upper))
    enorm = 2.0 / (freqs[2:n_mels + 2] - freqs[:n_mels])
    weights *= enorm[:, None]
    return weights.astype(np.float32)


_FILTERS = _mel_filters()
# Periodic Hann window (torch.hann_window's default): hann of length N_FFT+1 without its last
# point.
_WINDOW = np.hanning(N_FFT + 1)[:-1].astype(np.float32)


# Returns: samples (any length, floats in -1..1 at 16 kHz) as the model's input tensor, shape
#   (1, 80, 800) float32. A list, numpy array or anything np.asarray reads is accepted.
def features(samples) -> np.ndarray:
    return _log_mel(samples)[None, :, :]


# Returns: the (80, 800) log-mel of samples (features without the batch axis).
def _log_mel(samples) -> np.ndarray:
    wav = np.asarray(samples, dtype=np.float32).reshape(-1)
    if len(wav) >= SAMPLES:
        wav = wav[-SAMPLES:]
    else:
        wav = np.concatenate([np.zeros(SAMPLES - len(wav), dtype=np.float32), wav])
    wav = wav - wav.mean()
    std = float(wav.std())
    if std > 0:
        wav = wav / std
    pad = N_FFT // 2
    padded = np.pad(wav, (pad, pad), mode="reflect")
    n_frames = 1 + (len(padded) - N_FFT) // HOP
    frames = np.lib.stride_tricks.as_strided(
        padded, shape=(n_frames, N_FFT),
        strides=(padded.strides[0] * HOP, padded.strides[0])).copy()
    frames *= _WINDOW
    spec = np.fft.rfft(frames, n=N_FFT, axis=1)
    power = (spec.real ** 2 + spec.imag ** 2).T        # (1 + N_FFT // 2, n_frames)
    power = power[:, :FRAMES]                           # exactly 800 frames
    mel = _FILTERS @ power
    log_spec = np.log10(np.maximum(mel, 1e-10))
    log_spec = np.maximum(log_spec, log_spec.max() - 8.0)
    log_spec = (log_spec + 4.0) / 4.0
    return log_spec.astype(np.float32)
