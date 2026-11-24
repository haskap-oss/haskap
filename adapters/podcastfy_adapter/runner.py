# adapters/podcastfy_adapter/runner.py
# Purpose: How Haskap starts Podcastfy (unmodified: its own Python API, generate_podcast, run
#   from its pinned source by shim/haskap_podcastfy_run.py) and reads how it ended. Everything
#   is set through its documented options and environment:
#   * its model is a LiteLLM model (its llm_model_name and api_key_label): LiteLLM's
#     "litellm_proxy" provider, an OpenAI-compatible endpoint, at Haskap's proxy
#     (LITELLM_PROXY_API_BASE) with the run's grant token as its key, as the run's model (on
#     an Anthropic API key too: the proxy sends its Chat Completions to Anthropic as
#     Messages, harness.providers.chat_messages, so its fixed Anthropic address is not used);
#   * its voices are its "openai" TTS provider (the OpenAI client, OPENAI_BASE_URL): Kokoro TTS
#     on loopback in the jail with the pinned Kokoro-82M weights, one Kokoro voice per host;
#     or, with ``voices: edge`` (optionally two Edge voice names after it), its own free
#     default, Edge TTS, which sends the script to Microsoft's read-aloud service through the
#     public-web way out; or, with ``voices: elevenlabs`` (optionally two of its voice
#     names), ElevenLabs on the person's own ElevenLabs account (harness.entries.accounts,
#     connected on its page; its key only in the run's own .env); or, with ``voices: openai``
#     (optionally two of OpenAI's voices and its model), OpenAI's own voices: the same "openai"
#     provider at Haskap's speech route (harness.runtime.speech) with the run's grant token as
#     its key, paid by an OpenAI API key per character; or, with ``voices: google``
#     (optionally two of its voice names) or ``voices: google-multi``, Google Cloud
#     Text-to-Speech's voices (its "gemini" and "geminimulti" providers), their client on its
#     REST transport through the interception of texttospeech.googleapis.com to Haskap's route
#     for it (harness.runtime.cloud_tts), paid by the Gemini API key per character;
#   * its two LangChain Hub prompts are served on loopback from pinned copies
#     (LANGSMITH_ENDPOINT), never pulled from LangChain Hub;
#   * the pages the task names are read through Haskap's fetch; its documents are the
#     ``documents`` input (else the workspace's): PDFs read by its own PDF reader, text files
#     as text; a YouTube link is read by its own YouTube transcriber (YouTube's transcript
#     service, through the public-web way out). ``topic:`` has its own topic search (Gemini
#     with Google Search grounding, its own google-genai client reaching Haskap's Gemini route
#     through the interception of generativelanguage.googleapis.com: paid by the Gemini API
#     key, its searches counted and recorded); pictures among its documents are its image
#     material, given to the run's model as inline pictures.
#   The podcast and transcript are written to podcast.mp3 and transcript.txt in its outputs
#   folder, with podcast.json.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from adapters._shared import grant_env, model_env, pinned_files, search_env
from adapters.kokoro_onnx_adapter import runner as kokoro
from harness.entries import broker
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
INJAIL = HERE.parent / "_shared" / "injail"
SUMMARY = "podcast.json"
LOOP_PORT = 8880
# Its pinned prompts (install.data), by the path the LangSmith API gives each commit.
PROMPTS = ("souzatharsis/podcastfy_multimodal_cleanmarkup/b2365f11",
           "souzatharsis/podcastfy_longform/acfdbc91")
MAX_URLS = 10
MAX_DOCUMENTS = 20
TEXT_TYPES = frozenset({"txt", "md", "markdown"})
_URL = re.compile(r"^\s*url\s*:\s*(\S+)\s*$", re.IGNORECASE)
_SETTING = re.compile(r"^\s*(language|length|name|tagline|style|voices|transcript-only|"
                      r"instructions|topic)\s*:\s*(.*?)\s*$", re.IGNORECASE)
