# adapters/videolingo_adapter/runner.py
# Purpose: How Haskap starts VideoLingo (unmodified: its own pipeline, driven through its
#   documented local HTTP API by shim/haskap_videolingo_run.py) and reads how it ended.
#   Everything is set through its documented config.yaml, written into the run's copy of its
#   pinned source (it reads its settings and writes output/ in its working folder):
#   * its model ("api") is an OpenAI-compatible endpoint: Haskap's proxy, with the run's grant
#     token as its key and the run's model, reached through the shim's loopback pass-through
#     (it adds /v1 to every base URL; the proxy serves /chat/completions);
#   * its speech is recognised on this computer with its default local backend, Qwen3-ASR
#     0.6B and its forced aligner, from the pinned weights in its installation (model_dir);
#     or, with the task's engine: audiocpp, by its optional audio.cpp engine: the person's own
#     audio.cpp server at the address their audio-cpp account gives (whisper.audiocpp_url),
#     reached through the run's way out (network.account_ports), the same models there as GGUF;
#     or, with the task's recognition:, on the person's ElevenLabs account or with
#     MAI-Transcribe (its mai_provider): on their Azure Speech resource, or through OpenRouter,
#     whose openrouter.ai it posts to itself, stood in for in its jail (manifest
#     models.intercept) and sent to Haskap's transcription route (harness.runtime.transcription)
#     on the run's grant (its mai_openrouter_api_key, replaced by the run's OpenRouter grant on
#     the way), paid by the person's OpenRouter API key inside the run's spending limit;
#   * its sentences are split with spaCy's pinned pipelines (installed as wheels); Italian
#     and Greek, whose pipelines are not open source (CC BY-NC-SA), are split by punctuation,
#     its own fallback for a language without one;
#   * its dubbing voice is its "openai_tts" method (any service with OpenAI's speech API, by
#     base URL): Kokoro TTS on loopback in the jail, with the pinned Kokoro-82M weights; or,
#     with the task's tts: edge, its "edge_tts" method (its own default upstream): Microsoft
#     Edge's read-aloud voices (no account), reached through the jail's way out to the public
#     web, in a voice named or the target language's own (EDGE_VOICES); with tts: openai,
#     OpenAI's voices at Haskap's speech route (on the person's OpenAI API key); and on the
#     person's own accounts (harness.entries.accounts, connected on its page), Fish Audio,
#     SiliconFlow's FishSpeech and CosyVoice2, and 302.ai's F5-TTS, each key written into
#     config.yaml only when the task picks its service; or the person's own GPT-SoVITS server
#     on this computer (SOVITS_PORT). custom_tts (code the person writes into its source) is
#     not offered;
#   * its FFmpeg and FFprobe are the pinned build in its installation (VIDEOLINGO_FFMPEG_DIR);
#   * its vocal separation (Demucs, installed as its installer installs it by default, its
#     htdemucs weights pinned and given in its torch hub cache): always for the dubbing's
#     background track, and before recognition when the task's demucs: is yes (its config's
#     own default is no);
#   * a video named by its address (the task's url:) is downloaded by its own yt-dlp step
#     (core/_1_ytdlp.py, at its ytb_resolution, with the person's cookies file when given),
#     through the jail's way out to the public web; its update of yt-dlp with pip has no pip
#     in its installation (and no index: PIP_NO_INDEX), so the pinned yt-dlp, with Deno for
#     YouTube's challenges (on PATH beside its Python), is used.
#   The files it writes to output/ (subtitles, the subtitled and dubbed videos, the dubbing's
#   sound) are copied into its outputs folder, with videolingo.json.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

import yaml

from adapters._shared import grant_env, pinned_files
from adapters._shared.jail_path import jail_path
from adapters.kokoro_onnx_adapter import runner as kokoro
from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import file_lock

HERE = Path(__file__).resolve().parent
INJAIL = HERE.parent / "_shared" / "injail"
SUMMARY = "videolingo.json"
# Loopback ports inside the jail: the shim's server (Kokoro, the model pass-through) and its
# API.
LOOP_PORT = 8880
API_PORT = 8000
# Its own page's port (Streamlit's default, as its launch.py serves it).
PAGE_PORT = 8501
VIDEO_TYPES = frozenset({"mp4", "mov", "avi", "mkv", "flv", "wmv", "webm"})
AUDIO_TYPES = frozenset({"wav", "mp3", "flac", "m4a"})
# Demucs' pinned weights (install.data), and where its torch hub cache looks for them.
DEMUCS_WEIGHTS = Path("models") / "demucs" / "955717e8-8726e21a.th"
# The pinned speech-recognition models (install.data), as its model_dir holds them.
ASR_MODELS = ("Qwen3-ASR-0.6B", "Qwen3-ForcedAligner-0.6B")
# The variable CJK fonts it would fetch, by the name its local_source looks for in fonts/.
CJK_FONTS = ("NotoSansSC[wght].ttf", "NotoSansTC[wght].ttf", "NotoSansHK[wght].ttf",
             "NotoSansJP[wght].ttf")
# Languages whose spaCy pipeline is not open source (CC BY-NC-SA 3.0, from its training
# data): split by punctuation instead, unless the task says its work is non-commercial
# ("non-commercial: yes"), when that pipeline is fetched once (an optional data set) and used,
# as upstream uses it.
NO_PIPELINE = ("it", "el")
SPACY_SETS = {"it": "spacy-it", "el": "spacy-el"}
# Settings a task may give, one per line; the rest of it is the translation's style.
_SETTING = re.compile(
    r"^\s*(target|source|dub|demucs|voice|tts|mode|tts_model|recognition|mai|only|url|"
    r"resolution|asr|engine|config|terms|non-commercial|noncommercial)\s*:"
    r"\s*(.*?)\s*$", re.IGNORECASE)
# Its own settings a "config:" line may set (key=value, its config.yaml's names): its subtitles'
# shape and style, how it splits and translates; not its model, keys, folders or recognition.
CONFIG_KEYS = ("subtitle.", "max_split_length", "summary_length", "reflect_translate",
               "burn_subtitles", "max_workers", "translation_style")
