# harness/voice/runtime.py
# Purpose: Finds the installed speech engine and model of voice input, and the owner's own model, and says whether they are ready.
# Used by: harness.voice.install, harness.voice.transcribe, harness.voice.route, tests/voice/.
#
# config/toolchains.yaml pins voice input (section voice): the engine's wheels by sha256 in
# config/voice/requirements.txt, and each model file by its Hugging Face URL at a fixed
# revision, its size and its sha256. harness.voice.install puts them into
# install_root()/voice-<digest>/ (engine/, model/, check/), where digest covers the section, the
# requirement file and the licence policy, so any change of a pin makes a new folder. A folder
# counts only when its .haskap-sha256 marker equals the digest (the installer writes it last,
# after a confined self-check transcription of the pinned check clip). Nothing here updates
# itself: a new engine or model is a change of the pins, installed again.
#
# Which model is the default (installed with the engine, and what a chosen model falls back to) is
# a fact of this installation (``default_id``): the one installed here keeps being it, across
# changes of the pins too; with none installed, a person who chose a model before keeps the one
# the section names (voice.model), and a fresh computer gets the lightest model pinned, by the
# size of its files (``lightest``). declared() is the section as that default has it, so every
# reader of it (the installer, the list in Settings, the fallback) has the same one.
#
# The owner's own model (a fine-tune, exported to sherpa-onnx's Whisper format: an encoder, a
# decoder and tokens.txt) is named in <config_dir>/voice-model.json: each file's local path and
# its sha256. It is used instead of the pinned model only when every file is present and its
# digest matches (checked once per file size and modification time).

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import toolchains
from harness.ui.words import tr

PREFIX = "voice-"
# Changes when the installed folder's layout changes (a new folder then).
LAYOUT = 1
INFO = "runtime.json"
ENGINE = "engine"
MODEL = "model"
CHECK = "check"
OWNER_FILE = "voice-model.json"
INSTALL_HINT = "./setup.sh install voice"
# What a person of the no-VM Mac app is told instead: it has no ./setup.sh; its Tools
# (harness.runtime.app_install) install voice input.
MAC_APP_NOTE = "install it with Voice input's Install button in Settings > System > Tools"


# Returns: How to install voice input here, said in a sentence after what is missing: the
#   command on a checkout; on the no-VM Mac app (harness.desktop_host) its Tools; behind the
#   Linux desktop app (or Windows' container), which has no shell to run the command in, the
#   app's own step (desktop_host.say), whose installer puts voice input in with every size.
#   ``when``: "first", "again", or "model" (to install the engine and model, about ``mb`` MB);
#   the command's sentence is in the person's language.
def how_to_install(when: str = "", mb: int = 0) -> str:
    from harness import desktop_host

    if _mac_app():
        return MAC_APP_NOTE[:1].upper() + MAC_APP_NOTE[1:] + "."
    linux = (tr("Run {command} first.", command=INSTALL_HINT) if when == "first"
             else tr("Run {command} again.", command=INSTALL_HINT) if when == "again"
             else tr("Run {command} to install the speech engine and model (about {mb} MB, "
                     "nothing is sent anywhere when you talk).", command=INSTALL_HINT, mb=mb)
             if when == "model" else tr("Run {command}.", command=INSTALL_HINT))
    return desktop_host.say(linux, "install")


# Returns: How to install voice input here as a clause that follows "; " or "(": the command
#   (``run ./setup.sh install voice``) on a checkout, else what how_to_install says, in lower case.
def install_clause() -> str:
    from harness import desktop_host

    if _mac_app():
        return MAC_APP_NOTE
    kind = desktop_host.kind()
    return desktop_host.ACTIONS[kind]["install"] if kind else f"run {INSTALL_HINT}"


# Returns: Whether this backend runs behind the no-VM Mac app (harness.desktop_host).
def _mac_app() -> bool:
    from harness import desktop_host

    return desktop_host.kind() == desktop_host.NATIVE_MACOS