# The pictures it takes as material (its image_paths), at most MAX_IMAGES of them.
IMAGE_TYPES = frozenset({"png", "jpg", "jpeg", "webp", "gif"})
MAX_IMAGES = 10
# The two hosts' Kokoro voices for each language Kokoro reads, by the language's name in
# lower case (Kokoro has one French voice: both hosts share it).
HOST_VOICES = {
    "english": ("af_heart", "am_michael"), "american english": ("af_heart", "am_michael"),
    "british english": ("bf_emma", "bm_george"), "spanish": ("ef_dora", "em_alex"),
    "french": ("ff_siwis", "ff_siwis"), "italian": ("if_sara", "im_nicola"),
    "portuguese": ("pf_dora", "pm_alex"), "brazilian portuguese": ("pf_dora", "pm_alex"),
    "hindi": ("hf_alpha", "hm_omega"), "japanese": ("jf_alpha", "jm_kumo"),
    "chinese": ("zf_xiaobei", "zm_yunjian"), "mandarin": ("zf_xiaobei", "zm_yunjian"),
}
_VOICE = re.compile(r"^[abefhijpz][fm]_[a-z]+$")
# An Edge voice's name (en-US-JennyNeural), and its two voices by default (its own config's).
_EDGE_VOICE = re.compile(r"^[a-z]{2,3}-[A-Z]{2,4}-[A-Za-z]+Neural$")
EDGE_VOICES = ("en-US-JennyNeural", "en-US-EricNeural")
# ElevenLabs' two voices by default (its own config's).
ELEVENLABS_VOICES = ("Chris", "Jessica")
# OpenAI's own voices (its speech API's), its two by default and its model by default (its own
# config's), and the speech models Haskap prices (harness.runtime.speech).
OPENAI_VOICES = frozenset({"alloy", "ash", "ballad", "coral", "echo", "fable", "onyx", "nova",
                           "sage", "shimmer", "verse", "marin", "cedar"})
OPENAI_DEFAULT_VOICES = ("echo", "shimmer")
OPENAI_MODELS = ("tts-1-hd", "tts-1", "gpt-4o-mini-tts")
# Google Cloud Text-to-Speech's voices (its "gemini" provider: en-US-Journey-D and the like),
# its two by default (its own config's); and its multi-speaker Studio voice's two speakers (its
# "geminimulti" provider).
_GOOGLE_VOICE = re.compile(r"^[a-z]{2,3}-[A-Z]{2,4}-[A-Za-z0-9]+(-[A-Za-z0-9]+)*$")
GOOGLE_VOICES = ("en-US-Journey-D", "en-US-Journey-O")
GOOGLE_MULTI = ("R", "S")
GOOGLE_MULTI_MODEL = "en-US-Studio-MultiSpeaker"
# The links its own YouTube transcriber reads (its config's youtube_url_patterns).
_YOUTUBE = re.compile(r"^https?://(www\.|m\.)?(youtube\.com/(watch|shorts|live)|youtu\.be/)")


# Returns: Whether ``url`` is a YouTube video its own transcriber reads.
def is_youtube(url: str) -> bool:
    return bool(_YOUTUBE.match(url))