# Its local recognition model's sizes (asr:, its whisper.qwen_model): 0.6b pinned in its
# installation, 1.7b (its own default) an optional data set fetched the first time it is asked
# for (install.optional_data).
ASR_SIZES = ("0.6b", "1.7b")
ASR_17B = "asr-1.7b"
# Its Qwen engines (engine:, its whisper.qwen_engine): Transformers on this computer, with the
# pinned weights (its "transformers"; "auto" picks it off Apple silicon), or its optional
# audio.cpp engine: a server of the person's own running Qwen3-ASR and Qwen3-ForcedAligner as
# GGUF files (its docs' "Optional audio.cpp engine"), at the address their audio-cpp account
# gives (AUDIOCPP_URL, its whisper.audiocpp_url; manifest network.account_ports reaches its host
# on its port, one on this computer's loopback listened for in the jail). VideoLingo sends it
# each window as 16 kHz WAV over HTTP (POST /v1/tasks/run) and keeps the rest of its Qwen path.
ENGINES = {"": "transformers", "local": "transformers", "transformers": "transformers",
           "audiocpp": "audiocpp", "audio.cpp": "audiocpp", "audio-cpp": "audiocpp"}
AUDIOCPP_ACCOUNT, AUDIOCPP_VAR = "audio-cpp", "AUDIOCPP_URL"


# Returns: The value of a "config:" line's ``raw`` as its config.yaml reads it.
def _config_value(raw: str):
    try:
        return yaml.safe_load(raw)
    except yaml.YAMLError:
        return raw


# Its dubbing voices (tts:), each by its own name in its config.yaml's tts_method: Kokoro on this
# computer (as openai_tts at the loopback server), Edge's, OpenAI's (openai_tts at Haskap's speech
# route, on an OpenAI API key), and on the person's own accounts Fish Audio's, SiliconFlow's
# FishSpeech and CosyVoice2, and 302.ai's F5-TTS.
TTS_NAMES = {"": "kokoro", "kokoro": "kokoro", "edge": "edge", "edge_tts": "edge",
             "edge-tts": "edge", "openai": "openai", "openai_tts": "openai",
             "fish": "fish", "fish_audio": "fish", "fish-audio": "fish",
             "siliconflow": "siliconflow", "sf_fish_tts": "siliconflow",
             "cosyvoice": "cosyvoice", "sf_cosyvoice2": "cosyvoice", "f5tts": "f5tts",
             "f5-tts": "f5tts", "302": "f5tts", "gpt_sovits": "gpt_sovits",
             "gpt-sovits": "gpt_sovits", "sovits": "gpt_sovits"}
TTS_METHOD = {"kokoro": "openai_tts", "edge": "edge_tts", "openai": "openai_tts",
              "fish": "fish_audio", "siliconflow": "sf_fish_tts", "cosyvoice": "sf_cosyvoice2",
              "f5tts": "f5tts", "gpt_sovits": "gpt_sovits"}
# GPT-SoVITS: the person's own server on this computer, where VideoLingo's code looks for it
# (its gpt_sovits_tts.py: 127.0.0.1:9880; manifest network.local_ports), reached through the
# run's way out; its reference audio (refer modes 2 and 3) is the run's own file, read by that
# server at the same path. Its refer mode 1 reads a GPT-SoVITS folder beside VideoLingo's own,
# which a run has none of.
SOVITS_PORT = 9880
SOVITS_MODES = ("2", "3")
# The account each voice or recognition service needs, and its key's variable
# (harness.entries.accounts).
NEEDS_ACCOUNT = {"fish": ("fish-audio", "FISH_AUDIO_API_KEY"),
                 "siliconflow": ("siliconflow", "SILICONFLOW_API_KEY"),
                 "cosyvoice": ("siliconflow", "SILICONFLOW_API_KEY"),
                 "f5tts": ("302ai", "AI302_API_KEY"),
                 "elevenlabs": ("elevenlabs", "ELEVENLABS_API_KEY"),
                 "mai": ("azure-speech", "AZURE_SPEECH_KEY")}
# OpenAI's voices and speech models (its speech API; config/speech-prices.yaml prices each).
OPENAI_VOICES = ("alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage",
                 "shimmer", "verse", "marin", "cedar")
OPENAI_TTS_MODELS = ("gpt-4o-mini-tts", "tts-1", "tts-1-hd")
FISH_MODELS = ("s2.1-pro", "s2-pro", "s1")
# Each voice's modes (mode:), its own default first.
MODES = {"fish": ("clone", "preset"), "siliconflow": ("preset", "custom", "dynamic"),
         "gpt_sovits": SOVITS_MODES}
