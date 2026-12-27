# adapters/kokoro_onnx_adapter/runner.py
# Purpose: How Haskap starts Kokoro TTS (kokoro-onnx, unmodified, built from its pinned source
#   into its pinned installation, driven through its documented Python API by
#   shim/haskap_kokoro_speak.py) and reads how it ended. It calls no model and is given no
#   grant: it reads the task's text aloud on the CPU with the pinned Kokoro-82M weights and
#   voices in its installation (its manifest's install.data, fetched and checked when it is
#   installed), and writes speech.wav (kind audio) and a summary of who said what, when
#   (speech.json) into its outputs folder. Its jail has no network and no workspace. A text
#   in Japanese also gets the pinned UniDic dictionary (install.optional_data "unidic"), one
#   in Hebrew for non-commercial work its pinned Hebrew model and G2P ("hebrew"), and one
#   asking for another precision (model: fp32 or fp16) that Kokoro-82M export ("fp32",
#   "fp32-zh", "fp16", "fp16-zh"): each fetched into Haskap's data store the first time a
#   run needs it, read-only in its jail. On a computer with an NVIDIA GPU (its jail is then
#   given the GPU's device nodes: manifest compute.gpu "optional") it reads on the GPU, as
#   kokoro-onnx[gpu] does: its cuda layer (onnxruntime-gpu with NVIDIA's CUDA and cuDNN
#   libraries, install.environments "cuda") first on the speak program's path, and every
#   provider that build has, the CPU among them for what the GPU cannot take; elsewhere the
#   CPU, as before.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import importlib.util
import json
import os
import sys
import wave
from pathlib import Path

from adapters._shared import pinned_files
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# What it writes in its outputs folder: the speech and its summary.
AUDIO = "speech.wav"
SUMMARY = "speech.json"
# Its pinned weights and voices (install.data), by file name.
MODEL = "kokoro-v1.0.int8.onnx"
VOICES = "voices-v1.0.bin"
# Its v1.1-zh model, voices and config (install.data): Chinese, and its English voices
# (af_maple, af_sol, bf_vale).
ZH_MODEL, ZH_VOICES, ZH_CONFIG = "kokoro-v1.1-zh.int8.onnx", "voices-v1.1-zh.bin", "config.json"
# Its Japanese dictionary (install.optional_data), and its folder in the set.
UNIDIC, UNIDIC_FOLDER = "unidic", "unidic"
# Its Japanese layer (install.environments): Linux's, and a Mac's and Windows'.
JA_LAYERS = ("ja", "ja-wheels")
# Its Hebrew model, voices, config and G2P model (install.optional_data, non-commercial).
HEBREW = "hebrew"
# Its other precisions (install.optional_data), by precision: the v1.0 export's set and file,
# and the v1.1-zh export's.
PRECISION_SETS = {"fp32": (("fp32", "kokoro-v1.0.onnx"), ("fp32-zh", "kokoro-v1.1-zh.onnx")),
                  "fp16": (("fp16", "kokoro-v1.0.fp16.onnx"),
                           ("fp16-zh", "kokoro-v1.1-zh.fp16.onnx"))}


# Its GPU layer (install.environments "cuda": onnxruntime-gpu and NVIDIA's libraries it loads).
CUDA_LAYER = "cuda"


# Returns: The site-packages of its cuda layer for this run, when it reads on an NVIDIA GPU:
#   it runs on this computer (a machine's GPU is found there, not here, so a run there stays
#   on its CPU) and this computer has one, which the broker then gives its jail (its GPU
#   device nodes, NVIDIA's among them: compute.gpu "optional"); the layer installed on this
#   first run given the GPU when it is not yet (harness.entries.install.gpu_environment). None
#   otherwise, and when that install fails (the CPU, as before).
def cuda_site(ctx) -> Path | None:
    if getattr(ctx, "compute", "local") != "local":
        return None
    from harness.entries import install

    try:
        env = install.gpu_environment(ctx.entry, ctx.install_dir, CUDA_LAYER)
    except install.InstallError as exc:
        print(f"its GPU layer could not be installed, so it runs on the CPU: {exc}",
              file=sys.stderr)
        return None
    found = install.venv_site_packages(env) if env is not None else []
    return found[0] if len(found) == 1 else None