# Returns: Its request from the task's text: the pages (url: lines), the settings and the
#   notes (the rest).
# Errors: ValueError for a page or setting it cannot use.
def parse_task(text: str) -> dict:
    urls, settings, notes = [], {}, []
    for row in text.replace("\r\n", "\n").split("\n"):
        m = _URL.match(row)
        if m:
            urls.append(m.group(1))
            continue
        m = _SETTING.match(row)
        if m:
            settings[m.group(1).lower()] = m.group(2)
            continue
        notes.append(row)
    for u in urls:
        if not re.fullmatch(r"https?://[^\s/]+(/\S*)?", u):
            raise ValueError(f"{u!r} is not a web page's address")
    if len(urls) > MAX_URLS:
        raise ValueError(f"it reads at most {MAX_URLS} pages")
    language = settings.get("language", "English").strip() or "English"
    length = settings.get("length", "short").lower()
    if length not in ("short", "long"):
        raise ValueError("length: must be short or long")
    only = settings.get("transcript-only", "no").lower()
    if only not in ("yes", "no"):
        raise ValueError("transcript-only: must be yes or no")
    tts, openai_model = "openai", ""
    said = settings.get("voices", "").strip()
    if said.lower().startswith("google-multi"):
        # Google's multi-speaker Studio voice, through Haskap's Cloud Text-to-Speech route.
        tts, voices = "geminimulti", GOOGLE_MULTI
    elif said.lower().startswith("google"):
        # Google Cloud Text-to-Speech's voices, through Haskap's route for it on the Gemini key.
        tts = "gemini"
        names = tuple(v.strip() for v in said[6:].split(",") if v.strip())
        voices = names or GOOGLE_VOICES
        if len(voices) != 2 or not all(_GOOGLE_VOICE.match(v) for v in voices):
            raise ValueError("voices: google names two of Google's voices after it, such as "
                             "google en-GB-Studio-B, en-GB-Studio-C (or none, for its own), or "
                             "voices: google-multi for its two-speaker Studio voice")
    elif said.lower().startswith("openai"):
        # OpenAI's own voices, through Haskap's speech route on an OpenAI API key.
        names = [v.strip() for v in said[6:].split(",") if v.strip()]
        openai_model = next((n for n in names if n in OPENAI_MODELS), OPENAI_MODELS[0])
        names = [n for n in names if n not in OPENAI_MODELS]
        voices = tuple(names) or OPENAI_DEFAULT_VOICES
        if len(voices) != 2 or not all(v in OPENAI_VOICES for v in voices):
            raise ValueError("voices: openai names two of OpenAI's voices after it, such as "
                             "openai echo, shimmer (and a model: tts-1-hd, tts-1 or "
                             "gpt-4o-mini-tts), or none for its own")
    elif said.lower().startswith("elevenlabs"):
        tts = "elevenlabs"
        names = tuple(v.strip() for v in said[10:].split(",") if v.strip())
        voices = names or ELEVENLABS_VOICES
        if len(voices) != 2:
            raise ValueError("voices: elevenlabs names two of its voices after it, such as "
                             "elevenlabs Chris, Jessica (or none, for its own)")
    elif said.lower().startswith("edge"):
        tts = "edge"
        names = tuple(v.strip() for v in said[4:].split(",") if v.strip())
        voices = names or EDGE_VOICES
        if len(voices) != 2 or not all(_EDGE_VOICE.match(v) for v in voices):
            raise ValueError("voices: edge names two Edge voices after it, such as "
                             "edge en-GB-SoniaNeural, en-GB-RyanNeural (or none, for its own)")
    elif "voices" in settings:
        voices = tuple(v.strip() for v in settings["voices"].split(","))
        if len(voices) != 2 or not all(_VOICE.match(v) for v in voices):
            raise ValueError("voices: names two Kokoro voices, such as af_heart, am_michael, "
                             "or edge for Edge's voices")
    else:
        voices = HOST_VOICES.get(language.lower())
        if voices is None:
            raise ValueError(
                f"Kokoro does not read {language!r}: podcasts are read in "
                + ", ".join(sorted({k.title() for k in HOST_VOICES})) + " (or name voices:)")
    return {"urls": urls, "notes": "\n".join(notes).strip(), "language": language,
            "longform": length == "long", "transcript_only": only == "yes",
            "voices": list(voices), "tts": tts, "name": settings.get("name", ""),
            "openai_model": openai_model,
            "tagline": settings.get("tagline", ""),
            "style": [s.strip() for s in settings.get("style", "").split(",") if s.strip()],
            "instructions": settings.get("instructions", ""),
            "topic": settings.get("topic", "").strip()}


# Returns: The accounts a run on ``task`` needs connected, each with what for: ElevenLabs for
#   "voices: elevenlabs" ([] otherwise, or for a task it cannot read: prepare says why). A
#   plan waits for it before Start (harness.ui.plan_runs.task_accounts_missing), as prepare
#   refuses without it.
def accounts_needed(task: str) -> list[tuple[str, str]]:
    try:
        req = parse_task(task)
    except ValueError:
        return []
    return [("elevenlabs", "its ElevenLabs voices")] if req["tts"] == "elevenlabs" else []


# Returns: The pictures among its documents (the ``documents`` input, else the workspace),
#   at most MAX_IMAGES.
def images_of(ctx) -> list[Path]:
    given = ctx.inputs.get("documents")
    folder = Path(given) if given is not None else ctx.workspace
    if folder.is_file():
        found = [folder]
    elif folder.is_dir():
        found = [p for p in sorted(folder.rglob("*")) if p.is_file() and not p.is_symlink()
                 and not any(part.startswith(".") for part in p.relative_to(folder).parts)]
    else:
        found = []
    return [p for p in found if p.suffix.lower().lstrip(".") in IMAGE_TYPES][:MAX_IMAGES]


# Returns: (its PDFs, its text documents) in the ``documents`` input (else the workspace).
def documents_of(ctx) -> tuple[list[Path], list[Path]]:
    given = ctx.inputs.get("documents")
    folder = Path(given) if given is not None else ctx.workspace
    if folder.is_file():
        found = [folder]
    elif folder.is_dir():
        found = [p for p in sorted(folder.rglob("*"))
                 if p.is_file() and not p.is_symlink()
                 and not any(part.startswith(".") for part in p.relative_to(folder).parts)]
    else:
        found = []
    pdfs = [p for p in found if p.suffix.lower() == ".pdf"][:MAX_DOCUMENTS]
    texts = [p for p in found if p.suffix.lower().lstrip(".") in TEXT_TYPES][:MAX_DOCUMENTS]
    return pdfs, texts