# Returns: Whether this backend runs behind any desktop app (harness.desktop_host), where the
#   person has no shell to run INSTALL_HINT in.
def _desktop_app() -> bool:
    from harness import desktop_host

    return desktop_host.kind() is not None


# The parts a Whisper model in sherpa-onnx's format has.
PARTS = ("encoder", "decoder", "tokens")
# The parts of each kind of model the engine loads: Whisper, and NVIDIA's NeMo transducers
# (Parakeet TDT), which add a joiner.
KIND_PARTS = {"whisper": PARTS, "nemo_transducer": ("encoder", "decoder", "joiner", "tokens")}
# The memory one transcription may use (MB, the engine's address space) when a model's pin
# names none.
MEMORY_MB = 4096
# The engine's wheels (config/voice/requirements.txt): each system and machine it is built for,
# and the Python. A Linux without glibc has none.
WHEELS = {("linux", "x86_64"), ("linux", "aarch64"), ("darwin", "x86_64"), ("darwin", "arm64"),
          ("win32", "amd64")}
PYTHON = (3, 12)
# The disk space the engine takes once installed, with the check clip, measured on 2026-11-24
# (Linux on x86-64, du of engine/ and check/ in an installation made by this installer). The
# last term is the Smart Turn runtime (onnxruntime 1.23.2 and numpy, config/voice
# /requirements.txt), installed into engine/ on every computer the speech engine runs on
# (runtime.WHEELS), so it is part of the size everywhere the voice call runs.
ENGINE_BYTES = 45_903_872 + 212_992 + 4_096 + 102_381_236
# The memory a computer needs (MB in all) for voice input: a clip of two minutes takes the engine
# and Whisper tiny 486 MB at most, and Whisper base 701 MB (peak resident, measured 2026-11-24). A
# model's memory_mb is a limit on its process's address space, not memory the computer must have.
COMPUTER_MB = 2048


# A model the engine can load: its files, its kind, its name, licence and where it came from.
# id is its pin's name in config/toolchains.yaml (voice.model is "whisper-base"; voice.choices
# the others; "" for the owner's own model); memory_mb what one transcription may use.
@dataclass(frozen=True)
class Model:
    name: str
    encoder: Path
    decoder: Path
    tokens: Path
    licence: str = ""
    source: str = ""
    owner: bool = False
    kind: str = "whisper"
    joiner: Path | None = None
    id: str = ""
    memory_mb: int = MEMORY_MB

    # Returns: The model's files (encoder, decoder, the joiner when it has one, tokens).
    def files(self) -> tuple[Path, ...]:
        return tuple(p for p in (self.encoder, self.decoder, self.joiner, self.tokens)
                     if p is not None)


# One installed voice folder: the engine's import folder, the pinned model, the check clip.
@dataclass(frozen=True)
class Runtime:
    home: Path
    engine: Path
    model: Model
    check: Path
    versions: dict = field(default_factory=dict)


# The owner's model file is unusable: unreadable, incomplete or not the files it names.
class OwnerModelError(ValueError):
    pass


# Returns: The voice section of config/toolchains.yaml as it is written ({} when none).
def section() -> dict:
    return toolchains.declared().get("voice") or {}


# Returns: The voice section with this installation's default model (default_id) as its "model"
#   and the other pinned models as its "choices" ({} when none): what is installed, listed and
#   fallen back to.
def declared() -> dict:
    raw = section()
    return with_default(raw, default_id(raw)) if raw.get("model") else raw


# Returns: The section's models by id: the one it names (voice.model), then its choices.
def _models(raw: dict) -> dict[str, dict]:
    model = raw.get("model") or {}
    out = {str(model.get("id") or ""): model}
    for cid, m in (raw.get("choices") or {}).items():
        if isinstance(m, dict):
            out.setdefault(str(cid), m)
    return out


