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
#   * its sentences are split with spaCy's pinned pipelines (installed as wheels); Italian
#     and Greek, whose pipelines are not open source (CC BY-NC-SA), are split by punctuation,
#     its own fallback for a language without one;
#   * its dubbing voice is its "openai_tts" method (any service with OpenAI's speech API, by
#     base URL): Kokoro TTS on loopback in the jail, with the pinned Kokoro-82M weights. Edge
#     TTS, Fish Audio, SiliconFlow, 302.ai and GPT-SoVITS are never configured;
#   * its FFmpeg and FFprobe are the pinned build in its installation (VIDEOLINGO_FFMPEG_DIR);
#   * no vocal separation (Demucs is not installed), no YouTube download (local media only).
#   The files it writes to output/ (subtitles, the subtitled and dubbed videos, the dubbing's
#   sound) are copied into its outputs folder, with videolingo.json.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
import shutil
from pathlib import Path

import yaml

from adapters._shared import grant_env, model_env, pinned_files
from adapters.kokoro_onnx_adapter import runner as kokoro
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
INJAIL = HERE.parent / "_shared" / "injail"
SUMMARY = "videolingo.json"
# Loopback ports inside the jail: the shim's server (Kokoro, the model pass-through) and its
# API.
LOOP_PORT = 8880
API_PORT = 8000
VIDEO_TYPES = frozenset({"mp4", "mov", "avi", "mkv", "flv", "wmv", "webm"})
AUDIO_TYPES = frozenset({"wav", "mp3", "flac", "m4a"})
# The pinned speech-recognition models (install.data), as its model_dir holds them.
ASR_MODELS = ("Qwen3-ASR-0.6B", "Qwen3-ForcedAligner-0.6B")
# The variable CJK fonts it would fetch, by the name its local_source looks for in fonts/.
CJK_FONTS = ("NotoSansSC[wght].ttf", "NotoSansTC[wght].ttf", "NotoSansHK[wght].ttf",
             "NotoSansJP[wght].ttf")
# Languages whose spaCy pipeline is not open source: split by punctuation instead.
NO_PIPELINE = ("it", "el")
# Settings a task may give, one per line; the rest of it is the translation's style.
_SETTING = re.compile(r"^\s*(target|source|dub|voice|only)\s*:\s*(.*?)\s*$", re.IGNORECASE)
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


# Returns: Its settings from the task's text: target, source (ISO code or ""), dub (bool),
#   voice ("" for the target's own), only ("" or "transcribe") and style (the rest).
# Errors: ValueError for a setting that is not valid.
def parse_task(text: str) -> dict:
    out = {"target": "", "source": "", "dub": False, "voice": "", "only": "", "style": ""}
    rest = []
    for row in text.replace("\r\n", "\n").split("\n"):
        m = _SETTING.match(row)
        if not m:
            rest.append(row.strip())
            continue
        key, value = m.group(1).lower(), m.group(2)
        if key == "dub":
            if value.lower() not in ("yes", "no", "true", "false"):
                raise ValueError("dub: must be yes or no")
            out["dub"] = value.lower() in ("yes", "true")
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
    if not out["only"] and not out["target"]:
        raise ValueError("the task names no target: language to translate into")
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
    cfg["demucs"] = False
    whisper = cfg["whisper"]
    whisper.update({"runtime": "local", "backend": "qwen", "qwen_model": "0.6b",
                    "qwen_engine": "transformers", "language": settings["source"] or "auto",
                    "elevenlabs_api_key": "", "mai_api_key": "",
                    "mai_openrouter_api_key": ""})
    cfg["burn_subtitles"] = True
    cfg["ffmpeg_gpu"] = False
    cfg["translation_style"] = settings["style"]
    cfg["pause_before_translate"] = False
    cfg["pause_after_translate"] = False
    cfg["tts_method"] = "openai_tts"
    cfg["openai_tts"] = {"api_key": "kokoro", "voice": settings["voice"] or "af_heart",
                         "base_url": f"http://127.0.0.1:{LOOP_PORT}/v1", "model": "kokoro"}
    # The keys of the services it is never pointed at, emptied.
    for name in ("sf_fish_tts", "fish_audio", "sf_cosyvoice2"):
        if isinstance(cfg.get(name), dict) and "api_key" in cfg[name]:
            cfg[name]["api_key"] = ""
    if isinstance(cfg.get("f5tts"), dict):
        cfg["f5tts"]["302_api"] = ""
    cfg["model_dir"] = str(install / "models")
    cfg["spacy_model_map"] = {**cfg.get("spacy_model_map", {}),
                              **{lang: None for lang in NO_PIPELINE}}
    return yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False)


