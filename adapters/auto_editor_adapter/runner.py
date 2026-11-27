# adapters/auto_editor_adapter/runner.py
# Purpose: How Haskap starts auto-editor as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: the one video or audio file given, read-only; the edited media written to the
#   outputs folder (edited.mp4, or the audio's own format); nothing opened afterwards; no
#   progress bar; the settings the task names (margin, edit, silent speed), each checked to be
#   a value and never an option; an "export:" line its timeline export for an editor
#   (premiere, resolve, final-cut-pro, shotcut, kdenlive, premiere-otio, edl, clip-sequence,
#   v1, v3: edited.xml, .fcpxml, .mlt, .kdenlive, .otio, .edl...), and "auto-editor:" lines
#   any other of its options (--when-active, --smooth, --cut-out, --add-in, --set-speed,
#   --video-codec, --audio-bitrate, -res, -fps, -ar, -anorm, -vn, -an, -sn, --scale,
#   --background, --mix-audio-streams...), each as it takes them; its output is the run's.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

OUTPUT = "edited.mp4"
VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v"})
AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac"})
# Its exports for an editor (src/conductor.nim, parseExportString) and the file each writes.
EXPORTS = {"premiere": ".xml", "resolve-fcp7": ".xml", "final-cut-pro": ".fcpxml",
           "resolve": ".fcpxml", "shotcut": ".mlt", "kdenlive": ".kdenlive",
           "premiere-otio": ".otio", "edl": ".edl", "v1": ".json", "v3": ".v3",
           "clip-sequence": ""}
# Its options an "auto-editor:" line may not give: the run's output and what it opens.
REFUSED = ("-o", "--output", "--output-file", "--open", "--progress", "--export", "-ex",
           "-k", "--license-key",
           "-exp", "-exr", "-exf", "-exs", "-exk", "--export-to-premiere",
           "--export-to-resolve", "--export-to-final-cut-pro", "--export-to-shotcut",
           "--export-to-kdenlive", "--temp-dir", "--player")
# Each setting the task may name: its option, and the form its value must have (letters,
# digits and the punctuation its own syntax uses; never a leading "-", so never an option).
SETTINGS = {
    "margin": ("--margin", re.compile(r"[0-9][0-9.]*(?:s|sec|ms)?(?:,[0-9][0-9.]*(?:s|sec|ms)?)?")),
    "edit": ("--edit", re.compile(r"[a-z(][a-zA-Z0-9:=.,%()\- ]{0,120}")),
    "silent-speed": ("--when-inactive", re.compile(r"[0-9]+(?:\.[0-9]+)?")),
}


# Returns: [(option, value), ...] from the task's settings lines ("name: value"), in the
#   order given.
# Errors: ValueError naming a setting it does not take, or a value of the wrong form.
def settings(text: str) -> list[tuple[str, str]]:
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition(":")
        name, value = name.strip().lower(), value.strip()
        if sep and name in ("export", "auto-editor"):
            continue
        if not sep or name not in SETTINGS:
            raise ValueError(f"auto-editor takes the settings {', '.join(SETTINGS)}, export: "
                             f"and auto-editor: (one per line, as 'name: value'); not "
                             f"{line[:80]!r}")
        option, form = SETTINGS[name]
        if not form.fullmatch(value):
            raise ValueError(f"{name}: {value[:80]!r} is not a value it takes")
        out.append((option, f"speed:{value}" if name == "silent-speed" else value))
    return out


# Returns: The media to edit, in order: the media input (a file, or a folder's videos, else its
#   audio files), else the working copy's; several are joined into one edit, as its own
#   command line joins the files it is given.
# Errors: ValueError when there is none.
def media(ctx) -> list[Path]:
    given = ctx.inputs.get("media")
    if given is not None and Path(given).is_file():
        return [Path(given)]
    folder = Path(given) if given is not None else ctx.workspace
    found = sorted(p for p in folder.rglob("*") if p.is_file()
                   and p.suffix.lower() in VIDEO_SUFFIXES | AUDIO_SUFFIXES
                   and not p.is_symlink())
    videos = [p for p in found if p.suffix.lower() in VIDEO_SUFFIXES]
    found = videos or [p for p in found if p.suffix.lower() in AUDIO_SUFFIXES]
    if not found:
        raise ValueError("auto-editor edits videos (MP4, MOV, MKV or WebM) or audio files; "
                         "none was given")
    return found


