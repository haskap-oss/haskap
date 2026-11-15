# adapters/kokoro_onnx_adapter/runner.py
# Purpose: How Haskap starts Kokoro TTS (kokoro-onnx, unmodified, built from its pinned source
#   into its pinned installation, driven through its documented Python API by
#   shim/haskap_kokoro_speak.py) and reads how it ended. It calls no model and is given no
#   grant: it reads the task's text aloud on the CPU with the pinned Kokoro-82M weights and
#   voices in its installation (its manifest's install.data, fetched and checked when it is
#   installed), and writes speech.wav (kind audio) and a summary of who said what, when
#   (speech.json) into its outputs folder. Its jail has no network and no workspace.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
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
        if task is None:
            raise ValueError("Kokoro needs the text to read aloud (the task)")
        text = Path(task).read_text(encoding="utf-8")
        if not text.strip():
            raise ValueError("the text to read aloud is empty")
        why = pinned_files.problem(ctx.entry, ctx.install_dir, MODEL, VOICES)
        if why:
            raise ValueError(why)
        given = ctx.scratch / "text.txt"
        given.write_text(text, encoding="utf-8")
        python = ctx.install_dir / "venv" / "bin" / "python"
        argv = (str(python), "-m", "haskap_kokoro_speak", "--text-file", str(given),
                "--model", str(pinned_files.path_of(ctx.entry, ctx.install_dir, MODEL)),
                "--voices", str(pinned_files.path_of(ctx.entry, ctx.install_dir, VOICES)),
                "--audio", str(ctx.outputs_dir / AUDIO),
                "--summary", str(ctx.outputs_dir / SUMMARY))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "PYTHONPATH": str(HERE / "shim"), "DO_NOT_TRACK": "1",
            # The CPU only, as kokoro-onnx documents (ONNX_PROVIDER).
            "ONNX_PROVIDER": "CPUExecutionProvider",
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, HERE / "shim", *((interpreter,) if interpreter else ())]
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
        return Outcome(status="completed", outputs=outputs,
                       detail=f"Kokoro read the text aloud into {AUDIO} "
                              f"({data.get('duration_s', '?')} s, "
                              f"{len(voices)} voice(s): {', '.join(voices)}).")


RUNNER = _Runner()
