# adapters/moneyprinter_turbo_adapter/runner.py
# Purpose: How Haskap starts MoneyPrinterTurbo (unmodified, its command line cli.py run from
#   its pinned source on its pinned installation by shim/haskap_mpt_make.py) and reads how it
#   ended. Everything is set through its documented config.toml (written into its own home,
#   MPT_HOME, in the run's scratch) and command-line options:
#   * its script is written by its "openai" LLM provider (an OpenAI Chat Completions
#     client) at Haskap's proxy, with the run's grant token as its key and the run's model;
#   * its footage is its documented "local" source, the images and clips given (the
#     ``materials`` input, else the workspace's, which it only reads), or with ``footage:
#     pexels`` or ``footage: pixabay`` its stock footage source, on the person's own Pexels or
#     Pixabay account (harness.entries.accounts, connected on its page; its key only in this
#     run's own config.toml), through the public-web way out;
#   * with ``post: tiktok, instagram, youtube`` it posts the finished video through the
#     person's own Upload-Post account (its documented cross-posting), after the person
#     approves (its risk is Very high, so the run always asks);
#   * its voice is its [kokoro] provider, served by the shim inside the jail with the pinned
#     Kokoro-82M weights and voices (its manifest's install.data, the same files as Kokoro
#     TTS's, fetched and checked when it is installed);
#   * its subtitles come from that speech (its "edge" subtitle provider, no Whisper), in a
#     pinned OFL font of its own; its background music is a song of its own songs folder
#     (resource/songs in the pinned copy, which it copies into its MPT_HOME itself), picked
#     at random as it does by default, or the one ``music:`` names, or none (``music:
#     none``).
#   The video is written to <task>.mp4 in its outputs folder (kind video), with a summary.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