# Returns: Section ``raw`` with model ``cid`` as its "model" and the others as its "choices", in
#   their order (raw itself when it is its model, or pins none of that id). The check clip is in
#   the repository of the section's own model: its source and revision go with it.
def with_default(raw: dict, cid: str) -> dict:
    models = _models(raw)
    if cid not in models or models[cid] is raw.get("model"):
        return raw
    rest = {i: {k: v for k, v in m.items() if k != "id"} for i, m in models.items() if i != cid}
    named = raw.get("model") or {}
    clip = {**{k: named.get(k) for k in ("source", "revision")}, **(raw.get("check") or {})}
    return {**raw, "model": {**models[cid], "id": cid}, "choices": rest, "check": clip}


# Returns: The bytes of model ``m``'s files, or None when its kind is unknown or a part is not
#   pinned by path, size and sha256.
def _bytes(m: dict) -> int | None:
    parts = KIND_PARTS.get(str(m.get("kind") or "whisper"))
    files = m.get("files") or {}
    if not parts or not m.get("source") or not m.get("revision"):
        return None
    if any(not isinstance(files.get(p), dict) or not files[p].get("path")
           or not files[p].get("size") or not files[p].get("sha256") for p in parts):
        return None
    return sum(int(files[p]["size"]) for p in parts)


# Returns: The id of the lightest model section ``raw`` pins completely, by the size of its files.
def lightest(raw: dict) -> str:
    sizes = {cid: n for cid, m in _models(raw).items() if (n := _bytes(m)) is not None}
    return min(sizes, key=sizes.get) if sizes else str((raw.get("model") or {}).get("id") or "")


# An installed voice folder's name (never a choice's, the voices' or the noise filter's).
_HOME = re.compile(re.escape(PREFIX) + r"[0-9a-f]{12}$")


# Returns: The id of this installation's default model (the module header): the one installed as
#   pinned now, else the one an earlier folder here was installed with (its pins have changed
#   since), else the section's own where a model was chosen before, else the lightest.
def default_id(raw: dict) -> str:
    named = str((raw.get("model") or {}).get("id") or "")
    models = _models(raw)
    root = toolchains.install_root()
    homes = [h for h in (sorted(root.glob(PREFIX + "*")) if root.is_dir() else [])
             if _HOME.fullmatch(h.name) and _marker(h)]
    if homes:
        for cid in models:
            decl = with_default(raw, cid)
            if _marker(home_dir(decl)) == digest(decl):
                return cid
        before = {_source(h) for h in homes}
        for cid, m in models.items():
            if m.get("source") in before:
                return cid
        return named
    return named if _chosen_before() else lightest(raw)


# Returns: The folders of earlier pins of a speech model that is installed as pinned now: a
#   voice-<12 hex> folder that is not any pinned model's folder (home_dir) and holds the same
#   model repository as one that is, each its own engine and model. A folder of a model with no
#   current installation stays (it is what its person chose, and what default_id reads).
def superseded() -> list[Path]:
    raw = section()
    root = toolchains.install_root()
    if not raw.get("model") or not root.is_dir():
        return []
    current = {}
    for cid in _models(raw):
        decl = with_default(raw, cid)
        home = home_dir(decl)
        current[home] = _source(home) if _marker(home) == digest(decl) else ""
    have = {src for src in current.values() if src}
    return [h for h in sorted(root.glob(PREFIX + "*"))
            if _HOME.fullmatch(h.name) and h not in current and h.is_dir()
            and not h.is_symlink() and _marker(h) and _source(h) in have]