# Returns: Its speak program (shim/haskap_kokoro_speak.py) as a module, for its settings'
#   parsing (it imports Kokoro only when it speaks), loaded once under a name of its own (its
#   dataclasses look their module up in sys.modules).
def _speak_module():
    name = "_haskap_kokoro_speak_settings"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, HERE / "shim" / "haskap_kokoro_speak.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[name]
            raise
    return sys.modules[name]


# Returns: The plan of ``text`` (its settings, lines and voices), or None for one the speak
#   program refuses (in its jail, with the reason).
def _plan_of(text: str):
    try:
        return _speak_module().parse(text)
    except ValueError:
        return None


# Returns: The folder of ``ctx.entry``'s optional data set ``name``: fetched into the data store
#   the first time (harness.entries.install.fetch_optional).
# Errors: InstallError when it cannot be fetched or is not the pinned one.
def _optional(ctx, name: str) -> Path:
    from harness.entries import install

    return (install.optional_ready(ctx.entry, name)
            or install.fetch_optional(ctx.entry, name)).resolve()


# Returns: The pinned UniDic's folder when ``text`` is to be read in Japanese through misaki's
#   G2P (language: ja, its text not phonemes) and its ja layer is installed: fetched into the
#   data store the first time (harness.entries.install.fetch_optional); else None (a text it
#   refuses is refused by the speak program, in its jail).
# Errors: InstallError when the dictionary cannot be fetched or is not the pinned one.
def unidic_for(ctx, text: str) -> Path | None:
    plan = _plan_of(text)
    if plan is None or plan.language != "ja" or plan.phonemes \
            or not any((ctx.install_dir / "envs" / n).is_dir() for n in JA_LAYERS):
        return None
    return _optional(ctx, UNIDIC) / UNIDIC_FOLDER


# Returns: The folder of its pinned Hebrew model, voices, config and G2P model when ``text`` is
#   to be read in Hebrew (language: he) for work its person says is non-commercial
#   (non-commercial: yes: the Hebrew model's SASPEECH terms) and its he layer is installed:
#   fetched the first time; else None (the speak program refuses it, in its jail, saying why).
# Errors: InstallError when a file cannot be fetched or is not the pinned one.
def hebrew_for(ctx, text: str) -> Path | None:
    plan = _plan_of(text)
    if plan is None or plan.language != "he" or not plan.noncommercial \
            or not (ctx.install_dir / "envs" / "he").is_dir():
        return None
    return _optional(ctx, HEBREW)


# Returns: (the v1.0 export, the v1.1-zh export) of the precision ``text`` asks for (model:
#   fp32 or fp16), the one it reads with fetched the first time; (None, None) for its default
#   int8 (its installation's), Hebrew (its own model) or a text it refuses. The v1.1-zh one
#   for Chinese and the v1.1-zh English voices, the v1.0 one otherwise (timed speech too);
#   the other None.
# Errors: InstallError when the file cannot be fetched or is not the pinned one.
def precision_for(ctx, text: str) -> tuple[Path | None, Path | None]:
    plan = _plan_of(text)
    if plan is None or plan.model == "int8" or plan.language == "he":
        return None, None
    (v10, v10_file), (zh, zh_file) = PRECISION_SETS[plan.model]
    if plan.on_zh:
        return None, _optional(ctx, zh) / zh_file
    return _optional(ctx, v10) / v10_file, None


# Returns: Why ``path`` is not a WAV file with sound in it, or "".
def wav_problem(path: Path) -> str:
    try:
        with wave.open(str(path), "rb") as w:
            frames, rate = w.getnframes(), w.getframerate()
    except (OSError, EOFError, wave.Error) as exc:
        return f"{AUDIO} is not a WAV file ({exc})"
    if path.is_symlink() or frames == 0 or rate <= 0:
        return f"{AUDIO} holds no sound"
    return ""