from adapters._shared import grant_env, model_env, pinned_files
from adapters.kokoro_onnx_adapter import runner as kokoro
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The folder of a workspace whose clips are never taken as materials (where earlier runs
# wrote their videos), and the summary in the outputs folder (beside the video).
VIDEO_DIR = "video"
SUMMARY = "video.json"
# The loopback port the Kokoro speech server listens on inside the jail.
SPEECH_PORT = 8880
# The footage it uses (its const.FILE_TYPE_VIDEOS and FILE_TYPE_IMAGES).
MATERIAL_TYPES = frozenset({"mp4", "mov", "mkv", "webm", "jpg", "jpeg", "png", "bmp"})
# The subtitle font: one of its own fonts kept in catalog_upstream/moneyprinter-turbo (OFL-1.1).
FONT = "BeVietnamPro-Bold.ttf"
# The most materials one video uses.
MAX_MATERIALS = 40
# Settings a task may start with, one per line, before its topic.
_SETTING = re.compile(r"^\s*(voice|aspect|prompt|language|footage|post|music)\s*:\s*(.*?)"
                      r"\s*$", re.IGNORECASE)
# The background music files it plays (its bgm service's SUPPORTED_BGM_EXTENSIONS).
SONG_TYPES = frozenset({".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"})
FOOTAGE = ("local", "pexels", "pixabay")
PLATFORMS = ("tiktok", "instagram", "youtube")
ASPECTS = ("9:16", "16:9", "1:1")
# The script languages it is told (its --video-language) and the Kokoro language and
# default voice of each.
LANGUAGES = {"en-US": ("en-us", "af_heart"), "en-GB": ("en-gb", "bf_emma"),
             "es-ES": ("es", "ef_dora"), "fr-FR": ("fr-fr", "ff_siwis"),
             "it-IT": ("it", "if_sara"), "pt-BR": ("pt-br", "pf_dora"),
             "hi-IN": ("hi", "hf_alpha")}


# Returns: (the topic, its settings) from the task's text: leading ``voice:``, ``aspect:``,
#   ``prompt:``, ``language:``, ``footage:``, ``post:`` and ``music:`` lines, then the topic.
#   ``music:`` is "random" (the default: one of its own songs, at random), "none", or the
#   file name of one of its songs (output003.mp3).
# Errors: ValueError for no topic or a setting that is not valid.
def parse_task(text: str) -> tuple[str, dict[str, str]]:
    rows = text.replace("\r\n", "\n").split("\n")
    settings = {"aspect": "9:16", "language": "en-US", "prompt": "", "voice": "",
                "footage": "local", "post": "", "music": "random"}
    while rows and (not rows[0].strip() or _SETTING.match(rows[0])):
        m = _SETTING.match(rows.pop(0))
        if m:
            settings[m.group(1).lower()] = m.group(2)
    topic = " ".join(r.strip() for r in rows if r.strip())
    if not topic:
        raise ValueError("the task names no topic for the video")
    if len(topic) > 500:
        raise ValueError("the topic is longer than 500 characters")
    if settings["aspect"] not in ASPECTS:
        raise ValueError(f"aspect must be one of {', '.join(ASPECTS)}")
    lang = next((k for k in LANGUAGES if k.lower() == settings["language"].lower()), None)
    if lang is None:
        raise ValueError("language must be one of " + ", ".join(LANGUAGES))
    settings["language"] = lang
    voice = settings["voice"] or LANGUAGES[lang][1]
    if not re.fullmatch(r"[a-z]{2}_[a-z]+", voice):
        raise ValueError(f"{voice!r} is not a Kokoro voice name (such as af_heart)")
    settings["voice"] = voice
    settings["footage"] = settings["footage"].strip().lower() or "local"
    if settings["footage"] not in FOOTAGE:
        raise ValueError("footage must be one of " + ", ".join(FOOTAGE))
    posts = [x.strip().lower() for x in settings["post"].split(",") if x.strip()]
    if [x for x in posts if x not in PLATFORMS]:
        raise ValueError("post names one or more of " + ", ".join(PLATFORMS))
    settings["post"] = ",".join(dict.fromkeys(posts))
    music = settings["music"].strip() or "random"
    if music.lower() in ("random", "none"):
        music = music.lower()
    elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", music) \
            or Path(music).suffix.lower() not in SONG_TYPES:
        raise ValueError("music must be random, none, or the file name of one of its songs "
                         "(such as output003.mp3)")
    settings["music"] = music
    return topic, settings


# Returns: The accounts a run on ``task`` needs connected, each with what for: Pexels or
#   Pixabay for "footage: pexels" or "footage: pixabay", Upload-Post for "post: ..."; [] when
#   it needs none or the task cannot be read (prepare then says why). A plan waits for them
#   before Start (harness.ui.plan_runs.task_accounts_missing), as prepare refuses without.
def accounts_needed(task: str) -> list[tuple[str, str]]:
    try:
        _topic, settings = parse_task(task)
    except ValueError:
        return []
    out = []
    if settings["footage"] in ("pexels", "pixabay"):
        out.append((settings["footage"], f"its {settings['footage'].title()} footage"))
    if settings["post"]:
        out.append(("upload-post", "posting the video"))
    return out


# Returns: Its command-line options for background music by ``music`` (parse_task's): its
#   own random pick of its songs, none, or the one named, which must be in its songs folder
#   ``songs``.
# Errors: ValueError when the song named is not one of its songs.
def music_args(music: str, songs: Path) -> list[str]:
    if music in ("none", "random"):
        return ["--bgm-type", music]
    if not (Path(songs) / music).is_file():
        found = sorted(p.name for p in Path(songs).glob("*") if p.suffix.lower() in SONG_TYPES)
        raise ValueError(f"{music} is not one of its songs (" + ", ".join(found[:4])
                         + (", ..." if len(found) > 4 else "") + ")")
    return ["--bgm-type", "custom", "--bgm-file", music]


# Returns: The materials it uses under ``folder``: images and clips it reads, sorted, not in
#   a hidden folder or its own video/ folder.
def materials_in(folder: Path) -> list[Path]:
    out = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if p.is_file() and not p.is_symlink() \
                and p.suffix.lower().lstrip(".") in MATERIAL_TYPES \
                and rel.parts[0] != VIDEO_DIR \
                and not any(part.startswith(".") for part in rel.parts):
            out.append(p)
    return out[:MAX_MATERIALS]


# Returns: The materials folder (the ``materials`` input, else the workspace) and its files.
# Errors: ValueError when it is not a folder or holds no image or clip.
def materials(ctx) -> tuple[Path, list[Path]]:
    given = ctx.inputs.get("materials")
    folder = Path(given) if given is not None else ctx.workspace
    if not folder.is_dir():
        raise ValueError(f"its materials must be a folder: {folder}")
    found = materials_in(folder)
    if not found:
        raise ValueError(f"{folder} holds no image or clip to make the video from ("
                         + ", ".join(sorted(MATERIAL_TYPES)) + "); stock footage is not "
                         "downloaded")
    return folder, found


# Returns: The FFmpeg binary imageio-ffmpeg carries in the installation ``install_dir`` (the
#   pinned wheel's), which every FFmpeg it runs must be, never the system's.
# Errors: ValueError when the installation holds none.
def ffmpeg_of(install_dir: Path) -> Path:
    found = sorted((Path(install_dir) / "venv" / "lib").glob(
        "python3*/site-packages/imageio_ffmpeg/binaries/ffmpeg-*"))
    if not found:
        raise ValueError("its installation holds no pinned FFmpeg (imageio-ffmpeg)")
    return found[0]


# Returns: ``value`` as a TOML basic string.
def _toml(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


# Returns: Its config.toml for this run: the LLM at the proxy with the grant token, local
#   materials, Kokoro at the loopback speech server, subtitles from the speech, the pinned
#   FFmpeg, no tracing.
def config_toml(ctx, bare_model: str, ffmpeg: Path, settings: dict | None = None,
                keys: dict | None = None) -> str:
    settings, keys = settings or {}, keys or {}
    posts = [x for x in (settings.get("post") or "").split(",") if x]
    extra = []
    if keys.get("PEXELS_API_KEY"):
        extra.append(f"pexels_api_keys = [{_toml(keys['PEXELS_API_KEY'])}]")
    if keys.get("PIXABAY_API_KEY"):
        extra.append(f"pixabay_api_keys = [{_toml(keys['PIXABAY_API_KEY'])}]")
    if posts:
        extra += ["upload_post_enabled = true",
                  f"upload_post_api_key = {_toml(keys.get('UPLOAD_POST_API_KEY', ''))}",
                  f"upload_post_username = {_toml(keys.get('UPLOAD_POST_USERNAME', ''))}",
                  "upload_post_platforms = [" + ", ".join(_toml(x) for x in posts) + "]",
                  "upload_post_auto_upload = true"]
    return "\n".join([
        'log_level = "INFO"',
        'listen_host = "127.0.0.1"',
        "[diagnostics]",
        "log_requests = false",
        "[app]",
        'llm_provider = "openai"',
        f"openai_api_key = {_toml(ctx.proxy_token)}",
        f"openai_base_url = {_toml(model_env.base_url(ctx))}",
        f"openai_model_name = {_toml(bare_model)}",
        f"video_source = {_toml(settings.get('footage') or 'local')}",
        *extra,
        'subtitle_provider = "edge"',
        # Its documented FFmpeg setting: the pinned binary, so it never runs the system's.
        f"ffmpeg_path = {_toml(str(ffmpeg))}",
        "tls_verify = true",
        "[kokoro]",
        f'base_url = "http://127.0.0.1:{SPEECH_PORT}/v1"',
        'api_key = ""',
        'model_id = "kokoro"',
        "[ui]",
        f"font_name = {_toml(FONT)}",
        'bgm_type = ""',
        "",
    ])


class _Runner:

    # Returns: The launch of the shim, which serves Kokoro and runs its command line on the
    #   task's topic with the given materials.
    # Errors: ValueError without a topic, materials, or the pinned Kokoro files.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("MoneyPrinterTurbo needs a topic for the video (the task)")
        topic, settings = parse_task(Path(task).read_text(encoding="utf-8"))
        from harness.entries import accounts

        keys = accounts.env_for(ctx.entry.manifest)
        need = {"pexels": "PEXELS_API_KEY", "pixabay": "PIXABAY_API_KEY"}.get(
            settings["footage"])
        if need and not keys.get(need):
            raise ValueError(f"its {settings['footage'].title()} footage needs your "
                             f"{settings['footage'].title()} account: connect it on "
                             "MoneyPrinterTurbo's page (Setup)")
        if settings["post"] and not keys.get("UPLOAD_POST_API_KEY"):
            raise ValueError("posting needs your Upload-Post account: connect it on "
                             "MoneyPrinterTurbo's page (Setup)")
        if settings["footage"] == "local":
            folder, found = materials(ctx)
        else:
            folder, found = ctx.workspace, []
        why = pinned_files.problem(ctx.entry, ctx.install_dir, kokoro.MODEL, kokoro.VOICES)
        if why:
            raise ValueError(why)
        home = ctx.scratch / "mpt-home"
        home.mkdir(parents=True, exist_ok=True)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        ffmpeg = ffmpeg_of(ctx.install_dir)
        (home / "config.toml").write_text(config_toml(ctx, bare, ffmpeg, settings, keys),
                                          encoding="utf-8")
        (home / "config.toml").chmod(0o600)
        task_id = str(uuid.uuid4())
        video = ctx.outputs_dir / f"{task_id[:8]}.mp4"
        kokoro_lang = LANGUAGES[settings["language"]][0]
        python = ctx.install_dir / "venv" / "bin" / "python"
        argv = [str(python), "-m", "haskap_mpt_make",
                "--cli", str(ctx.entry.source_dir / "cli.py"),
                "--kokoro-model", str(pinned_files.path_of(ctx.entry, ctx.install_dir,
                                                           kokoro.MODEL)),
                "--kokoro-voices", str(pinned_files.path_of(ctx.entry, ctx.install_dir,
                                                            kokoro.VOICES)),
                "--language", kokoro_lang, "--port", str(SPEECH_PORT),
                "--video", str(video), "--summary", str(ctx.outputs_dir / SUMMARY),
                "--task-id", task_id, "--",
                "--video-subject", topic, "--video-language", settings["language"],
                "--paragraph-number", "1", "--video-source", settings["footage"],
                *(("--video-materials", ",".join(str(p) for p in found)) if found else ()),
                "--video-aspect", settings["aspect"], "--video-concat-mode", "sequential",
                "--voice-name", f"kokoro:{settings['voice']}",
                *music_args(settings["music"], ctx.entry.source_dir / "resource" / "songs"),
                "--font-name", FONT, "--subtitle-enabled", "--n-threads", "4"]
        if settings["prompt"]:
            argv += ["--video-script-prompt", settings["prompt"]]
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PATH": "/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "PYTHONPATH": str(HERE / "shim"),
            # Its documented home for config.toml, storage/ and its copied fonts.
            "MPT_HOME": str(home),
            # MoviePy's and imageio's documented FFmpeg setting, the same pinned binary.
            "IMAGEIO_FFMPEG_EXE": str(ffmpeg),
            "ONNX_PROVIDER": "CPUExecutionProvider", "DO_NOT_TRACK": "1",
            # No proxy settings of the person's leak in; the jail has none either.
            "NO_PROXY": "127.0.0.1,localhost",
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim", ctx.workspace,
              *((interpreter,) if interpreter else ())]
        if folder != ctx.workspace:
            ro.append(folder)
        # With Haskap's grant guard in its process: no program it starts holds, or can read,
        # the grant token (it runs no command or code of its model's).
        return grant_env.guard_python(LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch)))

    # Returns: Completed when it exited 0 and its video is an MP4 in its outputs folder (the
    #   video output, checked by its kind); failed with its
    #   reason otherwise (2: it refused the input; 3: it said it made a video but none was
    #   found).
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            why = {2: "MoneyPrinterTurbo refused the input",
                   3: "MoneyPrinterTurbo reported a video but none was found"}.get(
                returncode, f"MoneyPrinterTurbo exited with status {returncode}")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=why + ".")
        made = sorted((o.path for o in outputs if o.kind == "video"),
                      key=lambda p: p.stat().st_mtime)
        try:
            ok = bool(made) and not made[-1].is_symlink() \
                and made[-1].read_bytes()[4:8] == b"ftyp"
        except OSError:
            ok = False
        if not ok:
            return Outcome(status="failed", outputs=outputs,
                           problems=("no MP4 video written",),
                           detail="MoneyPrinterTurbo did not write its video.")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"MoneyPrinterTurbo made {made[-1].name} "
                              f"({made[-1].stat().st_size // 1024} KB).")


RUNNER = _Runner()