# Where its speech is recognised (recognition:): on this computer, or on an account.
RECOGNITION = ("local", "elevenlabs", "mai")
# Where MAI-Transcribe runs (mai:, its whisper.mai_provider): on the person's Azure Speech
# resource, or through OpenRouter on their OpenRouter API key (Haskap's transcription route).
# Unnamed: Azure when that account is connected, else OpenRouter.
MAI_PROVIDERS = ("azure", "openrouter")
# The heights its download may ask for (its ytb_resolution), or "best".
RESOLUTIONS = ("360", "480", "720", "1080", "1440", "2160", "best")
# The Kokoro voice its dubbing is read in for each target language Kokoro speaks, by the
# language's name in lower case.
DUB_VOICES = {
    "english": "af_heart", "american english": "af_heart", "british english": "bf_emma",
    "spanish": "ef_dora", "french": "ff_siwis", "hindi": "hf_alpha", "italian": "if_sara",
    "japanese": "jf_alpha", "portuguese": "pf_dora", "brazilian portuguese": "pf_dora",
    "chinese": "zf_xiaobei", "simplified chinese": "zf_xiaobei", "mandarin": "zf_xiaobei",
    "mandarin chinese": "zf_xiaobei", "简体中文": "zf_xiaobei", "中文": "zf_xiaobei",
}
# The languages Kokoro reads, by the first letter of a voice's name.
VOICE_FAMILIES = frozenset("abefhijpz")
# The Edge voice its dubbing is read in with tts: edge, for each target language named here (any
# other Edge voice may be named with voice:; edge-tts --list-voices lists them).
EDGE_VOICES = {
    "english": "en-US-JennyNeural", "american english": "en-US-JennyNeural",
    "british english": "en-GB-SoniaNeural", "spanish": "es-ES-ElviraNeural",
    "french": "fr-FR-DeniseNeural", "german": "de-DE-TanjaNeural",
    "italian": "it-IT-ElsaNeural", "japanese": "ja-JP-NanamiNeural",
    "korean": "ko-KR-SunHiNeural", "chinese": "zh-CN-XiaoxiaoNeural",
    "simplified chinese": "zh-CN-XiaoxiaoNeural", "mandarin": "zh-CN-XiaoxiaoNeural",
    "mandarin chinese": "zh-CN-XiaoxiaoNeural", "简体中文": "zh-CN-XiaoxiaoNeural",
    "中文": "zh-CN-XiaoxiaoNeural", "traditional chinese": "zh-TW-HsiaoChenNeural",
    "繁體中文": "zh-TW-HsiaoChenNeural", "portuguese": "pt-PT-RaquelNeural",
    "brazilian portuguese": "pt-BR-FranciscaNeural", "russian": "ru-RU-SvetlanaNeural",
    "hindi": "hi-IN-SwaraNeural", "arabic": "ar-SA-ZariyahNeural",
    "dutch": "nl-NL-ColetteNeural", "polish": "pl-PL-ZofiaNeural",
    "turkish": "tr-TR-EmelNeural", "vietnamese": "vi-VN-HoaiMyNeural",
    "thai": "th-TH-PremwadeeNeural", "indonesian": "id-ID-GadisNeural",
    "ukrainian": "uk-UA-PolinaNeural", "swedish": "sv-SE-SofieNeural",
}
# An Edge voice's name: language, region (and variant), name, "Neural".
_EDGE_VOICE = re.compile(r"[a-z]{2,3}-[A-Za-z0-9]{2,8}(-[A-Za-z0-9]+)*-[A-Za-z0-9]+Neural")


# Returns: Its settings from the task's text: target, source (ISO code or ""), dub (bool),
#   voice ("" for the target's own or its service's default), tts (a TTS_NAMES value), mode
#   ("" or one of MODES[tts]), tts_model, recognition (one of RECOGNITION), only ("" or
#   "transcribe"), url ("" or the http(s) address of a video to download), resolution ("" or
#   one of RESOLUTIONS) and style (the rest).
# Errors: ValueError for a setting that is not valid (``page``: its page's starting choices, where
#   no target is needed).
def parse_task(text: str, page: bool = False) -> dict:
    out = {"target": "", "source": "", "dub": False, "demucs": None, "voice": "", "tts": "",
           "mode": "",
           "tts_model": "", "recognition": "", "only": "", "url": "", "resolution": "",
           "style": "", "asr": "", "config": {}, "terms": "", "noncommercial": False,
           "mai": "", "engine": ""}
    rest = []
    for row in text.replace("\r\n", "\n").split("\n"):
        m = _SETTING.match(row)
        if not m:
            rest.append(row.strip())
            continue
        key, value = m.group(1).lower(), m.group(2)
        if key in ("non-commercial", "noncommercial"):
            if value.lower() not in ("yes", "no", "true", "false"):
                raise ValueError(f"{key}: must be yes or no")
            out["noncommercial"] = value.lower() in ("yes", "true")
        elif key in ("dub", "demucs"):
            if value.lower() not in ("yes", "no", "true", "false"):
                raise ValueError(f"{key}: must be yes or no")
            out[key] = value.lower() in ("yes", "true")
        elif key == "config":
            name, sep, raw = value.partition("=")
            name = name.strip()
            if not sep or not re.fullmatch(r"[\w.]+", name) or not any(
                    name == k or (k.endswith(".") and name.startswith(k)) for k in CONFIG_KEYS):
                raise ValueError(f"config: sets key=value of its subtitle and translation "
                                 f"settings ({', '.join(CONFIG_KEYS)}), not {value!r}")
            out["config"][name] = _config_value(raw.strip())
        else:
            out[key] = value
    out["style"] = " ".join(r for r in rest if r)[:400]
    if len(out["target"]) > 60 or "\n" in out["target"]:
        raise ValueError("target: is a language's name, such as Spanish")
    if out["source"] and not re.fullmatch(r"auto|[a-z]{2,3}", out["source"].lower()):
        raise ValueError("source: is the spoken language's ISO code (such as en), or auto")
    out["source"] = out["source"].lower()
    if out["only"] and out["only"].lower() != "transcribe":
        raise ValueError("only: may only be transcribe")
    out["only"] = out["only"].lower()
    if out["url"]:
        from urllib.parse import urlparse

        where = urlparse(out["url"])
        if where.scheme not in ("http", "https") or not where.hostname \
                or any(c.isspace() for c in out["url"]):
            raise ValueError("url: is a video's http or https address")
    out["resolution"] = out["resolution"].lower().removesuffix("p")
    if out["resolution"] and out["resolution"] not in RESOLUTIONS:
        raise ValueError("resolution: is one of " + ", ".join(RESOLUTIONS))
    if not out["only"] and not out["target"] and not page:
        raise ValueError("the task names no target: language to translate into")
    out["asr"] = out["asr"].lower().replace(" ", "") or "0.6b"
    if out["asr"] not in ASR_SIZES:
        raise ValueError("asr: is 0.6b (pinned, faster) or 1.7b (its default, more accurate)")
    out["engine"] = ENGINES.get(out["engine"].lower().replace(" ", ""), "?")
    if out["engine"] == "?":
        raise ValueError("engine: is transformers (on this computer, the default) or audiocpp "
                         "(your own audio.cpp server)")
    out["mai"] = out["mai"].lower()
    if out["mai"] and out["mai"] not in MAI_PROVIDERS:
        raise ValueError("mai: is azure (your Azure Speech account) or openrouter (your "
                         "OpenRouter API key)")
    out["recognition"] = out["recognition"].lower() or ("mai" if out["mai"] else "local")
    if out["recognition"] not in RECOGNITION:
        raise ValueError("recognition: is local (on this computer), elevenlabs or mai")
    if out["mai"] and out["recognition"] != "mai":
        raise ValueError("mai: says where MAI-Transcribe runs (recognition: mai)")
    if out["engine"] == "audiocpp" and out["recognition"] != "local":
        raise ValueError("engine: audiocpp is its local recognition's engine (recognition: "
                         "local)")
    out["tts"] = TTS_NAMES.get(out["tts"].lower(), "?")
    if out["tts"] == "?":
        raise ValueError("tts: is kokoro (on this computer), edge, openai, fish, siliconflow, "
                         "cosyvoice, f5tts or gpt_sovits (your own server on this computer)")
    out["mode"] = out["mode"].lower()
    if out["mode"] and out["mode"] not in MODES.get(out["tts"], ()):
        raise ValueError(f"mode: is not one of {out['tts']}'s modes "
                         f"({', '.join(MODES.get(out['tts'], ())) or 'it has none'})")
    if out["tts_model"] and out["tts_model"] not in {"openai": OPENAI_TTS_MODELS,
                                                     "fish": FISH_MODELS}.get(out["tts"], ()):
        raise ValueError("tts_model: is one of OpenAI's (" + ", ".join(OPENAI_TTS_MODELS)
                         + ") or Fish Audio's (" + ", ".join(FISH_MODELS) + ")")
    if out["tts"] == "openai":
        out["voice"] = out["voice"].lower() or "alloy"
        if out["voice"] not in OPENAI_VOICES:
            raise ValueError(f"{out['voice']!r} is not an OpenAI voice ("
                             + ", ".join(OPENAI_VOICES) + ")")
        return out
    if out["tts"] == "fish":
        # A voice's ID (the end of its page's address on fish.audio) reads in that voice;
        # without one, the video's own voice is cloned (its default).
        if out["voice"] and not re.fullmatch(r"[0-9a-f]{32}", out["voice"].split("/")[-1]):
            raise ValueError("voice: is a Fish Audio voice's ID (32 letters and digits)")
        out["voice"] = out["voice"].split("/")[-1]
        out["mode"] = out["mode"] or ("preset" if out["voice"] else "clone")
        if out["mode"] == "preset" and not out["voice"]:
            raise ValueError("Fish Audio's preset mode needs the voice: to read in")
        return out
    if out["tts"] == "siliconflow":
        if out["voice"] and not re.fullmatch(r"[a-z]{2,20}", out["voice"]):
            raise ValueError("voice: is one of SiliconFlow's FishSpeech voices (such as anna)")
        out["mode"] = out["mode"] or "preset"
        return out
    if out["tts"] in ("cosyvoice", "f5tts"):
        # Both clone the video's own voice.
        if out["voice"]:
            raise ValueError(f"{out['tts']} reads in the video's own voice: no voice: is named")
        return out
    if out["tts"] == "edge":
        if out["voice"] and not _EDGE_VOICE.fullmatch(out["voice"]):
            raise ValueError(f"{out['voice']!r} is not an Edge voice name (such as "
                             "en-US-JennyNeural)")
        if out["dub"] and not out["voice"]:
            out["voice"] = EDGE_VOICES.get(out["target"].strip().lower(), "")
            if not out["voice"]:
                raise ValueError(f"name the Edge voice to read {out['target']!r} in (voice:, "
                                 "such as de-DE-ChristophNeural)")
        return out
    if out["tts"] == "gpt_sovits":
        # Its character: the voice the person's GPT-SoVITS server loads (its config's name).
        if out["voice"] and not re.fullmatch(r"[\w .-]{1,64}", out["voice"]):
            raise ValueError("voice: is the GPT-SoVITS character's name")
        return out
    if out["voice"] and not (re.fullmatch(r"[a-z]{2}_[a-z]+", out["voice"])
                             and out["voice"][0] in VOICE_FAMILIES):
        raise ValueError(f"{out['voice']!r} is not a Kokoro voice name (such as af_heart)")
    if out["dub"] and not out["voice"]:
        out["voice"] = DUB_VOICES.get(out["target"].strip().lower(), "")
        if not out["voice"]:
            raise ValueError(
                f"Kokoro does not read {out['target']!r}: dubbing is offered in "
                + ", ".join(sorted({k.title() for k in DUB_VOICES if k.isascii()}))
                + " (or name a voice:)")
    return out


