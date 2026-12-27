# adapters/auto_editor_adapter/runner.py
# Purpose: How Haskap starts auto-editor as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: the one video, audio file or exported timeline given (.v3, Premiere/Resolve .xml,
#   .fcpxml, .edl: it re-renders the timeline), read-only; the edited media written to the
#   outputs folder (edited.mp4, the audio's own format, or the container an "output:" line
#   names, as edited.<ext>); nothing opened afterwards; no
#   progress bar; the settings the task names (margin, edit, silent speed), each checked to be
#   a value and never an option; an "export:" line its timeline export for an editor
#   (premiere, resolve, final-cut-pro, shotcut, kdenlive, premiere-otio, edl, clip-sequence,
#   v1, v3: edited.xml, .fcpxml, .mlt, .kdenlive, .otio, .edl...), and "auto-editor:" lines
#   any other of its options (--when-active, --smooth, --cut-out, --add-in, --set-speed,
#   --video-codec, --audio-bitrate, -res, -fps, -ar, -anorm, -vn, -an, -sn, --scale,
#   --background, --mix-audio-streams...), each as it takes them; its output is the run's. A
#   "url:" line names a video or audio by its address, which auto-editor itself downloads with
#   yt-dlp (its URL input), fetched with Deno and FFmpeg into Haskap's data store the first time
#   (install.optional_data link-*); a run whose task names none has no network at all.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import os
import re
from dataclasses import replace
from pathlib import Path

from adapters._shared import said, scanner
from adapters._shared.jail_path import jail_path
from harness.entries.contract import Outcome

OUTPUT = "edited.mp4"
VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v"})
AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac"})
# The containers and types an "output:" line may name for the edited media (as "edited.<ext>"):
# any video or audio container it writes, or an animated GIF.
OUTPUT_SUFFIXES = VIDEO_SUFFIXES | AUDIO_SUFFIXES | frozenset({".gif"})
# Exported timelines auto-editor re-renders or converts as its input (src/conductor.nim): its
# own v1/v3, Premiere and Resolve XML, Final Cut's and an EDL. The generic .json and .xml are
# taken only when named as the single media input, not found by scanning a folder.
TIMELINE_SUFFIXES = frozenset({".v1", ".v2", ".v3", ".json", ".xml", ".fcpxml", ".fcpxmld",
                               ".edl", ".otio", ".mlt", ".kdenlive"})
SCAN_TIMELINE = TIMELINE_SUFFIXES - {".json", ".xml"}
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
           "--export-to-kdenlive", "--temp-dir", "--player", "--yt-dlp-location")
# yt-dlp's options its --yt-dlp-extras may not give: those that run a program or code of
# their own, or read more options from elsewhere (yt-dlp takes any of them shortened too).
YT_DLP_REFUSED = ("--exec", "--exec-before-download", "--netrc-cmd", "--downloader",
                  "--external-downloader", "--use-postprocessor", "--plugin-dirs",
                  "--config-locations", "--alias", "--ffmpeg-location", "--js-runtimes",
                  "--remote-components", "--update-to")
# The way out's address in the jail (harness.entries.broker.PROXY_PORT), for yt-dlp.
WAY_OUT = "http://127.0.0.1:18080"
# Each setting the task may name: its option, and the form its value must have (letters,
# digits and the punctuation its own syntax uses; never a leading "-", so never an option).
SETTINGS = {
    "margin": ("--margin", re.compile(r"[0-9][0-9.]*(?:s|sec|ms)?(?:,[0-9][0-9.]*(?:s|sec|ms)?)?")),
    "edit": ("--edit", re.compile(r"[a-z(][a-zA-Z0-9:=.,%()\- ]{0,120}")),
    "silent-speed": ("--when-inactive", re.compile(r"[0-9]+(?:\.[0-9]+)?")),
}


# Returns: Whether a line of the task is words, not a setting: a sentence, or what an earlier
#   step noted. "speed: 2" and "margin 0.2s" are not: each reads as a setting written wrong.
def _words(line: str) -> bool:
    name, sep, value = line.partition(":")
    if not sep:
        return line.split()[0].lower() not in SETTINGS or len(line.split()) > 2
    return name.strip().lower() not in SETTINGS and (
        re.fullmatch(r"[a-z-]+", name.strip()) is None or len(value.split()) != 1)