# Its own commands the inspect entry point runs (its cli.nim: info, levels, desc, subdump),
# each one's output kept as <command>.txt (info as JSON).
COMMANDS = ("info", "levels", "desc", "subdump")
# Its whisper's ggml models (install.optional_data, fetched the first time a task asks for one).
WHISPER = ("tiny", "base", "small", "medium", "large-v3-turbo")
WHISPER_FORMATS = {"text": ".txt", "srt": ".srt", "json": ".json"}
WHISPER_REFUSED = ("-o", "--output", "-f", "--format")


# Returns: The one video to edit: the media input (a file, or a folder holding exactly one
#   video), else the one video in the working copy.
# Errors: ValueError when there is none, or more than one.
def video(ctx) -> Path:
    given = ctx.inputs.get("media")
    if given is not None and Path(given).is_file():
        found = [Path(given)]
    else:
        folder = Path(given) if given is not None else ctx.workspace
        found = sorted(p for p in folder.rglob("*") if p.is_file()
                       and p.suffix.lower() in VIDEO_SUFFIXES | AUDIO_SUFFIXES
                       and not p.is_symlink())
    videos = [p for p in found if p.suffix.lower() in VIDEO_SUFFIXES]
    found = videos or [p for p in found if p.suffix.lower() in AUDIO_SUFFIXES]
    if len(found) != 1:
        raise ValueError("auto-editor edits one video (MP4, MOV, MKV or WebM) or audio file; "
                         + (f"{len(found)} were given" if found else "none was given"))
    return found[0]


# Returns: Its environment: scanner's, with the person's own licence key (its AE_PRIVATE_LK)
#   when its account is connected, for its paid features.
def _env(ctx, **more) -> dict[str, str]:
    from harness.entries import accounts

    key = accounts.env_for(ctx.entry.manifest).get("AE_PRIVATE_LK", "")
    return {**scanner.env(ctx, **more), **({"AE_PRIVATE_LK": key} if key else {})}