# Returns: The conversation settings it is given (merged by Podcastfy over its own).
def conversation(req: dict) -> dict:
    out = {"output_language": req["language"],
           "text_to_speech": {
               "default_tts_model": req.get("tts", "openai"),
               "output_directories": {"transcripts": "data/transcripts",
                                      "audio": "data/audio"},
               "temp_audio_dir": "data/audio/tmp/",
               "audio_format": "mp3",
               **({req["tts"]: {"default_voices": {"question": req["voices"][0],
                                                   "answer": req["voices"][1]},
                                **({"model": GOOGLE_MULTI_MODEL}
                                   if req["tts"] == "geminimulti" else {})}}
                  if req.get("tts") in ("edge", "elevenlabs", "gemini", "geminimulti") else
                  {"openai": {"default_voices": {"question": req["voices"][0],
                                                 "answer": req["voices"][1]},
                              "model": req.get("openai_model") or "kokoro"}})}}
    for key, value in (("podcast_name", req["name"]), ("podcast_tagline", req["tagline"]),
                       ("conversation_style", req["style"]),
                       ("user_instructions", req["instructions"])):
        if value:
            out[key] = value
    return out


# The name Podcastfy is given for a model with "gemini" in its own, which it would send to
# Google's own address by that name alone (content_generator.LLMBackend), whatever connection
# serves it (a Gemini key, OpenRouter, a Copilot plan): the proxy reads it back as the run's
# model on this run's grant alone (LaunchPlan.model_names).
MODEL_NAME = "haskap-run-model"