# Returns: [(option, value), ...] from the task's settings lines ("name: value"), in the
#   order given; its other words are passed over.
# Errors: ValueError naming a setting it does not take, or a value of the wrong form.
def settings(text: str) -> list[tuple[str, str]]:
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition(":")
        name, value = name.strip().lower(), value.strip()
        if sep and name in ("export", "auto-editor", "output", "url"):
            continue
        if _words(line):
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


# Returns: (the lines its jail says as the edit starts, those it says once it ended well), for its
#   graph (adapters/_shared/said.py; its manifest's signals): what its edit: setting measures
#   (the audio's loudness unless it says otherwise), then what every edit goes through. An
#   exported timeline (``src``) is only rendered: it was measured and cut before.
def steps_said(src: Path, chosen: list[tuple[str, str]], more: list[str]) -> tuple[list, list]:
    done = ["auto-editor wrote the edited file"]
    if src.suffix.lower() in SCAN_TIMELINE:
        return [], done
    given = [v for o, v in chosen if o == "--edit"] + [
        (a.split("=", 1)[1:] or more[i + 1:i + 2] or [""])[0] for i, a in enumerate(more)
        if a.split("=", 1)[0] in ("--edit", "-e")]
    edit = (given or ["audio"])[-1].lower()
    return ([f"auto-editor measures {what}" for how, what in (
        ("audio", "the loudness"), ("motion", "the motion")) if how in edit],
        ["auto-editor kept a margin around each part that stays",
         "auto-editor cut the quiet parts", *done])


# Returns: The media to edit, in order: the media input (a file, or a folder's videos, else its
#   audio files), else the working copy's; several are joined into one edit, as its own
#   command line joins the files it is given.
# Errors: ValueError when there is none.
def media(ctx) -> list[Path]:
    given = ctx.inputs.get("media")
    # A single file named outright (any video, audio or exported timeline) is edited as given.
    if given is not None and Path(given).is_file():
        return [Path(given)]
    folder = Path(given) if given is not None else ctx.workspace
    found = sorted(p for p in folder.rglob("*") if p.is_file()
                   and p.suffix.lower() in VIDEO_SUFFIXES | AUDIO_SUFFIXES | SCAN_TIMELINE
                   and not p.is_symlink())
    videos = [p for p in found if p.suffix.lower() in VIDEO_SUFFIXES]
    audios = [p for p in found if p.suffix.lower() in AUDIO_SUFFIXES]
    # A timeline is a fallback, only when there is no media of its own to edit beside it.
    found = videos or audios or [p for p in found if p.suffix.lower() in SCAN_TIMELINE]
    if not found:
        raise ValueError("auto-editor edits videos (MP4, MOV, MKV or WebM), audio files, or an "
                         "exported timeline (.v3, .xml, .fcpxml, .edl); none was given")
    return found


# Returns: The addresses the task's "url:" lines name, in order.
# Errors: ValueError for one that is not an http:// or https:// address.
def urls(text: str) -> list[str]:
    found = re.findall(r"^\s*url\s*:[ \t]*(\S+)[ \t]*$", text, re.MULTILINE | re.IGNORECASE)
    if bad := [u for u in found if not re.match(r"https?://[^/\s]+", u)]:
        raise ValueError(f"a url: line is an http:// or https:// address, not {bad[0][:80]!r}")
    return found