class _Runner:

    def prepare(self, ctx):
        point = getattr(getattr(ctx, "entry_point", None), "id", "cut-silence")
        if point == "inspect":
            return self._inspect(ctx)
        if point == "transcribe":
            return self._transcribe(ctx)
        files = media(ctx)
        src = files[0]
        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        chosen = settings(text)
        m = re.search(r"^\s*export:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
        export = m.group(1).lower() if m else ""
        kind = export.split(":", 1)[0]
        if export and kind not in EXPORTS:
            raise ValueError(f"auto-editor exports {', '.join(EXPORTS)}, not {kind!r}")
        if export:
            # Its timeline for an editor, by the extension its export writes; a clip sequence
            # is a folder of clips.
            out = ctx.outputs_dir / (f"edited{EXPORTS[kind]}" if EXPORTS[kind] else "edited")
        else:
            audio = src.suffix.lower() in AUDIO_SUFFIXES
            out = ctx.outputs_dir / (f"edited{src.suffix.lower()}" if audio else OUTPUT)
        argv = [scanner.program(ctx), *(str(p) for p in files), "--no-open", "--progress", "none",
                *(("--export", export) if export else ()), "-o", str(out)]
        for option, value in chosen:
            argv += [option, value]
        argv += scanner.task_options(ctx, "auto-editor", REFUSED)
        ro = list(dict.fromkeys(p.parent for p in files if not p.is_relative_to(ctx.workspace)))
        return scanner.plan(ctx, argv, _env(ctx), ro=ro, chdir=ctx.scratch)

    # Returns: The launch of one of its own commands (COMMANDS: "command: levels", info by
    #   default) on each of the media given, its output kept as <command>.txt (info.json).
    def _inspect(self, ctx):
        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        m = re.search(r"^\s*command:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
        command = (m.group(1).lower() if m else "info")
        if command not in COMMANDS:
            raise ValueError(f"command: is one of {', '.join(COMMANDS)}")
        files = media(ctx)
        out = ctx.outputs_dir / (f"{command}.json" if command == "info" else f"{command}.txt")
        inner = [scanner.program(ctx), command, *(str(p) for p in files),
                 *(("--json",) if command == "info" else ()),
                 *scanner.task_options(ctx, "auto-editor", ("-o", "--output"))]
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_OUT"', "sh", *inner]
        env = {**_env(ctx), "HASKAP_OUT": str(out)}
        ro = list(dict.fromkeys(p.parent for p in files if not p.is_relative_to(ctx.workspace)))
        return scanner.plan(ctx, argv, env, ro=ro, chdir=ctx.scratch)

    # Returns: The launch of its whisper on the media given (each in turn), with the ggml model
    #   a "model:" line names (base by default), fetched into Haskap's data store the first time
    #   (install.optional_data), its transcript as transcript-<n>.<format> ("format: srt").
    def _transcribe(self, ctx):
        from harness.entries import install

        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        m = re.search(r"^\s*model:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
        size = m.group(1).lower() if m else "base"
        if size not in WHISPER:
            raise ValueError(f"model: is one of its whisper models ({', '.join(WHISPER)})")
        f = re.search(r"^\s*format:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
        fmt = f.group(1).lower() if f else "srt"
        if fmt not in WHISPER_FORMATS:
            raise ValueError("format: is text, srt or json")
        name = f"whisper-{size}"
        folder = install.optional_ready(ctx.entry, name) or install.fetch_optional(ctx.entry,
                                                                                    name)
        model = next(folder.rglob("*.bin"))
        files = media(ctx)
        options = scanner.task_options(ctx, "whisper", WHISPER_REFUSED)
        import shlex

        # Its whisper takes one file: once for each, in order, stopping at the first that fails.
        program = str(scanner.program(ctx))
        script = " && ".join(shlex.join([
            program, "whisper", str(p), str(model), "-f", fmt,
            "-o", str(ctx.outputs_dir / f"transcript-{n}{WHISPER_FORMATS[fmt]}"), *options])
            for n, p in enumerate(files, 1))
        argv = ["/bin/sh", "-c", script]
        env = _env(ctx)
        ro = [folder, *dict.fromkeys(p.parent for p in files
                                     if not p.is_relative_to(ctx.workspace))]
        return scanner.plan(ctx, argv, env, ro=ro, chdir=ctx.scratch)

    def interpret(self, ctx, returncode, outputs, problems):
        point = getattr(getattr(ctx, "entry_point", None), "id", "cut-silence")
        if point in ("inspect", "transcribe"):
            made = sorted(p.name for p in ctx.outputs_dir.iterdir() if p.is_file()
                          and (p.name.startswith("transcript-") or p.stem in COMMANDS))
            if returncode == 0 and not problems and made:
                return Outcome(status="completed", outputs=outputs,
                               detail=f"auto-editor wrote {', '.join(made)}.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"auto-editor's {point} exited with status {returncode}.")
        if returncode != 0:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"auto-editor exited with status {returncode}.")
        if problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="auto-editor ran but its edited video is not usable.")
        made = sorted(p for p in ctx.outputs_dir.glob("edited*"))
        if not made:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="auto-editor ran but wrote no edit.")
        size = sum(p.stat().st_size for p in made if p.is_file())
        return Outcome(status="completed", outputs=outputs,
                       detail=f"auto-editor wrote {made[0].name} ({size:,} bytes).")


RUNNER = _Runner()