# Returns: The media file it works on: the ``media`` input (a file, or a folder holding exactly
#   one), else the one in the workspace.
# Errors: ValueError when there is none, or more than one.
def media_of(ctx) -> Path:
    given = ctx.inputs.get("media")
    where = Path(given) if given is not None else ctx.workspace
    if where.is_file():
        found = [where]
    elif where.is_dir():
        found = [p for p in sorted(where.rglob("*"))
                 if p.is_file() and not p.is_symlink()
                 and p.suffix.lower().lstrip(".") in VIDEO_TYPES | AUDIO_TYPES
                 and not any(part.startswith(".") for part in p.relative_to(where).parts)]
    else:
        found = []
    if where.is_file() and where.suffix.lower().lstrip(".") not in VIDEO_TYPES | AUDIO_TYPES:
        raise ValueError(f"{where.name} is not a video or audio file it reads")
    if len(found) != 1:
        raise ValueError(f"{where} holds {len(found)} videos or audio files; it works on "
                         "exactly one")
    return found[0]


# Returns: The SRT file given as ``subtitles`` (a file, or a folder holding exactly one), or
#   None.
# Errors: ValueError when it is not one SRT file.
def subtitles_of(ctx) -> Path | None:
    given = ctx.inputs.get("subtitles")
    if given is None:
        return None
    p = Path(given)
    found = [p] if p.is_file() else sorted(p.glob("*.srt")) if p.is_dir() else []
    if len(found) != 1 or found[0].suffix.lower() != ".srt":
        raise ValueError("subtitles must be one SRT file")
    return found[0]