class _Runner:

    # Returns: The launch of the shim, which reads the pages, serves Kokoro and the prompts, and
    #   runs Podcastfy on the material.
    # Errors: ValueError for a task it cannot use, no material, or a pinned file missing.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Podcastfy needs a task: notes, pages or settings")
        req = parse_task(Path(task).read_text(encoding="utf-8"))
        pdfs, texts = documents_of(ctx)
        images = images_of(ctx)
        if not (req["urls"] or req["notes"] or pdfs or texts or images or req["topic"]):
            raise ValueError("there is nothing to make a podcast of: give notes, url: lines, "
                             "a topic: line or documents")
        install = Path(ctx.install_dir)
        why = pinned_files.problem(ctx.entry, install, kokoro.MODEL, kokoro.VOICES,
                                   *(f"{Path(p).name}.json" for p in PROMPTS))
        ffmpeg_dir = install / "ffmpeg" / "bin"
        if why or not (ffmpeg_dir / "ffprobe").is_file():
            raise ValueError(why or f"its installation lacks FFmpeg (harness entries install "
                             f"{ctx.entry.id})")
        if [u for u in req["urls"] if not is_youtube(u)] and not ctx.search_token:
            raise ValueError("it reads pages through Haskap's fetch, which this run does not "
                             "have" + (f": {ctx.search_refusal}" if ctx.search_refusal else ""))
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        named = MODEL_NAME if "gemini" in bare.lower() else bare
        request = {"urls": req["urls"], "notes": req["notes"],
                   "pdfs": [str(p) for p in pdfs], "texts": [str(p) for p in texts],
                   "images": [str(p) for p in images], "topic": req["topic"],
                   "documents": [p.name for p in pdfs + texts],
                   "voices": req["voices"], "tts": req["tts"], "longform": req["longform"],
                   "transcript_only": req["transcript_only"],
                   "conversation": conversation(req),
                   "model": f"litellm_proxy/{named}", "key_label": "LITELLM_PROXY_API_KEY"}
        work = ctx.scratch / "podcastfy"
        work.mkdir(parents=True, exist_ok=True)
        # Its package writes its sound's temporary files inside its own folder
        # (text_to_speech.py: temp_audio_dir under the package): it runs from a fresh copy of
        # its pinned source in the run's scratch, checked unchanged first.
        why = ctx.entry.source_refusal()
        if why:
            raise ValueError(why)
        code = work / "src"
        shutil.rmtree(code, ignore_errors=True)
        shutil.copytree(ctx.entry.source_dir, code, symlinks=True,
                        ignore=shutil.ignore_patterns(".haskap-upstream.json"))
        (work / "request.json").write_text(json.dumps(request, ensure_ascii=False),
                                           encoding="utf-8")
        # Its documented .env (its Config reads keys from there): the placeholder key its
        # "openai" voice requires, for Kokoro, which takes none. (Haskap passes no *_API_KEY
        # variable but the run's grant token into a jail.)
        from harness.entries import accounts

        keys = accounts.env_for(ctx.entry.manifest)
        if req["tts"] == "elevenlabs" and not keys.get("ELEVENLABS_API_KEY"):
            raise ValueError("its ElevenLabs voices need your ElevenLabs account: connect it "
                             "on Podcastfy's page (Setup)")
        # The person's ElevenLabs key, when its voices are asked for: only in this run's own
        # .env (its Config reads it there), never in its environment.
        # Its Gemini client's key is a placeholder: the in-jail forwarder replaces whatever it
        # sends with the run's grant (manifest intercept), and the proxy adds the real key.
        # OpenAI's own voices: its "openai" voice at Haskap's speech route, the run's grant token
        # as its key (harness.runtime.speech: paid by an OpenAI API key, per character).
        speaks = req["tts"] == "openai" and bool(req.get("openai_model"))
        voice_key = ctx.proxy_token if speaks else "kokoro"
        env_file = f"OPENAI_API_KEY={voice_key}\nGEMINI_API_KEY=haskap-intercepted\n" + (
            f"ELEVENLABS_API_KEY={keys['ELEVENLABS_API_KEY']}\n"
            if req["tts"] == "elevenlabs" else "")
        (work / ".env").write_text(env_file, encoding="utf-8")
        (work / ".env").chmod(0o600)
        python = install / "venv" / "bin" / "python"
        argv = [str(python), "-m", "haskap_podcastfy_run",
                "--request", str(work / "request.json"),
                "--kokoro-model", str(pinned_files.path_of(ctx.entry, install, kokoro.MODEL)),
                "--kokoro-voices", str(pinned_files.path_of(ctx.entry, install,
                                                            kokoro.VOICES)),
                "--ffmpeg", str(ffmpeg_dir / "ffmpeg"), "--prompts", str(install / "prompts"),
                "--port", str(LOOP_PORT), "--outputs", str(ctx.outputs_dir)]
        cache = work / "cache"
        env = {
            "HOME": str(work), "TMPDIR": str(work), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "PATH": f"{ffmpeg_dir}:/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": f"{HERE / 'shim'}:{INJAIL}:{code}",
            "XDG_CACHE_HOME": str(cache),
            # Its model: LiteLLM's litellm_proxy provider at the proxy, the grant token.
            **model_env.for_manifest(ctx),
            # LiteLLM's own price list, not fetched; no telemetry.
            "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False",
            # Its "openai" voice: Kokoro on loopback.
            "OPENAI_BASE_URL": (f"http://127.0.0.1:{broker.PROXY_PORT}" if speaks
                                else f"http://127.0.0.1:{LOOP_PORT}/v1"),
            # Its LangChain Hub prompts, from the pinned copies; no tracing.
            "LANGSMITH_ENDPOINT": f"http://127.0.0.1:{LOOP_PORT}",
            "LANGCHAIN_ENDPOINT": f"http://127.0.0.1:{LOOP_PORT}",
            "LANGCHAIN_TRACING_V2": "false", "LANGSMITH_TRACING": "false",
            # Pages through Haskap's fetch, on the run's grant.
            **search_env.for_run(ctx),
            "GRADIO_ANALYTICS_ENABLED": "False", "DO_NOT_TRACK": "1",
            "ONNX_PROVIDER": "CPUExecutionProvider", "NO_PROXY": "127.0.0.1,localhost",
        }
        from harness.entries import install as entry_install

        interpreter = entry_install.interpreter_root(install)
        ro = [install, ctx.entry.source_dir, HERE / "shim", INJAIL, ctx.workspace,
              *{p.parent for p in pdfs + texts}, *((interpreter,) if interpreter else ())]
        # With Haskap's grant guard in its process: no program it starts holds, or can read,
        # the grant token (it runs no command or code of its model's).
        return grant_env.guard_python(LaunchPlan(argv=tuple(argv), env=env, chdir=work,
                          ro=tuple(dict.fromkeys(ro)), rw=(ctx.outputs_dir, ctx.scratch),
                          model_names={named: bare} if named != bare else {}))

    # Returns: Completed when it made the podcast (or its transcript, when only that was
    #   asked); failed with its reason otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            why = {1: "Podcastfy failed", 2: "nothing could be read to make the podcast "
                                             "from"}.get(returncode,
                                                         f"Podcastfy exited with {returncode}")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=why + " (see podcast.json).")
        kinds = {o.kind for o in outputs}
        if "document" not in kinds:
            return Outcome(status="failed", outputs=outputs,
                           problems=("no transcript written",),
                           detail="Podcastfy did not write its transcript.")
        made = "a podcast and its transcript" if "audio" in kinds else "a transcript"
        return Outcome(status="completed", outputs=outputs, detail=f"Podcastfy made {made}.")


RUNNER = _Runner()