class _Runner:

    # Returns: The launch of the speak program on the task's text.
    # Errors: ValueError without a task, with an empty one, or without the pinned weights
    #   and voices in its installation.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        texts = ctx.inputs.get("texts")
        if task is None and texts is None:
            raise ValueError("Kokoro needs the text to read aloud (the task, or text files)")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        if texts is not None:
            # Text files to read aloud (its "texts" input, or the person's Library files as
            # them: harness.entries.run), each in turn after the task's own words or settings.
            parts = [f.read_text(encoding="utf-8", errors="replace")
                     for f in sorted(Path(texts).rglob("*"))
                     if f.is_file() and not f.is_symlink()
                     and f.suffix.lower() in (".txt", ".md", ".markdown")]
            text = "\n\n".join(x.strip() for x in (text, *parts) if x.strip())
        if not text.strip():
            raise ValueError("the text to read aloud is empty")
        why = pinned_files.problem(ctx.entry, ctx.install_dir, MODEL, VOICES)
        if why:
            raise ValueError(why)
        given = ctx.scratch / "text.txt"
        given.write_text(text, encoding="utf-8")
        unidic = unidic_for(ctx, text)
        hebrew = hebrew_for(ctx, text)
        model, zh_model = precision_for(ctx, text)
        site = cuda_site(ctx)
        gpu = site is not None
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        argv = (str(python), "-m", "haskap_kokoro_speak", "--text-file", str(given),
                "--model", str(model or pinned_files.path_of(ctx.entry, ctx.install_dir, MODEL)),
                "--voices", str(pinned_files.path_of(ctx.entry, ctx.install_dir, VOICES)),
                "--audio", str(ctx.outputs_dir / AUDIO),
                "--summary", str(ctx.outputs_dir / SUMMARY),
                *(("--zh-model", str(zh_model or pinned_files.path_of(ctx.entry, ctx.install_dir,
                                                                      ZH_MODEL)),
                   "--zh-voices", str(pinned_files.path_of(ctx.entry, ctx.install_dir, ZH_VOICES)),
                   "--zh-config", str(pinned_files.path_of(ctx.entry, ctx.install_dir, ZH_CONFIG)))
                  if not pinned_files.problem(ctx.entry, ctx.install_dir, ZH_MODEL, ZH_VOICES,
                                              ZH_CONFIG) else ()),
                *(("--unidic", str(unidic)) if unidic is not None else ()),
                *(("--hebrew", str(hebrew)) if hebrew is not None else ()),
                *(("--cuda",) if gpu else ()))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "PYTHONPATH": str(HERE / "shim"), "DO_NOT_TRACK": "1",
            # The CPU only, as kokoro-onnx documents (ONNX_PROVIDER).
            "ONNX_PROVIDER": "CPUExecutionProvider",
        }
        if gpu:
            # Its NVIDIA GPU: the cuda layer's onnxruntime-gpu found before the main
            # environment's CPU build (the layer holds only what that lacks; its Chinese,
            # Japanese and Hebrew layers are still found after it), and no ONNX_PROVIDER, so
            # kokoro-onnx uses every provider onnxruntime-gpu has (session.resolve_providers),
            # as kokoro-onnx[gpu] does: CUDA first, the CPU for the rest. The speak program
            # loads the layer's CUDA and cuDNN libraries first (--cuda: onnxruntime's
            # preload_dlls, how its cuda and cudnn extras are used).
            env["PYTHONPATH"] = os.pathsep.join([str(HERE / "shim"), str(site)])
            del env["ONNX_PROVIDER"]
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, HERE / "shim", *((interpreter,) if interpreter else ()),
              *((Path(texts),) if texts is not None else ()),
              *(p for p in (unidic, hebrew, model and model.parent,
                            zh_model and zh_model.parent) if p is not None)]
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when it exited 0, wrote a WAV with sound in it and a summary;
    #   failed when the text or a setting was refused (exit 2) or otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 2:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="Kokoro refused the text or one of its settings.")
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Kokoro exited with status {returncode}.")
        why = wav_problem(ctx.outputs_dir / AUDIO)
        if why:
            return Outcome(status="failed", outputs=outputs, problems=(why,),
                           detail="Kokoro did not write its speech.")
        summary = next((o for o in outputs if o.name == "summary"), None)
        try:
            data = json.loads(summary.path.read_text(encoding="utf-8")) if summary else {}
        except (OSError, ValueError):
            data = {}
        voices = sorted({r.get("voice") for r in data.get("lines") or ()} - {None})
        on = "an NVIDIA GPU" if "CUDAExecutionProvider" in (data.get("providers") or ()) \
            else "the CPU"
        return Outcome(status="completed", outputs=outputs,
                       detail=f"Kokoro read the text aloud into {AUDIO} "
                              f"({data.get('duration_s', '?')} s, "
                              f"{len(voices)} voice(s): {', '.join(voices)}; on {on}).")


RUNNER = _Runner()