# Returns: Its config.yaml for this run: upstream's own, with the settings above.
def config_yaml(source: Path, ctx, bare_model: str, settings: dict, install: Path) -> str:
    cfg = yaml.safe_load((source / "config.yaml").read_text(encoding="utf-8"))
    cfg["display_language"] = "en"
    cfg["api"] = {"key": ctx.proxy_token, "base_url": f"http://127.0.0.1:{LOOP_PORT}/v1",
                  "model": bare_model, "llm_support_json": False}
    cfg["max_workers"] = 2
    if settings["target"]:
        cfg["target_language"] = settings["target"]
    # Its vocal separation before recognition: the task's demucs:, else its own default.
    if settings.get("demucs") is not None:
        cfg["demucs"] = bool(settings["demucs"])
    whisper = cfg["whisper"]
    whisper.update({"runtime": "local", "backend": "qwen",
                    "qwen_model": settings.get("asr") or "0.6b",
                    "qwen_engine": settings.get("engine") or "transformers",
                    "language": settings["source"] or "auto",
                    "elevenlabs_api_key": "", "mai_api_key": "",
                    "mai_openrouter_api_key": ""})
    cfg["burn_subtitles"] = True
    cfg["ffmpeg_gpu"] = False
    cfg["translation_style"] = settings["style"]
    cfg["pause_before_translate"] = False
    cfg["pause_after_translate"] = False
    # Upstream's placeholder keys emptied: a service is given the person's key only when the
    # task picks it (below).
    for name in ("sf_fish_tts", "fish_audio", "sf_cosyvoice2"):
        if isinstance(cfg.get(name), dict) and "api_key" in cfg[name]:
            cfg[name]["api_key"] = ""
    if isinstance(cfg.get("f5tts"), dict):
        cfg["f5tts"]["302_api"] = ""
    cfg["openai_tts"] = {"api_key": "kokoro", "voice": "af_heart",
                         "base_url": f"http://127.0.0.1:{LOOP_PORT}/v1", "model": "kokoro"}
    tts = settings.get("tts") or "kokoro"
    keys = settings.get("keys") or {}
    if settings.get("page"):
        # Its page lets the person pick any voice and recognition: every connected account's
        # key in its place, as its page's settings would save it.
        cfg["fish_audio"]["api_key"] = keys.get("FISH_AUDIO_API_KEY", "")
        cfg["sf_fish_tts"]["api_key"] = keys.get("SILICONFLOW_API_KEY", "")
        cfg["sf_cosyvoice2"]["api_key"] = keys.get("SILICONFLOW_API_KEY", "")
        cfg["f5tts"]["302_api"] = keys.get("AI302_API_KEY", "")
        # MAI-Transcribe through OpenRouter on the run's grant (Haskap's transcription route,
        # its openrouter.ai stood in for), offered first when no Azure account is connected.
        whisper.update({"elevenlabs_api_key": keys.get("ELEVENLABS_API_KEY", ""),
                        "mai_api_key": keys.get("AZURE_SPEECH_KEY", ""),
                        "mai_region": keys.get("AZURE_SPEECH_REGION", ""),
                        "mai_provider": settings.get("mai") or (
                            "azure" if keys.get("AZURE_SPEECH_KEY") else "openrouter"),
                        "mai_openrouter_api_key": ctx.proxy_token})
    cfg["tts_method"] = TTS_METHOD[tts]
    if tts == "kokoro":
        cfg["openai_tts"]["voice"] = settings["voice"] or "af_heart"
    elif tts == "edge":
        cfg["edge_tts"] = {"voice": settings["voice"] or cfg["edge_tts"]["voice"]}
    elif tts == "openai":
        # OpenAI's voices at Haskap's speech route (/audio/speech), on the run's grant token,
        # paid by the person's OpenAI API key (harness.runtime.speech).
        cfg["openai_tts"] = {"api_key": ctx.proxy_token, "voice": settings["voice"],
                             "base_url": f"http://127.0.0.1:{ctx.proxy_port}",
                             "model": settings.get("tts_model") or "gpt-4o-mini-tts"}
    elif tts == "fish":
        cfg["fish_audio"].update({"api_key": keys.get("FISH_AUDIO_API_KEY", ""),
                                  "mode": settings["mode"],
                                  "voice_id": settings["voice"] or cfg["fish_audio"]["voice_id"],
                                  "model": settings.get("tts_model") or cfg["fish_audio"]["model"]})
    elif tts == "siliconflow":
        cfg["sf_fish_tts"].update({"api_key": keys.get("SILICONFLOW_API_KEY", ""),
                                   "mode": settings["mode"],
                                   "voice": settings["voice"] or cfg["sf_fish_tts"]["voice"]})
    elif tts == "cosyvoice":
        cfg["sf_cosyvoice2"]["api_key"] = keys.get("SILICONFLOW_API_KEY", "")
    elif tts == "f5tts":
        cfg["f5tts"]["302_api"] = keys.get("AI302_API_KEY", "")
    elif tts == "gpt_sovits":
        # Its character (the voice the person's server loads) and its reference mode.
        cfg["gpt_sovits"] = {"character": settings["voice"] or cfg["gpt_sovits"]["character"],
                             "refer_mode": int(settings["mode"] or 3)}
    # Its audio.cpp engine's server: the person's own, at their account's address (on its
    # page too, where an engine: line picks it).
    if keys.get(AUDIOCPP_VAR):
        whisper["audiocpp_url"] = keys[AUDIOCPP_VAR]
    # Where its speech is recognised: on this computer, or on the person's account.
    recognition = settings.get("recognition") or "local"
    whisper["runtime"] = recognition
    if recognition == "elevenlabs":
        whisper["elevenlabs_api_key"] = keys.get("ELEVENLABS_API_KEY", "")
    elif recognition == "mai" and mai_provider(settings) == "openrouter":
        # Through OpenRouter: its openrouter.ai stood in for in its jail, so its request reaches
        # Haskap's transcription route on the run's grant (replacing the key it sends), paid by
        # the person's OpenRouter API key (harness.runtime.transcription).
        whisper.update({"mai_provider": "openrouter", "mai_openrouter_api_key": ctx.proxy_token})
    elif recognition == "mai":
        whisper.update({"mai_provider": "azure", "mai_api_key": keys.get("AZURE_SPEECH_KEY", ""),
                        "mai_region": keys.get("AZURE_SPEECH_REGION", "")})
    # Its download of a video by address: at the height asked, with the person's cookies
    # (a copy in the run's scratch, which yt-dlp writes back), its proxy setting left unset
    # (the jail's way out needs none).
    if settings.get("resolution"):
        cfg["ytb_resolution"] = settings["resolution"]
    youtube = cfg.setdefault("youtube", {})
    youtube["cookies_path"] = str(settings.get("cookies") or "")
    cfg["model_dir"] = str(settings.get("model_dir") or install / "models")
    # Its own settings from the task's "config:" lines (CONFIG_KEYS).
    for name, value in (settings.get("config") or {}).items():
        node, parts = cfg, name.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    cfg["spacy_model_map"] = {**cfg.get("spacy_model_map", {}),
                              **{lang: None for lang in NO_PIPELINE
                                 if lang not in (settings.get("pipelines") or ())}}
    return yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False)