# Returns: (its options, environment, the folder to read) for auto-editor's download of an
#   address: the pinned yt-dlp, fetched with Deno (YouTube's player code) and FFmpeg (joins
#   the picture and the sound) into Haskap's data store the first time, reaching the public
#   web through the run's one way out. ``more``: the options the task gives; its own
#   --yt-dlp-extras come last, so the person's own win.
# Errors: ValueError for a computer they are not pinned for, or an extra option refused.
def link_tools(ctx, more: list[str]) -> tuple[list[str], dict[str, str], Path]:
    from harness.entries import install

    name = f"link-{install.platform_key()}"
    if name not in ctx.entry.manifest.install.optional_data:
        raise ValueError("auto-editor's download of a video by its address is not pinned for "
                         "this computer")
    folder = install.optional_ready(ctx.entry, name) or install.fetch_optional(ctx.entry, name)
    extras: list[str] = []
    for i, a in enumerate(more):
        if a.split("=", 1)[0] == "--yt-dlp-extras":
            extras += (a.split("=", 1)[1] if "=" in a else "".join(more[i + 1:i + 2])).split()
    for a in extras:
        flag = a.split("=", 1)[0]
        if len(flag) > 3 and any(r.startswith(flag) for r in YT_DLP_REFUSED):
            raise ValueError(f"--yt-dlp-extras gives {flag}, which Haskap does not run")
    program = next(p for p in sorted((folder / "yt-dlp").glob("yt-dlp*")) if p.is_file())
    ways = {v: WAY_OUT for v in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
    path = os.pathsep.join([str(folder / "deno"), str(folder / "ffmpeg"), jail_path(git=True)])
    # (A site's plain file is one format with both picture and sound, which auto-editor's own
    # "bestvideo+bestaudio" does not take: "best" beside it.)
    own = [] if any(a in ("-f", "--format") for a in extras) else \
        ["-f", "bestvideo+bestaudio/best"]
    return (["--yt-dlp-location", str(program),
             "--yt-dlp-extras", " ".join([*own, *extras])], {**ways, "PATH": path}, folder)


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
                       and p.suffix.lower() in VIDEO_SUFFIXES | AUDIO_SUFFIXES | SCAN_TIMELINE
                       and not p.is_symlink())
    videos = [p for p in found if p.suffix.lower() in VIDEO_SUFFIXES | TIMELINE_SUFFIXES]
    found = videos or [p for p in found if p.suffix.lower() in AUDIO_SUFFIXES]
    if len(found) != 1:
        raise ValueError("auto-editor edits one video (MP4, MOV, MKV or WebM), audio file or "
                         "exported timeline; "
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
        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        links = urls(text)
        # (With an address, only files given beside it are edited too, not the working copy's.)
        files = media(ctx) if not links or ctx.inputs.get("media") is not None else []
        src = files[0] if files else Path("link.mp4")
        chosen = settings(text)
        m = re.search(r"^\s*export:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
        export = m.group(1).lower() if m else ""
        kind = export.split(":", 1)[0]
        if export and kind not in EXPORTS:
            raise ValueError(f"auto-editor exports {', '.join(EXPORTS)}, not {kind!r}")
        # The container and type of the edited media: an "output:" line names its extension
        # (a video or audio container, or a GIF), else the audio's own, else MP4 for a video.
        o = re.search(r"^\s*output:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
        out_ext = "." + o.group(1).strip().lower().rsplit(".", 1)[-1] if o else ""
        if out_ext and out_ext not in OUTPUT_SUFFIXES:
            raise ValueError(f"output: names a container it writes ({', '.join(sorted(s[1:] for s in OUTPUT_SUFFIXES))})")
        if export:
            # Its timeline for an editor, by the extension its export writes; a clip sequence
            # is a folder of clips.
            out = ctx.outputs_dir / (f"edited{EXPORTS[kind]}" if EXPORTS[kind] else "edited")
        elif out_ext:
            out = ctx.outputs_dir / f"edited{out_ext}"
        else:
            audio = src.suffix.lower() in AUDIO_SUFFIXES
            out = ctx.outputs_dir / (f"edited{src.suffix.lower()}" if audio else OUTPUT)
        argv = [scanner.program(ctx), *(str(p) for p in files), *links, "--no-open",
                "--progress", "none",
                *(("--export", export) if export else ()), "-o", str(out)]
        for option, value in chosen:
            argv += [option, value]
        more = scanner.task_options(ctx, "auto-editor", REFUSED)
        argv += more
        ro = list(dict.fromkeys(p.parent for p in files if not p.is_relative_to(ctx.workspace)))
        env, before, after = {}, *steps_said(src, chosen, more)
        if links:
            options, env, folder = link_tools(ctx, more)
            argv += options
            ro.append(folder)
            before = [f"auto-editor downloads {', '.join(links)[:200]}", *before]
        plan = scanner.plan(ctx, argv, _env(ctx, **env), ro=ro, chdir=ctx.scratch)
        # With no address named, it is given no network at all.
        return said.plan(replace(plan, offline=not links), before, after)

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
        return said.plan(scanner.plan(ctx, argv, env, ro=ro, chdir=ctx.scratch),
                         ["auto-editor reads your media"])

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
        return said.plan(scanner.plan(ctx, argv, env, ro=ro, chdir=ctx.scratch),
                         ["Whisper writes down what is said"])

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