# Makes the run's copy of its pinned source at ``dest`` (checked unchanged first; its docs and
# tests left out), with the pinned CJK fonts linked into its fonts/ folder.
# Errors: ValueError when its source changed or a pinned file is missing.
def make_copy(ctx, dest: Path) -> None:
    why = ctx.entry.source_refusal()
    if why:
        raise ValueError(why)
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(ctx.entry.source_dir, dest, symlinks=True,
                    ignore=shutil.ignore_patterns("docs", "tests", ".haskap-upstream.json",
                                                  "*.ipynb", "Dockerfile", "*.bat"))
    for name in CJK_FONTS:
        (dest / "fonts" / name).symlink_to(pinned_files.path_of(ctx.entry, ctx.install_dir,
                                                                name))


class _Runner:

    # Returns: The launch of the shim, which serves Kokoro and the pass-through and runs its
    #   pipeline on the media given.
    # Errors: ValueError for a task, media or subtitles it cannot use, or a pinned file
    #   missing.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("VideoLingo needs a task naming the target language")
        settings = parse_task(Path(task).read_text(encoding="utf-8"))
        media = media_of(ctx)
        srt = subtitles_of(ctx)
        if settings["dub"] and media.suffix.lower().lstrip(".") in AUDIO_TYPES:
            raise ValueError("dubbing needs a video; audio given alone is only subtitled")
        why = pinned_files.problem(ctx.entry, ctx.install_dir, kokoro.MODEL, kokoro.VOICES,
                                   *CJK_FONTS)
        install = Path(ctx.install_dir)
        missing = [m for m in ASR_MODELS
                   if not (install / "models" / m / "model.safetensors").is_file()]
        ffmpeg_dir = install / "ffmpeg" / "bin"
        if why or missing or not (ffmpeg_dir / "ffprobe").is_file():
            raise ValueError(why or f"its installation lacks {missing or 'FFmpeg'} (harness "
                             f"entries install {ctx.entry.id})")
        app = ctx.scratch / "videolingo"
        make_copy(ctx, app)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        (app / "config.yaml").write_text(
            config_yaml(ctx.entry.source_dir, ctx, bare, settings, install), encoding="utf-8")
        (app / "config.yaml").chmod(0o600)
        stage = ("transcribe" if settings["only"] else "all" if settings["dub"]
                 else "subtitles")
        python = install / "venv" / "bin" / "python"
        argv = [str(python), "-m", "haskap_videolingo_run",
                "--app", str(app), "--media", str(media), "--stage", stage,
                "--kokoro-model", str(pinned_files.path_of(ctx.entry, install, kokoro.MODEL)),
                "--kokoro-voices", str(pinned_files.path_of(ctx.entry, install,
                                                            kokoro.VOICES)),
                "--ffmpeg", str(ffmpeg_dir / "ffmpeg"), "--port", str(LOOP_PORT),
                "--api-port", str(API_PORT), "--proxy-port", str(ctx.proxy_port),
                "--outputs", str(ctx.outputs_dir),
                "--summary", str(ctx.outputs_dir / SUMMARY)]
        if srt is not None:
            argv += ["--subtitles", str(srt)]
        if settings["dub"]:
            argv.append("--dub")
        if settings["target"]:
            argv += ["--target", settings["target"]]
        if settings["source"]:
            argv += ["--source", settings["source"]]
        cache = ctx.scratch / "cache"
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PATH": f"{ffmpeg_dir}:/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": f"{HERE / 'shim'}:{INJAIL}",
            "XDG_CACHE_HOME": str(cache), "MPLCONFIGDIR": str(cache / "matplotlib"),
            "NUMBA_CACHE_DIR": str(cache / "numba"), "TORCH_HOME": str(cache / "torch"),
            # Its documented FFmpeg setting: the pinned pair, never a download.
            "VIDEOLINGO_FFMPEG_DIR": str(ffmpeg_dir),
            # Models only from its installation: Hugging Face and Transformers offline.
            "HF_HOME": str(cache / "huggingface"), "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
            "GRADIO_ANALYTICS_ENABLED": "False", "DO_NOT_TRACK": "1",
            "ONNX_PROVIDER": "CPUExecutionProvider",
            "NO_PROXY": "127.0.0.1,localhost",
        }
        from harness.entries import install as entry_install

        interpreter = entry_install.interpreter_root(install)
        ro = [install, ctx.entry.source_dir, HERE / "shim", INJAIL, ctx.workspace,
              media.parent, *((srt.parent,) if srt is not None else ()),
              *((interpreter,) if interpreter else ())]
        # With Haskap's grant guard in its process: no program it starts holds, or can read,
        # the grant token (it runs no command or code of its model's).
        return grant_env.guard_python(LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=tuple(dict.fromkeys(ro)), rw=(ctx.outputs_dir, ctx.scratch)))

    # Returns: Completed when its pipeline completed and wrote its subtitles; failed with its
    #   reason otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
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