# Returns: Where a task's MAI-Transcribe runs (MAI_PROVIDERS): its mai:, else Azure when the
#   person's Azure Speech account is connected (``settings["keys"]``, or ``saved``), else
#   OpenRouter.
def mai_provider(settings: dict, saved: dict | None = None) -> str:
    if settings.get("mai"):
        return settings["mai"]
    keys = saved if saved is not None else (settings.get("keys") or {})
    return "azure" if keys.get("AZURE_SPEECH_KEY") else "openrouter"


# Returns: {variable: key} of the person's accounts the task's voice and recognition use
#   (NEEDS_ACCOUNT; MAI-Transcribe's Azure account only where it runs there: mai_provider),
#   from the accounts connected on its page (harness.entries.accounts).
# Errors: ValueError naming the account to connect when one it needs is not connected.
def account_keys(ctx, settings: dict) -> dict[str, str]:
    if settings.get("page"):
        # Its page: whichever of them are connected (the page offers each).
        from harness.entries import accounts

        mine = {v for _a, v in NEEDS_ACCOUNT.values()} | {"AZURE_SPEECH_REGION"}
        got = {k: v for k, v in accounts.env_for(ctx.entry.manifest).items() if k in mine}
        if settings.get("engine") == "audiocpp" or got.get(AUDIOCPP_VAR):
            got.update(audiocpp_url(ctx, settings.get("engine") == "audiocpp"))
        return got
    from harness.entries import accounts

    uses = [settings["tts"] if settings["dub"] else "", settings["recognition"]]
    saved = None
    if settings["recognition"] == "mai" and not settings.get("mai"):
        saved = accounts.env_for(ctx.entry.manifest)
    if settings["recognition"] == "mai" and mai_provider(settings, saved or {}) != "azure":
        uses[1] = ""        # through OpenRouter: on the run's grant, no account of its own
    wanted = [NEEDS_ACCOUNT[s] for s in uses if s in NEEDS_ACCOUNT]
    server = audiocpp_url(ctx) if settings.get("engine") == "audiocpp" else {}
    if not wanted:
        return server
    saved = saved if saved is not None else accounts.env_for(ctx.entry.manifest)
    for account, var in wanted:
        if not saved.get(var):
            raise ValueError(f"it needs your {accounts.ACCOUNTS[account].name} account: connect "
                             "it on VideoLingo's page (Setup)")
    return {**{k: v for k, v in saved.items()
               if k in {var for _a, var in wanted} or k == "AZURE_SPEECH_REGION"}, **server}


# Returns: {AUDIOCPP_VAR: the address} of the person's audio.cpp server (their audio-cpp
#   account), as VideoLingo's whisper.audiocpp_url takes it; {} when none is connected and
#   ``needed`` is false.
# Errors: ValueError naming the account to connect when it is needed and not connected, or for
#   an address its client cannot use (http:// or https://, a host, no login in it).
def audiocpp_url(ctx, needed: bool = True) -> dict[str, str]:
    from urllib.parse import urlsplit

    from harness.entries import accounts

    url = accounts.env_for(ctx.entry.manifest).get(AUDIOCPP_VAR, "").strip()
    if not url:
        if not needed:
            return {}
        raise ValueError(f"engine: audiocpp needs your "
                         f"{accounts.ACCOUNTS[AUDIOCPP_ACCOUNT].name} (its address): connect "
                         "it on VideoLingo's page (Setup)")
    try:
        u = urlsplit(url)
        _ = u.port  # (a port out of range raises here)
    except ValueError:
        u = None
    if u is None or u.scheme not in ("http", "https") or not u.hostname or "@" in u.netloc \
            or u.query or u.fragment:
        raise ValueError("your audio.cpp server's address is not one VideoLingo can use "
                         "(http://host:port, with no login in it)")
    return {AUDIOCPP_VAR: url.rstrip("/")}


# Makes the run's copy of its pinned source at ``dest`` (checked unchanged first; its docs and
# tests left out), with the pinned CJK fonts linked into its fonts/ folder.
# Errors: ValueError when its source changed or a pinned file is missing.
# Returns: The person's terminology table for the run (its custom_terms.xlsx): the Library's
#   file ``name`` (a "terms:" line), else one named custom_terms.xlsx in it; None for neither.
# Errors: ValueError for a terms: file the Library does not hold.
def _terms_file(ctx, name: str) -> Path | None:
    lib = (getattr(ctx, "inputs", None) or {}).get("library")
    files = ([Path(lib)] if lib and Path(lib).is_file() else
             sorted(p for p in Path(lib).rglob("*.xlsx") if p.is_file() and not p.is_symlink())
             if lib and Path(lib).is_dir() else [])
    if name:
        found = next((p for p in files if p.name == name), None)
        if found is None:
            raise ValueError(f"terms: {name} is not an .xlsx file of your Library")
        return found
    return next((p for p in files if p.name == "custom_terms.xlsx"), None)


# Unpacks wheel ``wheel`` (a spaCy pipeline, checked by sha256 already) into ``dest``, every
#   member inside it (none absolute, none with ".."), so spaCy loads it from its own folder.
def unpack_wheel(wheel: Path, dest: Path) -> None:
    import zipfile

    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel) as z:
        for name in z.namelist():
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError(f"{wheel.name} holds a path outside itself: {name}")
        z.extractall(dest)