# Returns: The repository of the model an installed folder holds (its runtime.json), or "".
def _source(home: Path) -> str:
    try:
        return str(json.loads((home / INFO).read_text(encoding="utf-8"))["model"]["source"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


# Returns: Whether a speech model was chosen here before (<config_dir>/voice.json, "model").
def _chosen_before() -> bool:
    from harness.runtime import private_json

    try:
        doc = json.loads((private_json.config_dir() / "voice.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - none, or a folder this process may not read: not chosen
        return False
    return isinstance(doc, dict) and bool(doc.get("model"))


# Returns: This computer's memory in MB, or 0 when it cannot be read.
def computer_mb() -> int:
    if sys.platform == "win32":
        from harness.runtime import windows_process

        return windows_process.memory_bytes() // (1 << 20)
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1 << 20)
    except (AttributeError, OSError, ValueError):
        return 0


# Returns: Why the speech engine cannot run on this computer, in plain words, or "": it has no
#   build for it (its wheels: WHEELS, glibc, Haskap's Python), or too little memory
#   (COMPUTER_MB).
def cannot_run() -> str:
    here = (sys.platform, platform.machine().lower())
    if here not in WHEELS:
        return (f"the speech engine has no build for this computer ({platform.system()} on "
                f"{platform.machine()})")
    if here[0] == "linux" and platform.libc_ver()[0] != "glibc":
        return "the speech engine has no build for a Linux without glibc"
    if sys.version_info[:2] != PYTHON:
        return (f"the speech engine's build is for Python {PYTHON[0]}.{PYTHON[1]}, and Haskap "
                f"runs on {sys.version_info[0]}.{sys.version_info[1]} here")
    mb = computer_mb()
    if 0 < mb < COMPUTER_MB * 95 // 100:
        return (f"voice input needs {COMPUTER_MB // 1024} GB of memory, and this computer has "
                f"{mb / 1024:.1f} GB")
    return ""


# The words about a model that the person reads (Settings, Voice input), not its pins: they
# may change without installing the model again.
WORDS = ("id", "label", "summary", "good_at", "languages", "memory_mb")


# Returns: The section without the other models one may choose (voice.choices, each installed
#   on its own, harness.voice.choices), without the voice call's speech (voice.speech, installed
#   on its own, harness.voice.speech), without the noise filter (voice.denoise, installed on its
#   own, harness.voice.denoise) and without the default model's WORDS.
def pinned(decl: dict) -> dict:
    out = {k: v for k, v in decl.items() if k not in ("choices", "speech", "stage", "denoise")}
    if isinstance(out.get("model"), dict):
        out["model"] = {k: v for k, v in out["model"].items() if k not in WORDS}
    return out


# Returns: The sha256 hex digest of the pins: the section (pinned()), LAYOUT and the files it
#   names (the requirement file and the licence policy; an unreadable one counts as empty).
def digest(decl: dict | None = None) -> str:
    from harness.paths import harness_root

    decl = declared() if decl is None else decl
    h = hashlib.sha256(json.dumps({"layout": LAYOUT, "voice": pinned(decl)},
                                  sort_keys=True).encode())
    for rel in (decl.get("requirements"), decl.get("licence_policy")):
        try:
            h.update((harness_root() / str(rel or "")).read_bytes())
        except OSError:
            h.update(b"")
    return h.hexdigest()


# Returns: The folder the declared voice input is installed in: install_root()/voice-<12>.
def home_dir(decl: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(decl)[:12]}"


# Returns: The download URL of a file of the pinned model repository at its pinned revision.
def file_url(model: dict, path: str) -> str:
    return f"{str(model['source']).rstrip('/')}/resolve/{model['revision']}/{path}"


# Returns: The digest in a folder's marker (stripped), or "" when unreadable.
def _marker(home: Path) -> str:
    try:
        return (home / toolchains.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


# Returns: The installed voice input of the declared pins, or None (files only; nothing runs).
def find() -> Runtime | None:
    decl = declared()
    model = decl.get("model") or {}
    files = model.get("files") or {}
    parts = KIND_PARTS.get(str(model.get("kind") or "whisper"), ())
    if not decl or not parts or any(part not in files for part in parts):
        return None
    home = home_dir(decl)
    if _marker(home) != digest(decl) or not (home / ENGINE).is_dir():
        return None
    try:
        meta = json.loads((home / INFO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    m = Model(name=str(model.get("label") or model.get("name") or "the pinned model"),
              licence=str(model.get("licence") or ""), source=str(model.get("source") or ""),
              id=str(model.get("id") or ""), kind=str(model.get("kind") or "whisper"),
              memory_mb=int(model.get("memory_mb") or MEMORY_MB),
              **{part: home / MODEL / Path(str(files[part]["path"])).name for part in parts})
    check = home / CHECK / Path(str((decl.get("check") or {}).get("path") or "check.wav")).name
    return Runtime(home=home, engine=home / ENGINE, model=m, check=check,
                   versions=dict((meta if isinstance(meta, dict) else {}).get("versions") or {}))


# Says whether voice input can be used here (files only; the installer ran its self-check).
# Returns: {"state": "ready"|"not_installed"|"unavailable" (not installed, and the engine cannot
#   run on this computer: cannot_run), "detail", "fix", "home", "model", "engine"}.
def preflight() -> dict:
    decl = declared()
    if not decl:
        return {"state": "not_installed", "detail": tr("This Haskap pins no speech model."),
                "fix": "", "home": "", "model": "", "engine": ""}
    rt = find()
    if rt is None:
        why = cannot_run()
        if why:
            return {"state": "unavailable", "detail": tr("Voice input cannot run here: {why}.", why=why),
                    "fix": "", "home": "", "model": "", "engine": ""}
        size = _bytes(decl.get("model") or {}) or 0
        return {"state": "not_installed",
                "detail": tr("Voice input is not installed. {how}", how=how_to_install(
                    "model", mb=(ENGINE_BYTES + size) // 1_000_000)),
                "fix": "" if _desktop_app() else INSTALL_HINT, "home": str(home_dir(decl)),
                "model": "", "engine": ""}
    engine = decl.get("engine") or {}
    return {"state": "ready", "detail": tr("Voice input: ready."), "fix": "", "home": str(rt.home),
            "model": rt.model.name, "engine": f"{engine.get('name', '')} "
                                              f"{engine.get('version', '')}".strip()}


# Returns: The sha256 hex digest of a file, read in 1 MiB blocks.
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# (path, size, mtime_ns) -> sha256 of the owner's files already checked.
_CHECKED: dict[tuple[str, int, int], str] = {}


# Returns: The sha256 of path, computed once per its size and modification time.
def _checked_digest(path: Path) -> str:
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _CHECKED:
        _CHECKED[key] = sha256_file(path)
    return _CHECKED[key]


# Returns: Where the owner names their own model: <config_dir>/voice-model.json.
def owner_file() -> Path:
    from harness import paths

    return paths.config_dir() / OWNER_FILE


# Returns: The owner's own model, checked file by file against the sha256 they recorded, or
#   None when they named none.
# Errors: OwnerModelError when the file is unreadable, a part is missing, a path is not an
#   absolute path to a file, or a digest differs (the model is then not used).
def owner_model(where: Path | None = None) -> Model | None:
    where = owner_file() if where is None else where
    if not where.exists():
        return None
    try:
        spec = json.loads(where.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OwnerModelError(f"{where} cannot be read as JSON ({type(exc).__name__})") from None
    if not isinstance(spec, dict):
        raise OwnerModelError(f"{where} must hold a JSON object")
    parts: dict[str, Path] = {}
    for part in PARTS:
        entry = spec.get(part)
        if not isinstance(entry, dict) or not entry.get("path") or not entry.get("sha256"):
            raise OwnerModelError(f"{where} names no {part} (its path and sha256)")
        path = Path(os.path.expanduser(str(entry["path"])))
        if not path.is_absolute() or not path.is_file():
            raise OwnerModelError(f"the {part} of your model, {path}, is not a file")
        want = str(entry["sha256"]).strip().lower()
        try:
            got = _checked_digest(path)
        except OSError as exc:
            raise OwnerModelError(f"the {part} of your model cannot be read ({exc})") from None
        if got != want:
            raise OwnerModelError(f"the {part} of your model, {path}, is not the file you "
                                  f"recorded: its sha256 is {got}, not {want}")
        parts[part] = path
    return Model(name=str(spec.get("name") or "your own model"),
                 licence=str(spec.get("licence") or ""), source=str(spec.get("source") or ""),
                 owner=True, **parts)