def make_copy(ctx, dest: Path) -> None:
    why = ctx.entry.source_refusal()
    if why:
        raise ValueError(why)
    file_lock.rmtree(dest, ignore_errors=True)
    shutil.copytree(ctx.entry.source_dir, dest, symlinks=True,
                    ignore=shutil.ignore_patterns("docs", "tests", ".haskap-upstream.json",
                                                  "*.ipynb", "Dockerfile", "*.bat"))
    # Its page's logo (st.py), from the docs left out.
    (dest / "docs").mkdir(exist_ok=True)
    for name in ("logo.png", "logo.svg"):
        if (ctx.entry.source_dir / "docs" / name).is_file():
            shutil.copyfile(ctx.entry.source_dir / "docs" / name, dest / "docs" / name)
    for name in CJK_FONTS:
        link(dest / "fonts" / name, pinned_files.path_of(ctx.entry, ctx.install_dir, name))


# Makes ``at`` a symbolic link to ``target``. On Windows, where a symbolic link needs an
#   administrator or Developer Mode, a folder is a junction to it and a file a copy of it (never
#   a hard link: the access list the jail is given on the run's scratch folder would then be the
#   installation's file's too).
def link(at: Path, target: Path) -> None:
    if sys.platform != "win32":
        at.symlink_to(target)
    elif target.is_dir():
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    else:
        shutil.copyfile(target, at)


# Returns: Program ``name`` of the pinned FFmpeg in ``folder`` (ffmpeg.exe on Windows).
def ffmpeg_program(folder: Path, name: str) -> Path:
    return folder / (name + ".exe" if sys.platform == "win32" else name)


class _Runner:
    # The run's copy of the cookies given, and its configuration, which holds the keys of its services.
    key_files = ("cookies.txt", "videolingo/config.yaml",)

    # Returns: The launch of the shim, which serves Kokoro and the pass-through and runs its
    #   pipeline on the media given (subtitle-video), or serves its own page (app).
    # Errors: ValueError for a task, media or subtitles it cannot use, an account it needs not
    #   connected, or a pinned file missing.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        on_page = ctx.entry_point.id == "app"
        if task is None and not on_page:
            raise ValueError("VideoLingo needs a task naming the target language")
        settings = parse_task(Path(task).read_text(encoding="utf-8") if task else "",
                              page=on_page)
        settings["page"] = on_page
        if on_page:
            settings["keys"] = account_keys(ctx, settings)
            # Its page, served on loopback in its jail for the person to open
            # (sandbox.preview); everything else is chosen there.
            return self._launch(ctx, settings, ["--page", "--page-port", str(PAGE_PORT)], [])
        if settings["url"] and ctx.inputs.get("media") is not None:
            raise ValueError("give the media or a url:, not both")
        media = settings["url"] or media_of(ctx)
        srt = subtitles_of(ctx)
        cookies = ctx.inputs.get("cookies")
        if cookies is not None:
            if not settings["url"]:
                raise ValueError("its cookies are for a download: the task names no url:")
            if not Path(cookies).is_file():
                raise ValueError("its cookies must be one file (Netscape cookies.txt)")
            settings["cookies"] = ctx.scratch / "cookies.txt"
            shutil.copyfile(cookies, settings["cookies"])
            settings["cookies"].chmod(0o600)
        if settings["dub"] and not settings["url"] \
                and media.suffix.lower().lstrip(".") in AUDIO_TYPES:
            raise ValueError("dubbing needs a video; audio given alone is only subtitled")
        settings["keys"] = account_keys(ctx, settings)
        if settings["recognition"] == "mai":
            settings["mai"] = mai_provider(settings)
        stage =("transcribe" if settings["only"] else "all" if settings["dub"]
                 else "subtitles")
        argv = ["--media", str(media), "--stage", stage]
        if srt is not None:
            argv += ["--subtitles", str(srt)]
        if settings["dub"]:
            argv.append("--dub")
        if settings["target"]:
            argv += ["--target", settings["target"]]
        if settings["source"]:
            argv += ["--source", settings["source"]]
        ro = [*((media.parent,) if isinstance(media, Path) else ()),
              *((srt.parent,) if srt is not None else ())]
        return self._launch(ctx, settings, argv, ro)

    # Returns: The shim's launch with ``mode_argv`` after its own arguments: the pinned files
    #   checked, the run's copy of its source made with its config.yaml, and ``extra_ro`` read-only.
    # Errors: ValueError for a pinned file missing.
    def _launch(self, ctx, settings: dict, mode_argv: list[str], extra_ro: list[Path]):
        why = pinned_files.problem(ctx.entry, ctx.install_dir, kokoro.MODEL, kokoro.VOICES,
                                   *CJK_FONTS)
        install = Path(ctx.install_dir)
        missing = [m for m in ASR_MODELS
                   if not (install / "models" / m / "model.safetensors").is_file()]
        if not (install / DEMUCS_WEIGHTS).is_file():
            missing.append("Demucs' htdemucs weights")
        ffmpeg_dir = install / "ffmpeg" / "bin"
        if why or missing or not ffmpeg_program(ffmpeg_dir, "ffprobe").is_file():
            raise ValueError(why or f"its installation lacks {missing or 'FFmpeg'} (harness "
                             f"entries install {ctx.entry.id})")
        app = ctx.scratch / "videolingo"
        make_copy(ctx, app)
        from harness.entries import install as entry_install

        if settings.get("asr") == "1.7b" and settings.get("engine") != "audiocpp":
            # Its own default model, fetched once into Haskap's data store (checked by sha256),
            # beside the pinned aligner in a model folder of the run's.
            larger = entry_install.optional_ready(ctx.entry, ASR_17B) or \
                entry_install.fetch_optional(ctx.entry, ASR_17B)
            models = ctx.scratch / "models"
            models.mkdir(parents=True, exist_ok=True)
            for name, target in (("Qwen3-ASR-1.7B", larger / "Qwen3-ASR-1.7B"),
                                 ("Qwen3-ForcedAligner-0.6B",
                                  install / "models" / "Qwen3-ForcedAligner-0.6B")):
                if not (models / name).exists():
                    link(models / name, target)
            settings = {**settings, "model_dir": models}
            extra_ro = [*extra_ro, larger]
        spacy_dir = None
        if settings.get("noncommercial"):
            # Its non-commercial spaCy pipelines for the spoken language (every one when it is
            # detected), each wheel checked by sha256 and unpacked into the run's own folder.
            langs = [lang for lang in NO_PIPELINE
                     if settings.get("source") in (lang, "", "auto")]
            spacy_dir = ctx.scratch / "spacy-pipelines"
            for lang in langs:
                got = entry_install.optional_ready(ctx.entry, SPACY_SETS[lang]) or \
                    entry_install.fetch_optional(ctx.entry, SPACY_SETS[lang])
                for wheel in sorted(got.glob("*.whl")):
                    unpack_wheel(wheel, spacy_dir)
            settings = {**settings, "pipelines": tuple(langs)}
        terms = _terms_file(ctx, settings.get("terms") or "")
        if terms is not None:
            # Its terminology table (custom_terms.xlsx in its folder), the person's own.
            shutil.copyfile(terms, app / "custom_terms.xlsx")
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        # Made owner-only from the start (it holds the grant token and the person's keys);
        # upstream reads it throughout the run, so it cannot be removed after loading.
        conf = app / "config.yaml"
        conf.unlink(missing_ok=True)
        fd = os.open(conf, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(config_yaml(ctx.entry.source_dir, ctx, bare, settings, install))
        python = entry_install.venv_python(install / "venv")
        argv = [str(python), "-m", "haskap_videolingo_run", "--app", str(app),
                "--kokoro-model", str(pinned_files.path_of(ctx.entry, install, kokoro.MODEL)),
                "--kokoro-voices", str(pinned_files.path_of(ctx.entry, install,
                                                            kokoro.VOICES)),
                "--ffmpeg", str(ffmpeg_program(ffmpeg_dir, "ffmpeg")), "--port", str(LOOP_PORT),
                "--api-port", str(API_PORT), "--proxy-port", str(ctx.proxy_port),
                "--outputs", str(ctx.outputs_dir),
                "--summary", str(ctx.outputs_dir / SUMMARY), *mode_argv]
        cache = ctx.scratch / "cache"
        # Demucs' weights where torch hub looks first (its cache's checkpoints), never fetched.
        # (On Windows that folder is a junction to the pinned weights' own folder, which holds
        # nothing else: no copy of them for each run.)
        hub = cache / "torch" / "hub" / "checkpoints"
        if sys.platform == "win32":
            hub.parent.mkdir(parents=True, exist_ok=True)
            if not hub.exists():
                link(hub, (install / DEMUCS_WEIGHTS).parent)
        else:
            hub.mkdir(parents=True, exist_ok=True)
            if not (hub / DEMUCS_WEIGHTS.name).exists():
                (hub / DEMUCS_WEIGHTS.name).symlink_to(install / DEMUCS_WEIGHTS)
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1",
            "PATH": jail_path(ffmpeg_dir, python.parent),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": os.pathsep.join([str(HERE / "shim"), str(INJAIL),
                                    *([str(spacy_dir)] if spacy_dir else [])]),
            "XDG_CACHE_HOME": str(cache), "MPLCONFIGDIR": str(cache / "matplotlib"),
            "NUMBA_CACHE_DIR": str(cache / "numba"), "TORCH_HOME": str(cache / "torch"),
            # Its documented FFmpeg setting: the pinned pair, never a download.
            "VIDEOLINGO_FFMPEG_DIR": str(ffmpeg_dir),
            # Models only from its installation: Hugging Face and Transformers offline.
            "HF_HOME": str(cache / "huggingface"), "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
            "GRADIO_ANALYTICS_ENABLED": "False", "DO_NOT_TRACK": "1",
            # Its page's server without Streamlit's usage statistics.
            "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false",
            "ONNX_PROVIDER": "CPUExecutionProvider",
            "NO_PROXY": "127.0.0.1,localhost",
            # Its update of yt-dlp before a download (pip install --upgrade), which fails as
            # it allows: no pip in its installation, and no index, so the pinned one is kept.
            "PIP_NO_INDEX": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        }
        if sys.platform == "win32":
            # Its logs and files are UTF-8 (rich's output, its subtitles), not the code page
            # Windows would give a pipe or a file.
            env["PYTHONUTF8"] = "1"

        interpreter = entry_install.interpreter_root(install)
        ro = [install, ctx.entry.source_dir, HERE / "shim", INJAIL, ctx.workspace, *extra_ro,
              *((interpreter,) if interpreter else ())]
        # With Haskap's grant guard in its process: no program it starts holds, or can read,
        # the grant token (it runs no command or code of its model's). Its voice server and
        # model pass-through, and its API, are not pages for the person (its preview).
        return grant_env.guard_python(LaunchPlan(
            argv=tuple(argv), env=env, chdir=ctx.scratch, ro=tuple(dict.fromkeys(ro)),
            rw=(ctx.outputs_dir, ctx.scratch), preview_exclude=(LOOP_PORT, API_PORT),
            local_port=SOVITS_PORT if settings.get("tts") == "gpt_sovits" else 0))

    # Returns: Completed when its pipeline completed and wrote its subtitles (or its page was
    #   served until stopped); failed with its reason otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id == "app":
            if returncode != 0 or problems:
                return Outcome(status="failed", outputs=outputs, problems=problems,
                               detail=f"VideoLingo's page ended with status {returncode}.")
            made = sorted(o.path.name for o in outputs if o.name != "summary")
            return Outcome(status="completed", outputs=outputs,
                           detail="VideoLingo's page was used"
                                  + (f"; it made {', '.join(made)}." if made else "."))
        if returncode != 0 or problems:
            why = {1: "VideoLingo stopped with an error",
                   2: "VideoLingo refused the input"}.get(
                returncode, f"VideoLingo exited with status {returncode}")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=why + " (see videolingo.json).")
        subs = [o.path for o in outputs if o.kind == "document"]
        if not subs:
            return Outcome(status="failed", outputs=outputs, problems=("no subtitles written",),
                           detail="VideoLingo did not write its subtitles.")
        videos = sorted(o.path.name for o in outputs if o.kind == "video")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"VideoLingo wrote {len(subs)} subtitle files"
                              + (f" and {', '.join(videos)}" if videos else "") + ".")


RUNNER = _Runner()
